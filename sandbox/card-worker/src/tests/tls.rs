//! Exercise HTTP intake and HTTPS pictures together.
use super::{common, transport};
use crate::{Status, Status::*};
use rcgen::{BasicConstraints, CertificateParams, IsCa, KeyPair};
use rustls::{ServerConfig, ServerConnection, StreamOwned, pki_types::PrivatePkcs8KeyDer};
use std::{
    fs,
    io::{BufRead, BufReader, Read, Write},
    os::unix::net::UnixStream,
    process::Command,
    sync::{Arc, mpsc},
    thread,
};

fn credentials(host: &str) -> (String, Arc<ServerConfig>) {
    let mut params = CertificateParams::default();
    params.is_ca = IsCa::Ca(BasicConstraints::Unconstrained);
    let signer = KeyPair::generate().unwrap();
    let ca = params.self_signed(&signer).unwrap();
    let key = KeyPair::generate().unwrap();
    let cert = CertificateParams::new(vec![host.into()])
        .unwrap()
        .signed_by(&key, &ca, &signer)
        .unwrap();
    #[expect(deprecated, reason = "Use the same ring provider as the worker")]
    let provider = rustls::crypto::ring::default_provider();
    let config = ServerConfig::builder_with_provider(provider.into())
        .with_safe_default_protocol_versions()
        .unwrap()
        .with_no_client_auth()
        .with_single_cert(
            vec![cert.der().clone()],
            PrivatePkcs8KeyDer::from(key.serialize_der()).into(),
        )
        .unwrap();
    (ca.pem(), Arc::new(config))
}

const PLAN: &str = r#"{"job_id":"abc","helper_id":"h","picture_path":"/p/a"}"#;

const HOST: &str = "picture.invalid";
const PHOTO: &str = "200 OK\r\nContent-Length: 4\r\n\r\ndata";
const REDIRECT: &str =
    "307 Temporary Redirect\r\nLocation: http://other:8444/\r\nContent-Length: 0\r\n\r\n";

#[derive(Clone, Copy, PartialEq)]
enum Case {
    Correct,
    NoCloseNotify,
    Untrusted,
    WrongHost,
    RedirectPlan,
    RedirectPost,
}
use Case::*;

fn respond(mut stream: impl Write, reply: &str) {
    let (status, rest) = reply.split_once("\r\n").unwrap();
    write!(stream, "HTTP/1.1 {status}\r\nConnection: close\r\n{rest}").unwrap();
}

fn exchange(case: Case, recipe: &'static str, picture_reply: &'static str, want: Status) {
    let host = if case == WrongHost {
        "other.invalid"
    } else {
        HOST
    };
    let (picture_ca, picture) = credentials(host);
    let (sender, server) = mpsc::channel::<UnixStream>();
    let settings = common::Settings::new(super::INTAKE, "https://picture.invalid:8443", 16);
    if case != Untrusted {
        fs::write(&settings.picture_ca, picture_ca).unwrap();
    }
    let handle = thread::spawn(move || {
        let mut paths = Vec::new();
        for (index, mut peer) in server.into_iter().enumerate() {
            if index == 1 {
                if recipe != "foil-v1" || case == RedirectPlan {
                    assert_eq!(peer.read(&mut [0]).unwrap(), 0);
                    continue;
                }
                let session = ServerConnection::new(picture.clone()).unwrap();
                let mut stream = StreamOwned::new(session, peer);
                let mut lines = BufReader::new(&mut stream).lines();
                let first = lines.next().unwrap();
                if matches!(case, WrongHost | Untrusted) {
                    assert!(first.is_err(), "expected a failed handshake");
                    paths.push("handshake".to_string());
                    continue;
                }
                assert_eq!(first.unwrap(), "GET /p/a HTTP/1.0");
                for line in lines {
                    if line.unwrap().is_empty() {
                        break;
                    }
                }
                assert_eq!(stream.conn.server_name(), Some(HOST));
                paths.push("/p/a".to_string());
                respond(&mut stream, picture_reply);
                if case != NoCloseNotify {
                    stream.conn.send_close_notify();
                }
                let _ = stream.flush();
                transport::finish(stream.sock);
                continue;
            }
            let mut input = BufReader::new(&mut peer);
            let mut lines = (&mut input).lines();
            let Some(line) = lines.next() else { continue };
            let line = line.unwrap();
            let path = line.split_ascii_whitespace().nth(1).unwrap();
            let mut length = 0;
            let mut photo = None;
            for line in lines {
                let line = line.unwrap();
                if line.is_empty() {
                    break;
                }
                let (name, value) = line.split_once(':').unwrap();
                match name.to_ascii_lowercase().as_str() {
                    "content-length" => length = value.trim().parse().unwrap(),
                    "x-photo" => photo = Some(value.trim().to_owned()),
                    _ => {}
                }
            }
            let mut body = vec![0; length];
            input.read_exact(&mut body).unwrap();
            paths.push(path.to_string());
            let reply = match path {
                "/intake/abc/plan" if case == RedirectPlan => REDIRECT.into(),
                "/intake/abc/plan" => {
                    format!("200 OK\r\nContent-Length: {}\r\n\r\n{PLAN}", PLAN.len())
                }
                "/intake/abc" if case == RedirectPost => REDIRECT.into(),
                "/intake/abc" => {
                    assert_eq!(want, CardReady);
                    if recipe == "foil-v1" {
                        assert_eq!(photo.as_deref(), Some("present"));
                        assert_eq!(body, b"data");
                    } else {
                        assert_eq!(photo.as_deref(), Some("none"));
                        assert!(body.is_empty());
                    }
                    "201 Created\r\nContent-Length: 0\r\n\r\n".into()
                }
                _ => panic!("unexpected path"),
            };
            respond(&mut peer, &reply);
            transport::finish(peer);
        }
        paths
    });
    let got = transport::run(&settings, "abc", recipe, &sender, &sender);
    drop(sender);
    let paths = handle.join().unwrap();
    assert_eq!(got, want);
    match want {
        NoPlan => assert_eq!(paths, ["/intake/abc/plan"]),
        PictureFailed if matches!(case, WrongHost | Untrusted) => {
            assert_eq!(paths, ["/intake/abc/plan", "handshake"])
        }
        PictureFailed | Cut | NoAccess | PictureGone => {
            assert_eq!(paths, ["/intake/abc/plan", "/p/a"])
        }
        CardReady | IntakeFailed if recipe == "foil-v1" => {
            assert_eq!(paths, ["/intake/abc/plan", "/p/a", "/intake/abc"])
        }
        CardReady => assert_eq!(paths, ["/intake/abc/plan", "/intake/abc"]),
        _ => unreachable!(),
    }
}

