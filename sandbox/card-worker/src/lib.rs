use serde::Deserialize;
use std::{
    ffi::CString,
    fs::File,
    io::{self, Read},
    os::{
        fd::AsRawFd,
        unix::fs::{MetadataExt, OpenOptionsExt},
    },
    path::{Path, PathBuf},
    time::Duration,
};
use ureq::{
    Agent,
    http::Uri,
    tls::{PemItem, RootCerts, TlsConfig, parse_pem},
};

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
#[repr(u8)]
pub enum Status {
    CardReady = 0,
    BadInput = 2,
    SealFailed,
    ConfigUnsafe,
    NoPlan,
    NoAccess,
    PictureGone,
    Cut,
    PictureFailed,
    IntakeRefused,
    IntakeFailed,
}
use Status::*;
const JSON_LIMIT: u64 = 64 * 1024;

impl Status {
    pub fn word(self) -> &'static str {
        match self {
            CardReady => "CARD_READY",
            BadInput => "BAD_INPUT",
            SealFailed => "SEAL_FAILED",
            ConfigUnsafe => "CONFIG_UNSAFE",
            NoPlan => "NO_PLAN",
            NoAccess => "NO_ACCESS",
            PictureGone => "PICTURE_GONE",
            Cut => "CUT",
            PictureFailed => "PICTURE_FAILED",
            IntakeRefused => "INTAKE_REFUSED",
            IntakeFailed => "INTAKE_FAILED",
        }
    }
}

