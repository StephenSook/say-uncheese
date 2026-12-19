//! Hand the renderer connected sockets without binding ports.
use super::common::Settings;
use crate::{ProbeOutcome, Status, Streams, load_config, make_card};
use std::{
    net::TcpStream,
    os::{fd::OwnedFd, unix::net::UnixStream},
    sync::mpsc::Sender,
    time::Duration,
};

pub fn pair() -> (TcpStream, UnixStream) {
    let (client, peer) = UnixStream::pair().unwrap();
    peer.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
    peer.set_write_timeout(Some(Duration::from_secs(3)))
        .unwrap();
    (TcpStream::from(OwnedFd::from(client)), peer)
}

pub fn run(
    settings: &Settings,
    job: &str,
    recipe: &str,
    intake: &Sender<UnixStream>,
    picture: &Sender<UnixStream>,
) -> Status {
    let cfg = load_config(&settings.path, settings.uid).unwrap();
    let socket = |server: &Sender<UnixStream>| {
        let (client, peer) = pair();
        server.send(peer).unwrap();
        client
    };
    let streams = Streams {
        plan: socket(intake),
        picture: Ok(socket(picture)),
        card: socket(intake),
    };
    make_card(
        streams,
        &cfg,
        job,
        recipe,
        |_| Ok(ProbeOutcome::Failed(libc::EACCES)),
        &settings.receipt(),
    )
    .err()
    .unwrap_or(Status::CardReady)
}

// macOS rejects timeout changes after a full peer close. Send EOF and
// keep the read half open until the renderer is finished.
pub fn finish(mut peer: UnixStream) {
    use std::io::Read;
    let _ = peer.shutdown(std::net::Shutdown::Write);
    let _ = peer.read(&mut [0]);
}
