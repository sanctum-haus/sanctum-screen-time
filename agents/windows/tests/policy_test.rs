//! Integration tests for the pure policy state machine (plan Task 2).
//!
//! Every scenario is driven purely by `server_time` (captured at fetch) plus
//! monotonic elapsed time — the local wall clock is never an input to
//! `decide`, which is the whole anti-clock-tampering design.

use std::time::Duration;

use sanctum_agent::policy::{decide, Action, Mode, Policy, STALE_RELEASE_AFTER};

const T0: Duration = Duration::ZERO;

fn mins(m: u64) -> Duration {
    Duration::from_secs(m * 60)
}

fn hours_mins(h: u64, m: u64) -> Duration {
    Duration::from_secs(h * 3600 + m * 60)
}

/// 21:00 → 07:00 overnight curfew, 15-minute winddown, no budget, no gating.
fn overnight(mode: Mode, server_time: &str) -> Policy {
    Policy {
        mode,
        curfew_at: Some("21:00".to_string()),
        wake_at: Some("07:00".to_string()),
        warn_minutes: 15,
        budget_remaining_minutes: None,
        gated_processes: Vec::new(),
        server_time: server_time.to_string(),
    }
}

fn warn_text(action: &Action) -> &str {
    match action {
        Action::Warn(msg) => msg,
        other => panic!("expected Warn, got {other:?}"),
    }
}

// ---------------------------------------------------------------- contract

#[test]
fn engine_contract_json_deserializes_exact_field_names() {
    // Verbatim shape from engine plan Task 8 (`device` is extra → ignored).
    let json = r#"{
        "device": "vrvana_pc",
        "mode": "lock",
        "curfew_at": "21:00",
        "wake_at": "07:00",
        "warn_minutes": 15,
        "budget_remaining_minutes": null,
        "gated_processes": ["steam.exe"],
        "server_time": "2026-07-17T22:15:30"
    }"#;
    let p: Policy = serde_json::from_str(json).unwrap();
    assert_eq!(p.mode, Mode::Lock);
    assert_eq!(p.curfew_at.as_deref(), Some("21:00"));
    assert_eq!(p.wake_at.as_deref(), Some("07:00"));
    assert_eq!(p.warn_minutes, 15);
    assert_eq!(p.budget_remaining_minutes, None);
    assert_eq!(p.gated_processes, vec!["steam.exe".to_string()]);
    assert_eq!(p.server_time, "2026-07-17T22:15:30");
}

