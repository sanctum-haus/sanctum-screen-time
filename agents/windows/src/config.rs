//! Agent configuration: `%PROGRAMDATA%\Sanctum\agent.toml` on Windows,
//! dev override via env `SANCTUM_AGENT_CONFIG` on any platform.
//!
//! Security invariant (plan Global Constraints): the agent token is only ever
//! sent to `engine_url`, and `engine_url` must be https, or http to loopback
//! or a tailnet MagicDNS name (a raw tailnet IP is refused — Tailscale Serve
//! is host-keyed and 404s it). Validation lives here so a bad config fails at
//! load, not at first request.

use std::fmt;
use std::path::{Path, PathBuf};

/// Env var that overrides the config file location (dev / non-Windows).
pub const CONFIG_ENV_OVERRIDE: &str = "SANCTUM_AGENT_CONFIG";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AgentConfig {
    pub engine_url: String,
    pub agent_token: String,
    pub device: String,
}

#[derive(Debug, PartialEq, Eq)]
pub enum ConfigError {
    /// No env override and no platform default location available.
    NoConfigPath,
    Io(String),
    /// The config location failed the pre-enrollment write probe.
    Unwritable(String),
    Parse(String),
    EmptyField(&'static str),
    /// http:// to a non-loopback, non-tailnet host — would leak the token.
    InsecureEngineUrl(String),
    /// A raw tailnet CGNAT literal: reachable in principle, but Tailscale Serve
    /// answers :4077 by MagicDNS name only, so this URL 404s at the proxy.
    TailnetIpEngineUrl(String),
    /// Not http(s) at all, or unparseable.
    InvalidEngineUrl(String),
}

impl fmt::Display for ConfigError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            ConfigError::NoConfigPath => write!(
                f,
                "no config path: set {CONFIG_ENV_OVERRIDE} (non-Windows) or ensure %PROGRAMDATA% exists"
            ),
            ConfigError::Io(e) => write!(f, "config read failed: {e}"),
            ConfigError::Unwritable(e) => write!(f, "config location not writable: {e}"),
            ConfigError::Parse(e) => write!(f, "config parse failed: {e}"),
            ConfigError::EmptyField(name) => write!(f, "config field `{name}` is empty"),
            ConfigError::InsecureEngineUrl(url) => write!(
                f,
                "engine_url `{url}` is plain http to a non-loopback/non-tailnet host; refusing to send agent token"
            ),
            ConfigError::TailnetIpEngineUrl(url) => write!(
                f,
                "engine_url `{url}` is a raw tailnet IP; the engine is published by Tailscale Serve, which answers by MagicDNS name only — use the engine host's `*.ts.net` name"
            ),
            ConfigError::InvalidEngineUrl(url) => {
                write!(f, "engine_url `{url}` is not a valid http(s) URL")
            }
        }
    }
}

impl std::error::Error for ConfigError {}

#[derive(serde::Deserialize)]
struct RawConfig {
    engine_url: String,
    agent_token: String,
    device: String,
}

impl AgentConfig {
    /// Parse and validate a TOML config document. Pure — unit-testable.
    pub fn from_toml_str(s: &str) -> Result<Self, ConfigError> {
        let raw: RawConfig = toml::from_str(s).map_err(|e| ConfigError::Parse(e.to_string()))?;
        let cfg = AgentConfig {
            engine_url: raw.engine_url.trim().to_string(),
            agent_token: raw.agent_token.trim().to_string(),
            device: raw.device.trim().to_string(),
        };
        if cfg.engine_url.is_empty() {
            return Err(ConfigError::EmptyField("engine_url"));
        }
        if cfg.agent_token.is_empty() {
            return Err(ConfigError::EmptyField("agent_token"));
        }
        if cfg.device.is_empty() {
            return Err(ConfigError::EmptyField("device"));
        }
        validate_engine_url(&cfg.engine_url)?;
        Ok(cfg)
    }

    /// Load from an explicit path. Refuses symlinks so a local user cannot
    /// redirect the agent to an arbitrary file on disk.
    pub fn load_from_path(path: &Path) -> Result<Self, ConfigError> {
        if let Ok(meta) = std::fs::symlink_metadata(path) {
            if meta.file_type().is_symlink() {
                return Err(ConfigError::Io(format!(
                    "{}: refusing to load symlinked config file",
                    path.display()
                )));
            }
        }
        let body = std::fs::read_to_string(path)
            .map_err(|e| ConfigError::Io(format!("{}: {e}", path.display())))?;
        Self::from_toml_str(&body)
    }

