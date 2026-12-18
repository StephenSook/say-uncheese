use super::*;
use std::io::{self, ErrorKind};
use ureq::{
    Body, SendBody,
    http::{Request, Response},
    middleware::MiddlewareNext,
    tls::RootCerts,
};

fn config() -> Config {
    Config {
        intake_base: "http://intake.invalid".into(),
        picture_base: "https://picture.invalid/".into(),
        ca_bundle: PathBuf::from("/etc/ssl/cert.pem"),
        max_picture_bytes: 4,
        timeout_seconds: 3,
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

#[test]
fn only_configured_roots_no_proxy_or_redirects() {
    let mut cfg = config();
    if !cfg.ca_bundle.exists() {
        cfg.ca_bundle = "/etc/ssl/certs/ca-certificates.crt".into();
    }
    let client = agent(&cfg).unwrap();
    let settings = client.config();
    assert!(settings.proxy().is_none());
    assert_eq!(settings.max_redirects(), 0);
    assert!(!settings.http_status_as_error());
    let tls = settings.tls_config();
    assert!(matches!(tls.root_certs(), RootCerts::Specific(certs) if !certs.is_empty()));
    assert!(tls.unversioned_rustls_crypto_provider().is_some());
    cfg.ca_bundle = "Cargo.toml".into();
    assert_eq!(agent(&cfg).err(), Some(ConfigUnsafe));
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
    for length in [None, Some(4)] {
        assert_eq!(read_picture(bytes, length, 4).unwrap().0, bytes);
        assert_eq!(read_picture(bytes, length, 3).err(), Some(PictureFailed));
    }
    assert_eq!(
        read_picture(io::empty(), None, 4).err(),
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
        assert_eq!(read_picture(Broken(kind), None, 4).err(), Some(Cut));
    }
    assert_eq!(
        read_picture(Broken(ErrorKind::InvalidData), None, 4).err(),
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
                "http://intake.invalid/intake/abc/plan" => {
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
                "http://intake.invalid/intake/abc" => {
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
        assert_eq!(make_card(&client, &config(), "abc", "foil-v1"), expected);
    }
}

#[path = "../tests/common/mod.rs"]
mod common;

#[test]
fn load_only_valid_config() {
    let base = "http://localhost:8091";
    let file = common::Settings::new(base, "https://pictures.example", 10485760);
    assert_eq!(load_config(&file.path, file.uid).unwrap().intake_base, base);
    for bad in [
        "",
        "http://",
        "file:///tmp",
        "http://host/path",
        "https://a@b",
        "https://a?b",
        "https://a#b",
        "http://host:bad",
    ] {
        let file = common::Settings::new(bad, base, 4);
        assert_eq!(load_config(&file.path, file.uid).err(), Some(ConfigUnsafe));
    }
    for limit in [0, 10485761] {
        let file = common::Settings::new(base, base, limit);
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
        br#"["http://a","http://b","/etc/ssl/cert.pem",4,3]"#,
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
        "OpenShell 0.1.12",
        "1000",
        "no_new_privs",
        "binary path",
        "PR_SET_DUMPABLE",
        "static",
        "Python",
        "best effort",
    ] {
        assert!(guide.contains(term), "missing {term}");
    }
}

#[test]
fn reject_bundle_without_a_usable_certificate() {
    let file = common::Settings::new("http://a", "http://b", 1);
    fs::write(
        &file.path,
        b"-----BEGIN CERTIFICATE-----\nYWJj\n-----END CERTIFICATE-----\n",
    )
    .unwrap();
    let mut cfg = config();
    cfg.ca_bundle = file.path.clone();
    assert_eq!(agent(&cfg).err(), Some(ConfigUnsafe));
}

#[test]
fn command_rejects_non_utf8_and_extra_arguments() {
    use std::{ffi::OsString, os::unix::ffi::OsStringExt};
    let invalid = OsString::from_vec(vec![0xff]);
    assert_eq!(command([invalid, "tag-v1".into()].into_iter()), BadInput);
    assert_eq!(
        command(["abc", "tag-v1", "extra"].into_iter().map(OsString::from)),
        BadInput
    );
}
