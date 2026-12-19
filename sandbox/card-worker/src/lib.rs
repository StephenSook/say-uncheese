//! Shared argument and trust checks for the launcher and sealed renderer.
//! Only the renderer calls the HTTP and picture code, on inherited streams.
mod http;
use ::http::Uri;
use http::Deadline;
use rustls::{
    ClientConfig, ClientConnection, StreamOwned,
    pki_types::{
        ServerName,
        pem::{PemObject, SectionKind},
    },
};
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
use std::{ffi::OsString, io::Write, net::TcpStream};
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
pub const PLAN_TIMEOUT: Duration = Duration::from_secs(10);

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
pub struct Config {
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

impl Config {
    pub fn timeout(&self) -> Duration {
        Duration::from_secs(self.timeout_seconds.into())
    }

    pub fn intake(&self) -> Uri {
        self.intake_base.parse().expect("validated intake origin")
    }

    pub fn picture(&self) -> Uri {
        self.picture_base.parse().expect("validated picture origin")
    }
}

type FolderProbe = fn(&File) -> Result<ProbeOutcome, Status>;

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

fn picture_tls(path: &Path, probe: FolderProbe) -> Result<ClientConfig, Status> {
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
    let mut items = <(SectionKind, Vec<u8>)>::pem_slice_iter(&pem);
    let (Some(Ok((SectionKind::Certificate, cert))), None) = (items.next(), items.next()) else {
        return Err(ConfigUnsafe);
    };
    let mut roots = rustls::RootCertStore::empty();
    roots.add(cert.into()).map_err(|_| ConfigUnsafe)?;

    #[expect(
        deprecated,
        reason = "The static musl build uses the pinned ring provider"
    )]
    let provider = rustls::crypto::ring::default_provider();
    Ok(ClientConfig::builder_with_provider(provider.into())
        .with_safe_default_protocol_versions()
        .map_err(|_| ConfigUnsafe)?
        .with_root_certificates(roots)
        .with_no_client_auth())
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

fn picture_status(code: u16) -> Result<(), Status> {
    match code {
        200 => Ok(()),
        403 => Err(NoAccess),
        410 => Err(PictureGone),
        _ => Err(PictureFailed),
    }
}