    /// Load from the resolved default location (env override first).
    pub fn load() -> Result<Self, ConfigError> {
        Self::load_with_path().map(|(cfg, _)| cfg)
    }

    /// Like [`AgentConfig::load`], but also returns the path the config was
    /// read from — the HTTP client re-reads the token from it on a 401.
    pub fn load_with_path() -> Result<(Self, PathBuf), ConfigError> {
        let path = default_config_path()?;
        let cfg = Self::load_from_path(&path)?;
        Ok((cfg, path))
    }
}

/// The path the agent reads its config from (and enrollment writes it to):
/// `SANCTUM_AGENT_CONFIG` env override first, then
/// `%PROGRAMDATA%\Sanctum\agent.toml` on Windows.
pub fn default_config_path() -> Result<PathBuf, ConfigError> {
    let env_override = std::env::var(CONFIG_ENV_OVERRIDE).ok();
    #[cfg(windows)]
    let program_data =
        Some(std::env::var("PROGRAMDATA").unwrap_or_else(|_| r"C:\ProgramData".to_string()));
    #[cfg(not(windows))]
    let program_data: Option<String> = None;
    resolve_config_path(env_override.as_deref(), program_data.as_deref())
}

/// Resolve the config file path. Pure — unit-testable.
///
/// Precedence: env override, then `<program_data>\Sanctum\agent.toml`
/// (Windows only — callers pass `None` for `program_data` off-Windows).
pub fn resolve_config_path(
    env_override: Option<&str>,
    program_data: Option<&str>,
) -> Result<PathBuf, ConfigError> {
    if let Some(p) = env_override {
        if !p.trim().is_empty() {
            return Ok(PathBuf::from(p));
        }
    }
    match program_data {
        Some(pd) if !pd.trim().is_empty() => {
            Ok(PathBuf::from(pd).join("Sanctum").join("agent.toml"))
        }
        _ => Err(ConfigError::NoConfigPath),
    }
}

/// Prove `path` can actually be written: create its parent directory and
/// perform a real write in it (existence of a location is NOT writability).
/// Enrollment calls this BEFORE the single-use pairing code is spent, so an
/// unwritable destination fails while re-running is still free.
pub fn probe_writable(path: &Path) -> Result<(), ConfigError> {
    let dir = match path.parent() {
        Some(d) if !d.as_os_str().is_empty() => d,
        // Relative single-component path (dev override) → current directory.
        _ => Path::new("."),
    };
    std::fs::create_dir_all(dir)
        .map_err(|e| ConfigError::Unwritable(format!("could not create {}: {e}", dir.display())))?;
    if let Ok(meta) = std::fs::symlink_metadata(path) {
        if meta.file_type().is_symlink() {
            return Err(ConfigError::Unwritable(format!(
                "{} is a symlink; refusing to overwrite",
                path.display()
            )));
        }
    }
    if path.exists() {
        // Re-enrollment over an existing file: prove the FILE is writable
        // (covers a read-only agent.toml) without truncating it.
        std::fs::OpenOptions::new()
            .append(true)
            .open(path)
            .map_err(|e| {
                ConfigError::Unwritable(format!(
                    "{} exists but cannot be opened for writing: {e}",
                    path.display()
                ))
            })?;
        return Ok(());
    }
    let probe = dir.join(format!(".sanctum-write-probe-{}", std::process::id()));
    std::fs::write(&probe, b"probe")
        .map_err(|e| ConfigError::Unwritable(format!("{}: {e}", dir.display())))?;
    let _ = std::fs::remove_file(&probe);
    Ok(())
}

/// Write `agent.toml` atomically with restricted permissions (`0600` on Unix)
/// and refuse symlinks on `path` so enrollment can never leak `agent_token`
/// world-readably or clobber a symlink target.
pub fn write_config_secure(path: &Path, body: &str) -> Result<(), std::io::Error> {
    use std::io::Write;

    if let Ok(meta) = std::fs::symlink_metadata(path) {
        if meta.file_type().is_symlink() {
            return Err(std::io::Error::new(
                std::io::ErrorKind::InvalidInput,
                "refusing to write through symlink",
            ));
        }
    }
    let dir = match path.parent() {
        Some(d) if !d.as_os_str().is_empty() => d,
        _ => Path::new("."),
    };
    std::fs::create_dir_all(dir)?;
    let tmp = dir.join(format!(
        ".agent.toml.tmp.{}.{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0)
    ));
    let mut opts = std::fs::OpenOptions::new();
    opts.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(0o600);
    }
    let write_res = (|| -> Result<(), std::io::Error> {
        let mut fh = opts.open(&tmp)?;
        fh.write_all(body.as_bytes())?;
        fh.sync_all()?;
        drop(fh);
        if let Ok(meta) = std::fs::symlink_metadata(path) {
            if meta.file_type().is_symlink() {
                return Err(std::io::Error::new(
                    std::io::ErrorKind::InvalidInput,
                    "refusing to replace symlink",
                ));
            }
        }
        std::fs::rename(&tmp, path)?;
        Ok(())
    })();
    if write_res.is_err() {
        let _ = std::fs::remove_file(&tmp);
    }
    write_res
}