#[test]
fn http_intake_with_https_picture() {
    exchange(Correct, "foil-v1", PHOTO, CardReady);
}

#[test]
fn intake_refuses_redirects() {
    exchange(RedirectPlan, "foil-v1", PHOTO, NoPlan);
    exchange(RedirectPost, "foil-v1", PHOTO, IntakeFailed);
}

#[test]
fn wrong_host() {
    exchange(WrongHost, "foil-v1", PHOTO, PictureFailed);
}

#[test]
fn untrusted_ca() {
    exchange(Untrusted, "foil-v1", PHOTO, PictureFailed);
}

#[test]
fn refuses_redirect() {
    exchange(Correct, "foil-v1", REDIRECT, PictureFailed);
}

#[test]
fn ignores_proxy_environment() {
    let url = "http://127.0.0.1:8445";
    let child = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", "tests::tls::http_intake_with_https_picture"])
        .env("http_proxy", url)
        .env("HTTP_PROXY", url)
        .env("https_proxy", url)
        .env("HTTPS_PROXY", url)
        .env_remove("no_proxy")
        .env_remove("NO_PROXY")
        .output()
        .unwrap();
    assert!(child.status.success());
    assert!(
        String::from_utf8(child.stdout)
            .unwrap()
            .contains("1 passed")
    );
}

#[test]
fn close_delimited_picture_is_rejected() {
    exchange(Correct, "foil-v1", "200 OK\r\n\r\nda", PictureFailed);
}

#[test]
fn non_cards_skip_picture() {
    for recipe in ["envelope-v1", "tag-v1"] {
        exchange(Correct, recipe, PHOTO, CardReady);
    }
}

#[test]
fn in_memory_flow_never_posts_a_partial_body() {
    for (reply, expected) in [
        ("200 OK\r\nContent-Length: 4\r\n\r\nda", Cut),
        ("200 OK\r\nContent-Length: 4\r\n\r\ndata!", PictureFailed),
        ("403 Forbidden\r\n\r\n", NoAccess),
        ("410 Gone\r\n\r\n", PictureGone),
        (
            "200 OK\r\nContent-Length: 4\r\nContent-Length: 4\r\n\r\ndata",
            PictureFailed,
        ),
        ("200 OK\r\nContent-Length: +4\r\n\r\ndata", PictureFailed),
        (
            "200 OK\r\nTransfer-Encoding: identity\r\nContent-Length: 4\r\n\r\ndata",
            PictureFailed,
        ),
    ] {
        exchange(Correct, "foil-v1", reply, expected);
    }
}

#[test]
fn tls_eof_requires_the_entire_declared_picture() {
    exchange(NoCloseNotify, "foil-v1", PHOTO, CardReady);
    exchange(
        NoCloseNotify,
        "foil-v1",
        "200 OK\r\nContent-Length: 4\r\n\r\nda",
        Cut,
    );
}
