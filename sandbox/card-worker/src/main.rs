use card_worker::Status;
use std::{io::Write, process::ExitCode};

#[cfg(target_os = "linux")]
fn start() -> Status {
    // SAFETY: no pointers are passed. Clear the environment while single-threaded,
    // before ureq builds its defaults and checks for inherited proxies.
    unsafe {
        if libc::prctl(libc::PR_SET_DUMPABLE, 0, 0, 0, 0) != 0 || libc::clearenv() != 0 {
            return Status::SealFailed;
        }
    }
    std::panic::set_hook(Box::new(|_| {}));
    let Ok(filters) = card_worker::process_filters() else {
        return Status::SealFailed;
    };
    card_worker::command(std::env::args_os().skip(1), filters)
}

#[cfg(not(target_os = "linux"))]
fn start() -> Status {
    Status::SealFailed
}

fn main() -> ExitCode {
    let status = start();
    let _ = writeln!(std::io::stdout().lock(), "{}", status.word());
    ExitCode::from(status as u8)
}
