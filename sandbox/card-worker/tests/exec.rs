//! Only Linux can run the two entry points. The launcher uses loopback in CI.
#![cfg(all(target_os = "linux", feature = "insecure-http-for-tests"))]
mod common;

use common::Settings;
use std::{
    fs,
    io::{self, Read, Write},
    net::TcpListener,
    os::{
        fd::AsRawFd,
        unix::{fs::PermissionsExt, net::UnixStream, process::CommandExt},
    },
    process::Command,
};

#[test]
fn launcher_hands_off_only_the_expected_sockets() {
    for state in ["open", "no-access", "failed"] {
        let intake = TcpListener::bind("127.0.0.1:0").unwrap();
        let picture = TcpListener::bind("127.0.0.1:0").unwrap();
        let cfg = Settings::new(
            &format!("http://{}", intake.local_addr().unwrap()),
            &format!("https://{}", picture.local_addr().unwrap()),
            4,
        );
        // The feature accepts a config owned by the runner.
        assert_eq!(cfg.uid, unsafe { libc::geteuid() });
        let target = cfg.path.with_extension("py");
        fs::write(
            &target,
            r#"#!/usr/bin/python3 -IB
import os, socket, sys, struct
assert open('/proc/self/environ','rb').read() == b''
job, recipe, state = sys.argv[1:]
assert (job, recipe) == ('abc', 'foil-v1')
expected = [3, 4, 5] if state == 'open' else [3, 4]
for fd in range(3, 20):
    if fd not in expected:
        try:
            os.fstat(fd)
        except OSError:
            continue
        raise AssertionError(fd)
    sock = socket.socket(fileno=fd)
    for option in (socket.SO_RCVTIMEO, socket.SO_SNDTIMEO):
        assert struct.unpack('ll', sock.getsockopt(socket.SOL_SOCKET, option, 16)) == (3, 0)
    sock.sendall(bytes([fd]))
print(state)
"#,
        )
        .unwrap();
        fs::set_permissions(&target, fs::Permissions::from_mode(0o700)).unwrap();
        if state == "no-access" {
            // Keep the port reserved but refuse connects.
            assert_eq!(
                unsafe { libc::shutdown(picture.as_raw_fd(), libc::SHUT_RDWR) },
                0
            );
        }
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_card-worker"));
        cmd.arg("--test-config")
            .arg(&cfg.path)
            .arg("--test-exec")
            .arg(&target)
            .args(["abc", "foil-v1"])
            .env("EXTRA", "discard");
        // SAFETY: only async-signal-safe calls before exec. Reserve all but two
        // slots in the failure case so the third socket gets EMFILE.
        unsafe {
            cmd.pre_exec(move || {
                for fd in 3..=10 {
                    if libc::dup2(0, fd) < 0 {
                        return Err(io::Error::last_os_error());
                    }
                }
                if state == "failed"
                    && libc::setrlimit(
                        libc::RLIMIT_NOFILE,
                        &libc::rlimit {
                            rlim_cur: 13,
                            rlim_max: 13,
                        },
                    ) != 0
                {
                    return Err(io::Error::last_os_error());
                }
                Ok(())
            });
        }
        let output = cmd.output().unwrap();
        fs::remove_file(target).unwrap();
        assert!(output.status.success(), "{output:?}");
        assert_eq!(output.stdout, format!("{state}\n").as_bytes());
        for (listener, fd) in [(&intake, 3), (&intake, 4), (&picture, 5)] {
            if fd == 5 && state != "open" {
                break;
            }
            listener.set_nonblocking(true).unwrap();
            let mut byte = [0];
            listener.accept().unwrap().0.read_exact(&mut byte).unwrap();
            assert_eq!(byte, [fd]);
        }
    }
}

#[test]
fn renderer_requires_streams_and_skips_the_unused_picture() {
    let cfg = Settings::new("http://127.0.0.1:8001", "https://localhost", 4);
    for bad in [3, 4, 5, 0] {
        let (plan, mut plan_peer) = UnixStream::pair().unwrap();
        let (card, mut card_peer) = UnixStream::pair().unwrap();
        let (picture, mut picture_peer) = UnixStream::pair().unwrap();
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_card-sealed"));
        cmd.arg("--test-config")
            .arg(&cfg.path)
            .args(["abc", "foil-v1", "open"]);
        let fds = [plan.as_raw_fd(), card.as_raw_fd(), picture.as_raw_fd()];
        // SAFETY: descriptors stay open until the child has executed.
        unsafe {
            cmd.pre_exec(move || {
                // Another test may release a low descriptor between pair creations.
                let copies = fds.map(|fd| libc::fcntl(fd, libc::F_DUPFD_CLOEXEC, 6));
                for (source, dest) in copies.into_iter().zip(3..=5) {
                    if libc::dup2(if dest == bad { 0 } else { source }, dest) < 0
                        || libc::fcntl(dest, libc::F_SETFD, 0) < 0
                    {
                        return Err(io::Error::last_os_error());
                    }
                }
                Ok(())
            });
        }
        let data = r#"{"job_id":"abc","helper_id":"h","picture_path":null}"#;
        write!(
            plan_peer,
            "HTTP/1.0 200 OK\r\nContent-Length: {}\r\n\r\n{data}",
            data.len()
        )
        .unwrap();
        plan_peer.shutdown(std::net::Shutdown::Write).unwrap();
        card_peer
            .write_all(b"HTTP/1.0 201 Created\r\nContent-Length: 0\r\n\r\n")
            .unwrap();
        let out = cmd.output().unwrap();
        drop((plan, card, picture));
        assert_eq!(
            out.stdout,
            if bad == 0 {
                &b"CARD_READY\n"[..]
            } else {
                b"SEAL_FAILED\n"
            }
        );
        assert_eq!(out.status.code(), Some(if bad == 0 { 0 } else { 3 }));
        assert_eq!(picture_peer.read(&mut [0]).unwrap(), 0);
    }
}
