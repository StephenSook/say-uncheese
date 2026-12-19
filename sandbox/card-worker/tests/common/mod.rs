use std::{
    fs,
    io::Write,
    os::unix::fs::{MetadataExt, PermissionsExt},
    path::PathBuf,
    sync::atomic::{AtomicUsize, Ordering},
};

pub struct Settings {
    pub path: PathBuf,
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
        let dir = path.with_extension("material");
        fs::create_dir(&dir).unwrap();
        let picture_ca = dir.join("ca.crt");
        file.set_permissions(fs::Permissions::from_mode(0o600))
            .unwrap();
        let mut f = fs::File::create_new(&picture_ca).unwrap();
        f.set_permissions(fs::Permissions::from_mode(0o600))
            .unwrap();
        let cert = rcgen::generate_simple_self_signed(vec!["localhost".into()])
            .unwrap()
            .cert;
        f.write_all(cert.pem().as_bytes()).unwrap();
        let settings = Self {
            path,
            picture_ca,
            uid,
        };
        settings.set_ca_dir_mode(0o755);
        let cfg = serde_json::json!({
            "intake_base":intake, "picture_base":picture,
            "expected_seccomp_filters":filters(),
            "picture_ca":settings.picture_ca,
            "timeout_seconds":3,"max_picture_bytes":limit
        });
        write!(file, "{cfg}").unwrap();
        settings
    }

    pub fn receipt(&self) -> PathBuf {
        self.path.with_extension("receipt")
    }

    pub fn set_ca_dir_mode(&self, mode: u32) {
        let dir = self.picture_ca.parent().unwrap();
        fs::set_permissions(dir, fs::Permissions::from_mode(mode)).unwrap();
    }
}

impl Drop for Settings {
    fn drop(&mut self) {
        if self.receipt().exists() {
            fs::remove_file(self.receipt()).unwrap();
        }
        self.set_ca_dir_mode(0o755);
        fs::remove_file(&self.picture_ca).unwrap();
        fs::remove_dir(self.picture_ca.parent().unwrap()).unwrap();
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
