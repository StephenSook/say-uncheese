use super::*;
use std::os::unix::fs::PermissionsExt;
use std::{
    fs,
    io::{self, ErrorKind},
};

#[test]
fn words_and_codes_match_the_contract() {
    for (status, word, code) in [
        (CardReady, "CARD_READY", 0),
        (BadInput, "BAD_INPUT", 2),
        (SealFailed, "SEAL_FAILED", 3),
        (ConfigUnsafe, "CONFIG_UNSAFE", 4),
        (NoPlan, "NO_PLAN", 5),
        (NoAccess, "NO_ACCESS", 6),
        (PictureGone, "PICTURE_GONE", 7),
        (Cut, "CUT", 8),
        (PictureFailed, "PICTURE_FAILED", 9),
        (IntakeRefused, "INTAKE_REFUSED", 10),
        (IntakeFailed, "INTAKE_FAILED", 11),
    ] {
        assert_eq!((status.word(), status as u8), (word, code));
    }
}

#[test]
fn only_two_valid_ids() {
    for recipe in ["globe-v1", "foil-v1", "post-v1", "tag-v1", "envelope-v1"] {
        assert_eq!(parse_args(&["0-a", recipe]), Ok(("0-a", recipe)));
    }
    assert!(parse_args(&[&"x".repeat(63), "tag-v1"]).is_ok());
    for job in [
        "-aa",
        "ab",
        "Abc",
        "ab/",
        "abc\n",
        "a_a",
        "aé",
        &"x".repeat(64),
    ] {
        assert_eq!(parse_args(&[job, "foil-v1"]), Err(BadInput));
    }
    assert_eq!(parse_args(&["abc", "post-v2"]), Err(BadInput));
}

#[test]
fn join_keeps_port_and_one_slash() {
    for base in ["http://localhost:8091", "http://localhost:8091/"] {
        let origin: Uri = base.parse().unwrap();
        assert_eq!(origin.authority().unwrap().as_str(), "localhost:8091");
        assert_eq!(origin.path(), "/");
    }
}

#[test]
fn plan_requires_matching_job_and_explicit_picture_choice() {
    let none = br#"{"job_id":"abc","helper_id":"a","picture_path":null}"#;
    assert!(parse_plan(none, "abc").unwrap().picture_path.is_none());
    assert_eq!(parse_plan(none, "other").err(), Some(NoPlan));
    for bad in [
        "{}",
        "?",
        r#"{"job_id":"abc","helper_id":"h"}"#,
        r#"{"job_id":"abc","helper_id":"h","picture_path":null,"picture_path":null}"#,
    ] {
        assert_eq!(parse_plan(bad.as_bytes(), "abc").err(), Some(NoPlan));
    }
}

#[test]
fn plan_fields_cannot_change_the_request() {
    let check = |helper: &str, path: &str| {
        let value = serde_json::json!({"job_id":"abc", "helper_id":helper, "picture_path":path});
        parse_plan(value.to_string().as_bytes(), "abc")
    };
    assert!(check("A_9-", "/p/A.9_-").is_ok());
    assert!(check(&"X".repeat(64), &format!("/p/{}", "0".repeat(100))).is_ok());
    for helper in ["", "a b", "a\r\nX: y", "é", &"X".repeat(65)] {
        assert_eq!(check(helper, "/p/a").err(), Some(NoPlan));
    }
    for path in [
        "/p/",
        "/p/..",
        "/p/a/../b",
        "/p/.a",
        "/p/a?x",
        "/p/a%2fb",
        "//host",
        "https://host/p/a",
        &format!("/p/{}", "a".repeat(101)),
    ] {
        assert_eq!(check("a", path).err(), Some(NoPlan));
    }
}

// Simulate only the create denial so the offline tests still validate the CA.
fn test_tls(config: &Config) -> Result<ClientConfig, Status> {
    picture_tls(&config.picture_ca, |_| {
        Ok(ProbeOutcome::Failed(libc::EACCES))
    })
}

