use super::{common::Settings, settings, test_tls};
use crate::{
    FolderDecision::{Allow, Probe, Refuse},
    ProbeOutcome::{Created, Failed, Pending},
    Status,
    Status::ConfigUnsafe,
    ca_folder_decision, load_config, picture_tls, probe_folder,
};
use std::{
    fs,
    os::unix::fs::{PermissionsExt, symlink},
    path::Path,
};

fn validate(file: &Settings) -> Result<(), Status> {
    let cfg = load_config(&file.path, file.uid)?;
    test_tls(&cfg).map(|_| ())
}

fn config_json(file: &Settings) -> serde_json::Value {
    serde_json::from_slice(&fs::read(&file.path).unwrap()).unwrap()
}

#[test]
fn legacy_intake_ca_is_unknown() {
    let file = settings();
    let mut json = config_json(&file);
    json["intake_ca"] = serde_json::json!(file.picture_ca);
    let bytes = json.to_string();
    assert_eq!(
        crate::object::<crate::Config>(bytes.as_bytes(), ConfigUnsafe).err(),
        Some(ConfigUnsafe)
    );
    fs::write(&file.path, bytes).unwrap();
    assert_eq!(load_config(&file.path, file.uid).err(), Some(ConfigUnsafe));
}

#[test]
fn legacy_ca_bundle_is_unknown() {
    let file = settings();
    let mut json = config_json(&file);
    json["ca_bundle"] = serde_json::json!(file.picture_ca);
    fs::write(&file.path, json.to_string()).unwrap();
    assert_eq!(load_config(&file.path, file.uid).err(), Some(ConfigUnsafe));
}

#[test]
fn picture_ca_is_required() {
    let file = settings();
    let mut json = config_json(&file);
    json.as_object_mut().unwrap().remove("picture_ca");
    fs::write(&file.path, json.to_string()).unwrap();
    assert_eq!(load_config(&file.path, file.uid).err(), Some(ConfigUnsafe));
}

#[test]
fn ca_folder_decision_skips_probe_for_root_owned_picture_ca() {
    assert_eq!(ca_folder_decision(0, 1000, 0o555, Pending), Allow);
}

#[test]
fn ca_folder_decision_refuses_mismatched_owner() {
    for outcome in [Pending, Failed(libc::EACCES)] {
        assert_eq!(ca_folder_decision(1000, 0, 0o755, outcome), Refuse);
    }
}

#[test]
fn ca_folder_decision_refuses_permission_bits_alone() {
    for outcome in [Pending, Failed(libc::EACCES)] {
        assert_eq!(ca_folder_decision(1000, 1000, 0o555, outcome), Refuse);
    }
}

#[test]
fn ca_folder_decision_requires_probe_and_refuses_creation() {
    assert_eq!(ca_folder_decision(1000, 1000, 0o755, Pending), Probe);
    assert_eq!(ca_folder_decision(1000, 1000, 0o755, Created), Refuse);
}

#[test]
fn ca_folder_decision_accepts_only_expected_denials() {
    for errno in [libc::EACCES, libc::EPERM, libc::EROFS] {
        assert_eq!(ca_folder_decision(1000, 1000, 0o755, Failed(errno)), Allow);
    }
    for errno in [libc::EEXIST, libc::EIO] {
        assert_eq!(ca_folder_decision(1000, 1000, 0o755, Failed(errno)), Refuse);
    }
}

#[test]
fn worker_owned_picture_ca_rejects_permission_bits_alone() {
    let file = settings();
    file.set_ca_dir_mode(0o555);
    fs::set_permissions(&file.picture_ca, fs::Permissions::from_mode(0o444)).unwrap();
    let cfg = load_config(&file.path, file.uid).unwrap();
    assert_eq!(
        picture_tls(&cfg.picture_ca, probe_folder).err(),
        Some(ConfigUnsafe)
    );
    assert_eq!(
        picture_tls(&cfg.picture_ca, |_| panic!("unexpected probe")).err(),
        Some(ConfigUnsafe)
    );
}

#[test]
fn worker_owned_picture_ca_rejects_writable_folder_and_cleans_up() {
    let file = settings();
    let dir = file.picture_ca.parent().unwrap();
    let cfg = load_config(&file.path, file.uid).unwrap();
    assert!(matches!(
        probe_folder(&fs::File::open(dir).unwrap()),
        Ok(Created)
    ));
    assert_eq!(
        picture_tls(&cfg.picture_ca, probe_folder).err(),
        Some(ConfigUnsafe)
    );
    let entries: Vec<_> = fs::read_dir(dir)
        .unwrap()
        .map(|e| e.unwrap().path())
        .collect();
    assert_eq!(entries.len(), 1);
    assert_eq!(entries[0], file.picture_ca);
}

#[test]
fn probe_name_uses_fresh_hex_suffix() {
    let name = crate::probe_name().unwrap();
    let suffix = name
        .to_str()
        .unwrap()
        .strip_prefix(".card-worker-probe-")
        .unwrap();
    assert_eq!(suffix.len(), 16);
    assert!(suffix.bytes().all(|b| b.is_ascii_hexdigit()));
    assert_ne!(name, crate::probe_name().unwrap());
}

fn rejects_picture_ca(change: impl FnOnce(&Path)) {
    let file = settings();
    assert_eq!(validate(&file), Ok(()));
    change(&file.picture_ca);
    assert_eq!(validate(&file), Err(ConfigUnsafe));
}

#[test]
fn picture_ca_rejects_two_certificates() {
    rejects_picture_ca(|path| fs::write(path, fs::read(path).unwrap().repeat(2)).unwrap());
}

#[test]
fn picture_ca_rejects_appended_private_key() {
    rejects_picture_ca(|path| {
        let mut pem = fs::read(path).unwrap();
        pem.extend_from_slice(
            rcgen::KeyPair::generate()
                .unwrap()
                .serialize_pem()
                .as_bytes(),
        );
        fs::write(path, pem).unwrap();
    });
}

#[test]
fn picture_ca_rejects_key_marker_outside_pem() {
    rejects_picture_ca(|path| {
        let mut pem = fs::read(path).unwrap();
        pem.extend_from_slice(b"\xff PRIVATE KEY marker");
        fs::write(path, pem).unwrap();
    });
}

#[test]
fn picture_ca_rejects_group_or_world_write() {
    for mode in [0o620, 0o602] {
        rejects_picture_ca(|path| {
            fs::set_permissions(path, fs::Permissions::from_mode(mode)).unwrap()
        });
    }
}

#[test]
fn picture_ca_rejects_symlink() {
    let file = settings();
    assert_eq!(validate(&file), Ok(()));
    let target = file.path.with_extension("original");
    fs::rename(&file.picture_ca, &target).unwrap();
    symlink(&target, &file.picture_ca).unwrap();
    let result = validate(&file);
    fs::remove_file(target).unwrap();
    assert_eq!(result, Err(ConfigUnsafe));
}

#[test]
fn picture_ca_size_boundary() {
    let file = settings();
    let mut pem = fs::read(&file.picture_ca).unwrap();
    pem.resize(64 * 1024, b'\n');
    fs::write(&file.picture_ca, &pem).unwrap();
    assert_eq!(validate(&file), Ok(()));
    pem.push(b'\n');
    fs::write(&file.picture_ca, pem).unwrap();
    assert_eq!(validate(&file), Err(ConfigUnsafe));
}

#[test]
fn picture_ca_requires_a_certificate() {
    rejects_picture_ca(|path| fs::write(path, b"").unwrap());
}
