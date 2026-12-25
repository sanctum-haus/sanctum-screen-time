//! Integration tests for the engine HTTP client (plan Task 3), wiremock-backed.
//!
//! Covers: bearer auth + exact Task 8 contract parsing, beat body shape,
//! jittered retry on 5xx/transport errors, fail-fast on other 4xx, the
//! 401 → single-config-re-read ladder, timeouts, and decode errors.
//! Nothing here may panic inside the client; tests panic, the client never.

use std::path::PathBuf;
use std::time::Duration;

use sanctum_agent::client::{ClientError, EngineClient, RetryPolicy};
use sanctum_agent::config::AgentConfig;
use sanctum_agent::policy::Mode;
use wiremock::matchers::{body_json, header, method, path};
use wiremock::{Mock, MockServer, ResponseTemplate};

/// Verbatim shape from engine plan Task 8.
const POLICY_JSON: &str = r#"{
    "device": "gaming_pc",
    "mode": "lock",
    "curfew_at": "21:00",
    "wake_at": "07:00",
    "warn_minutes": 15,
    "budget_remaining_minutes": null,
    "gated_processes": ["steam.exe"],
    "server_time": "2026-07-17T22:15:30"
}"#;

fn policy_200() -> ResponseTemplate {
    ResponseTemplate::new(200).set_body_raw(POLICY_JSON, "application/json")
}

fn agent_cfg(engine_url: &str, token: &str) -> AgentConfig {
    AgentConfig {
        engine_url: engine_url.to_string(),
        agent_token: token.to_string(),
        device: "gaming_pc".to_string(),
    }
}

/// Fast retry policy so tests don't sleep for real production backoffs.
fn fast_retry(max_attempts: u32) -> RetryPolicy {
    RetryPolicy {
        max_attempts,
        base_delay: Duration::from_millis(2),
        max_delay: Duration::from_millis(10),
    }
}

fn client_with(engine_url: &str, token: &str, config_path: Option<PathBuf>) -> EngineClient {
    EngineClient::with_options(
        &agent_cfg(engine_url, token),
        config_path,
        Duration::from_secs(2),
        fast_retry(3),
    )
    .unwrap()
}

/// Write a throwaway agent.toml for token re-read tests.
fn write_config_file(name: &str, engine_url: &str, token: &str) -> PathBuf {
    let path = std::env::temp_dir().join(format!(
        "sanctum-agent-client-test-{name}-{}.toml",
        std::process::id()
    ));
    std::fs::write(
        &path,
        format!(
            "engine_url = \"{engine_url}\"\nagent_token = \"{token}\"\ndevice = \"gaming_pc\"\n"
        ),
    )
    .unwrap();
    path
}

// ------------------------------------------------------------ happy paths

#[tokio::test]
async fn fetch_policy_sends_bearer_and_parses_exact_contract() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .and(header("authorization", "Bearer tok-1"))
        .respond_with(policy_200())
        .expect(1)
        .mount(&server)
        .await;

    let client = client_with(&server.uri(), "tok-1", None);
    let p = client.fetch_policy().await.unwrap();
    assert_eq!(p.mode, Mode::Lock);
    assert_eq!(p.curfew_at.as_deref(), Some("21:00"));
    assert_eq!(p.wake_at.as_deref(), Some("07:00"));
    assert_eq!(p.warn_minutes, 15);
    assert_eq!(p.budget_remaining_minutes, None);
    assert_eq!(p.gated_processes, vec!["steam.exe".to_string()]);
    assert_eq!(p.server_time, "2026-07-17T22:15:30");
    server.verify().await;
}

#[tokio::test]
async fn trailing_slash_engine_url_normalized() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/screen/agent/policy")) // NOT //screen/agent/policy
        .respond_with(policy_200())
        .expect(1)
        .mount(&server)
        .await;

    let client = client_with(&format!("{}/", server.uri()), "tok-1", None);
    client.fetch_policy().await.unwrap();
    server.verify().await;
}

#[tokio::test]
async fn beat_posts_active_minutes_and_foreground_app() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/screen/agent/beat"))
        .and(header("authorization", "Bearer tok-1"))
        .and(body_json(serde_json::json!({
            "active_minutes": 42,
            "foreground_app": "steam.exe"
        })))
        .respond_with(ResponseTemplate::new(200))
        .expect(1)
        .mount(&server)
        .await;

    let client = client_with(&server.uri(), "tok-1", None);
    client.beat(Some(42), Some("steam.exe")).await.unwrap();
    server.verify().await;
}