#[test]
fn only_configured_roots_no_proxy_or_redirects() {
    let file = settings();
    let cfg = load_config(&file.path, file.uid).unwrap();
    let tls = test_tls(&cfg).unwrap();
    assert!(tls.enable_sni);
    assert!(!tls.crypto_provider().cipher_suites.is_empty());
    // The TLS exchanges also check untrusted peers, redirects and proxy settings.
    assert_eq!(host(&cfg.picture()), "picture.invalid");
}

#[test]
fn picture_status_before_body() {
    assert_eq!(picture_status(200), Ok(()));
    assert_eq!(picture_status(403), Err(NoAccess));
    assert_eq!(picture_status(410), Err(PictureGone));
    for code in [206, 302, 404, 500] {
        assert_eq!(picture_status(code), Err(PictureFailed));
    }
}

#[test]
fn only_created_means_ready() {
    assert_eq!(intake_status(Some(201)), Ok(()));
    for code in [400, 403, 404, 413, 499] {
        assert_eq!(intake_status(Some(code)), Err(IntakeRefused));
    }
    for outcome in [None, Some(200), Some(307), Some(500)] {
        assert_eq!(intake_status(outcome), Err(IntakeFailed));
    }
}

struct Broken(ErrorKind);
impl Read for Broken {
    fn read(&mut self, _: &mut [u8]) -> io::Result<usize> {
        Err(self.0.into())
    }
}

#[test]
fn receipt_in_a_new_workspace() {
    let file = settings();
    let workspace = file.path.with_extension("workspace");
    let state = workspace.join("say-uncheese-job-1.json");
    record_picture(&state, 3, 10).unwrap();
    assert_eq!(
        fs::read(&state).unwrap(),
        include_bytes!("../tests/picture-state.json")
    );
    fs::remove_file(state).unwrap();
    fs::remove_dir(workspace).unwrap();
}

#[test]
fn picture_receipt_records_body_bytes_and_keeps_status() {
    fn check(reader: impl Read, received: u64, status: Status, word: &str) {
        let file = settings();
        let state = file.receipt();
        let result = read_picture(reader, Some(10), 10, &state);
        let got = result.err().unwrap_or(CardReady);
        assert_eq!((got, got.word()), (status, word));
        let data = fs::read(&state).expect("worker did not record the picture read");
        if received == 3 {
            assert_eq!(data, include_bytes!("../tests/picture-state.json"));
        }
        assert_eq!(
            serde_json::from_slice::<serde_json::Value>(&data).unwrap(),
            serde_json::json!({"picture_bytes_received":received,"picture_bytes_declared":10})
        );
    }
    check(
        (&b"abc"[..]).chain(Broken(ErrorKind::ConnectionReset)),
        3,
        Cut,
        "CUT",
    );
    check(&b"abc"[..], 3, Cut, "CUT");
    check(&b"0123456789"[..], 10, CardReady, "CARD_READY");
    check(
        Broken(ErrorKind::InvalidData),
        0,
        PictureFailed,
        "PICTURE_FAILED",
    );
    check(&b"0123456789extra"[..], 11, PictureFailed, "PICTURE_FAILED");
}

fn read_body(reader: impl Read, length: Option<u64>, limit: u64) -> Result<Picture, Status> {
    read_picture(reader, length, limit, &settings().receipt())
}

#[test]
fn exact_limit_empty_oversize_and_short_read() {
    let bytes = &b"abcd"[..];
    assert_eq!(read_body(bytes, Some(4), 4).unwrap().0, bytes);
    assert_eq!(read_body(bytes, Some(4), 3).err(), Some(PictureFailed));
    assert_eq!(
        read_body(io::empty(), Some(0), 4).err(),
        Some(PictureFailed)
    );
    assert_eq!(read_body(bytes, Some(5), 5).err(), Some(Cut));
}

#[test]
fn body_errors_are_distinct_from_connect_errors() {
    for kind in [
        ErrorKind::ConnectionReset,
        ErrorKind::UnexpectedEof,
        ErrorKind::TimedOut,
    ] {
        assert_eq!(read_body(Broken(kind), Some(4), 4).err(), Some(Cut));
    }
    assert_eq!(
        read_body(Broken(ErrorKind::InvalidData), Some(4), 4).err(),
        Some(PictureFailed)
    );
}