fn parse_args<'a>(args: &[&'a str]) -> Result<(&'a str, &'a str), Status> {
    let &[job, recipe] = args else {
        return Err(BadInput);
    };
    if !(3..=63).contains(&job.len())
        || job.starts_with('-')
        || !job
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
        || !matches!(
            recipe,
            "globe-v1" | "foil-v1" | "post-v1" | "envelope-v1" | "tag-v1"
        )
    {
        return Err(BadInput);
    }
    Ok((job, recipe))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config {
    intake_base: String,
    picture_base: String,
    picture_ca: PathBuf,
    max_picture_bytes: u64,
    timeout_seconds: u32,
    expected_seccomp_filters: u32,
}

// Match the literal gateway origin before any URL normalization.
fn valid_intake_base(base: &str) -> bool {
    let base = base.strip_suffix('/').unwrap_or(base);
    let Some((origin, port)) = base.rsplit_once(':') else {
        return false;
    };
    (origin == "http://host.openshell.internal"
        || (cfg!(feature = "insecure-http-for-tests") && origin == "http://127.0.0.1"))
        && port.bytes().all(|b| b.is_ascii_digit())
        && port.parse::<u16>().is_ok_and(|p| p != 0)
}

// Only an origin, with an optional trailing slash. The worker owns every path.
fn valid_picture_base(base: &str) -> bool {
    let Ok(uri) = base.parse::<Uri>() else {
        return false;
    };
    let Some(host) = uri.host() else { return false };
    let Some(authority) = uri.authority() else {
        return false;
    };
    (uri.scheme_str() == Some("https")
        || (cfg!(feature = "insecure-http-for-tests") && uri.scheme_str() == Some("http")))
        && !host.is_empty()
        && !base.contains(['@', '?', '#'])
        && uri.path() == "/"
        && (authority.as_str() == host || uri.port_u16().is_some_and(|p| p != 0))
}

// Serde also accepts arrays for a struct unless we require a JSON object.
fn object<T: serde::de::DeserializeOwned>(bytes: &[u8], error: Status) -> Result<T, Status> {
    if !bytes.trim_ascii_start().starts_with(b"{") {
        return Err(error);
    }
    serde_json::from_slice(bytes).map_err(|_| error)
}

fn trusted_file(path: &Path, owners: &[u32], limit: u64) -> Result<(Vec<u8>, u32), Status> {
    if !path.is_absolute() {
        return Err(ConfigUnsafe);
    }
    let file = File::options()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .map_err(|_| ConfigUnsafe)?;
    let meta = file.metadata().map_err(|_| ConfigUnsafe)?;
    if !meta.is_file()
        || !owners.contains(&meta.uid())
        || meta.mode() & 0o022 != 0
        || meta.len() > limit
    {
        return Err(ConfigUnsafe);
    }
    let mut bytes = Vec::new();
    file.take(meta.len() + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| ConfigUnsafe)?;
    if bytes.len() as u64 != meta.len() {
        return Err(ConfigUnsafe);
    }
    Ok((bytes, meta.uid()))
}

fn load_config(path: &Path, owner: u32) -> Result<Config, Status> {
    let (bytes, _) = trusted_file(path, &[owner], JSON_LIMIT)?;
    let cfg: Config = object(&bytes, ConfigUnsafe)?;
    if !valid_intake_base(&cfg.intake_base)
        || !valid_picture_base(&cfg.picture_base)
        || !cfg.picture_ca.is_absolute()
        || !(1..=10 * 1024 * 1024).contains(&cfg.max_picture_bytes)
        || cfg.timeout_seconds == 0
    {
        return Err(ConfigUnsafe);
    }
    Ok(cfg)
}

fn join(base: &str, path: &str) -> String {
    format!("{}{path}", base.trim_end_matches('/'))
}

struct Clients {
    intake: Agent,
    picture: Agent,
}

type FolderProbe = fn(&File) -> Result<ProbeOutcome, Status>;

fn clients(config: &Config, probe: FolderProbe) -> Result<Clients, Status> {
    let agent = || {
        Agent::config_builder()
            .proxy(None)
            .max_redirects(0)
            .http_status_as_error(false)
            .timeout_global(Some(Duration::from_secs(config.timeout_seconds.into())))
    };
    Ok(Clients {
        intake: agent().build().into(),
        picture: agent()
            .tls_config(picture_tls(&config.picture_ca, probe)?)
            .build()
            .into(),
    })
}

#[derive(Debug, PartialEq, Eq)]
enum FolderDecision {
    Allow,
    Probe,
    Refuse,
}

enum ProbeOutcome {
    Pending,
    Created,
    Failed(i32),
}

fn ca_folder_decision(
    owner: u32,
    folder_owner: u32,
    mode: u32,
    outcome: ProbeOutcome,
) -> FolderDecision {
    use FolderDecision::*;
    if owner == 0 {
        return Allow;
    }
    // The helper shares the owner's uid and can change permission bits.
    if folder_owner != owner || mode & 0o200 == 0 {
        return Refuse;
    }
    match outcome {
        ProbeOutcome::Pending => Probe,
        ProbeOutcome::Failed(libc::EACCES | libc::EPERM | libc::EROFS) => Allow,
        _ => Refuse,
    }
}

fn probe_name() -> Result<CString, Status> {
    let mut bytes = [0u8; 8];
    // SAFETY: both calls write at most the size of the live buffer.
    #[cfg(target_os = "linux")]
    let filled = unsafe { libc::getrandom(bytes.as_mut_ptr().cast(), bytes.len(), 0) }
        == bytes.len() as isize;
    #[cfg(not(target_os = "linux"))]
    let filled = unsafe { libc::getentropy(bytes.as_mut_ptr().cast(), bytes.len()) } == 0;
    if !filled {
        return Err(ConfigUnsafe);
    }
    CString::new(format!(
        ".card-worker-probe-{:016x}",
        u64::from_be_bytes(bytes)
    ))
    .map_err(|_| ConfigUnsafe)
}

fn probe_folder(dir: &File) -> Result<ProbeOutcome, Status> {
    let name = probe_name()?;
    let flags = libc::O_WRONLY | libc::O_CREAT | libc::O_EXCL | libc::O_NOFOLLOW | libc::O_CLOEXEC;
    // SAFETY: the directory and NUL-terminated name live through both calls.
    let fd = unsafe { libc::openat(dir.as_raw_fd(), name.as_ptr(), flags, 0o600 as libc::c_uint) };
    if fd < 0 {
        let errno = io::Error::last_os_error()
            .raw_os_error()
            .ok_or(ConfigUnsafe)?;
        return Ok(ProbeOutcome::Failed(errno));
    }
    // SAFETY: openat returned a new descriptor that we close exactly once.
    unsafe {
        libc::close(fd);
        if libc::unlinkat(dir.as_raw_fd(), name.as_ptr(), 0) != 0 {
            return Err(ConfigUnsafe);
        }
    }
    Ok(ProbeOutcome::Created)
}

fn check_picture_ca_folder(dir: &Path, owner: u32, probe: FolderProbe) -> Result<(), Status> {
    if owner == 0 {
        return Ok(());
    }
    let dir = File::options()
        .read(true)
        .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW)
        .open(dir)
        .map_err(|_| ConfigUnsafe)?;
    let meta = dir.metadata().map_err(|_| ConfigUnsafe)?;
    let decide = |outcome| ca_folder_decision(owner, meta.uid(), meta.mode(), outcome);
    if decide(ProbeOutcome::Pending) != FolderDecision::Probe
        || decide(probe(&dir)?) != FolderDecision::Allow
    {
        return Err(ConfigUnsafe);
    }
    Ok(())
}

