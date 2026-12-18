use std::{
    fs,
    io::Write,
    os::unix::fs::{MetadataExt, PermissionsExt},
    path::PathBuf,
    sync::atomic::{AtomicUsize, Ordering},
};

pub struct Settings {
    pub path: PathBuf,
    pub intake_ca: PathBuf,
    pub picture_ca: PathBuf,
    pub uid: u32,
}

impl Settings {
    pub fn new(intake: &str, picture: &str, limit: u64) -> Self {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let path = std::env::temp_dir().join(format!(
            "card-worker-{}-{}.json",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        let mut file = fs::File::create_new(&path).unwrap();
        let uid = file.metadata().unwrap().uid();
        let intake_ca = path.with_extension("pem");
        let picture_ca = path.with_extension("picture.pem");
        file.set_permissions(fs::Permissions::from_mode(0o600))
            .unwrap();
        for path in [&intake_ca, &picture_ca] {
            let mut f = fs::File::create_new(path).unwrap();
            f.set_permissions(fs::Permissions::from_mode(0o600))
                .unwrap();
            let cert = rcgen::generate_simple_self_signed(vec!["localhost".into()])
                .unwrap()
                .cert;
            f.write_all(cert.pem().as_bytes()).unwrap();
        }
        let settings = Self {
            path,
            intake_ca,
            picture_ca,
            uid,
        };
        let cfg = serde_json::json!({
            "intake_base":intake, "picture_base":picture,
            "expected_seccomp_filters":filters(),
            "picture_ca":settings.picture_ca, "intake_ca":settings.intake_ca,
            "timeout_seconds":3,"max_picture_bytes":limit
        });
        write!(file, "{cfg}").unwrap();
        settings
    }
}

impl Drop for Settings {
    fn drop(&mut self) {
        fs::remove_file(&self.picture_ca).unwrap();
        fs::remove_file(&self.intake_ca).unwrap();
        fs::remove_file(&self.path).unwrap();
    }
}

#[cfg(target_os = "linux")]
pub fn filters() -> u32 {
    fs::read_to_string("/proc/self/status")
        .unwrap()
        .lines()
        .find_map(|line| line.strip_prefix("Seccomp_filters:"))
        .unwrap()
        .trim()
        .parse()
        .unwrap()
}

#[cfg(not(target_os = "linux"))]
pub fn filters() -> u32 {
    0
}
