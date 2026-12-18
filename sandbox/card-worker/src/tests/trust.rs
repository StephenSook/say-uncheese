use super::{common::Settings, settings};
use crate::{Status, Status::ConfigUnsafe, clients, load_config};
use std::{
    fs,
    os::unix::fs::{MetadataExt, PermissionsExt, symlink},
    path::Path,
};

fn validate(file: &Settings) -> Result<(), Status> {
    let cfg = load_config(&file.path, file.uid)?;
    clients(&cfg).map(|_| ())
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
fn worker_owned_picture_ca_passes_in_protected_folder() {
    let file = settings();
    let dir = file.picture_ca.parent().unwrap();
    assert_ne!(Some(dir), file.path.parent());
    assert_eq!(fs::metadata(dir).unwrap().mode() & 0o777, 0o555);
    fs::set_permissions(&file.picture_ca, fs::Permissions::from_mode(0o444)).unwrap();
    // SAFETY: geteuid takes no arguments and has no preconditions.
    assert_eq!(fs::metadata(&file.picture_ca).unwrap().uid(), unsafe {
        libc::geteuid()
    });
    assert_eq!(validate(&file), Ok(()));
}

#[test]
fn worker_owned_picture_ca_rejects_writable_folder_and_cleans_up() {
    let file = settings();
    assert_eq!(validate(&file), Ok(()));
    file.set_ca_dir_mode(0o755);
    let result = validate(&file);
    let dir = file.picture_ca.parent().unwrap();
    let probe = dir.join(format!(".card-worker-probe-{}", std::process::id()));
    assert!(!probe.try_exists().unwrap());
    assert_eq!(result, Err(ConfigUnsafe));
}

#[test]
fn root_owned_picture_ca_skips_folder_probe() {
    let file = settings();
    file.set_ca_dir_mode(0o755);
    let dir = file.picture_ca.parent().unwrap();
    assert_eq!(crate::check_picture_ca_folder(dir, 0), Ok(()));
    assert_eq!(
        crate::check_picture_ca_folder(dir, file.uid),
        Err(ConfigUnsafe)
    );
}

#[test]
fn picture_ca_rejects_existing_probe_without_changing_it() {
    let file = settings();
    file.set_ca_dir_mode(0o755);
    let dir = file.picture_ca.parent().unwrap();
    let probe = dir.join(format!(".card-worker-probe-{}", std::process::id()));
    fs::write(&probe, b"existing").unwrap();
    let result = validate(&file);
    let contents = fs::read(&probe).unwrap();
    fs::remove_file(probe).unwrap();
    assert_eq!(contents, b"existing");
    assert_eq!(result, Err(ConfigUnsafe));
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
    file.set_ca_dir_mode(0o755);
    fs::rename(&file.picture_ca, &target).unwrap();
    symlink(&target, &file.picture_ca).unwrap();
    file.set_ca_dir_mode(0o555);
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
