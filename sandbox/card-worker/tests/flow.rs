//! Real HTTP requests to two separate loopback origins.
mod common;

use card_worker::{
    Status::{self, *},
    run,
};
use std::{
    collections::HashMap,
    io::{BufRead, BufReader, Read, Write},
    net::{SocketAddr, TcpListener, TcpStream},
    thread::{self, JoinHandle},
    time::Duration,
};

const PHOTO: &[u8] = b"\x89PNG\r\n\x1a\n\0\xff";
const PLAN: &[u8] = br#"{"job_id":"job-1","helper_id":"A_9","picture_path":"/p/example.png"}"#;
const NONE: &[u8] = br#"{"job_id":"job-1","helper_id":"A_9","picture_path":null}"#;

struct Request {
    line: String,
    headers: HashMap<String, String>,
    body: Vec<u8>,
}

struct Server(SocketAddr, JoinHandle<Vec<Request>>);

impl Server {
    fn start(reply: impl Fn(&str) -> (u16, &'static [u8], usize) + Send + 'static) -> Self {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let addr = listener.local_addr().unwrap();
        let handle = thread::spawn(move || {
            let mut requests = Vec::new();
            for stream in listener.incoming() {
                let mut stream = stream.unwrap();
                stream
                    .set_read_timeout(Some(Duration::from_secs(3)))
                    .unwrap();
                let mut input = BufReader::new(&stream);
                let mut lines = (&mut input).lines();
                let Some(line) = lines.next() else { break }; // Empty connection stops the server.
                let line = line.unwrap();
                let mut headers = HashMap::new();
                for header in lines {
                    let header = header.unwrap();
                    if header.is_empty() {
                        break;
                    }
                    let (key, value) = header.split_once(':').unwrap();
                    assert!(
                        headers
                            .insert(key.to_lowercase(), value.trim().to_owned())
                            .is_none()
                    );
                }
                let size = headers
                    .get("content-length")
                    .map_or(0, |s| s.parse().unwrap());
                let mut body = vec![0; size];
                input.read_exact(&mut body).unwrap();
                let (code, data, length) = reply(&line);
                requests.push(Request {
                    line,
                    headers,
                    body,
                });
                let mut output = format!("HTTP/1.1 {code} Result\r\nContent-Type: application/json\r\nContent-Length: {length}\r\nConnection: close\r\n\r\n").into_bytes();
                output.extend_from_slice(data);
                stream.write_all(&output).unwrap();
            }
            requests
        });
        Self(addr, handle)
    }

    fn finish(self) -> Vec<Request> {
        drop(TcpStream::connect(self.0).unwrap());
        self.1.join().unwrap()
    }
}

fn check(
    plan: &'static [u8],
    picture_code: u16,
    bytes: &'static [u8],
    limit: u64,
    post_code: u16,
    want: Status,
) {
    let intake = Server::start(move |line| {
        if line.starts_with("GET ") {
            (200, plan, plan.len())
        } else {
            (post_code, b"{}", 2)
        }
    });
    let picture = Server::start(move |_| (picture_code, bytes, PHOTO.len()));
    let settings = common::Settings::new(
        &format!("http://{}", intake.0),
        &format!("http://{}", picture.0),
        limit,
    );
    let got = run(&["job-1", "post-v1"], &settings.path, settings.uid);
    let requests = intake.finish();
    let gets = picture.finish();
    assert_eq!(got, want);
    assert_eq!(requests[0].line, "GET /intake/job-1/plan HTTP/1.1");
    if plan == PLAN {
        assert_eq!(gets.len(), 1);
        assert_eq!(gets[0].line, "GET /p/example.png HTTP/1.1");
        assert_eq!(
            gets[0].headers["user-agent"],
            "say-uncheese-card-worker/0.1"
        );
        assert_eq!(gets[0].headers["x-helper-id"], "A_9");
    } else {
        assert!(gets.is_empty());
    }
    if !matches!(want, CardReady | IntakeRefused | IntakeFailed) {
        assert_eq!(requests.len(), 1, "only the plan request is allowed");
        assert!(requests[0].body.is_empty());
        return;
    }
    assert_eq!(requests.len(), 2);
    let post = &requests[1];
    assert_eq!(post.line, "POST /intake/job-1 HTTP/1.1");
    assert_eq!(post.headers["content-type"], "application/octet-stream");
    assert_eq!(post.headers["x-recipe-id"], "post-v1");
    assert_eq!(post.headers["x-helper-id"], "A_9");
    assert_eq!(
        post.headers["x-photo"],
        if plan == NONE { "none" } else { "present" }
    );
    assert_eq!(post.headers["content-length"], post.body.len().to_string());
    assert_eq!(post.body, if plan == NONE { &[][..] } else { bytes });
}

#[test]
fn ready_with_photo() {
    check(PLAN, 200, PHOTO, PHOTO.len() as u64, 201, CardReady);
}

#[test]
fn ready_without_photo() {
    check(NONE, 200, PHOTO, 100, 201, CardReady);
}

#[test]
fn gone() {
    check(PLAN, 410, PHOTO, 100, 201, PictureGone);
}

#[test]
fn access_denied() {
    check(PLAN, 403, PHOTO, 100, 201, NoAccess);
}

#[test]
fn half_a_picture_never_reaches_intake() {
    check(PLAN, 200, &PHOTO[..PHOTO.len() / 2], 100, 201, Cut);
}

#[test]
fn picture_over_limit() {
    check(PLAN, 200, PHOTO, 1, 201, PictureFailed);
}

#[test]
fn refused() {
    check(PLAN, 200, PHOTO, 100, 400, IntakeRefused);
}

#[test]
fn host_failed() {
    check(PLAN, 200, PHOTO, 100, 500, IntakeFailed);
}

#[test]
fn invalid_json() {
    check(b"{", 200, PHOTO, 100, 201, NoPlan);
}
