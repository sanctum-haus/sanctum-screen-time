//! HTTP client for the engine agent API (plan Task 3).
//!
//! Endpoints (engine plan Task 8 — the wire contract):
//! - `GET /screen/agent/policy` (bearer agent token) → [`Policy`]
//! - `POST /screen/agent/beat` `{active_minutes?, foreground_app?}` → 200
//!
//! Behaviors:
//! - Every request carries `Authorization: Bearer <agent_token>` and times
//!   out after [`REQUEST_TIMEOUT`] (10s).
//! - Transport errors and 5xx responses are retried with jittered
//!   exponential backoff, up to [`RetryPolicy::max_attempts`] total tries.
//! - `401` triggers at most ONE re-read of the config file per call, to pick
//!   up a token rotated by re-enrollment. If the re-read yields a NEW token
//!   the request is retried immediately; otherwise the call fails with
//!   [`ClientError::Auth`] and the 60s poll loop provides the backoff.
//! - Other 4xx fail fast: they are deterministic, retrying is pointless.
//! - Never panics. The token never appears in errors or logs, and is only
//!   ever sent to the configured `engine_url` (re-validated at construction
//!   — defense in depth on top of the config-load check).

use std::path::PathBuf;
use std::sync::Mutex;
use std::time::Duration;

use crate::config::{self, AgentConfig};
use crate::policy::Policy;

/// Per-request timeout (plan Task 3: "timeouts 10s").
pub const REQUEST_TIMEOUT: Duration = Duration::from_secs(10);

/// Jittered exponential backoff parameters for transient failures.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RetryPolicy {
    /// Total tries per call (first attempt included). Clamped to >= 1.
    pub max_attempts: u32,
    /// Delay before the first retry; doubles each retry after that.
    pub base_delay: Duration,
    /// Cap on the exponential part (jitter may add up to +50% on top).
    pub max_delay: Duration,
}

impl Default for RetryPolicy {
    fn default() -> Self {
        RetryPolicy {
            max_attempts: 3,
            base_delay: Duration::from_secs(1),
            max_delay: Duration::from_secs(30),
        }
    }
}

#[derive(Debug)]
pub enum ClientError {
    /// Client could not be constructed (insecure engine_url, TLS init, ...).
    Build(String),
    /// Transport-level failure (connect refused, timeout, ...) after retries.
    Http(String),
    /// Final non-2xx, non-401 status after any retries.
    Status(u16),
    /// 401 handling exhausted: token rejected and re-read did not fix it.
    Auth(String),
    /// 2xx response whose body did not match the policy contract.
    Decode(String),
}

impl std::fmt::Display for ClientError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ClientError::Build(e) => write!(f, "client build failed: {e}"),
            ClientError::Http(e) => write!(f, "engine request failed: {e}"),
            ClientError::Status(code) => write!(f, "engine returned HTTP {code}"),
            ClientError::Auth(e) => write!(f, "engine auth failed: {e}"),
            ClientError::Decode(e) => write!(f, "engine response decode failed: {e}"),
        }
    }
}

impl std::error::Error for ClientError {}

/// `POST /screen/agent/beat` body — both fields optional per the engine
/// contract (`active_minutes?: int, foreground_app?: str`); absent fields
/// are omitted from the JSON entirely.
#[derive(serde::Serialize)]
struct BeatBody<'a> {
    #[serde(skip_serializing_if = "Option::is_none")]
    active_minutes: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    foreground_app: Option<&'a str>,
}

pub struct EngineClient {
    http: reqwest::Client,
    /// `engine_url` with any trailing `/` removed.
    base: String,
    /// Current bearer token; replaced in place after a successful 401 re-read.
    token: Mutex<String>,
    /// Where to re-read the token from on 401 (`None` ⇒ no re-read possible).
    config_path: Option<PathBuf>,
    retry: RetryPolicy,
}

// Manual impl: the token must never appear in Debug output.
impl std::fmt::Debug for EngineClient {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("EngineClient")
            .field("base", &self.base)
            .field("token", &"<redacted>")
            .field("config_path", &self.config_path)
            .field("retry", &self.retry)
            .finish_non_exhaustive()
    }
}

