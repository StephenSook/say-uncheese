use serde::Deserialize;
use std::{
    fs::{self, File},
    io::{self, Read},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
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
    ca_bundle: PathBuf,
    max_picture_bytes: u64,
    timeout_seconds: u32,
}

// Only an origin, with an optional trailing slash. The worker owns every path.
fn valid_base(base: &str) -> bool {
    let Ok(uri) = base.parse::<Uri>() else {
        return false;
    };
    let Some(host) = uri.host() else { return false };
    let Some(authority) = uri.authority() else {
        return false;
    };
    matches!(uri.scheme_str(), Some("http" | "https"))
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

fn load_config(path: &Path, owner: u32) -> Result<Config, Status> {
    let file = File::options()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .map_err(|_| ConfigUnsafe)?;
    let meta = file.metadata().map_err(|_| ConfigUnsafe)?;
    if !meta.is_file() || meta.uid() != owner || meta.mode() & 0o022 != 0 || meta.len() > JSON_LIMIT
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
    let cfg: Config = object(&bytes, ConfigUnsafe)?;
    if !valid_base(&cfg.intake_base)
        || !valid_base(&cfg.picture_base)
        || !cfg.ca_bundle.is_absolute()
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

fn agent(config: &Config) -> Result<Agent, Status> {
    let mut roots = Vec::new();
    if [&config.intake_base, &config.picture_base]
        .iter()
        .any(|base| base.to_ascii_lowercase().starts_with("https:"))
    {
        let pem = fs::read(&config.ca_bundle).map_err(|_| ConfigUnsafe)?;
        for item in parse_pem(&pem) {
            let Ok(PemItem::Certificate(cert)) = item else {
                return Err(ConfigUnsafe);
            };
            roots.push(cert);
        }
        // ureq ignores unusable roots. Require at least one rustls can load.
        if !roots.iter().any(|cert| {
            rustls::RootCertStore::empty()
                .add(cert.der().into())
                .is_ok()
        }) {
            return Err(ConfigUnsafe);
        }
    }
    #[expect(
        deprecated,
        reason = "The static musl build uses the pinned ring provider"
    )]
    let provider = rustls::crypto::ring::default_provider();
    let tls = TlsConfig::builder()
        .unversioned_rustls_crypto_provider(provider.into())
        .root_certs(RootCerts::from(roots))
        .build();
    Ok(Agent::config_builder()
        .proxy(None)
        .max_redirects(0)
        .http_status_as_error(false)
        .timeout_global(Some(Duration::from_secs(config.timeout_seconds.into())))
        .tls_config(tls)
        .build()
        .into())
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

impl Drop for Picture {
    fn drop(&mut self) {
        // Best effort on every return, including failed reads and POSTs.
        // This cannot wipe copies inside the HTTP or TLS implementation.
        self.0.fill(0);
        std::hint::black_box(&self.0);
    }
}

fn read_picture(reader: impl Read, length: Option<u64>, limit: u64) -> Result<Picture, Status> {
    if length.is_some_and(|n| n > limit) {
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
    if length.is_some_and(|n| count < n) {
        return Err(Cut);
    }
    if count == 0 || count > limit || length.is_some_and(|n| count > n) {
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

fn make_card(client: &Agent, config: &Config, job: &str, recipe: &str) -> Status {
    let url = join(&config.intake_base, &format!("/intake/{job}"));
    let Ok(mut response) = client.get(format!("{url}/plan")).call() else {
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
    let Ok(plan) = parse_plan(&bytes, job) else {
        return NoPlan;
    };
    let picture = match fetch_picture(client, config, &plan) {
        Ok(bytes) => bytes,
        Err(status) => return status,
    };
    let result = client
        .post(url)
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

/// The binary fixes both the path and owner. Tests can supply a local config.
pub fn run(args: &[&str], path: &Path, owner: u32) -> Status {
    let Ok((job, recipe)) = parse_args(args) else {
        return BadInput;
    };
    let Ok(config) = load_config(path, owner) else {
        return ConfigUnsafe;
    };
    let Ok(client) = agent(&config) else {
        return ConfigUnsafe;
    };
    make_card(&client, &config, job, recipe)
}

/// Called only after the binary seals its memory.
pub fn command(mut args: impl Iterator<Item = std::ffi::OsString>) -> Status {
    let (Some(job), Some(recipe), None) = (args.next(), args.next(), args.next()) else {
        return BadInput;
    };
    let (Some(job), Some(recipe)) = (job.to_str(), recipe.to_str()) else {
        return BadInput;
    };
    run(
        &[job, recipe],
        Path::new("/etc/say-uncheese/worker.json"),
        0,
    )
}

#[cfg(test)]
mod tests;