fn intake_status(code: Option<u16>) -> Result<(), Status> {
    match code {
        Some(201) => Ok(()),
        Some(400..=499) => Err(IntakeRefused),
        _ => Err(IntakeFailed),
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

fn record_picture(state: &Path, received: u64, declared: u64) -> io::Result<()> {
    // A scripted sandbox starts with just the skills folder.
    if let Some(workspace) = state.parent() {
        std::fs::create_dir_all(workspace)?;
    }
    // Never follow or overwrite a file placed there by another process.
    let mut file = File::options()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(state)?;
    let counts = serde_json::json!({
        "picture_bytes_received": received,
        "picture_bytes_declared": declared,
    });
    writeln!(file, "{counts}")
}

fn read_picture(
    reader: impl Read,
    length: Option<u64>,
    limit: u64,
    state: &Path,
) -> Result<Picture, Status> {
    let length = length.ok_or(PictureFailed)?;
    if length == 0 || length > limit {
        return Err(PictureFailed);
    }
    // Reserve once so the allocation cannot move while it holds picture bytes.
    let mut picture = Picture(Vec::with_capacity((length + 1) as usize));
    let result = reader.take(length + 1).read_to_end(&mut picture.0);
    // read_to_end keeps the prefix even on error. Missing evidence must not change the status.
    let count = picture.0.len() as u64;
    let _ = record_picture(state, count, length);
    if let Err(err) = result {
        use io::ErrorKind::*;
        match err.kind() {
            // Without TLS close_notify, rustls reports EOF as an error.
            // Only accept it if the declared body arrived in full.
            UnexpectedEof => {}
            ConnectionReset | ConnectionAborted | TimedOut | WouldBlock => return Err(Cut),
            _ => return Err(PictureFailed),
        }
    }
    if count < length {
        return Err(Cut);
    }
    if count > length {
        return Err(PictureFailed);
    }
    Ok(picture)
}

fn get_picture(
    stream: impl Read + Write,
    origin: &Uri,
    path: &str,
    helper: &str,
    limit: u64,
    state: &Path,
) -> Result<Picture, Status> {
    let response = http::exchange(
        stream,
        origin.authority().ok_or(ConfigUnsafe)?.as_str(),
        path,
        &[
            ("User-Agent", "say-uncheese-card-worker/0.1"),
            ("X-Helper-Id", helper),
        ],
        None,
    )
    .map_err(|_| PictureFailed)?;
    picture_status(response.code)?;
    read_picture(response.body, response.length, limit, state)
}

fn fetch_picture(
    socket: Result<TcpStream, Status>,
    cfg: &Config,
    plan: &Plan,
    probe: FolderProbe,
    state: &Path,
) -> Result<Picture, Status> {
    let Some(path) = &plan.picture_path else {
        return Ok(Picture(Vec::new()));
    };
    let stream = Deadline::new(socket?, cfg.timeout());
    let origin = cfg.picture();
    #[cfg(feature = "insecure-http-for-tests")]
    if origin.scheme_str() == Some("http") {
        return get_picture(
            stream,
            &origin,
            path,
            &plan.helper_id,
            cfg.max_picture_bytes,
            state,
        );
    }
    let name = ServerName::try_from(host(&origin).to_owned()).map_err(|_| PictureFailed)?;
    let tls = picture_tls(&cfg.picture_ca, probe)?;
    let session = ClientConnection::new(tls.into(), name).map_err(|_| PictureFailed)?;
    get_picture(
        StreamOwned::new(session, stream),
        &origin,
        path,
        &plan.helper_id,
        cfg.max_picture_bytes,
        state,
    )
}

/// URI authorities use brackets around IPv6 literals.
pub fn host(origin: &Uri) -> &str {
    origin
        .host()
        .expect("validated host")
        .trim_matches(['[', ']'])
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

pub struct Streams {
    pub plan: TcpStream,
    pub card: TcpStream,
    pub picture: Result<TcpStream, Status>,
}

fn get_plan(stream: Deadline, authority: &str, sandbox: &str, job: &str) -> Result<Plan, Status> {
    let response = http::exchange(
        stream,
        authority,
        &format!("/intake/{job}/plan"),
        &[("X-Sandbox-Id", sandbox)],
        None,
    )
    .map_err(|_| NoPlan)?;
    if response.code != 200 || response.length.is_some_and(|n| n > JSON_LIMIT) {
        return Err(NoPlan);
    }
    let mut bytes = Vec::new();
    let size = response
        .body
        .take(JSON_LIMIT + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| NoPlan)? as u64;
    if size > JSON_LIMIT || response.length.is_some_and(|n| n != size) {
        return Err(NoPlan);
    }
    parse_plan(&bytes, job)
}

fn make_card(
    streams: Streams,
    config: &Config,
    job: &str,
    recipe: &str,
    probe: FolderProbe,
    state: &Path,
) -> Result<(), Status> {
    let sandbox = sandbox_id()?;
    let intake = config.intake();
    let authority = intake.authority().ok_or(ConfigUnsafe)?.as_str();
    let mut plan = get_plan(
        Deadline::new(streams.plan, config.timeout().min(PLAN_TIMEOUT)),
        authority,
        &sandbox,
        job,
    )?;
    if !matches!(recipe, "globe-v1" | "foil-v1" | "post-v1") {
        plan.picture_path = None;
    }
    let picture = fetch_picture(streams.picture, config, &plan, probe, state)?;
    let result = http::exchange(
        Deadline::new(streams.card, config.timeout()),
        authority,
        &format!("/intake/{job}"),
        &[
            ("X-Sandbox-Id", &sandbox),
            ("X-Recipe-Id", recipe),
            ("X-Helper-Id", &plan.helper_id),
            (
                "X-Photo",
                if plan.picture_path.is_some() {
                    "present"
                } else {
                    "none"
                },
            ),
            ("Content-Type", "application/octet-stream"),
        ],
        Some(&picture.0),
    );
    drop(picture);
    intake_status(result.ok().map(|response| response.code))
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

#[cfg(not(target_os = "linux"))]
pub fn process_filters() -> Result<u32, Status> {
    Err(SealFailed)
}

pub struct Command<'a> {
    pub job: &'a str,
    pub recipe: &'a str,
    pub state: Option<&'a str>,
    pub target: &'a str,
    path: &'a Path,
    owner: u32,
}

pub fn command(raw: &[OsString], sealed: bool) -> Result<Command<'_>, Status> {
    let args = raw
        .iter()
        .map(|s| s.to_str().ok_or(BadInput))
        .collect::<Result<Vec<_>, _>>()?;
    let (args, path, owner, target) = (
        args.as_slice(),
        Path::new("/etc/say-uncheese/worker.json"),
        0,
        "/usr/local/libexec/say-uncheese/card-sealed",
    );
    #[cfg(feature = "insecure-http-for-tests")]
    let (args, path, owner, target) = match args {
        ["--test-config", cfg, "--test-exec", exe, rest @ ..] if !sealed => {
            (rest, Path::new(*cfg), unsafe { libc::geteuid() }, *exe)
        }
        ["--test-config", cfg, rest @ ..] => {
            (rest, Path::new(*cfg), unsafe { libc::geteuid() }, target)
        }
        _ => (args, path, owner, target),
    };
    let (args, state) = match (sealed, args) {
        (true, [_, _, state @ ("open" | "no-access" | "failed")]) => (&args[..2], Some(*state)),
        (false, _) => (args, None),
        _ => return Err(BadInput),
    };
    let (job, recipe) = parse_args(args)?;
    Ok(Command {
        job,
        recipe,
        state,
        target,
        path,
        owner,
    })
}

impl Command<'_> {
    pub fn config(&self, filters: Option<u32>) -> Result<Config, Status> {
        let cfg = load_config(self.path, self.owner)?;
        let count = match filters {
            Some(n) => n,
            None => process_filters()?,
        };
        if count != cfg.expected_seccomp_filters {
            return Err(SealFailed);
        }
        Ok(cfg)
    }

    pub fn render(&self, config: &Config, streams: Streams) -> Result<(), Status> {
        let state = PathBuf::from(format!("/sandbox/workspace/say-uncheese-{}.json", self.job));
        make_card(streams, config, self.job, self.recipe, probe_folder, &state)
    }
}

pub fn finish(status: Status) -> std::process::ExitCode {
    let _ = writeln!(std::io::stdout().lock(), "{}", status.word());
    std::process::ExitCode::from(status as u8)
}

#[cfg(test)]
mod tests;