impl EngineClient {
    /// Production constructor: 10s timeout, default retry policy.
    pub fn new(cfg: &AgentConfig, config_path: Option<PathBuf>) -> Result<Self, ClientError> {
        Self::with_options(cfg, config_path, REQUEST_TIMEOUT, RetryPolicy::default())
    }

    /// Fully parameterized constructor (tests shrink timeout and delays).
    pub fn with_options(
        cfg: &AgentConfig,
        config_path: Option<PathBuf>,
        timeout: Duration,
        retry: RetryPolicy,
    ) -> Result<Self, ClientError> {
        // Token-destination invariant, re-checked here so even a hand-built
        // AgentConfig cannot send the token somewhere insecure.
        config::validate_engine_url(&cfg.engine_url)
            .map_err(|e| ClientError::Build(e.to_string()))?;
        let http = reqwest::Client::builder()
            .timeout(timeout)
            // Token-hygiene hardening (v0.1.1): the engine never redirects,
            // so refuse ALL redirects rather than relying on reqwest's
            // default auth-stripping; and never route the token through a
            // system/env proxy an admin (or kid with HTTP_PROXY) could set.
            .redirect(reqwest::redirect::Policy::none())
            .no_proxy()
            .build()
            .map_err(|e| ClientError::Build(e.to_string()))?;
        Ok(EngineClient {
            http,
            base: cfg.engine_url.trim_end_matches('/').to_string(),
            token: Mutex::new(cfg.agent_token.clone()),
            config_path,
            retry: RetryPolicy {
                max_attempts: retry.max_attempts.max(1),
                ..retry
            },
        })
    }

    /// `GET /screen/agent/policy` → the engine's current [`Policy`].
    ///
    /// The caller records its own monotonic `fetched_at` on success; a
    /// [`ClientError`] means "keep the last good policy and let the stale
    /// ladder degrade" (fail-safe doctrine).
    pub async fn fetch_policy(&self) -> Result<Policy, ClientError> {
        let url = format!("{}/screen/agent/policy", self.base);
        let resp = self
            .execute(|http, token| http.get(&url).bearer_auth(token))
            .await?;
        resp.json::<Policy>()
            .await
            .map_err(|e| ClientError::Decode(e.to_string()))
    }

    /// `POST /screen/agent/beat` — activity heartbeat.
    pub async fn beat(
        &self,
        active_minutes: Option<u32>,
        foreground_app: Option<&str>,
    ) -> Result<(), ClientError> {
        let url = format!("{}/screen/agent/beat", self.base);
        let body = BeatBody {
            active_minutes,
            foreground_app,
        };
        self.execute(|http, token| http.post(&url).bearer_auth(token).json(&body))
            .await
            .map(|_| ())
    }

    /// Request loop: retries transient failures with jittered backoff and
    /// walks the 401 → single-config-re-read ladder. Never panics.
    async fn execute<F>(&self, build: F) -> Result<reqwest::Response, ClientError>
    where
        F: Fn(&reqwest::Client, &str) -> reqwest::RequestBuilder,
    {
        let mut token = self.current_token();
        let mut attempt: u32 = 0;
        let mut reread_done = false;
        loop {
            match build(&self.http, &token).send().await {
                Ok(resp) => {
                    let status = resp.status();
                    if status.is_success() {
                        return Ok(resp);
                    }
                    if status == reqwest::StatusCode::UNAUTHORIZED {
                        if reread_done {
                            return Err(ClientError::Auth(
                                "engine rejected the agent token (401) even after a config re-read; re-enroll the device".into(),
                            ));
                        }
                        reread_done = true;
                        match self.reload_token() {
                            Ok(new_token) if new_token != token => {
                                // Rotated token found: store it and retry
                                // immediately (not a transient failure — no
                                // backoff, not counted against max_attempts).
                                self.store_token(new_token.clone());
                                token = new_token;
                                continue;
                            }
                            Ok(_) => {
                                return Err(ClientError::Auth(
                                    "engine rejected the agent token (401); config re-read returned the same token — re-enroll the device".into(),
                                ));
                            }
                            Err(e) => {
                                return Err(ClientError::Auth(format!(
                                    "engine rejected the agent token (401); config re-read failed: {e}"
                                )));
                            }
                        }
                    }
                    if status.is_server_error() && attempt + 1 < self.retry.max_attempts {
                        tokio::time::sleep(backoff_delay(&self.retry, attempt, jitter_seed()))
                            .await;
                        attempt += 1;
                        continue;
                    }
                    return Err(ClientError::Status(status.as_u16()));
                }
                Err(e) => {
                    if attempt + 1 < self.retry.max_attempts {
                        tokio::time::sleep(backoff_delay(&self.retry, attempt, jitter_seed()))
                            .await;
                        attempt += 1;
                        continue;
                    }
                    // reqwest errors carry the URL at most — never the
                    // Authorization header, so this is safe to surface.
                    return Err(ClientError::Http(e.to_string()));
                }
            }
        }
    }