#[test]
fn mode_variants_parse_and_unknown_mode_is_a_failed_fetch() {
    for (raw, want) in [
        ("allow", Mode::Allow),
        ("warn", Mode::Warn),
        ("lock", Mode::Lock),
    ] {
        let json = format!(r#"{{"mode":"{raw}","server_time":"2026-07-17T12:00:00"}}"#);
        let p: Policy = serde_json::from_str(&json).unwrap();
        assert_eq!(p.mode, want);
    }
    // Unknown mode must fail deserialization: a policy we cannot understand
    // is a failed fetch and degrades through the stale ladder, not a guess.
    let bad = r#"{"mode":"gate","server_time":"2026-07-17T12:00:00"}"#;
    assert!(serde_json::from_str::<Policy>(bad).is_err());
}

// ------------------------------------------------------------ curfew lock

#[test]
fn lock_during_curfew_window() {
    let p = overnight(Mode::Lock, "2026-07-17T23:30:00");
    assert_eq!(decide(&p, T0, Duration::from_secs(5)), Action::Lock);
}

#[test]
fn lock_during_curfew_overnight_wrap_past_midnight() {
    // Fetched at 23:59; two hours later the projected server clock is 01:59,
    // which is still inside the wrapped 21:00→07:00 window.
    let p = overnight(Mode::Lock, "2026-07-17T23:59:00");
    assert_eq!(decide(&p, T0, hours_mins(2, 0)), Action::Lock);
}

#[test]
fn lock_when_projection_crosses_into_curfew() {
    // Engine said "warn" at 20:58 (winddown); 3 minutes later the projection
    // is 21:01 → the transition authority locks without waiting for a fetch.
    let p = overnight(Mode::Warn, "2026-07-17T20:58:00");
    assert_eq!(decide(&p, T0, mins(3)), Action::Lock);
    // Same policy, 6h into an engine outage: projected 02:58, still curfew.
    assert_eq!(decide(&p, T0, hours_mins(6, 0)), Action::Lock);
}

#[test]
fn lock_exactly_at_curfew_boundary_inclusive() {
    let p = overnight(Mode::Warn, "2026-07-17T20:59:00");
    assert_eq!(decide(&p, T0, mins(1)), Action::Lock); // 21:00:00 exactly
}

#[test]
fn same_day_curfew_window_non_wrap() {
    let mut p = overnight(Mode::Lock, "2026-07-17T02:00:00");
    p.curfew_at = Some("01:00".to_string());
    p.wake_at = Some("06:00".to_string());
    assert_eq!(decide(&p, T0, mins(1)), Action::Lock);

    let mut open = overnight(Mode::Allow, "2026-07-17T23:00:00");
    open.curfew_at = Some("01:00".to_string());
    open.wake_at = Some("06:00".to_string());
    assert_eq!(decide(&open, T0, mins(1)), Action::Release);

    let mut wind = overnight(Mode::Warn, "2026-07-17T00:50:00");
    wind.curfew_at = Some("01:00".to_string());
    wind.wake_at = Some("06:00".to_string());
    let action = decide(&wind, T0, T0);
    assert!(warn_text(&action).contains("10 min"), "{action:?}");
}

// -------------------------------------------------------------- winddown

#[test]
fn warn_inside_winddown_with_minutes_remaining() {
    let p = overnight(Mode::Warn, "2026-07-17T20:50:00");
    let action = decide(&p, T0, T0);
    assert!(warn_text(&action).contains("10 min"), "{action:?}");
}

#[test]
fn warn_when_projection_crosses_into_winddown() {
    // Engine said "allow" at 20:40; 6 minutes later the projection is 20:46,
    // inside the 15-minute winddown → Warn with 14 minutes remaining.
    let p = overnight(Mode::Allow, "2026-07-17T20:40:00");
    let action = decide(&p, T0, mins(6));
    assert!(warn_text(&action).contains("14 min"), "{action:?}");
}

#[test]
fn winddown_boundary_starts_at_curfew_minus_warn_minutes() {
    // Exactly curfew − warn_minutes is inside the winddown window.
    let at_start = overnight(Mode::Warn, "2026-07-17T20:45:00");
    let action = decide(&at_start, T0, T0);
    assert!(warn_text(&action).contains("15 min"), "{action:?}");

    // One second earlier is still open.
    let before = overnight(Mode::Allow, "2026-07-17T20:44:59");
    assert_eq!(decide(&before, T0, T0), Action::Release);
}

// -------------------------------------------------------- release at wake

#[test]
fn release_after_wake() {
    // Fetched mid-curfew with mode=lock; the engine then goes unreachable.
    // Three hours later the projected server clock is past wake → Release.
    let p = overnight(Mode::Lock, "2026-07-17T05:00:00");
    assert_eq!(decide(&p, T0, hours_mins(3, 0)), Action::Release);
}

#[test]
fn release_exactly_at_wake_boundary_exclusive() {
    let p = overnight(Mode::Lock, "2026-07-17T06:59:00");
    assert_eq!(decide(&p, T0, mins(1)), Action::Release); // 07:00:00 exactly
}

// --------------------------------------------------- 24h stale fail-safe

#[test]
fn stale_23h59_still_enforces() {
    // Expiry boundary edge: 23h59m after fetch the policy is still live. Projected
    // server clock: 22:00 + 23:59 → 21:59 next day, inside curfew → Lock.
    let p = overnight(Mode::Lock, "2026-07-17T22:00:00");
    assert_eq!(decide(&p, T0, hours_mins(23, 59)), Action::Lock);
}

#[test]
fn stale_24h01_releases() {
    let p = overnight(Mode::Lock, "2026-07-17T22:00:00");
    assert_eq!(decide(&p, T0, hours_mins(24, 1)), Action::Release);
}

#[test]
fn stale_exactly_24h_releases() {
    // "Enforce FOR 24h" ⇒ the boundary itself releases (elapsed >= 24h).
    assert_eq!(STALE_RELEASE_AFTER, Duration::from_secs(24 * 60 * 60));
    let p = overnight(Mode::Lock, "2026-07-17T22:00:00");
    assert_eq!(decide(&p, T0, hours_mins(24, 0)), Action::Release);
}

#[test]
fn stale_release_wins_even_with_unparseable_times() {
    let mut p = overnight(Mode::Lock, "not-a-time");
    p.curfew_at = None;
    p.wake_at = None;
    assert_eq!(decide(&p, T0, hours_mins(25, 0)), Action::Release);
}

#[test]
fn stale_window_measured_from_fetched_at_not_t0() {
    let p = overnight(Mode::Lock, "2026-07-17T23:30:00");
    let fetched_at = hours_mins(100, 0);
    assert_eq!(decide(&p, fetched_at, fetched_at + mins(30)), Action::Lock);
    assert_eq!(
        decide(&p, fetched_at, fetched_at + hours_mins(24, 0)),
        Action::Release
    );
}

// -------------------------------------------- server-time vs local clock

#[test]
fn server_time_offset_defeats_local_clock_rollback() {
    // The kid rolls the Windows clock back to 15:00 hoping to dodge curfew.
    // Irrelevant: `decide` has no wall-clock input. The decision clock is
    // server_time (20:58, authoritative at fetch) plus MONOTONIC elapsed
    // time, which keeps counting no matter what the wall clock claims.
    let p = overnight(Mode::Warn, "2026-07-17T20:58:00");
    // At fetch: winddown warn.
    assert!(matches!(decide(&p, T0, T0), Action::Warn(_)));
    // 3 monotonic minutes later: projected server time 21:01 → Lock,
    // regardless of any local clock rollback.
    assert_eq!(decide(&p, T0, mins(3)), Action::Lock);
}

#[test]
fn now_before_fetched_at_saturates_no_panic() {
    // Monotonic time cannot run backwards; if a caller ever hands us a
    // now < fetched_at pair, treat it as elapsed 0 rather than panicking.
    let p = overnight(Mode::Lock, "2026-07-17T23:00:00");
    assert_eq!(decide(&p, hours_mins(5, 0), T0), Action::Lock);
}

// ------------------------------------------------------- budgets (shadow)

#[test]
fn budget_zero_mode_allow_warns_only() {
    // Shadow parity with the engine: budget exhaustion never LOCKS.
    let mut p = overnight(Mode::Allow, "2026-07-17T14:00:00");
    p.budget_remaining_minutes = Some(0);
    let action = decide(&p, T0, mins(1));
    assert!(warn_text(&action).contains("budget"), "{action:?}");
}

#[test]
fn budget_negative_also_exhausted() {
    let mut p = overnight(Mode::Allow, "2026-07-17T14:00:00");
    p.budget_remaining_minutes = Some(-3);
    assert!(matches!(decide(&p, T0, mins(1)), Action::Warn(_)));
}

#[test]
fn budget_positive_or_null_releases() {
    let mut p = overnight(Mode::Allow, "2026-07-17T14:00:00");
    p.budget_remaining_minutes = Some(45);
    assert_eq!(decide(&p, T0, mins(1)), Action::Release);
    p.budget_remaining_minutes = None;
    assert_eq!(decide(&p, T0, mins(1)), Action::Release);
}

// ---------------------------------------------------------------- gating

#[test]
fn gated_process_list_passthrough() {
    let procs = vec!["steam.exe".to_string(), "epicgameslauncher.exe".to_string()];
    let mut p = overnight(Mode::Allow, "2026-07-17T14:00:00");
    p.gated_processes = procs.clone();
    assert_eq!(decide(&p, T0, mins(1)), Action::Gate(procs));
}

#[test]
fn gating_not_weakened_by_exhausted_budget() {
    // Burning the budget to zero must never un-gate steam.exe.
    let mut p = overnight(Mode::Allow, "2026-07-17T14:00:00");
    p.gated_processes = vec!["steam.exe".to_string()];
    p.budget_remaining_minutes = Some(0);
    assert_eq!(
        decide(&p, T0, mins(1)),
        Action::Gate(vec!["steam.exe".to_string()])
    );
}

#[test]
fn lock_supersedes_gating_during_curfew() {
    let mut p = overnight(Mode::Lock, "2026-07-17T23:00:00");
    p.gated_processes = vec!["steam.exe".to_string()];
    assert_eq!(decide(&p, T0, mins(1)), Action::Lock);
}

#[test]
fn winddown_warn_supersedes_gating() {
    // Documented trade-off: the winddown toast wins the single-action slot;
    // the gating gap is bounded by warn_minutes and ends in a full Lock.
    let mut p = overnight(Mode::Warn, "2026-07-17T20:50:00");
    p.gated_processes = vec!["steam.exe".to_string()];
    assert!(matches!(decide(&p, T0, mins(1)), Action::Warn(_)));
}

// ------------------------------------------- engine-mode authority cases

#[test]
fn engine_allow_during_curfew_window_respected_when_no_transition() {
    // Pause/hold case: server clock says curfew, but the engine explicitly
    // said allow (it knows about pauses the agent cannot see). No window
    // transition happened since fetch → the engine's mode wins.
    let p = overnight(Mode::Allow, "2026-07-17T21:30:00");
    assert_eq!(decide(&p, T0, mins(1)), Action::Release);
}

#[test]
fn manual_block_outside_curfew_locks() {
    // mode=lock at 14:00 (manual block): no transition since fetch → Lock.
    let p = overnight(Mode::Lock, "2026-07-17T14:00:00");
    assert_eq!(decide(&p, T0, mins(1)), Action::Lock);
}

// ------------------------------------------------- degraded-input paths

#[test]
fn no_curfew_configured_mode_governs() {
    let mut p = overnight(Mode::Lock, "2026-07-17T14:00:00");
    p.curfew_at = None;
    p.wake_at = None;
    assert_eq!(decide(&p, T0, mins(1)), Action::Lock);
    p.mode = Mode::Warn;
    assert!(matches!(decide(&p, T0, mins(1)), Action::Warn(_)));
    p.mode = Mode::Allow;
    assert_eq!(decide(&p, T0, mins(1)), Action::Release);
}

#[test]
fn curfew_equal_wake_treated_as_no_window() {
    // Degenerate schedule (curfew == wake) defines no window; the engine's
    // mode still governs, so an all-day lock is expressed via mode=lock.
    let mut p = overnight(Mode::Allow, "2026-07-17T23:00:00");
    p.curfew_at = Some("21:00".to_string());
    p.wake_at = Some("21:00".to_string());
    assert_eq!(decide(&p, T0, mins(1)), Action::Release);
    p.mode = Mode::Lock;
    assert_eq!(decide(&p, T0, mins(1)), Action::Lock);
}

#[test]
fn unparseable_server_time_falls_back_to_mode() {
    let mut p = overnight(Mode::Lock, "garbage");
    assert_eq!(decide(&p, T0, mins(1)), Action::Lock);
    p.mode = Mode::Warn;
    assert!(matches!(decide(&p, T0, mins(1)), Action::Warn(_)));
    p.mode = Mode::Allow;
    assert_eq!(decide(&p, T0, mins(1)), Action::Release);
}

#[test]
fn iso_server_time_shapes_all_accepted() {
    for st in [
        "2026-07-17T20:50:00",
        "2026-07-17T20:50:00.123456",
        "2026-07-17T20:50:00Z",
        "2026-07-17T20:50:00-04:00",
        "2026-07-17 20:50:00",
    ] {
        let p = overnight(Mode::Warn, st);
        let action = decide(&p, T0, T0);
        assert!(warn_text(&action).contains("10 min"), "{st}: {action:?}");
    }
}
