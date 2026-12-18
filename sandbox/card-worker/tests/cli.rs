use std::process::Command;

#[test]
fn seal_precedes_argument_handling() {
    let output = Command::new(env!("CARGO_BIN_EXE_card-sealed"))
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

#[cfg(target_os = "linux")]
#[test]
fn traced_exec_fails_before_argv() {
    use std::{io, os::unix::process::CommandExt, process::Stdio};

    let mut command = Command::new(env!("CARGO_BIN_EXE_card-sealed"));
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
    assert_eq!(
        output.status.code(),
        Some(card_worker::Status::SealFailed as i32)
    );
    assert_eq!(output.stdout, b"SEAL_FAILED\n");
    assert!(output.stderr.is_empty());
}