#[tokio::test]
async fn beat_omits_absent_optional_fields() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/screen/agent/beat"))
        .and(body_json(serde_json::json!({})))
        .respond_with(ResponseTemplate::new(200))
        .expect(1)
        .mount(&server)
        .await;

    let client = client_with(&server.uri(), "tok-1", None);
    client.beat(None, None).await.unwrap();
    server.verify().await;
}

// ------------------------------------------------------------------ retry

#[tokio::test]
async fn retries_5xx_with_backoff_then_succeeds() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .respond_with(ResponseTemplate::new(500))
        .up_to_n_times(2)
        .expect(2)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .respond_with(policy_200())
        .expect(1)
        .mount(&server)
        .await;

    let client = client_with(&server.uri(), "tok-1", None);
    let p = client.fetch_policy().await.unwrap();
    assert_eq!(p.mode, Mode::Lock);
    server.verify().await;
}

#[tokio::test]
async fn gives_up_after_max_attempts_on_persistent_5xx() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .respond_with(ResponseTemplate::new(503))
        .expect(3) // exactly max_attempts requests, then give up
        .mount(&server)
        .await;

    let client = client_with(&server.uri(), "tok-1", None);
    let err = client.fetch_policy().await.unwrap_err();
    assert!(matches!(err, ClientError::Status(503)), "got {err:?}");
    server.verify().await;
}

#[tokio::test]
async fn client_4xx_fails_fast_without_retry() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .respond_with(ResponseTemplate::new(400))
        .expect(1) // a 4xx is deterministic — retrying it is pointless
        .mount(&server)
        .await;

    let client = client_with(&server.uri(), "tok-1", None);
    let err = client.fetch_policy().await.unwrap_err();
    assert!(matches!(err, ClientError::Status(400)), "got {err:?}");
    server.verify().await;
}

// -------------------------------------------------- 401 token re-read path

#[tokio::test]
async fn unauthorized_rereads_config_and_uses_rotated_token() {
    let server = MockServer::start().await;
    // The config file on disk already carries the rotated token.
    let cfg_path = write_config_file("rotated", &server.uri(), "tok-new");

    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .and(header("authorization", "Bearer tok-old"))
        .respond_with(ResponseTemplate::new(401))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .and(header("authorization", "Bearer tok-new"))
        .respond_with(policy_200())
        .expect(2) // the re-read retry + the follow-up call
        .mount(&server)
        .await;

    let client = client_with(&server.uri(), "tok-old", Some(cfg_path.clone()));
    let p = client.fetch_policy().await.unwrap();
    assert_eq!(p.mode, Mode::Lock);
    // The rotated token is remembered: the next call skips the 401 dance.
    client.fetch_policy().await.unwrap();
    server.verify().await;
    std::fs::remove_file(cfg_path).ok();
}

#[tokio::test]
async fn unauthorized_with_unchanged_token_fails_fast_single_request() {
    let server = MockServer::start().await;
    // Config re-read yields the SAME token — replaying it would 401 again,
    // so the client must not send a second request.
    let cfg_path = write_config_file("unchanged", &server.uri(), "tok-old");

    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .respond_with(ResponseTemplate::new(401))
        .expect(1)
        .mount(&server)
        .await;

    let client = client_with(&server.uri(), "tok-old", Some(cfg_path.clone()));
    let err = client.fetch_policy().await.unwrap_err();
    assert!(matches!(err, ClientError::Auth(_)), "got {err:?}");
    server.verify().await;
    std::fs::remove_file(cfg_path).ok();
}

#[tokio::test]
async fn unauthorized_persisting_after_rotation_is_auth_error() {
    let server = MockServer::start().await;
    let cfg_path = write_config_file("still-bad", &server.uri(), "tok-new");

    // 401 no matter which token: old attempt + one re-read retry = 2 requests,
    // never more (the re-read happens at most once per call).
    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .respond_with(ResponseTemplate::new(401))
        .expect(2)
        .mount(&server)
        .await;

    let client = client_with(&server.uri(), "tok-old", Some(cfg_path.clone()));
    let err = client.fetch_policy().await.unwrap_err();
    assert!(matches!(err, ClientError::Auth(_)), "got {err:?}");
    server.verify().await;
    std::fs::remove_file(cfg_path).ok();
}