#[path = "../tests/common/mod.rs"]
mod common;
#[cfg(feature = "insecure-http-for-tests")]
mod flow;
mod tls;
mod transport;
mod trust;

const INTAKE: &str = "http://host.openshell.internal:8091";
const PICTURE: &str = "https://picture.invalid";

#[test]
fn intake_accepts_gateway_with_explicit_port() {
    for base in [
        INTAKE,
        "http://host.openshell.internal:1/",
        "http://host.openshell.internal:65535",
    ] {
        let file = common::Settings::new(base, PICTURE, 4);
        assert_eq!(load_config(&file.path, file.uid).unwrap().intake_base, base);
    }
}

#[test]
fn intake_rejects_other_origins_and_malformed_ports() {
    for base in [
        "https://host.openshell.internal:8091",
        "http://localhost:8091",
        "http://other:8091",
        "http://127.0.0.2:8091",
        "http://user@host.openshell.internal:8091",
        "http://host.openshell.internal.example:8091",
        "http://host.openshell.internal",
        "http://host.openshell.internal:",
        "http://host.openshell.internal:0",
        "http://host.openshell.internal:65536",
        "http://host.openshell.internal:+80",
        "http://host.openshell.internal:80//",
        "http://host.openshell.internal:80/path",
        "http://host.openshell.internal:80?query",
        "http://host.openshell.internal:80#fragment",
    ] {
        let file = common::Settings::new(base, PICTURE, 4);
        assert_eq!(
            load_config(&file.path, file.uid).err(),
            Some(ConfigUnsafe),
            "{base}"
        );
    }
}

#[test]
fn intake_loopback_requires_test_feature() {
    let file = common::Settings::new("http://127.0.0.1:8091", PICTURE, 4);
    let result = load_config(&file.path, file.uid);
    if cfg!(feature = "insecure-http-for-tests") {
        assert!(result.is_ok());
    } else {
        assert_eq!(result.err(), Some(ConfigUnsafe));
    }
}

#[test]
fn load_only_valid_config() {
    let file = common::Settings::new(INTAKE, PICTURE, 10485760);
    assert_eq!(
        load_config(&file.path, file.uid).unwrap().intake_base,
        INTAKE
    );
    for bad in [
        "",
        "http://",
        "file:///tmp",
        "https://host/path",
        "https://a@b",
        "https://a?b",
        "https://a#b",
        "https://host:bad",
    ] {
        let file = common::Settings::new(INTAKE, bad, 4);
        assert_eq!(load_config(&file.path, file.uid).err(), Some(ConfigUnsafe));
    }
    for limit in [0, 10485761] {
        let file = common::Settings::new(INTAKE, PICTURE, limit);
        assert_eq!(load_config(&file.path, file.uid).err(), Some(ConfigUnsafe));
    }
    std::fs::write(&file.path, "{}").unwrap();
    assert_eq!(load_config(&file.path, file.uid).err(), Some(ConfigUnsafe));
}