fn picture_tls(path: &Path, probe: FolderProbe) -> Result<TlsConfig, Status> {
    // OpenShell mounts the picture CA under the worker's uid.
    // SAFETY: geteuid takes no arguments and has no preconditions.
    let uid = unsafe { libc::geteuid() };
    let (pem, owner) = trusted_file(path, &[0, uid], 64 * 1024)?;
    check_picture_ca_folder(path.parent().ok_or(ConfigUnsafe)?, owner, probe)?;
    // The PEM parser skips unrecognized sections and text outside PEM blocks.
    const MARKER: &[u8] = b"PRIVATE KEY";
    if pem.windows(MARKER.len()).any(|bytes| bytes == MARKER) {
        return Err(ConfigUnsafe);
    }
    let mut items = parse_pem(&pem);
    let (Some(Ok(PemItem::Certificate(cert))), None) = (items.next(), items.next()) else {
        return Err(ConfigUnsafe);
    };
    // ureq ignores unusable roots. Require one rustls can load.
    rustls::RootCertStore::empty()
        .add(cert.der().into())
        .map_err(|_| ConfigUnsafe)?;

    #[expect(
        deprecated,
        reason = "The static musl build uses the pinned ring provider"
    )]
    let provider = rustls::crypto::ring::default_provider();
    Ok(TlsConfig::builder()
        .unversioned_rustls_crypto_provider(provider.into())
        .root_certs(RootCerts::from(vec![cert]))
        .build())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Plan {
    job_id: String,
    helper_id: String,
    // A missing field must fail even though an explicit null is valid.
    #[serde(deserialize_with = "Option::deserialize")]
    picture_path: Option<String>,
}

fn parse_plan(bytes: &[u8], job: &str) -> Result<Plan, Status> {
    let plan: Plan = object(bytes, NoPlan)?;
    if plan.job_id != job
        || !(1..=64).contains(&plan.helper_id.len())
        || !plan
            .helper_id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
    {
        return Err(NoPlan);
    }
    if let Some(path) = &plan.picture_path {
        let name = path.strip_prefix("/p/").ok_or(NoPlan)?;
        if !(1..=100).contains(&name.len())
            || !name.as_bytes()[0].is_ascii_alphanumeric()
            || !name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
        {
            return Err(NoPlan);
        }
    }
    Ok(plan)
}

fn picture_status(result: Result<u16, &ureq::Error>) -> Result<(), Status> {
    match result {
        Ok(200) => Ok(()),
        Ok(403) => Err(NoAccess),
        Ok(410) => Err(PictureGone),
        Err(ureq::Error::Io(e))
            if matches!(
                e.kind(),
                io::ErrorKind::ConnectionRefused | io::ErrorKind::PermissionDenied
            ) =>
        {
            Err(NoAccess)
        }
        _ => Err(PictureFailed),
    }
}

fn intake_status(code: Option<u16>) -> Status {
    match code {
        Some(201) => CardReady,
        Some(400..=499) => IntakeRefused,
        _ => IntakeFailed,
    }
}

struct Picture(Vec<u8>);

impl Picture {
    fn wipe(&mut self) {
        let ptr = self.0.as_mut_ptr();
        for i in 0..self.0.capacity() {
            // SAFETY: each byte is within this exclusively owned allocation.
            // Volatile writes also clear spare space without reading it.
            unsafe { ptr.add(i).write_volatile(0) };
        }
    }
}

impl Drop for Picture {
    fn drop(&mut self) {
        // Best effort on every return, including failed reads and POSTs.
        // This cannot wipe copies inside the HTTP or TLS implementation.
        self.wipe();
    }
}

fn read_picture(reader: impl Read, length: Option<u64>, limit: u64) -> Result<Picture, Status> {
    let length = length.ok_or(PictureFailed)?;
    if length == 0 || length > limit {
        return Err(PictureFailed);
    }
    // Reserve once so the allocation cannot move while it holds picture bytes.
    let mut picture = Picture(Vec::with_capacity((limit + 1) as usize));
    let count = reader
        .take(limit + 1)
        .read_to_end(&mut picture.0)
        .map_err(|err| {
            use io::ErrorKind::*;
            if matches!(
                err.kind(),
                UnexpectedEof | ConnectionReset | ConnectionAborted | TimedOut | WouldBlock
            ) || matches!(
                err.get_ref().and_then(|e| e.downcast_ref::<ureq::Error>()),
                Some(ureq::Error::Timeout(_))
            ) {
                Cut
            } else {
                PictureFailed
            }
        })? as u64;
    if count < length {
        return Err(Cut);
    }
    if count > length {
        return Err(PictureFailed);
    }
    Ok(picture)
}

fn fetch_picture(client: &Agent, cfg: &Config, plan: &Plan) -> Result<Picture, Status> {
    let Some(path) = &plan.picture_path else {
        return Ok(Picture(Vec::new()));
    };
    let response = client
        .get(join(&cfg.picture_base, path))
        .header("User-Agent", "say-uncheese-card-worker/0.1")
        .header("X-Helper-Id", &plan.helper_id)
        .call();
    picture_status(response.as_ref().map(|r| r.status().as_u16()))?;
    let response = response.map_err(|_| PictureFailed)?;
    let length = response
        .headers()
        .get("Content-Length")
        .map(|v| {
            v.to_str()
                .ok()
                .and_then(|s| s.parse().ok())
                .ok_or(PictureFailed)
        })
        .transpose()?;
    read_picture(
        response.into_body().into_reader(),
        length,
        cfg.max_picture_bytes,
    )
}