#[tokio::test]
async fn unauthorized_with_no_config_path_is_auth_error_after_single_401() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .respond_with(ResponseTemplate::new(401))
        .expect(1)
        .mount(&server)
        .await;

    let client = client_with(&server.uri(), "tok-old", None);
    let err = client.fetch_policy().await.unwrap_err();
    assert!(matches!(err, ClientError::Auth(_)), "got {err:?}");
    server.verify().await;
}

#[tokio::test]
async fn unauthorized_with_unreadable_config_is_auth_error() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .respond_with(ResponseTemplate::new(401))
        .expect(1)
        .mount(&server)
        .await;

    let client = client_with(
        &server.uri(),
        "tok-old",
        Some(PathBuf::from("/nonexistent/sanctum/agent.toml")),
    );
    let err = client.fetch_policy().await.unwrap_err();
    assert!(matches!(err, ClientError::Auth(_)), "got {err:?}");
    server.verify().await;
}

#[tokio::test]
async fn beat_shares_the_401_reread_ladder() {
    let server = MockServer::start().await;
    let cfg_path = write_config_file("beat-rotated", &server.uri(), "tok-new");

    Mock::given(method("POST"))
        .and(path("/screen/agent/beat"))
        .and(header("authorization", "Bearer tok-old"))
        .respond_with(ResponseTemplate::new(401))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/screen/agent/beat"))
        .and(header("authorization", "Bearer tok-new"))
        .and(body_json(serde_json::json!({"active_minutes": 5})))
        .respond_with(ResponseTemplate::new(200))
        .expect(1)
        .mount(&server)
        .await;

    let client = client_with(&server.uri(), "tok-old", Some(cfg_path.clone()));
    client.beat(Some(5), None).await.unwrap();
    server.verify().await;
    std::fs::remove_file(cfg_path).ok();
}

// ------------------------------------------------- transport-level failure

#[tokio::test]
async fn timeout_surfaces_as_error_not_panic() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .respond_with(policy_200().set_delay(Duration::from_millis(400)))
        .mount(&server)
        .await;

    let client = EngineClient::with_options(
        &agent_cfg(&server.uri(), "tok-1"),
        None,
        Duration::from_millis(50), // client timeout << response delay
        fast_retry(2),
    )
    .unwrap();
    let err = client.fetch_policy().await.unwrap_err();
    assert!(matches!(err, ClientError::Http(_)), "got {err:?}");
}

#[tokio::test]
async fn connection_refused_surfaces_as_error_not_panic() {
    // Port 9 (discard) on loopback: nothing listens there.
    let client = client_with("http://127.0.0.1:9", "tok-1", None);
    let err = client.fetch_policy().await.unwrap_err();
    assert!(matches!(err, ClientError::Http(_)), "got {err:?}");
}

// ------------------------------------------------------------ decode errors

#[tokio::test]
async fn malformed_policy_body_is_decode_error() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .respond_with(ResponseTemplate::new(200).set_body_raw("not json", "application/json"))
        .mount(&server)
        .await;

    let client = client_with(&server.uri(), "tok-1", None);
    let err = client.fetch_policy().await.unwrap_err();
    assert!(matches!(err, ClientError::Decode(_)), "got {err:?}");
}

#[tokio::test]
async fn unknown_mode_body_is_decode_error() {
    // A policy we cannot understand is a failed fetch (policy.rs doctrine) —
    // the caller keeps its last good policy and degrades via the stale ladder.
    let server = MockServer::start().await;
    let body = r#"{"mode":"gate","server_time":"2026-07-17T12:00:00"}"#;
    Mock::given(method("GET"))
        .and(path("/screen/agent/policy"))
        .respond_with(ResponseTemplate::new(200).set_body_raw(body, "application/json"))
        .mount(&server)
        .await;

    let client = client_with(&server.uri(), "tok-1", None);
    let err = client.fetch_policy().await.unwrap_err();
    assert!(matches!(err, ClientError::Decode(_)), "got {err:?}");
}