#[test]
fn json_arrays_cannot_stand_in_for_objects() {
    assert_eq!(
        parse_plan(br#"["abc","h",null]"#, "abc").err(),
        Some(NoPlan)
    );
}

#[test]
fn config_must_be_an_object() {
    let cfg = common::Settings::new("http://a", "http://b", 4);
    std::fs::write(
        &cfg.path,
        br#"["http://host.openshell.internal:8091","https://b","/etc/picture.pem",4,3,0]"#,
    )
    .unwrap();
    assert_eq!(load_config(&cfg.path, cfg.uid).err(), Some(ConfigUnsafe));
}

#[test]
fn wrong_picture_length_is_never_forwarded() {
    assert_eq!(
        read_body(&b"abcd"[..], Some(3), 4).err(),
        Some(PictureFailed)
    );
}

#[test]
fn worker_guide_explains_the_sandbox() {
    let guide = std::fs::read_to_string("README.md").unwrap();
    for term in [
        "SP03",
        "picture_ca",
        "Landlock",
        "SP08",
        "parent-directory rename",
        "EROFS",
        "intake_ca",
        "http://host.openshell.internal:<port>",
        "GET /intake/*/plan",
        "POST /intake/*",
        "OpenShell 0.1.12",
        "1000",
        "no_new_privs",
        "binary path",
        "PR_SET_DUMPABLE",
        "expected_seccomp_filters",
        "X-Sandbox-Id",
        "insecure-http-for-tests",
        "static",
        "Python",
        "best effort",
    ] {
        assert!(guide.contains(term), "missing {term}");
    }
}

#[test]
fn reject_unusable_picture_certificate() {
    let file = settings();
    let cfg = load_config(&file.path, file.uid).unwrap();
    fs::write(
        &file.picture_ca,
        b"-----BEGIN CERTIFICATE-----\nYWJj\n-----END CERTIFICATE-----\n",
    )
    .unwrap();
    assert_eq!(test_tls(&cfg).err(), Some(ConfigUnsafe));
}

#[test]
fn command_rejects_non_utf8_and_extra_arguments() {
    use std::{ffi::OsString, os::unix::ffi::OsStringExt};
    let invalid = OsString::from_vec(vec![0xff]);
    assert_eq!(
        command(&[invalid, "tag-v1".into()], false).err(),
        Some(BadInput)
    );
    let args = ["abc", "tag-v1", "extra"].map(OsString::from);
    for sealed in [true, false] {
        assert_eq!(command(&args, sealed).err(), Some(BadInput));
    }
}

#[test]
fn path_overrides_require_the_test_feature() {
    let args = [
        "--test-config",
        "/tmp/config",
        "--test-exec",
        "/tmp/target",
        "abc",
        "tag-v1",
    ]
    .map(OsString::from);
    let parsed = command(&args, false);
    if cfg!(feature = "insecure-http-for-tests") {
        let cmd = parsed.unwrap();
        assert_eq!(cmd.path, Path::new("/tmp/config"));
        assert_eq!(cmd.target, "/tmp/target");
    } else {
        assert_eq!(parsed.err(), Some(BadInput));
    }
    let cmd = command(&args[4..], false).unwrap();
    assert_eq!(cmd.owner, 0);
    assert_eq!(cmd.path, Path::new("/etc/say-uncheese/worker.json"));
    assert_eq!(cmd.target, "/usr/local/libexec/say-uncheese/card-sealed");
}

#[test]
fn plan_timer_allows_at_most_50_ms_early() {
    let expected = Duration::from_secs(1);
    assert!(plan_wait_long_enough(Duration::from_millis(950), expected));
    assert!(!plan_wait_long_enough(Duration::from_millis(949), expected));
}

fn plan_wait_long_enough(elapsed: Duration, expected: Duration) -> bool {
    elapsed + Duration::from_millis(50) >= expected
}

#[test]
fn silent_plan_uses_the_shorter_deadline() {
    use std::time::Instant;

    let file = settings();
    let mut cfg = load_config(&file.path, file.uid).unwrap();
    for (timeout, expected) in [(13, 10), (1, 1)] {
        cfg.timeout_seconds = timeout;
        let (plan, mut server) = transport::pair();
        let (card, mut card_peer) = transport::pair();
        let (picture, mut picture_peer) = transport::pair();
        let streams = Streams {
            plan,
            card,
            picture: Ok(picture),
        };
        // Keep the server open without sending a response.
        let start = Instant::now();
        let result = make_card(
            streams,
            &cfg,
            "abc",
            "foil-v1",
            |_| panic!("CA probe"),
            &file.receipt(),
        );
        let elapsed = start.elapsed();
        assert_eq!(result, Err(NoPlan));
        let mut request = String::new();
        server.read_to_string(&mut request).unwrap();
        assert!(request.starts_with("GET /intake/abc/plan HTTP/1.0\r\n"));
        assert_eq!(picture_peer.read(&mut [0]).unwrap(), 0);
        assert_eq!(card_peer.read(&mut [0]).unwrap(), 0);
        assert!(
            plan_wait_long_enough(elapsed, Duration::from_secs(expected)),
            "{elapsed:?}"
        );
        assert!(elapsed < Duration::from_secs(expected + 2), "{elapsed:?}");
    }
}

#[test]
fn intake_receives_kernel_hostname_on_both_requests() {
    no_picture("foil-v1", "null");
}

#[test]
fn non_cards_do_not_request_a_picture() {
    for recipe in ["envelope-v1", "tag-v1"] {
        no_picture(recipe, r#""/p/a""#);
    }
}

fn no_picture(recipe: &str, path: &str) {
    use std::net::Shutdown;
    let hostname = std::process::Command::new("uname")
        .arg("-n")
        .output()
        .unwrap();
    assert!(hostname.status.success());
    let hostname = String::from_utf8(hostname.stdout).unwrap();
    let file = settings();
    let cfg = load_config(&file.path, file.uid).unwrap();
    let (plan, mut plan_peer) = transport::pair();
    let (card, mut card_peer) = transport::pair();
    let (picture, mut picture_peer) = transport::pair();
    let data = format!(r#"{{"job_id":"abc","helper_id":"h","picture_path":{path}}}"#);
    write!(
        plan_peer,
        "HTTP/1.0 200 OK\r\nContent-Length: {}\r\n\r\n{data}",
        data.len()
    )
    .unwrap();
    plan_peer.shutdown(Shutdown::Write).unwrap();
    card_peer.write_all(b"HTTP/1.0 201 OK\r\n\r\n").unwrap();
    let streams = Streams {
        plan,
        card,
        picture: Ok(picture),
    };
    assert_eq!(
        make_card(
            streams,
            &cfg,
            "abc",
            recipe,
            |_| panic!("CA probe"),
            &file.receipt()
        ),
        Ok(())
    );
    assert_eq!(picture_peer.read(&mut [0]).unwrap(), 0);
    for mut peer in [plan_peer, card_peer] {
        let mut request = String::new();
        peer.read_to_string(&mut request).unwrap();
        assert!(request.contains(&format!("X-Sandbox-Id: {}\r\n", hostname.trim_end())));
        assert!(request.contains("Host: host.openshell.internal:8091\r\n"));
        if request.starts_with("POST") {
            assert!(request.contains("X-Photo: none\r\n"));
            assert!(request.contains("Content-Length: 0\r\n"));
        }
    }
}

#[test]
fn missing_picture_length_fails() {
    assert_eq!(read_body(&b"ab"[..], None, 4).err(), Some(PictureFailed));
}

#[cfg(not(feature = "insecure-http-for-tests"))]
#[test]
fn production_requires_https_for_pictures() {
    let cfg = common::Settings::new(INTAKE, "http://localhost", 1);
    assert_eq!(load_config(&cfg.path, cfg.uid).err(), Some(ConfigUnsafe));
}

fn settings() -> common::Settings {
    common::Settings::new(INTAKE, PICTURE, 4)
}

#[test]
fn config_requires_filter_count() {
    let cfg = settings();
    let mut data: serde_json::Value =
        serde_json::from_slice(&fs::read(&cfg.path).unwrap()).unwrap();
    data.as_object_mut()
        .unwrap()
        .remove("expected_seccomp_filters");
    fs::write(&cfg.path, data.to_string()).unwrap();
    assert_eq!(load_config(&cfg.path, cfg.uid).err(), Some(ConfigUnsafe));
}

#[test]
fn config_rejects_relative_ca_and_unknown_fields() {
    for (key, value) in [("picture_ca", "ca.pem"), ("unknown", "value")] {
        let cfg = settings();
        let mut data: serde_json::Value =
            serde_json::from_slice(&fs::read(&cfg.path).unwrap()).unwrap();
        data[key] = value.into();
        fs::write(&cfg.path, data.to_string()).unwrap();
        assert_eq!(load_config(&cfg.path, cfg.uid).err(), Some(ConfigUnsafe));
    }
}

#[test]
fn config_rejects_links_directories_fifos_and_oversize() {
    use std::{ffi::CString, os::unix::fs::symlink};
    let cfg = settings();
    let other = cfg.path.with_extension("other");
    let rejected = |path: &Path| assert_eq!(load_config(path, cfg.uid).err(), Some(ConfigUnsafe));
    assert!(load_config(&cfg.path, cfg.uid).is_ok());
    symlink(&cfg.path, &other).unwrap();
    rejected(&other);
    fs::remove_file(&other).unwrap();
    fs::create_dir(&other).unwrap();
    rejected(&other);
    fs::remove_dir(&other).unwrap();
    let fifo = CString::new(other.as_os_str().as_encoded_bytes()).unwrap();
    // SAFETY: the path is a live, nul-terminated string.
    assert_eq!(unsafe { libc::mkfifo(fifo.as_ptr(), 0o600) }, 0);
    rejected(&other);
    fs::remove_file(&other).unwrap();
    let mut bytes = fs::read(&cfg.path).unwrap();
    bytes.resize(JSON_LIMIT as usize + 1, b' ');
    fs::write(&cfg.path, bytes).unwrap();
    rejected(&cfg.path);
}

#[test]
fn seal_requires_both_kernel_fields_and_no_tracer() {
    assert_eq!(parse_seal("TracerPid:\t0\nSeccomp_filters:\t2\n"), Ok(2));
    for bad in [
        "TracerPid: 0",
        "Seccomp_filters: 0",
        "TracerPid: 7\nSeccomp_filters: 0",
        "TracerPid: 0\nSeccomp_filters: x",
        "TracerPid: 0\nSeccomp_filters: -1",
    ] {
        assert_eq!(parse_seal(bad), Err(SealFailed));
    }
}

#[test]
fn wipe_includes_spare_picture_bytes() {
    let mut picture = Picture(vec![77; 16]);
    picture.0.truncate(2);
    picture.wipe();
    // SAFETY: all 16 bytes were initialized before truncation.
    unsafe { picture.0.set_len(16) };
    assert_eq!(picture.0, [0; 16]);
}

#[test]
fn strict_http_response_headers() {
    let valid = "HTTP/1.0 200\r\nContent-Length: 4\r\n\r\n";
    let parse = |text: &str| http::head(&mut text.as_bytes());
    assert_eq!(parse(valid).unwrap(), (200, Some(4)));
    assert_eq!(
        parse("HTTP/1.1 403 Forbidden\r\n\r\n").unwrap(),
        (403, None)
    );
    for invalid in [
        "HTTP/2 200 OK\r\n\r\n",
        "HTTP/1.1 20 OK\r\n\r\n",
        "HTTP/1.1 2000\r\n\r\n",
        "HTTP/1.1 200\n\n",
        "HTTP/1.1 200\r\n",
        "HTTP/1.1 200\r\n broken: x\r\n\r\n",
    ] {
        assert!(parse(invalid).is_err());
    }
    for header in [
        "Content-Length:",
        "Content-Length: +1",
        "Content-Length: 4,4",
        "Content-Length: 18446744073709551616",
        "transfer-Encoding: chunked",
        "Content-Length: 4\r\ncontent-length: 4",
        "Transfer-Encoding : identity",
        &"X: x\r\n".repeat(65),
        &format!("X: {}", "x".repeat(16384)),
    ] {
        assert!(
            parse(&format!("HTTP/1.1 200 OK\r\n{header}\r\n\r\n")).is_err(),
            "{header}"
        );
    }
}

#[test]
fn expired_exchange_cannot_read_or_write_even_if_ready() {
    use std::io::Write;
    let (client, mut peer) = transport::pair();
    peer.write_all(b"x").unwrap();
    let mut expired = http::Deadline::new(client, Duration::ZERO);
    assert_eq!(
        expired.read(&mut [0]).unwrap_err().kind(),
        ErrorKind::TimedOut
    );
    assert_eq!(expired.write(b"x").unwrap_err().kind(), ErrorKind::TimedOut);
}

fn run(args: &[&str], path: &Path, owner: u32) -> Status {
    let raw = args.iter().map(OsString::from).collect::<Vec<_>>();
    let mut cmd = match command(&raw, false) {
        Ok(cmd) => cmd,
        Err(status) => return status,
    };
    cmd.path = path;
    cmd.owner = owner;
    cmd.config(Some(common::filters())).err().unwrap()
}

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
