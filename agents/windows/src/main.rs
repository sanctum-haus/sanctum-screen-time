//! Sanctum Screen Time v4 — Windows agent binary (plan Task 4).
//!
//! The 60s poll/beat loop: fetch policy → decide (pure state machine) →
//! enforce through the [`Enforcer`] trait → beat with accumulated active
//! minutes. All decision logic lives in the library crate (fully
//! unit-tested on any host); this file only wires the platform pieces
//! together, so nothing here needs Windows to validate.
//!
//! Fail-safe shape (plan Global Constraints):
//! - fetch failure ⇒ keep the last known policy; `policy::decide` degrades
//!   to `Release` once it is 24h stale — a dead engine never bricks the PC.
//! - beat failure ⇒ active minutes stay pending and ride the next success.
//! - no policy ever fetched ⇒ `Release` (nothing to enforce yet).

use std::time::{Duration, Instant};

use sanctum_agent::activity::{is_active, ActivityTracker};
use sanctum_agent::client::{self, EngineClient};
use sanctum_agent::config::{self, AgentConfig};
use sanctum_agent::enforce::{Dispatcher, Enforcer};
use sanctum_agent::enroll;
use sanctum_agent::policy::{decide, Action, Policy, SuspendCreditor};

/// One enforcement cycle per minute (plan: "60s poll/beat loop").
const POLL_INTERVAL: Duration = Duration::from_secs(60);

#[tokio::main(flavor = "current_thread")]
async fn main() {
    let argv: Vec<String> = std::env::args().collect();
    if argv.get(1).map(String::as_str) == Some("enroll") {
        std::process::exit(run_enroll(&argv[2..]).await);
    }

    let (cfg, cfg_path) = match AgentConfig::load_with_path() {
        Ok(loaded) => loaded,
        Err(e) => {
            eprintln!("sanctum-agent: {e}");
            std::process::exit(2);
        }
    };
    let client = match EngineClient::new(&cfg, Some(cfg_path)) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("sanctum-agent: {e}");
            std::process::exit(2);
        }
    };
    // Never print the token.
    println!(
        "sanctum-agent: 60s poll/beat loop starting (device={}, engine={})",
        cfg.device, cfg.engine_url
    );
    run_loop(&client, platform_enforcer().as_ref()).await;
}

/// `sanctum-agent enroll --code XXXX --engine <url> --device <id>`:
/// trade a single-use pairing code for the agent token and write
/// `agent.toml` (INSTALL.md step 2). Exit codes: 0 success · 1 the engine
/// refused (mint a fresh code and re-run) · 2 local/usage error BEFORE the
/// code was spent (nothing consumed — fix and re-run with the same code) ·
/// 3 local failure AFTER the engine issued the token (the code is spent
/// and the token lost — mint a fresh code and re-run).
async fn run_enroll(args: &[String]) -> i32 {
    let parsed = match enroll::parse_enroll_args(args) {
        Ok(p) => p,
        Err(e) => {
            eprintln!("sanctum-agent: {e}\n{}", enroll::USAGE);
            return 2;
        }
    };
    // Resolve AND probe-write the destination BEFORE spending the pairing
    // code: existence of a location is not writability, so this creates the
    // config directory and proves a real write succeeds there — a
    // write-protected location must not burn a single-use code.
    let path = match config::default_config_path() {
        Ok(p) => p,
        Err(e) => {
            eprintln!("sanctum-agent: {e}");
            return 2;
        }
    };
    if let Err(e) = config::probe_writable(&path) {
        eprintln!("sanctum-agent: {e}");
        return 2;
    }
    println!(
        "sanctum-agent: enrolling device `{}` with {} ...",
        parsed.device, parsed.engine
    );
    let token = match client::register(
        &parsed.engine,
        &parsed.code,
        &parsed.device,
        std::env::consts::OS,
        client::REQUEST_TIMEOUT,
    )
    .await
    {
        Ok(t) => t,
        Err(e) => {
            eprintln!("sanctum-agent: enrollment failed: {e}");
            eprintln!("sanctum-agent: pairing codes are single-use and expire after 10 minutes — generate a fresh code and re-run");
            return 1;
        }
    };
    // From here on the single-use code has been SPENT: any failure below
    // exits 3 (not 2) and says so, because re-running needs a fresh code.
    const SPENT_HINT: &str =
        "the pairing code was spent — fix the problem above, mint a fresh code, and re-run";
    let body = match enroll::render_agent_toml(&parsed.engine, &token, &parsed.device) {
        Ok(b) => b,
        Err(e) => {
            eprintln!("sanctum-agent: {e}");
            eprintln!("sanctum-agent: {SPENT_HINT}");
            return 3;
        }
    };
    if let Err(e) = config::write_config_secure(&path, &body) {
        eprintln!("sanctum-agent: could not write {}: {e}", path.display());
        eprintln!("sanctum-agent: {SPENT_HINT}");
        return 3;
    }
    // Closed loop: prove the runtime loader accepts what we just wrote.
    match AgentConfig::load_from_path(&path) {
        Ok(cfg) if cfg.device == parsed.device => {
            println!(
                "sanctum-agent: enrolled — config written to {} and verified",
                path.display()
            );
            println!(
                "sanctum-agent: next, install the agent to run at logon (see INSTALL.md step 4)"
            );
            0
        }
        Ok(_) | Err(_) => {
            eprintln!(
                "sanctum-agent: wrote {} but re-loading it failed verification — do not proceed",
                path.display()
            );
            eprintln!("sanctum-agent: {SPENT_HINT}");
            3
        }
    }
}