// ------------------------------------------------- enrollment registration

/// Short timeout for register tests — nothing here sleeps for real.
const REG_TIMEOUT: Duration = Duration::from_secs(2);

#[tokio::test]
async fn register_posts_exact_contract_and_returns_token() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/screen/agent/register"))
        .and(body_json(serde_json::json!({
            "pairing_code": "482913",
            "device": "gaming_pc",
            "platform": "windows"
        })))
        .respond_with(
            ResponseTemplate::new(200)
                .set_body_raw(r#"{"agent_token": "tok-issued-once"}"#, "application/json"),
        )
        .expect(1)
        .mount(&server)
        .await;

    let token = sanctum_agent::client::register(
        &server.uri(),
        "482913",
        "gaming_pc",
        "windows",
        REG_TIMEOUT,
    )
    .await
    .unwrap();
    assert_eq!(token, "tok-issued-once");
    server.verify().await;
}

#[tokio::test]
async fn register_trailing_slash_engine_url_normalized() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/screen/agent/register")) // NOT //screen/agent/register
        .respond_with(
            ResponseTemplate::new(200)
                .set_body_raw(r#"{"agent_token": "tok"}"#, "application/json"),
        )
        .expect(1)
        .mount(&server)
        .await;

    sanctum_agent::client::register(
        &format!("{}/", server.uri()),
        "1",
        "pc",
        "windows",
        REG_TIMEOUT,
    )
    .await
    .unwrap();
    server.verify().await;
}

#[tokio::test]
async fn register_expired_or_used_code_maps_to_status() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/screen/agent/register"))
        .respond_with(ResponseTemplate::new(403))
        .expect(1)
        .mount(&server)
        .await;

    let err = sanctum_agent::client::register(&server.uri(), "0000", "pc", "windows", REG_TIMEOUT)
        .await
        .unwrap_err();
    assert!(matches!(err, ClientError::Status(403)), "got {err:?}");
    server.verify().await;
}

#[tokio::test]
async fn register_never_retries_a_single_use_code() {
    // Pairing codes are single-use: a blind retry after a 5xx could burn the
    // code server-side while losing the token. Exactly ONE request, ever.
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/screen/agent/register"))
        .respond_with(ResponseTemplate::new(500))
        .expect(1)
        .mount(&server)
        .await;

    let err = sanctum_agent::client::register(&server.uri(), "1", "pc", "windows", REG_TIMEOUT)
        .await
        .unwrap_err();
    assert!(matches!(err, ClientError::Status(500)), "got {err:?}");
    server.verify().await;
}

#[tokio::test]
async fn register_malformed_or_empty_token_body_is_decode_error() {
    for body in ["not json", r#"{"agent_token": "  "}"#, r#"{"other": 1}"#] {
        let server = MockServer::start().await;
        Mock::given(method("POST"))
            .and(path("/screen/agent/register"))
            .respond_with(ResponseTemplate::new(200).set_body_raw(body, "application/json"))
            .mount(&server)
            .await;

        let err = sanctum_agent::client::register(&server.uri(), "1", "pc", "windows", REG_TIMEOUT)
            .await
            .unwrap_err();
        assert!(
            matches!(err, ClientError::Decode(_)),
            "body {body}: {err:?}"
        );
    }
}

#[tokio::test]
async fn register_rejects_insecure_engine_url() {
    // Same token-destination invariant as the runtime client: the response
    // carries the agent token, so it may only travel https/loopback/tailnet.
    let err = sanctum_agent::client::register(
        "http://engine.example.com:4077",
        "1",
        "pc",
        "windows",
        REG_TIMEOUT,
    )
    .await
    .unwrap_err();
    assert!(matches!(err, ClientError::Build(_)), "got {err:?}");
}

// -------------------------------------------------------- token invariant

#[tokio::test]
async fn build_rejects_insecure_engine_url() {
    // Defense in depth: config load already rejects this, but the client
    // re-checks so a hand-built AgentConfig cannot leak the token either.
    let err = EngineClient::with_options(
        &agent_cfg("http://evil.example.com", "tok-1"),
        None,
        Duration::from_secs(2),
        fast_retry(1),
    )
    .unwrap_err();
    assert!(matches!(err, ClientError::Build(_)), "got {err:?}");
}
