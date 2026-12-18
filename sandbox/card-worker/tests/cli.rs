use std::process::Command;

#[test]
fn seal_precedes_argument_handling() {
    let output = Command::new(env!("CARGO_BIN_EXE_card-worker"))
        .output()
        .unwrap();
    let (code, word) = if cfg!(target_os = "linux") {
        (2, "BAD_INPUT\n")
    } else {
        (3, "SEAL_FAILED\n")
    };
    assert_eq!(output.status.code(), Some(code));
    assert_eq!(output.stdout, word.as_bytes());
    assert!(output.stderr.is_empty());
}

mod common;
use card_worker::{Status::*, run};
use std::{fs, os::unix::fs::PermissionsExt, path::Path};

#[test]
fn rejects_bad_argv_before_config() {
    let path = Path::new("missing-worker-config");
    for args in [
        &[][..],
        &["abc"],
        &["abc", "foil-v1", "extra"],
        &["-abc", "foil-v1"],
        &["abc", "-foil-v1"],
    ] {
        assert_eq!(run(args, path, 0), BadInput);
    }
    assert_eq!(run(&["abc", "foil-v1"], path, 0), ConfigUnsafe);
}

#[test]
fn refuses_wrong_owner_and_group_or_world_write() {
    let cfg = common::Settings::new(
        "http://host.openshell.internal:8091",
        "https://localhost",
        8,
    );
    let args = &["abc", "foil-v1"];
    assert_eq!(run(args, &cfg.path, cfg.uid ^ 1), ConfigUnsafe);
    for mode in [0o620, 0o602, 0o666, 0o020] {
        fs::set_permissions(&cfg.path, fs::Permissions::from_mode(mode)).unwrap();
        assert_eq!(run(args, &cfg.path, cfg.uid), ConfigUnsafe);
    }
}

#[cfg(target_os = "linux")]
#[test]
fn traced_exec_fails_before_argv() {
    use std::{io, os::unix::process::CommandExt, process::Stdio};

    let mut command = Command::new(env!("CARGO_BIN_EXE_card-worker"));
    command.stdout(Stdio::piped()).stderr(Stdio::piped());
    // SAFETY: the child makes only a ptrace syscall before exec.
    unsafe {
        command.pre_exec(|| {
            if libc::ptrace(libc::PTRACE_TRACEME, 0, 0usize, 0usize) == -1 {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        });
    }
    let child = command.spawn().unwrap();
    let pid = child.id() as libc::pid_t;
    let mut status = 0;
    // SAFETY: wait for our own child's exec trap, then let it run while traced.
    unsafe {
        assert_eq!(libc::waitpid(pid, &mut status, 0), pid);
        assert!(libc::WIFSTOPPED(status));
        assert_eq!(libc::WSTOPSIG(status), libc::SIGTRAP);
        assert_eq!(libc::ptrace(libc::PTRACE_CONT, pid, 0usize, 0usize), 0);
    }
    let output = child.wait_with_output().unwrap();
    assert_eq!(output.status.code(), Some(SealFailed as i32));
    assert_eq!(output.stdout, b"SEAL_FAILED\n");
    assert!(output.stderr.is_empty());
}

#[cfg(target_os = "linux")]
#[test]
fn wrong_filter_count_fails_before_loading_ca() {
    let cfg = common::Settings::new(
        "http://host.openshell.internal:8091",
        "https://localhost",
        8,
    );
    let mut data: serde_json::Value =
        serde_json::from_slice(&fs::read(&cfg.path).unwrap()).unwrap();
    data["expected_seccomp_filters"] = (common::filters() + 1).into();
    data["picture_ca"] = "/missing-picture".into();
    fs::write(&cfg.path, data.to_string()).unwrap();
    assert_eq!(run(&["abc", "foil-v1"], &cfg.path, cfg.uid), SealFailed);
}
