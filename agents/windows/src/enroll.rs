//! Enrollment plumbing (plan Task 5): parse the `enroll` subcommand's
//! arguments and render `agent.toml`. Pure — no I/O, fully unit-tested on
//! any host. The network exchange lives in [`crate::client::register`] and
//! the file write in `main.rs`, so everything decision-shaped stays here.

use std::fmt;

use crate::config;

/// One-line usage string printed with every argument error.
pub const USAGE: &str =
    "usage: sanctum-agent enroll --code <pairing-code> --engine <engine-url> --device <device-id>";

/// Parsed `enroll` subcommand arguments.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EnrollArgs {
    pub code: String,
    pub engine: String,
    pub device: String,
}

#[derive(Debug, PartialEq, Eq)]
pub enum EnrollError {
    /// A required flag was never supplied.
    MissingFlag(&'static str),
    /// A flag was supplied without a usable value.
    MissingValue(String),
    /// An argument we do not recognize (typo protection).
    UnknownArg(String),
    /// `--engine` failed the token-destination invariant (config rules).
    BadEngineUrl(String),
    /// The rendered TOML could not be produced (should never happen for
    /// plain string fields; surfaced instead of panicking).
    Render(String),
}

impl fmt::Display for EnrollError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            EnrollError::MissingFlag(flag) => write!(f, "missing required flag {flag}"),
            EnrollError::MissingValue(flag) => write!(f, "flag {flag} needs a value"),
            EnrollError::UnknownArg(arg) => write!(f, "unknown argument `{arg}`"),
            EnrollError::BadEngineUrl(e) => write!(f, "bad --engine value: {e}"),
            EnrollError::Render(e) => write!(f, "could not render agent.toml: {e}"),
        }
    }
}

impl std::error::Error for EnrollError {}

/// Parse `enroll` flags (everything after the `enroll` word). All three
/// flags are required; the engine URL is validated with the same rule the
/// runtime uses (https anywhere, http only to loopback or a tailnet MagicDNS
/// name — never a raw tailnet IP) so a typo'd URL fails HERE, before the
/// pairing code is spent.
pub fn parse_enroll_args(args: &[String]) -> Result<EnrollArgs, EnrollError> {
    let mut code: Option<String> = None;
    let mut engine: Option<String> = None;
    let mut device: Option<String> = None;

    let mut it = args.iter();
    while let Some(arg) = it.next() {
        let slot = match arg.as_str() {
            "--code" => &mut code,
            "--engine" => &mut engine,
            "--device" => &mut device,
            other => return Err(EnrollError::UnknownArg(other.to_string())),
        };
        match it.next() {
            // A value that looks like the next flag means the value is missing.
            Some(v) if !v.trim().is_empty() && !v.starts_with("--") => {
                // Last occurrence wins (shell-retry friendly).
                *slot = Some(v.trim().to_string());
            }
            _ => return Err(EnrollError::MissingValue(arg.clone())),
        }
    }

    let code = code.ok_or(EnrollError::MissingFlag("--code"))?;
    let engine = engine.ok_or(EnrollError::MissingFlag("--engine"))?;
    let device = device.ok_or(EnrollError::MissingFlag("--device"))?;
    config::validate_engine_url(&engine).map_err(|e| EnrollError::BadEngineUrl(e.to_string()))?;
    Ok(EnrollArgs {
        code,
        engine,
        device,
    })
}

/// The exact `agent.toml` field set the loader consumes.
#[derive(serde::Serialize)]
struct RenderConfig<'a> {
    engine_url: &'a str,
    agent_token: &'a str,
    device: &'a str,
}

/// Render `agent.toml` through the TOML serializer (proper escaping for any
/// token content — never string interpolation into a config file).
pub fn render_agent_toml(
    engine_url: &str,
    agent_token: &str,
    device: &str,
) -> Result<String, EnrollError> {
    toml::to_string(&RenderConfig {
        engine_url,
        agent_token,
        device,
    })
    .map_err(|e| EnrollError::Render(e.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::AgentConfig;

    fn v(args: &[&str]) -> Vec<String> {
        args.iter().map(|s| s.to_string()).collect()
    }

    const ENGINE: &str = "http://haus.haus.tailnet.ts.net:4077";

    #[test]
    fn parses_full_flag_set() {
        let args = v(&[
            "--code",
            "482913",
            "--engine",
            ENGINE,
            "--device",
            "gaming_pc",
        ]);
        assert_eq!(
            parse_enroll_args(&args).unwrap(),
            EnrollArgs {
                code: "482913".into(),
                engine: ENGINE.into(),
                device: "gaming_pc".into(),
            }
        );
    }

    #[test]
    fn flag_order_does_not_matter() {
        let args = v(&[
            "--device",
            "gaming_pc",
            "--code",
            "482913",
            "--engine",
            ENGINE,
        ]);
        assert!(parse_enroll_args(&args).is_ok());
    }

    #[test]
    fn each_missing_flag_is_named() {
        for (args, missing) in [
            (v(&["--engine", ENGINE, "--device", "pc"]), "--code"),
            (v(&["--code", "1", "--device", "pc"]), "--engine"),
            (v(&["--code", "1", "--engine", ENGINE]), "--device"),
        ] {
            assert_eq!(
                parse_enroll_args(&args).unwrap_err(),
                EnrollError::MissingFlag(missing)
            );
        }
    }

    #[test]
    fn flag_without_value_is_missing_value() {
        // Trailing flag, and a flag directly followed by another flag.
        for args in [
            v(&["--code"]),
            v(&["--code", "--engine", ENGINE, "--device", "pc"]),
            v(&["--code", "  ", "--engine", ENGINE, "--device", "pc"]),
        ] {
            assert!(
                matches!(
                    parse_enroll_args(&args).unwrap_err(),
                    EnrollError::MissingValue(_)
                ),
                "{args:?}"
            );
        }
    }

    #[test]
    fn unknown_argument_rejected() {
        let args = v(&["--code", "1", "--engine", ENGINE, "--devise", "pc"]);
        assert_eq!(
            parse_enroll_args(&args).unwrap_err(),
            EnrollError::UnknownArg("--devise".into())
        );
    }

    #[test]
    fn duplicate_flag_last_wins() {
        let args = v(&[
            "--code", "1", "--code", "2", "--engine", ENGINE, "--device", "pc",
        ]);
        assert_eq!(parse_enroll_args(&args).unwrap().code, "2");
    }

    #[test]
    fn insecure_engine_url_rejected_before_spending_the_code() {
        let args = v(&[
            "--code",
            "1",
            "--engine",
            "http://engine.example.com:4077",
            "--device",
            "pc",
        ]);
        assert!(matches!(
            parse_enroll_args(&args).unwrap_err(),
            EnrollError::BadEngineUrl(_)
        ));
    }

    #[test]
    fn rendered_toml_round_trips_through_the_loader() {
        // Nasty token: quotes and backslashes must survive serialization.
        let token = r#"tok-"quoted"\backslash"#;
        let body = render_agent_toml(ENGINE, token, "gaming_pc").unwrap();
        let cfg = AgentConfig::from_toml_str(&body).unwrap();
        assert_eq!(cfg.engine_url, ENGINE);
        assert_eq!(cfg.agent_token, token);
        assert_eq!(cfg.device, "gaming_pc");
    }

    #[test]
    fn rendered_toml_contains_all_three_keys() {
        let body = render_agent_toml("https://x.example", "tok", "pc").unwrap();
        for key in ["engine_url", "agent_token", "device"] {
            assert!(body.contains(key), "missing `{key}` in:\n{body}");
        }
    }
}
