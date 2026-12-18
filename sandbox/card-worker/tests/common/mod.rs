use std::{
    fs,
    io::Write,
    os::unix::fs::MetadataExt,
    path::PathBuf,
    sync::atomic::{AtomicUsize, Ordering},
};

pub struct Settings {
    pub path: PathBuf,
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
        let settings = Self { path, uid };
        let cfg = serde_json::json!({
            "intake_base":intake, "picture_base":picture,
            "ca_bundle":"/etc/ssl/cert.pem", "timeout_seconds":3,"max_picture_bytes":limit
        });
        write!(file, "{cfg}").unwrap();
        settings
    }
}

impl Drop for Settings {
    fn drop(&mut self) {
        fs::remove_file(&self.path).unwrap();
    }
}
