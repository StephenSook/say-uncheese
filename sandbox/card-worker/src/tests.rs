use super::*;
use std::{
    fs,
    io::{self, ErrorKind},
};
use ureq::{
    Body, SendBody,
    http::{Request, Response},
    middleware::MiddlewareNext,
    tls::RootCerts,
};

fn intercepted(client: Agent) -> Clients {
    Clients {
        intake: client.clone(),
        picture: client,
    }
}

fn config() -> Config {
    Config {
        intake_base: INTAKE.into(),
        picture_base: "https://picture.invalid/".into(),
        picture_ca: PathBuf::from("/etc/picture.pem"),
        max_picture_bytes: 4,
        timeout_seconds: 3,
        expected_seccomp_filters: common::filters(),
    }
}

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
        assert_eq!(join(base, "/p/a"), "http://localhost:8091/p/a");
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
fn test_clients(config: &Config) -> Result<Clients, Status> {
    clients(config, |_| Ok(ProbeOutcome::Failed(libc::EACCES)))
}

#[test]
fn only_configured_roots_no_proxy_or_redirects() {
    let file = settings();
    let cfg = load_config(&file.path, file.uid).unwrap();
    let pair = test_clients(&cfg).unwrap();
    for client in [&pair.intake, &pair.picture] {
        let settings = client.config();
        assert!(settings.proxy().is_none());
        assert_eq!(settings.max_redirects(), 0);
        assert!(!settings.http_status_as_error());
    }
    let tls = pair.picture.config().tls_config();
    assert!(matches!(tls.root_certs(), RootCerts::Specific(certs) if certs.len() == 1));
    assert!(tls.unversioned_rustls_crypto_provider().is_some());
    assert!(!matches!(
        pair.intake.config().tls_config().root_certs(),
        RootCerts::Specific(_)
    ));
}

#[test]
fn picture_status_before_body() {
    assert_eq!(picture_status(Ok(200)), Ok(()));
    assert_eq!(picture_status(Ok(403)), Err(NoAccess));
    assert_eq!(picture_status(Ok(410)), Err(PictureGone));
    for code in [206, 302, 404, 500] {
        assert_eq!(picture_status(Ok(code)), Err(PictureFailed));
    }
    for kind in [ErrorKind::ConnectionRefused, ErrorKind::PermissionDenied] {
        assert_eq!(
            picture_status(Err(&ureq::Error::Io(kind.into()))),
            Err(NoAccess)
        );
    }
    assert_eq!(
        picture_status(Err(&ureq::Error::HostNotFound)),
        Err(PictureFailed)
    );
}

#[test]
fn only_created_means_ready() {
    assert_eq!(intake_status(Some(201)), CardReady);
    for code in [400, 403, 404, 413, 499] {
        assert_eq!(intake_status(Some(code)), IntakeRefused);
    }
    for outcome in [None, Some(200), Some(307), Some(500)] {
        assert_eq!(intake_status(outcome), IntakeFailed);
    }
}

#[test]
fn exact_limit_empty_oversize_and_short_read() {
    let bytes = &b"abcd"[..];
    assert_eq!(read_picture(bytes, Some(4), 4).unwrap().0, bytes);
    assert_eq!(read_picture(bytes, Some(4), 3).err(), Some(PictureFailed));
    assert_eq!(
        read_picture(io::empty(), Some(0), 4).err(),
        Some(PictureFailed)
    );
    assert_eq!(read_picture(bytes, Some(5), 5).err(), Some(Cut));
}

#[test]
fn body_errors_are_distinct_from_connect_errors() {
    struct Broken(ErrorKind);
    impl Read for Broken {
        fn read(&mut self, _: &mut [u8]) -> io::Result<usize> {
            Err(self.0.into())
        }
    }
    for kind in [
        ErrorKind::ConnectionReset,
        ErrorKind::UnexpectedEof,
        ErrorKind::TimedOut,
    ] {
        assert_eq!(read_picture(Broken(kind), Some(4), 4).err(), Some(Cut));
    }
    assert_eq!(
        read_picture(Broken(ErrorKind::InvalidData), Some(4), 4).err(),
        Some(PictureFailed)
    );
}