/// Enforce the token-destination invariant: https anywhere, or http to
/// loopback (localhost / 127.0.0.0/8 / ::1) or a tailnet MagicDNS name
/// (`*.ts.net`).
///
/// Uses `reqwest::Url::parse` (WHATWG URL parser — identical to the HTTP
/// transport itself) and rejects embedded credentials (`user:pass@host`),
/// query strings, and fragments so URL authority confusion (`http://localhost:80@evil.com`,
/// `http://evil.com?.ts.net`, `http://evil.com#.ts.net`) can NEVER bypass the
/// cleartext HTTP check and exfiltrate the bearer `agent_token`.
///
/// A raw tailnet address (see `is_cgnat_v4`) is refused: Tailscale Serve is
/// host-keyed and 404s raw tailnet IPs before the engine ever sees them.
pub fn validate_engine_url(url: &str) -> Result<(), ConfigError> {
    if !url.starts_with("https://") && !url.starts_with("http://") {
        return Err(ConfigError::InvalidEngineUrl(url.to_string()));
    }
    let parsed =
        reqwest::Url::parse(url).map_err(|_| ConfigError::InvalidEngineUrl(url.to_string()))?;
    if !parsed.username().is_empty()
        || parsed.password().is_some()
        || parsed.query().is_some()
        || parsed.fragment().is_some()
    {
        return Err(ConfigError::InvalidEngineUrl(url.to_string()));
    }
    let host_str = match parsed.host_str() {
        Some(h) if !h.is_empty() => h,
        _ => return Err(ConfigError::InvalidEngineUrl(url.to_string())),
    };
    let clean_host = host_str
        .strip_prefix('[')
        .and_then(|s| s.strip_suffix(']'))
        .unwrap_or(host_str)
        .to_ascii_lowercase();

    match parsed.scheme() {
        "https" => Ok(()),
        "http" => {
            if is_cgnat_v4(&clean_host) {
                return Err(ConfigError::TailnetIpEngineUrl(url.to_string()));
            }
            if is_loopback(&clean_host) || is_tailnet_name(&clean_host) {
                return Ok(());
            }
            Err(ConfigError::InsecureEngineUrl(url.to_string()))
        }
        _ => Err(ConfigError::InvalidEngineUrl(url.to_string())),
    }
}

fn is_loopback(host: &str) -> bool {
    if host == "localhost" {
        return true;
    }
    if let Ok(v6) = host.parse::<std::net::Ipv6Addr>() {
        return v6.is_loopback();
    }
    matches!(parse_ipv4(host), Some([127, _, _, _]))
}

fn is_tailnet_name(host: &str) -> bool {
    host.len() > ".ts.net".len() && host.ends_with(".ts.net")
}

/// The CGNAT range that Tailscale uses → first octet 100, second 64..=127.
/// A host in this range is a tailnet address the Serve handler will not answer
/// for (see `validate_engine_url`), hence a reject, not an allow.
fn is_cgnat_v4(host: &str) -> bool {
    matches!(parse_ipv4(host), Some([100, b, _, _]) if (64..=127).contains(&b))
}

fn parse_ipv4(host: &str) -> Option<[u8; 4]> {
    let mut octets = [0u8; 4];
    let mut count = 0;
    for part in host.split('.') {
        if count == 4 {
            return None;
        }
        octets[count] = part.parse::<u8>().ok()?;
        count += 1;
    }
    (count == 4).then_some(octets)
}

#[cfg(test)]
mod tests {
    use super::*;

    const GOOD: &str = r#"
engine_url = "http://haus.haus.tailnet.ts.net:4077"
agent_token = "tok-abc123"
device = "gaming_pc"
"#;

    #[test]
    fn parses_valid_config() {
        let cfg = AgentConfig::from_toml_str(GOOD).unwrap();
        assert_eq!(cfg.engine_url, "http://haus.haus.tailnet.ts.net:4077");
        assert_eq!(cfg.agent_token, "tok-abc123");
        assert_eq!(cfg.device, "gaming_pc");
    }