    fn current_token(&self) -> String {
        match self.token.lock() {
            Ok(g) => g.clone(),
            Err(poisoned) => poisoned.into_inner().clone(),
        }
    }

    fn store_token(&self, new_token: String) {
        match self.token.lock() {
            Ok(mut g) => *g = new_token,
            Err(poisoned) => *poisoned.into_inner() = new_token,
        }
    }

    /// Re-read the agent token from the config file (401 recovery).
    fn reload_token(&self) -> Result<String, String> {
        let path = self
            .config_path
            .as_ref()
            .ok_or_else(|| "no config path available for token re-read".to_string())?;
        let cfg = AgentConfig::load_from_path(path).map_err(|e| e.to_string())?;
        Ok(cfg.agent_token)
    }
}

/// `POST /screen/agent/register` body — engine plan Task 8 contract:
/// `{pairing_code, device, platform}` → `{agent_token}` (returned ONCE).
#[derive(serde::Serialize)]
struct RegisterBody<'a> {
    pairing_code: &'a str,
    device: &'a str,
    platform: &'a str,
}

#[derive(serde::Deserialize)]
struct RegisterResponse {
    #[serde(default)]
    agent_token: String,
}

/// One-time enrollment exchange: trade a pairing code for the agent token.
///
/// Deliberately a free function with NO retry ladder: pairing codes are
/// single-use, so blindly retrying an ambiguous failure could burn the code
/// server-side while losing the token. A human is at the keyboard during
/// enrollment — on failure they mint a fresh code and re-run.
///
/// The engine URL passes the same token-destination invariant as the
/// runtime client (the RESPONSE carries the agent token): https anywhere,
/// http only to loopback or a tailnet MagicDNS name.
pub async fn register(
    engine_url: &str,
    pairing_code: &str,
    device: &str,
    platform: &str,
    timeout: Duration,
) -> Result<String, ClientError> {
    config::validate_engine_url(engine_url).map_err(|e| ClientError::Build(e.to_string()))?;
    let http = reqwest::Client::builder()
        .timeout(timeout)
        .redirect(reqwest::redirect::Policy::none())
        .no_proxy()
        .build()
        .map_err(|e| ClientError::Build(e.to_string()))?;
    let url = format!("{}/screen/agent/register", engine_url.trim_end_matches('/'));
    let resp = http
        .post(&url)
        .json(&RegisterBody {
            pairing_code,
            device,
            platform,
        })
        .send()
        .await
        .map_err(|e| ClientError::Http(e.to_string()))?;
    let status = resp.status();
    if !status.is_success() {
        return Err(ClientError::Status(status.as_u16()));
    }
    let body: RegisterResponse = resp
        .json()
        .await
        .map_err(|e| ClientError::Decode(e.to_string()))?;
    if body.agent_token.trim().is_empty() {
        return Err(ClientError::Decode(
            "register response carried no agent_token".into(),
        ));
    }
    Ok(body.agent_token)
}

