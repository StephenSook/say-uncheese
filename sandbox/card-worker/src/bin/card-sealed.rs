//! Seal memory first, then render using only the streams inherited at exec.
use card_worker::{Status, Status::*, Streams, command, finish, process_filters};
use std::{mem::MaybeUninit, net::TcpStream, os::fd::FromRawFd, process::ExitCode};

#[cfg(target_os = "linux")]
fn init() -> Result<(), Status> {
    // SAFETY: the 0711 image starts sealed. Repeat the seal and clear the
    // environment while still single-threaded.
    unsafe {
        if libc::prctl(libc::PR_SET_DUMPABLE, 0, 0, 0, 0) != 0 || libc::clearenv() != 0 {
            return Err(SealFailed);
        }
    }
    Ok(())
}

#[cfg(not(target_os = "linux"))]
fn init() -> Result<(), Status> {
    Err(SealFailed)
}

fn connected(fd: i32) -> bool {
    let mut stat = MaybeUninit::uninit();
    let mut kind: libc::c_int = 0;
    let mut size = size_of_val(&kind) as libc::socklen_t;
    let mut peer = MaybeUninit::<libc::sockaddr_storage>::uninit();
    let mut len = size_of_val(&peer) as libc::socklen_t;
    // SAFETY: each output has the supplied size. Read stat only on success.
    unsafe {
        libc::fstat(fd, stat.as_mut_ptr()) == 0
            && stat.assume_init().st_mode & libc::S_IFMT == libc::S_IFSOCK
            && libc::getsockopt(
                fd,
                libc::SOL_SOCKET,
                libc::SO_TYPE,
                (&raw mut kind).cast(),
                &mut size,
            ) == 0
            && kind == libc::SOCK_STREAM
            && libc::getpeername(fd, peer.as_mut_ptr().cast(), &mut len) == 0
    }
}

fn inherited(fd: i32) -> Result<TcpStream, Status> {
    if !connected(fd) {
        return Err(SealFailed);
    }
    // SAFETY: the entry point takes each inherited stream exactly once.
    Ok(unsafe { TcpStream::from_raw_fd(fd) })
}

fn start() -> Result<(), Status> {
    init()?;
    std::panic::set_hook(Box::new(|_| {}));
    let filters = process_filters()?;
    let args = std::env::args_os().skip(1).collect::<Vec<_>>();
    let cmd = command(&args, true)?;
    let cfg = cmd.config(Some(filters))?;
    let streams = Streams {
        plan: inherited(3)?,
        card: inherited(4)?,
        picture: match cmd.state {
            Some("open") => Ok(inherited(5)?),
            Some("no-access") => Err(NoAccess),
            Some("failed") => Err(PictureFailed),
            _ => return Err(BadInput),
        },
    };
    cmd.render(&cfg, streams)
}

fn main() -> ExitCode {
    finish(start().err().unwrap_or(CardReady))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        fs::File,
        os::{
            fd::AsRawFd,
            unix::net::{UnixDatagram, UnixStream},
        },
    };

    #[test]
    fn require_connected_streams() {
        let (stream, _peer) = UnixStream::pair().unwrap();
        let (datagram, _other) = UnixDatagram::pair().unwrap();
        let file = File::open("/dev/null").unwrap();
        assert!(connected(stream.as_raw_fd()));
        assert!(!connected(file.as_raw_fd()));
        assert!(!connected(datagram.as_raw_fd()));
        assert!(!connected(-1));
    }
}