/// The forever loop. Extracted from `main` so the wiring stays one screen.
async fn run_loop(client: &EngineClient, enforcer: &dyn Enforcer) {
    // Monotonic epoch: `policy::decide` deliberately never sees wall-clock
    // time, so rolling the Windows clock shifts nothing.
    let epoch = Instant::now();
    // v0.1.1: Instant may pause across S3 sleep; the creditor adds back
    // real-world time so the 24h fail-safe and curfew boundaries track
    // reality even before the first post-wake fetch (see policy.rs).
    let mut creditor = SuspendCreditor::new(Duration::from_secs(30));
    let mut dispatcher = Dispatcher::new();
    let mut tracker = ActivityTracker::new();
    let mut last_policy: Option<(Policy, Duration)> = None;

    let mut ticker = tokio::time::interval(POLL_INTERVAL);
    // After a sleep/hibernate, run ONE catch-up cycle, not a burst.
    ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);

    loop {
        ticker.tick().await;
        let wall_ms = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0);
        let credit = creditor.observe(wall_ms, epoch.elapsed());
        let now_eff = epoch.elapsed() + credit;

        match client.fetch_policy().await {
            Ok(p) => last_policy = Some((p, now_eff)),
            Err(e) => {
                eprintln!("sanctum-agent: policy fetch failed ({e}); enforcing last known policy")
            }
        }
        let action = match &last_policy {
            Some((policy, fetched_at)) => decide(policy, *fetched_at, epoch.elapsed() + credit),
            None => Action::Release,
        };
        dispatcher.dispatch(enforcer, &action);

        tracker.tick(is_active(idle_duration()));
        let pending = tracker.pending_minutes();
        // Beat every cycle (it is also the liveness heartbeat that updates
        // the engine's `last_seen`); omit active_minutes when there are none.
        let active_minutes = (pending > 0).then_some(pending);
        match client.beat(active_minutes, None).await {
            Ok(()) => tracker.flushed(),
            Err(e) => eprintln!(
                "sanctum-agent: beat failed ({e}); {pending} active min pending for next beat"
            ),
        }
    }
}

/// Real enforcement on Windows; log-only everywhere else (dev hosts).
#[cfg(windows)]
fn platform_enforcer() -> Box<dyn Enforcer> {
    Box::new(sanctum_agent::enforce_windows::WindowsEnforcer)
}
#[cfg(not(windows))]
fn platform_enforcer() -> Box<dyn Enforcer> {
    Box::new(sanctum_agent::enforce::NoopEnforcer)
}

/// Time since the last user input. Off-Windows there is no input source, so
/// the stub reports `None` ⇒ inactive ⇒ 0 active minutes (plan: "else stub 0").
#[cfg(windows)]
fn idle_duration() -> Option<Duration> {
    sanctum_agent::enforce_windows::idle_duration()
}
#[cfg(not(windows))]
fn idle_duration() -> Option<Duration> {
    None
}
