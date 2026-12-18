//! Exercise the library over TLS, with no changes to the test runner's environment.
mod common;

use card_worker::{Status, Status::*, run};
use rcgen::{BasicConstraints, CertificateParams, IsCa, KeyPair};
use rustls::{ServerConfig, ServerConnection, StreamOwned, pki_types::PrivatePkcs8KeyDer};
use std::{
    fs,
    io::{BufRead, BufReader, ErrorKind, Read, Write},
    net::{TcpListener, TcpStream},
    process::Command,
    sync::Arc,
    thread,
    time::Duration,
};

fn listener() -> TcpListener {
    TcpListener::bind(("127.0.0.1", 0)).unwrap()
}

fn untouched(listener: TcpListener) {
    listener.set_nonblocking(true).unwrap();
    assert_eq!(listener.accept().unwrap_err().kind(), ErrorKind::WouldBlock);
}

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

fn exchange(host: &str, trusted: bool, recipe: &'static str, picture_reply: String, want: Status) {
    let (ca, tls) = credentials(host);
    let server = listener();
    let addr = server.local_addr().unwrap();
    let base = format!("https://{addr}");
    let settings = common::Settings::new(&base, &base, 16);
    if trusted {
        fs::write(&settings.ca, ca).unwrap();
    }
    let handle = thread::spawn(move || {
        let mut paths = Vec::new();
        for tcp in server.incoming() {
            let tcp = tcp.unwrap();
            tcp.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
            if tcp.peek(&mut [0]).unwrap() == 0 {
                break; // Shutdown connection after run returns.
            }
            let session = ServerConnection::new(tls.clone()).unwrap();
            let mut stream = StreamOwned::new(session, tcp);
            let mut input = BufReader::new(&mut stream);
            let mut lines = (&mut input).lines();
            let first = lines.next().unwrap();
            if want == NoPlan {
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
    let got = run(&["abc", recipe], &settings.path, settings.uid);
    drop(TcpStream::connect(addr).unwrap());
    let paths = handle.join().unwrap();
    assert_eq!(got, want);
    match want {
        NoPlan => assert_eq!(paths, ["handshake"]),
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
    exchange(HOST, true, "foil-v1", PHOTO.into(), CardReady);
}

#[test]
fn wrong_host() {
    exchange("other.invalid", true, "foil-v1", PHOTO.into(), NoPlan);
}

#[test]
fn untrusted_ca() {
    exchange(HOST, false, "foil-v1", PHOTO.into(), NoPlan);
}

#[test]
fn refuses_redirect() {
    let other = listener();
    let addr = other.local_addr().unwrap();
    let reply = format!("302 Found\r\nLocation: https://{addr}/p/b\r\nContent-Length: 0\r\n\r\n");
    exchange(HOST, true, "foil-v1", reply, PictureFailed);
    untouched(other);
}

#[test]
fn ignores_proxy_environment() {
    let proxy = listener();
    let url = format!("http://{}", proxy.local_addr().unwrap());
    let child = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", "https_happy_path"])
        .env("https_proxy", &url)
        .env("HTTPS_PROXY", &url)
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
    untouched(proxy);
}

#[test]
fn close_delimited_picture_is_rejected() {
    exchange(
        HOST,
        true,
        "foil-v1",
        "200 OK\r\n\r\nda".into(),
        PictureFailed,
    );
}

#[test]
fn non_cards_skip_picture() {
    for recipe in ["envelope-v1", "tag-v1"] {
        exchange(HOST, true, recipe, PHOTO.into(), CardReady);
    }
}