    #[test]
    fn missing_field_is_parse_error() {
        let err = AgentConfig::from_toml_str("engine_url = \"https://x.example\"").unwrap_err();
        assert!(matches!(err, ConfigError::Parse(_)), "got {err:?}");
    }

    #[test]
    fn empty_fields_rejected() {
        let toml = r#"
engine_url = "https://x.example"
agent_token = "  "
device = "pc"
"#;
        assert_eq!(
            AgentConfig::from_toml_str(toml).unwrap_err(),
            ConfigError::EmptyField("agent_token")
        );
    }

    #[test]
    fn https_any_host_ok() {
        assert_eq!(
            validate_engine_url("https://engine.example.com:4077"),
            Ok(())
        );
    }

    #[test]
    fn http_loopback_ok() {
        for url in [
            "http://localhost:4077",
            "http://127.0.0.1:4077",
            "http://127.9.8.7/screen",
            "http://[::1]:4077",
        ] {
            assert_eq!(validate_engine_url(url), Ok(()), "{url}");
        }
    }

    #[test]
    fn http_tailnet_name_ok() {
        assert_eq!(
            validate_engine_url("http://haus.haus.tailnet.ts.net:4077"),
            Ok(())
        );
    }

    /// Tailscale Serve answers :4077 by MagicDNS name only, so a raw tailnet
    /// literal 404s before the engine sees it — reject it at config load.
    #[test]
    fn http_raw_tailnet_ip_rejected() {
        for second in [64, 90, 127] {
            for url in [
                format!("http://100.{second}.0.16:4077"),
                format!("http://100.{second}.0.16"),
            ] {
                assert!(
                    matches!(
                        validate_engine_url(&url),
                        Err(ConfigError::TailnetIpEngineUrl(_))
                    ),
                    "{url}"
                );
            }
        }
    }

    #[test]
    fn http_public_or_lan_rejected() {
        for url in [
            "http://engine.example.com:4077",
            "http://192.0.2.10:4077",
            "http://100.128.0.1:4077",    // just past the tailnet range
            "http://100.63.255.255:4077", // just before the tailnet range
            "http://evilts.net:4077",     // suffix must be a label boundary
            "http://.ts.net:4077",        // bare suffix without host label
        ] {
            assert!(
                matches!(
                    validate_engine_url(url),
                    Err(ConfigError::InsecureEngineUrl(_) | ConfigError::InvalidEngineUrl(_))
                ),
                "{url}"
            );
        }
    }

    #[test]
    fn url_authority_query_fragment_confusion_rejected() {
        // W2-S06: hand-rolled split('/') / split(':') previously accepted these
        // while reqwest connected in cleartext HTTP to evil.com with the bearer token!
        for url in [
            "http://localhost:80@evil.com:4077",
            "http://127.0.0.1:4077@evil.com",
            "http://[::1]@evil.com",
            "http://haus.haus.tailnet.ts.net@evil.com",
            "http://evil.com?.ts.net",
            "http://evil.com#.ts.net",
            "https://user:pass@engine.example.com:4077",
            "https://engine.example.com:4077?foo=1",
            "https://engine.example.com:4077#frag",
        ] {
            assert!(
                matches!(
                    validate_engine_url(url),
                    Err(ConfigError::InvalidEngineUrl(_))
                ),
                "must reject URL authority/query/fragment confusion: {url}"
            );
        }
    }

