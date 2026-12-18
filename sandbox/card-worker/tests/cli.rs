use std::process::Command;

#[test]
fn seal_precedes_argument_handling() {
    let output = Command::new(env!("CARGO_BIN_EXE_card-worker"))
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

mod common;
use card_worker::{Status::*, run};
use std::{fs, os::unix::fs::PermissionsExt, path::Path};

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
    let cfg = common::Settings::new("http://localhost", "http://localhost", 8);
    let args = &["abc", "foil-v1"];
    assert_eq!(run(args, &cfg.path, cfg.uid ^ 1), ConfigUnsafe);
    for mode in [0o620, 0o602] {
        fs::set_permissions(&cfg.path, fs::Permissions::from_mode(mode)).unwrap();
        assert_eq!(run(args, &cfg.path, cfg.uid), ConfigUnsafe);
    }
}