fn sandbox_id() -> Result<String, Status> {
    let mut info = std::mem::MaybeUninit::<libc::utsname>::uninit();
    // SAFETY: uname fills the struct, including a nul-terminated nodename, on success.
    let info = unsafe {
        if libc::uname(info.as_mut_ptr()) != 0 {
            return Err(SealFailed);
        }
        info.assume_init()
    };
    // SAFETY: info lives through the copy and uname terminated the field.
    let name = unsafe { std::ffi::CStr::from_ptr(info.nodename.as_ptr()) };
    let name = name.to_str().map_err(|_| SealFailed)?;
    if name.is_empty() {
        return Err(SealFailed);
    }
    Ok(name.to_owned())
}

fn make_card(clients: &Clients, config: &Config, job: &str, recipe: &str) -> Status {
    let Ok(sandbox) = sandbox_id() else {
        return SealFailed;
    };
    let url = join(&config.intake_base, &format!("/intake/{job}"));
    let Ok(mut response) = clients
        .intake
        .get(format!("{url}/plan"))
        .header("X-Sandbox-Id", &sandbox)
        .call()
    else {
        return NoPlan;
    };
    if response.status() != 200 {
        return NoPlan;
    }
    let Ok(bytes) = response
        .body_mut()
        .with_config()
        .limit(JSON_LIMIT)
        .read_to_vec()
    else {
        return NoPlan;
    };
    let Ok(mut plan) = parse_plan(&bytes, job) else {
        return NoPlan;
    };
    if !matches!(recipe, "globe-v1" | "foil-v1" | "post-v1") {
        plan.picture_path = None;
    }
    let picture = match fetch_picture(&clients.picture, config, &plan) {
        Ok(bytes) => bytes,
        Err(status) => return status,
    };
    let result = clients
        .intake
        .post(url)
        .header("X-Sandbox-Id", &sandbox)
        .header("X-Recipe-Id", recipe)
        .header("X-Helper-Id", &plan.helper_id)
        .header(
            "X-Photo",
            if plan.picture_path.is_some() {
                "present"
            } else {
                "none"
            },
        )
        .header("Content-Type", "application/octet-stream")
        .header("Content-Length", picture.0.len().to_string())
        .send(picture.0.as_slice());
    drop(picture);
    intake_status(result.ok().map(|response| response.status().as_u16()))
}

#[cfg(any(test, target_os = "linux"))]
fn parse_seal(status: &str) -> Result<u32, Status> {
    let field = |name: &str| {
        status
            .lines()
            .find_map(|line| line.strip_prefix(name))
            .and_then(|s| s.trim().parse::<u32>().ok())
            .ok_or(SealFailed)
    };
    if field("TracerPid:")? != 0 {
        return Err(SealFailed);
    }
    field("Seccomp_filters:")
}

#[cfg(target_os = "linux")]
pub fn process_filters() -> Result<u32, Status> {
    parse_seal(&std::fs::read_to_string("/proc/self/status").map_err(|_| SealFailed)?)
}

/// The binary fixes both the path and owner. Tests can supply a local config.
pub fn run(args: &[&str], path: &Path, owner: u32) -> Status {
    #[cfg(target_os = "linux")]
    let Ok(filters) = process_filters() else {
        return SealFailed;
    };
    #[cfg(not(target_os = "linux"))]
    let filters = 0;
    run_with_filters(args, path, owner, filters)
}

fn run_with_filters(args: &[&str], path: &Path, owner: u32, filters: u32) -> Status {
    let Ok((job, recipe)) = parse_args(args) else {
        return BadInput;
    };
    let Ok(config) = load_config(path, owner) else {
        return ConfigUnsafe;
    };
    if filters != config.expected_seccomp_filters {
        return SealFailed;
    }
    let Ok(clients) = clients(&config, probe_folder) else {
        return ConfigUnsafe;
    };
    make_card(&clients, &config, job, recipe)
}

/// Called only after the binary seals its memory.
pub fn command(mut args: impl Iterator<Item = std::ffi::OsString>, filters: u32) -> Status {
    let (Some(job), Some(recipe), None) = (args.next(), args.next(), args.next()) else {
        return BadInput;
    };
    let (Some(job), Some(recipe)) = (job.to_str(), recipe.to_str()) else {
        return BadInput;
    };
    run_with_filters(
        &[job, recipe],
        Path::new("/etc/say-uncheese/worker.json"),
        0,
        filters,
    )
}

#[cfg(test)]
mod tests;