    #[cfg(unix)]
    #[test]
    fn write_config_secure_sets_0600_and_refuses_symlinks() {
        use std::os::unix::fs::{symlink, PermissionsExt};
        let base = std::env::temp_dir().join(format!("sanctum-sec-write-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        std::fs::create_dir_all(&base).unwrap();
        let target = base.join("agent.toml");
        write_config_secure(&target, GOOD).unwrap();
        let mode = std::fs::metadata(&target).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600, "agent.toml must be 0600 on unix");

        let victim = base.join("victim.toml");
        std::fs::write(&victim, "keep").unwrap();
        let link = base.join("link.toml");
        symlink(&victim, &link).unwrap();
        assert!(write_config_secure(&link, GOOD).is_err());
        assert!(probe_writable(&link).is_err());
        assert!(AgentConfig::load_from_path(&link).is_err());
        assert_eq!(std::fs::read_to_string(&victim).unwrap(), "keep");
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn non_http_scheme_rejected() {
        for url in ["ftp://x", "engine.example.com", "https://", "http://"] {
            assert!(
                matches!(
                    validate_engine_url(url),
                    Err(ConfigError::InvalidEngineUrl(_))
                ),
                "{url}"
            );
        }
    }

    #[test]
    fn config_with_insecure_url_rejected_at_load() {
        let toml = r#"
engine_url = "http://evil.example.com"
agent_token = "tok"
device = "pc"
"#;
        assert!(matches!(
            AgentConfig::from_toml_str(toml).unwrap_err(),
            ConfigError::InsecureEngineUrl(_)
        ));
    }

    #[test]
    fn path_env_override_wins() {
        let p = resolve_config_path(Some("/tmp/dev-agent.toml"), Some(r"C:\ProgramData")).unwrap();
        assert_eq!(p, PathBuf::from("/tmp/dev-agent.toml"));
    }

    #[test]
    fn path_program_data_default() {
        let p = resolve_config_path(None, Some(r"C:\ProgramData")).unwrap();
        assert_eq!(
            p,
            PathBuf::from(r"C:\ProgramData")
                .join("Sanctum")
                .join("agent.toml")
        );
    }

    #[test]
    fn path_none_available_errors() {
        assert_eq!(
            resolve_config_path(None, None).unwrap_err(),
            ConfigError::NoConfigPath
        );
        assert_eq!(
            resolve_config_path(Some("  "), None).unwrap_err(),
            ConfigError::NoConfigPath
        );
    }

    #[test]
    fn load_from_path_reads_file() {
        let path = std::env::temp_dir().join(format!(
            "sanctum-agent-cfg-test-{}.toml",
            std::process::id()
        ));
        std::fs::write(&path, GOOD).unwrap();
        let cfg = AgentConfig::load_from_path(&path).unwrap();
        std::fs::remove_file(&path).ok();
        assert_eq!(cfg.device, "gaming_pc");
    }

    #[test]
    fn load_from_missing_path_is_io_error() {
        let err =
            AgentConfig::load_from_path(Path::new("/nonexistent/sanctum/agent.toml")).unwrap_err();
        assert!(matches!(err, ConfigError::Io(_)), "got {err:?}");
    }

    #[test]
    fn probe_writable_creates_dir_and_cleans_up() {
        let base = std::env::temp_dir().join(format!("sanctum-probe-ok-{}", std::process::id()));
        let target = base.join("nested").join("agent.toml");
        probe_writable(&target).unwrap();
        let dir = target.parent().unwrap();
        assert!(dir.is_dir(), "parent directory must have been created");
        assert!(!target.exists(), "probe must not create the target file");
        assert_eq!(
            std::fs::read_dir(dir).unwrap().count(),
            0,
            "probe file must be removed"
        );
        std::fs::remove_dir_all(&base).ok();
    }

    #[test]
    fn probe_writable_accepts_existing_writable_file() {
        let base = std::env::temp_dir().join(format!("sanctum-probe-ex-{}", std::process::id()));
        std::fs::create_dir_all(&base).unwrap();
        let target = base.join("agent.toml");
        std::fs::write(&target, "existing").unwrap();
        probe_writable(&target).unwrap();
        // The append-open probe must not touch the existing contents.
        assert_eq!(std::fs::read_to_string(&target).unwrap(), "existing");
        std::fs::remove_dir_all(&base).ok();
    }

    #[cfg(unix)]
    #[test]
    fn probe_writable_rejects_readonly_dir() {
        use std::os::unix::fs::PermissionsExt;
        let base = std::env::temp_dir().join(format!("sanctum-probe-ro-{}", std::process::id()));
        std::fs::create_dir_all(&base).unwrap();
        std::fs::set_permissions(&base, std::fs::Permissions::from_mode(0o555)).unwrap();
        let err = probe_writable(&base.join("agent.toml")).unwrap_err();
        std::fs::set_permissions(&base, std::fs::Permissions::from_mode(0o755)).unwrap();
        std::fs::remove_dir_all(&base).ok();
        assert!(matches!(err, ConfigError::Unwritable(_)), "got {err:?}");
    }

    #[cfg(unix)]
    #[test]
    fn probe_writable_rejects_readonly_existing_file() {
        use std::os::unix::fs::PermissionsExt;
        let base = std::env::temp_dir().join(format!("sanctum-probe-rf-{}", std::process::id()));
        std::fs::create_dir_all(&base).unwrap();
        let target = base.join("agent.toml");
        std::fs::write(&target, "x").unwrap();
        std::fs::set_permissions(&target, std::fs::Permissions::from_mode(0o444)).unwrap();
        let err = probe_writable(&target).unwrap_err();
        std::fs::set_permissions(&target, std::fs::Permissions::from_mode(0o644)).unwrap();
        std::fs::remove_dir_all(&base).ok();
        assert!(matches!(err, ConfigError::Unwritable(_)), "got {err:?}");
    }
}