/// Jittered exponential backoff. Pure and deterministic for a given seed:
/// `min(base_delay * 2^attempt, max_delay)` plus up to +50% jitter derived
/// from `seed` via splitmix64. Upper bound is therefore `1.5 * max_delay`.
/// Never panics (attempt saturates, arithmetic is checked/saturating).
pub fn backoff_delay(policy: &RetryPolicy, attempt: u32, seed: u64) -> Duration {
    let exp = policy
        .base_delay
        .saturating_mul(1u32 << attempt.min(20))
        .min(policy.max_delay);
    let half_nanos = exp.as_nanos() / 2;
    let frac = u128::from(splitmix64(seed.wrapping_add(u64::from(attempt))) % 1024);
    let jitter_nanos = ((half_nanos * frac) / 1024).min(u128::from(u64::MAX)) as u64;
    exp.saturating_add(Duration::from_nanos(jitter_nanos))
}

/// Entropy for production jitter — wall-clock nanos are plenty here; the
/// jitter only de-synchronizes retries, it is not security material.
fn jitter_seed() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| u64::from(d.subsec_nanos()) ^ d.as_secs().rotate_left(32))
        .unwrap_or(0x9E37_79B9_7F4A_7C15)
}

fn splitmix64(x: u64) -> u64 {
    let mut z = x.wrapping_add(0x9E37_79B9_7F4A_7C15);
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    z ^ (z >> 31)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ms(v: u64) -> Duration {
        Duration::from_millis(v)
    }

    fn policy() -> RetryPolicy {
        RetryPolicy {
            max_attempts: 5,
            base_delay: ms(100),
            max_delay: ms(2000),
        }
    }

    #[test]
    fn plan_constants_locked() {
        assert_eq!(REQUEST_TIMEOUT, Duration::from_secs(10));
        let d = RetryPolicy::default();
        assert_eq!(d.max_attempts, 3);
        assert_eq!(d.base_delay, Duration::from_secs(1));
        assert_eq!(d.max_delay, Duration::from_secs(30));
    }

    #[test]
    fn backoff_grows_exponentially_and_caps_with_bounded_jitter() {
        let p = policy();
        for (attempt, exp_ms) in [
            (0u32, 100u64),
            (1, 200),
            (2, 400),
            (3, 800),
            (4, 1600),
            (5, 2000), // capped
            (10, 2000),
        ] {
            for seed in 0..32u64 {
                let d = backoff_delay(&p, attempt, seed);
                assert!(d >= ms(exp_ms), "attempt {attempt} seed {seed}: {d:?}");
                assert!(
                    d <= ms(exp_ms) + ms(exp_ms) / 2,
                    "attempt {attempt} seed {seed}: {d:?}"
                );
            }
        }
    }

    #[test]
    fn backoff_is_deterministic_per_seed_and_varies_across_seeds() {
        let p = policy();
        assert_eq!(backoff_delay(&p, 2, 42), backoff_delay(&p, 2, 42));
        let distinct: std::collections::HashSet<Duration> =
            (0..16u64).map(|s| backoff_delay(&p, 2, s)).collect();
        assert!(distinct.len() > 1, "jitter never varied: {distinct:?}");
    }

    #[test]
    fn backoff_extreme_inputs_never_panic() {
        let p = policy();
        let d = backoff_delay(&p, u32::MAX, u64::MAX);
        assert!(d >= p.max_delay);
        let zero = RetryPolicy {
            max_attempts: 1,
            base_delay: Duration::ZERO,
            max_delay: Duration::ZERO,
        };
        assert_eq!(backoff_delay(&zero, 3, 7), Duration::ZERO);
    }

    #[test]
    fn errors_display_without_token_material() {
        // The Display impls interpolate only our own static text, status
        // codes, and transport/config error strings — never the token field
        // (ClientError has no token field to leak).
        let samples = [
            ClientError::Build("bad url".into()),
            ClientError::Http("connect refused".into()),
            ClientError::Status(503),
            ClientError::Auth("401 after re-read".into()),
            ClientError::Decode("eof".into()),
        ];
        for e in samples {
            let s = e.to_string();
            assert!(!s.is_empty());
        }
    }
}
