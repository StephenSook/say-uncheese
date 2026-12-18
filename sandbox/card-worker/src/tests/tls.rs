//! Exercise the library over TLS, with no changes to the test runner's environment.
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

#[derive(Clone, Copy, PartialEq)]
enum Trust {
    Correct,
    Untrusted,
    WrongPlan,
    WrongPicture,
    WrongPost,
}
use Trust::*;

fn exchange(host: &str, trust: Trust, recipe: &'static str, picture_reply: String, want: Status) {
    let (ca, intake) = credentials(host);
    let (picture_ca, picture) = credentials(host);
    let (sender, server) = mpsc::channel::<UnixStream>();
    let base = "https://127.0.0.1:8443";
    let settings = common::Settings::new(base, base, 16);
    if trust != Untrusted {
        fs::write(&settings.intake_ca, ca).unwrap();
        fs::write(&settings.picture_ca, picture_ca).unwrap();
    }
    let handle = thread::spawn(move || {
        let mut paths = Vec::new();
        for (index, peer) in server.into_iter().enumerate() {
            // Use the same hostname for all requests so only the issuer changes.
            let is_picture = recipe == "foil-v1" && index == 1;
            let wrong = matches!(
                (trust, index),
                (WrongPlan, 0) | (WrongPicture, 1) | (WrongPost, 2)
            );
            let tls = if is_picture ^ wrong {
                &picture
            } else {
                &intake
            };
            let session = ServerConnection::new(tls.clone()).unwrap();
            let mut stream = StreamOwned::new(session, peer);
            let mut input = BufReader::new(&mut stream);
            let mut lines = (&mut input).lines();
            let first = lines.next().unwrap();
            if (want == NoPlan && index == 0) || wrong {
                assert!(first.is_err(), "expected a failed handshake");
                paths.push("handshake".to_string());
                continue;
            }
            let line = first.unwrap();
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
                "/intake/abc/plan" => {
                    format!("200 OK\r\nContent-Length: {}\r\n\r\n{PLAN}", PLAN.len())
                }
                "/p/a" => picture_reply.clone(),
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
            let (status, rest) = reply.split_once("\r\n").unwrap();
            write!(stream, "HTTP/1.1 {status}\r\nConnection: close\r\n{rest}").unwrap();
            stream.conn.send_close_notify();
            let _ = stream.flush();
        }
        paths
    });
    let got = transport::run(&settings, "abc", recipe, vec![(8443, sender)]);
    let paths = handle.join().unwrap();
    assert_eq!(got, want);
    match want {
        NoPlan => assert_eq!(paths, ["handshake"]),
        PictureFailed if trust == WrongPicture => {
            assert_eq!(paths, ["/intake/abc/plan", "handshake"])
        }
        IntakeFailed => assert_eq!(paths, ["/intake/abc/plan", "/p/a", "handshake"]),
        PictureFailed => assert_eq!(paths, ["/intake/abc/plan", "/p/a"]),
        CardReady if recipe == "foil-v1" => {
            assert_eq!(paths, ["/intake/abc/plan", "/p/a", "/intake/abc"])
        }
        CardReady => assert_eq!(paths, ["/intake/abc/plan", "/intake/abc"]),
        _ => unreachable!(),
    }
}

const HOST: &str = "127.0.0.1";
const PHOTO: &str = "200 OK\r\nContent-Length: 4\r\n\r\ndata";

#[test]
fn https_happy_path() {
    exchange(HOST, Correct, "foil-v1", PHOTO.into(), CardReady);
}

#[test]
fn picture_rejects_intake_ca() {
    exchange(HOST, WrongPicture, "foil-v1", PHOTO.into(), PictureFailed);
}

#[test]
fn plan_rejects_picture_ca() {
    exchange(HOST, WrongPlan, "foil-v1", PHOTO.into(), NoPlan);
}

#[test]
fn post_rejects_picture_ca() {
    exchange(HOST, WrongPost, "foil-v1", PHOTO.into(), IntakeFailed);
}

#[test]
fn wrong_host() {
    exchange("other.invalid", Correct, "foil-v1", PHOTO.into(), NoPlan);
}

#[test]
fn untrusted_ca() {
    exchange(HOST, Untrusted, "foil-v1", PHOTO.into(), NoPlan);
}

#[test]
fn refuses_redirect() {
    let addr = "127.0.0.1:8444";
    let reply = format!("302 Found\r\nLocation: https://{addr}/p/b\r\nContent-Length: 0\r\n\r\n");
    exchange(HOST, Correct, "foil-v1", reply, PictureFailed);
}

#[test]
fn ignores_proxy_environment() {
    let url = "http://127.0.0.1:8445";
    let child = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", "tests::tls::https_happy_path"])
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
    exchange(
        HOST,
        Correct,
        "foil-v1",
        "200 OK\r\n\r\nda".into(),
        PictureFailed,
    );
}

#[test]
fn non_cards_skip_picture() {
    for recipe in ["envelope-v1", "tag-v1"] {
        exchange(HOST, Correct, recipe, PHOTO.into(), CardReady);
    }
}