#[test]
fn in_memory_flow_never_posts_a_partial_body() {
    let full = Some("abcd");
    for (picture, get, post, expected) in [
        (None, 200, 201, CardReady),
        (full, 200, 201, CardReady),
        (full, 403, 201, NoAccess),
        (full, 410, 201, PictureGone),
        (Some("ab"), 200, 201, Cut),
        (Some("abcde"), 200, 201, PictureFailed),
        (full, 200, 400, IntakeRefused),
        (full, 200, 500, IntakeFailed),
    ] {
        let intercept = move |req: Request<SendBody>, _: MiddlewareNext| {
            let response = Response::builder();
            match req.uri().to_string().as_str() {
                "http://host.openshell.internal:8091/intake/abc/plan" => {
                    let plan = serde_json::json!({
                        "job_id":"abc", "helper_id":"Test_1",
                        "picture_path":picture.map(|_| "/p/test")
                    });
                    Ok(response
                        .header("Content-Type", "application/json")
                        .body(Body::builder().data(plan.to_string()))
                        .unwrap())
                }
                "https://picture.invalid/p/test" => {
                    assert_eq!(req.headers()["X-Helper-Id"], "Test_1");
                    assert_eq!(req.headers()["User-Agent"], "say-uncheese-card-worker/0.1");
                    Ok(response
                        .status(get as u16)
                        .header("Content-Length", "4")
                        .body(Body::builder().data(picture.unwrap()))
                        .unwrap())
                }
                "http://host.openshell.internal:8091/intake/abc" => {
                    assert!(matches!(expected, CardReady | IntakeRefused | IntakeFailed));
                    assert_eq!(req.method(), "POST");
                    assert_eq!(req.headers()["X-Recipe-Id"], "foil-v1");
                    assert_eq!(req.headers()["X-Helper-Id"], "Test_1");
                    assert_eq!(
                        req.headers()["X-Photo"],
                        if picture.is_some() { "present" } else { "none" }
                    );
                    assert_eq!(req.headers()["Content-Type"], "application/octet-stream");
                    let bytes = picture.unwrap_or_default().as_bytes();
                    assert_eq!(req.headers()["Content-Length"], bytes.len().to_string());
                    let mut sent = Vec::new();
                    req.into_body()
                        .into_reader()
                        .read_to_end(&mut sent)
                        .unwrap();
                    assert_eq!(sent, bytes);
                    Ok(response
                        .status(post as u16)
                        .body(Body::builder().data(""))
                        .unwrap())
                }
                _ => panic!("unexpected request"),
            }
        };
        let client = Agent::config_builder()
            .proxy(None)
            .middleware(intercept)
            .build()
            .into();
        assert_eq!(
            make_card(&intercepted(client), &config(), "abc", "foil-v1"),
            expected
        );
    }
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
        read_picture(&b"abcd"[..], Some(3), 4).err(),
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
    assert_eq!(test_clients(&cfg).err(), Some(ConfigUnsafe));
}

#[test]
fn command_rejects_non_utf8_and_extra_arguments() {
    use std::{ffi::OsString, os::unix::ffi::OsStringExt};
    let invalid = OsString::from_vec(vec![0xff]);
    assert_eq!(command([invalid, "tag-v1".into()].into_iter(), 0), BadInput);
    assert_eq!(
        command(
            ["abc", "tag-v1", "extra"].into_iter().map(OsString::from),
            0
        ),
        BadInput
    );
}

#[test]
fn intake_receives_kernel_hostname_on_both_requests() {
    let hostname = std::process::Command::new("uname")
        .arg("-n")
        .output()
        .unwrap();
    assert!(hostname.status.success());
    let hostname = String::from_utf8(hostname.stdout).unwrap();
    let intercept = move |req: Request<SendBody>, _: MiddlewareNext| {
        assert_eq!(req.headers()["X-Sandbox-Id"], hostname.trim_end());
        let (code, data) = if req.method() == "GET" {
            (
                200,
                r#"{"job_id":"abc","helper_id":"h","picture_path":null}"#,
            )
        } else {
            (201, "{}")
        };
        Ok(Response::builder()
            .status(code)
            .body(Body::builder().data(data))
            .unwrap())
    };
    let client = Agent::config_builder().middleware(intercept).build().into();
    assert_eq!(
        make_card(&intercepted(client), &config(), "abc", "foil-v1"),
        CardReady
    );
}

#[test]
fn non_cards_do_not_request_a_picture() {
    let intercept = |req: Request<SendBody>, _: MiddlewareNext| {
        let (code, data) = match req.uri().path() {
            "/intake/abc/plan" => (
                200,
                r#"{"job_id":"abc","helper_id":"h","picture_path":"/p/a"}"#,
            ),
            "/intake/abc" => {
                assert_eq!(req.headers()["X-Photo"], "none");
                assert_eq!(req.headers()["Content-Length"], "0");
                (201, "{}")
            }
            _ => panic!("unexpected picture request"),
        };
        Ok(Response::builder()
            .status(code)
            .body(Body::builder().data(data))
            .unwrap())
    };
    let client = Agent::config_builder().middleware(intercept).build().into();
    let clients = intercepted(client);
    for recipe in ["envelope-v1", "tag-v1"] {
        assert_eq!(make_card(&clients, &config(), "abc", recipe), CardReady);
    }
}

#[test]
fn missing_picture_length_fails() {
    assert_eq!(read_picture(&b"ab"[..], None, 4).err(), Some(PictureFailed));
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
