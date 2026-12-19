//! Open the configured connections, then replace this process before any HTTP.
use card_worker::{PLAN_TIMEOUT, Status, Status::*, command, finish, host};
use http::Uri;
use std::{
    ffi::CString,
    io,
    net::{TcpStream, ToSocketAddrs},
    os::fd::IntoRawFd,
    process::ExitCode,
    ptr,
    time::{Duration, Instant},
};

fn port(origin: &Uri) -> u16 {
    origin
        .port_u16()
        .unwrap_or(if origin.scheme_str() == Some("https") {
            443
        } else {
            80
        })
}

fn connect(origin: &Uri, timeout: Duration) -> io::Result<TcpStream> {
    let start = Instant::now();
    let mut last = io::ErrorKind::AddrNotAvailable.into();
    for address in (host(origin), port(origin)).to_socket_addrs()? {
        // A second address shares the same connect deadline.
        let remaining = timeout.saturating_sub(start.elapsed());
        if remaining.is_zero() {
            return Err(io::ErrorKind::TimedOut.into());
        }
        match TcpStream::connect_timeout(&address, remaining) {
            Ok(stream) => {
                stream.set_read_timeout(Some(timeout))?;
                stream.set_write_timeout(Some(timeout))?;
                return Ok(stream);
            }
            Err(err) => last = err,
        }
    }
    Err(last)
}

fn failure(error: &io::Error) -> &'static str {
    match error.raw_os_error() {
        Some(libc::EACCES | libc::EPERM | libc::ECONNREFUSED) => "no-access",
        _ => "failed",
    }
}

fn close_from(first: i32) -> Result<(), Status> {
    // SAFETY: only the socket slots below first are still in use.
    unsafe {
        #[cfg(target_os = "linux")]
        if libc::syscall(libc::SYS_close_range, first as u32, u32::MAX, 0u32) == 0 {
            return Ok(());
        }
        let mut limit = std::mem::MaybeUninit::uninit();
        if libc::getrlimit(libc::RLIMIT_NOFILE, limit.as_mut_ptr()) != 0 {
            return Err(SealFailed);
        }
        let end = i32::try_from(limit.assume_init().rlim_max).map_err(|_| SealFailed)?;
        for fd in first..end {
            libc::close(fd);
        }
    }
    Ok(())
}

fn handoff(sockets: Vec<TcpStream>) -> Result<(), Status> {
    // All ownership passes to exec, or to process exit on failure.
    let mut sources: Vec<_> = sockets.into_iter().map(IntoRawFd::into_raw_fd).collect();
    // SAFETY: move any source that an earlier dup2 would overwrite out of the way.
    unsafe {
        for (source, dest) in sources.iter_mut().zip(3..) {
            if *source < dest {
                *source = libc::fcntl(*source, libc::F_DUPFD_CLOEXEC, 6);
                if *source < 0 {
                    return Err(SealFailed);
                }
            }
        }
        for (&source, dest) in sources.iter().zip(3..) {
            // dup2 leaves CLOEXEC alone when source == dest.
            if libc::dup2(source, dest) < 0 || libc::fcntl(dest, libc::F_SETFD, 0) < 0 {
                return Err(SealFailed);
            }
        }
    }
    close_from(3 + sources.len() as i32)
}

#[cfg(target_os = "linux")]
fn init() -> Result<(), Status> {
    // OpenShell 0.1.12 could not resolve names or connect for a non-dumpable caller.
    // SAFETY: clear the environment before starting any threads.
    if unsafe { libc::clearenv() } != 0 {
        return Err(SealFailed);
    }
    Ok(())
}

#[cfg(not(target_os = "linux"))]
fn init() -> Result<(), Status> {
    Err(SealFailed)
}

fn intake_sockets<T>(
    timeout: Duration,
    mut dial: impl FnMut(Duration) -> io::Result<T>,
) -> Result<Vec<T>, Status> {
    let mut intake = || dial(timeout.min(PLAN_TIMEOUT)).map_err(|_| NoPlan);
    Ok(vec![intake()?, intake()?])
}

fn start() -> Result<(), Status> {
    init()?;
    std::panic::set_hook(Box::new(|_| {}));
    let args = std::env::args_os().skip(1).collect::<Vec<_>>();
    let cmd = command(&args, false)?;
    let cfg = cmd.config(None)?;
    let mut sockets = intake_sockets(cfg.timeout(), |timeout| connect(&cfg.intake(), timeout))?;
    let state = match connect(&cfg.picture(), cfg.timeout()) {
        Ok(stream) => {
            sockets.push(stream);
            "open"
        }
        Err(err) => failure(&err),
    };
    let target = CString::new(cmd.target).map_err(|_| SealFailed)?;
    let job = CString::new(cmd.job).map_err(|_| BadInput)?;
    let recipe = CString::new(cmd.recipe).map_err(|_| BadInput)?;
    let state = CString::new(state).map_err(|_| SealFailed)?;
    let argv = [
        c"card-sealed".as_ptr(),
        job.as_ptr(),
        recipe.as_ptr(),
        state.as_ptr(),
        ptr::null(),
    ];
    handoff(sockets)?;
    // SAFETY: argv and the empty environment are terminated and live through exec.
    unsafe {
        libc::execve(target.as_ptr(), argv.as_ptr(), [ptr::null()].as_ptr());
    }
    Err(SealFailed)
}

fn main() -> ExitCode {
    finish(start().err().unwrap_or(SealFailed))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stalled_intake_connect_returns_no_plan() {
        use std::sync::mpsc::{RecvTimeoutError, channel};

        // No sender completes the dial. No listening port is needed.
        let (_sender, pending) = channel::<()>();
        for (configured, expected, stalled) in [(45, 10, 2), (1, 1, 1)] {
            let mut calls = 0;
            let start = Instant::now();
            let result = intake_sockets(Duration::from_secs(configured), |timeout| {
                calls += 1;
                assert_eq!(timeout, Duration::from_secs(expected));
                if calls < stalled {
                    return Ok(());
                }
                assert_eq!(
                    pending.recv_timeout(timeout),
                    Err(RecvTimeoutError::Timeout)
                );
                Err(io::ErrorKind::TimedOut.into())
            });
            assert_eq!(result, Err(NoPlan));
            assert_eq!(calls, stalled);
            assert!(start.elapsed() < Duration::from_secs(expected + 2));
        }
    }

    #[test]
    fn denied_and_failed_picture_connections_are_distinct() {
        for errno in [libc::ECONNREFUSED, libc::EPERM, libc::EACCES] {
            assert_eq!(failure(&io::Error::from_raw_os_error(errno)), "no-access");
        }
        for errno in [libc::ETIMEDOUT, libc::EMFILE, libc::ENETUNREACH] {
            assert_eq!(failure(&io::Error::from_raw_os_error(errno)), "failed");
        }
        assert_eq!(failure(&io::ErrorKind::NotFound.into()), "failed");
    }

    #[test]
    fn picture_defaults_to_https_port() {
        for (base, expected) in [
            ("https://example.invalid/", 443),
            ("https://example.invalid:8443", 8443),
            ("http://host.openshell.internal:8091", 8091),
        ] {
            assert_eq!(port(&base.parse().unwrap()), expected);
        }
    }
}
