//! Pure policy state machine (plan Task 2).
//!
//! Consumes EXACTLY the engine `/screen/agent/policy` contract (engine plan
//! Task 8): `mode` / `curfew_at` / `wake_at` / `warn_minutes` /
//! `budget_remaining_minutes` / `gated_processes` / `server_time`.
//!
//! # Fail-safe doctrine (plan Global Constraints)
//! - Engine unreachable ⇒ keep enforcing the LAST KNOWN policy for 24h from
//!   `fetched_at`, then RELEASE all enforcement. A dead server must never
//!   brick the PC; the engine-side network rung is the backstop.
//! - Every time decision uses `server_time` captured at fetch plus MONOTONIC
//!   elapsed time. The local wall clock is never an input, so rolling the
//!   Windows clock back (or forward) shifts nothing.
//!
//! # Authority model
//! - `mode` is the engine's authoritative decision for the state observed at
//!   fetch — the engine knows about pauses, holds, and manual blocks the
//!   agent cannot see.
//! - The curfew/winddown schedule projection is authoritative for window
//!   TRANSITIONS that happen after the fetch (lock at curfew, release at
//!   wake), so enforcement stays correct between polls and during outages.
//!
//! # Open-state precedence
//! `Gate` (non-empty list) outranks the budget-exhausted `Warn`: dropping the
//! gate for a budget toast would let a kid burn the budget to zero to un-gate
//! `steam.exe`. Budget shadow parity means "never Lock on budget", not "stop
//! gating". The winddown `Warn` outranks `Gate` (the "locks in N min" toast
//! is the winddown feature; the gating gap is bounded by `warn_minutes`).

use std::time::Duration;

/// How long a fetched policy stays enforceable without a successful refresh.
/// At or past this age the only safe action is [`Action::Release`].
pub const STALE_RELEASE_AFTER: Duration = Duration::from_secs(24 * 60 * 60);

const SECS_PER_DAY: u32 = 86_400;

/// Engine-computed mode snapshot. Unknown values fail deserialization on
/// purpose: a policy we cannot understand is a failed fetch, which degrades
/// through the stale ladder instead of guessing.
#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Mode {
    Allow,
    Warn,
    Lock,
}

/// The `/screen/agent/policy` response body (field names are the wire
/// contract — engine plan Task 8; extra fields like `device` are ignored).
#[derive(Debug, Clone, PartialEq, serde::Deserialize)]
pub struct Policy {
    pub mode: Mode,
    #[serde(default)]
    pub curfew_at: Option<String>,
    #[serde(default)]
    pub wake_at: Option<String>,
    #[serde(default)]
    pub warn_minutes: u32,
    #[serde(default)]
    pub budget_remaining_minutes: Option<i64>,
    #[serde(default)]
    pub gated_processes: Vec<String>,
    pub server_time: String,
}

/// What the enforcement loop should do right now.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Action {
    /// Lock the workstation (curfew active or engine says lock).
    Lock,
    /// Show a warning toast (winddown countdown, or budget exhausted).
    Warn(String),
    /// Kill/deny the listed process image names; screen stays usable.
    Gate(Vec<String>),
    /// No enforcement — also the fail-safe output for stale policy.
    Release,
}

/// Decide the current action from the last fetched policy.
///
/// `fetched_at` and `now_mono` are timestamps on the same MONOTONIC timeline
/// (e.g. `Instant` deltas from a fixed process epoch). Wall-clock time is
/// deliberately not an input. Never panics.
pub fn decide(policy: &Policy, fetched_at: Duration, now_mono: Duration) -> Action {
    let elapsed = now_mono.saturating_sub(fetched_at);
    if elapsed >= STALE_RELEASE_AFTER {
        // Fail-safe: a policy this stale means the engine has been dead for
        // a day. Release everything rather than brick the PC.
        return Action::Release;
    }

    let schedule = Schedule::from_policy(policy);
    if let (Some(sched), Some(fetch_s)) = (schedule, parse_time_of_day(&policy.server_time)) {
        let now_s = ((u64::from(fetch_s) + elapsed.as_secs()) % u64::from(SECS_PER_DAY)) as u32;
        let at_fetch = sched.window_state(fetch_s);
        let at_now = sched.window_state(now_s);
        if at_fetch != at_now {
            // A window transition happened after the fetch: the schedule
            // projection is authoritative (lock at curfew, release at wake).
            return match at_now {
                WindowState::Curfew => Action::Lock,
                WindowState::Winddown => {
                    Action::Warn(winddown_message(policy, Some((sched, now_s))))
                }
                WindowState::Open => open_action(policy),
            };
        }
        // No transition since fetch: the engine's mode is authoritative for
        // the observed state (it knows about pauses/holds/manual blocks).
        return mode_action(policy, Some((sched, now_s)));
    }

    // No usable schedule or server_time: the engine's mode is all we have.
    mode_action(policy, None)
}

fn mode_action(policy: &Policy, ctx: Option<(Schedule, u32)>) -> Action {
    match policy.mode {
        Mode::Lock => Action::Lock,
        Mode::Warn => Action::Warn(winddown_message(policy, ctx)),
        Mode::Allow => open_action(policy),
    }
}

/// Action while no lock/winddown applies. Precedence: Gate > budget-warn >
/// Release (see module docs — a zeroed budget must never un-gate anything).
fn open_action(policy: &Policy) -> Action {
    if !policy.gated_processes.is_empty() {
        return Action::Gate(policy.gated_processes.clone());
    }
    if matches!(policy.budget_remaining_minutes, Some(m) if m <= 0) {
        return Action::Warn("Daily screen budget is used up (shadow mode: warn only)".to_string());
    }
    Action::Release
}

fn winddown_message(policy: &Policy, ctx: Option<(Schedule, u32)>) -> String {
    match ctx {
        Some((sched, now_s)) => {
            let mins = sched.secs_until_curfew(now_s).div_ceil(60).max(1);
            match policy.curfew_at.as_deref() {
                Some(curfew) => format!("Screen locks in {mins} min (curfew {curfew})"),
                None => format!("Screen locks in {mins} min"),
            }
        }
        None => "Winddown: screen will lock soon".to_string(),
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum WindowState {
    Curfew,
    Winddown,
    Open,
}

/// Parsed curfew schedule, in seconds-of-day.
#[derive(Debug, Clone, Copy)]
struct Schedule {
    curfew_s: u32,
    wake_s: u32,
    warn_s: u32,
}

impl Schedule {
    /// A schedule is only usable when BOTH `curfew_at` and `wake_at` parse
    /// and differ. `curfew == wake` is degenerate (would mean a 24h window
    /// from a config typo); an all-day lock is expressed via `mode=lock`.
    fn from_policy(p: &Policy) -> Option<Self> {
        let curfew_s = parse_time_of_day(p.curfew_at.as_deref()?)?;
        let wake_s = parse_time_of_day(p.wake_at.as_deref()?)?;
        if curfew_s == wake_s {
            return None;
        }
        Some(Schedule {
            curfew_s,
            wake_s,
            warn_s: p.warn_minutes.saturating_mul(60).min(SECS_PER_DAY - 1),
        })
    }

    /// Curfew window membership; inclusive of `curfew_at`, exclusive of
    /// `wake_at`. `curfew > wake` wraps overnight (e.g. 21:00 → 07:00).
    fn in_curfew(&self, now_s: u32) -> bool {
        if self.curfew_s < self.wake_s {
            (self.curfew_s..self.wake_s).contains(&now_s)
        } else {
            now_s >= self.curfew_s || now_s < self.wake_s
        }
    }

    /// Seconds until the next curfew start (0 when `now_s` is exactly it).
    fn secs_until_curfew(&self, now_s: u32) -> u32 {
        (self.curfew_s + SECS_PER_DAY - now_s) % SECS_PER_DAY
    }

    fn window_state(&self, now_s: u32) -> WindowState {
        if self.in_curfew(now_s) {
            return WindowState::Curfew;
        }
        if self.warn_s > 0 {
            let until = self.secs_until_curfew(now_s);
            if until > 0 && until <= self.warn_s {
                return WindowState::Winddown;
            }
        }
        WindowState::Open
    }
}

/// Parse a time-of-day (seconds since local midnight) out of either a bare
/// `HH:MM[:SS]` string or an ISO 8601 datetime (`YYYY-MM-DD[T ]HH:MM:SS...`).
/// Fractional seconds and timezone suffixes are ignored: `server_time` is the
/// engine's local wall clock, used as-is (ISO-local everywhere per the engine
/// plan).
pub(crate) fn parse_time_of_day(s: &str) -> Option<u32> {
    let t = match s.split_once('T').or_else(|| s.split_once(' ')) {
        Some((_, time)) => time,
        None => s,
    };
    let b = t.as_bytes();
    let h = two_ascii_digits(b, 0)?;
    if b.get(2) != Some(&b':') {
        return None;
    }
    let m = two_ascii_digits(b, 3)?;
    let sec = if b.get(5) == Some(&b':') {
        two_ascii_digits(b, 6)?
    } else {
        0
    };
    if h > 23 || m > 59 || sec > 59 {
        return None;
    }
    Some(h * 3600 + m * 60 + sec)
}

fn two_ascii_digits(b: &[u8], i: usize) -> Option<u32> {
    let d1 = char::from(*b.get(i)?).to_digit(10)?;
    let d2 = char::from(*b.get(i + 1)?).to_digit(10)?;
    Some(d1 * 10 + d2)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_bare_and_iso_times() {
        assert_eq!(parse_time_of_day("21:00"), Some(21 * 3600));
        assert_eq!(parse_time_of_day("07:00"), Some(7 * 3600));
        assert_eq!(parse_time_of_day("21:00:30"), Some(21 * 3600 + 30));
        assert_eq!(
            parse_time_of_day("2026-07-17T22:15:30"),
            Some(22 * 3600 + 15 * 60 + 30)
        );
        assert_eq!(
            parse_time_of_day("2026-07-17 22:15:30"),
            Some(22 * 3600 + 15 * 60 + 30)
        );
        // Fractional seconds and timezone suffixes ignored (wall time as-is).
        assert_eq!(
            parse_time_of_day("2026-07-17T20:50:00.123456"),
            Some(20 * 3600 + 50 * 60)
        );
        assert_eq!(
            parse_time_of_day("2026-07-17T20:50:00Z"),
            Some(20 * 3600 + 50 * 60)
        );
        assert_eq!(
            parse_time_of_day("2026-07-17T20:50:00-04:00"),
            Some(20 * 3600 + 50 * 60)
        );
    }

    #[test]
    fn rejects_invalid_times() {
        for bad in ["", "25:00", "21:60", "aa:bb", "9:00", "2026-07-17", "21-00"] {
            assert_eq!(parse_time_of_day(bad), None, "{bad}");
        }
    }
}

// ── Suspend-aware time credit (v0.1.1) ──────────────────────────────────
//
// `Instant` is not guaranteed to advance across S3 sleep/hibernate on every
// platform. If it pauses, a laptop that slept 8 h wakes believing its cached
// policy is 8 h younger than it really is — which would silently stretch the
// 24 h fail-safe release ("a dead server never bricks the PC") and lag
// curfew boundaries until the next successful fetch.
//
// The creditor compares wall-clock deltas to monotonic deltas per tick and
// accumulates only the *excess* (minus slack) as credit. Effective time =
// monotonic + credit.
//
// Tamper analysis (why trusting wall-clock DELTAS here is safe):
// - Clock ROLLBACK: negative delta, clamped to zero — changes nothing,
//   preserving the original rollback immunity.
// - Clock JUMP FORWARD: could only inflate credit, which *shortens* time to
//   the fail-safe release — but changing the system clock requires admin
//   rights, which the supervised account does not have. A standard user
//   cannot reach this lever.
// - No suspend, honest clock: wall ≈ mono, credit stays zero.
pub struct SuspendCreditor {
    last_wall_ms: Option<u64>,
    last_mono: Option<Duration>,
    credit: Duration,
    slack: Duration,
}

impl SuspendCreditor {
    pub fn new(slack: Duration) -> Self {
        SuspendCreditor {
            last_wall_ms: None,
            last_mono: None,
            credit: Duration::ZERO,
            slack,
        }
    }

    /// Feed one tick's (wall_ms since epoch, monotonic elapsed); returns the
    /// accumulated credit to ADD to monotonic time everywhere it is compared
    /// against real-world durations.
    pub fn observe(&mut self, wall_ms: u64, mono: Duration) -> Duration {
        if let (Some(lw), Some(lm)) = (self.last_wall_ms, self.last_mono) {
            let wall_delta = Duration::from_millis(wall_ms.saturating_sub(lw));
            let mono_delta = mono.saturating_sub(lm);
            let excess = wall_delta
                .saturating_sub(mono_delta)
                .saturating_sub(self.slack);
            self.credit += excess;
        }
        self.last_wall_ms = Some(wall_ms);
        self.last_mono = Some(mono);
        self.credit
    }
}

#[cfg(test)]
mod suspend_credit_tests {
    use super::*;

    const S: u64 = 1000;

    #[test]
    fn steady_ticks_accrue_nothing() {
        let mut c = SuspendCreditor::new(Duration::from_secs(5));
        assert_eq!(c.observe(0, Duration::ZERO), Duration::ZERO);
        assert_eq!(c.observe(60 * S, Duration::from_secs(60)), Duration::ZERO);
        assert_eq!(c.observe(120 * S, Duration::from_secs(121)), Duration::ZERO);
    }

    #[test]
    fn paused_monotonic_over_sleep_is_credited() {
        let mut c = SuspendCreditor::new(Duration::from_secs(5));
        c.observe(0, Duration::ZERO);
        // 8h of wall time passed; monotonic only advanced 60s (slept paused)
        let credit = c.observe(8 * 3600 * S, Duration::from_secs(60));
        let expect = Duration::from_secs(8 * 3600 - 60 - 5);
        assert_eq!(credit, expect);
        // subsequent honest ticks keep the credit, add nothing
        let after = c.observe(8 * 3600 * S + 60 * S, Duration::from_secs(120));
        assert_eq!(after, expect);
    }

    #[test]
    fn clock_rollback_is_ignored() {
        let mut c = SuspendCreditor::new(Duration::from_secs(5));
        c.observe(10 * 3600 * S, Duration::ZERO);
        assert_eq!(
            c.observe(2 * 3600 * S, Duration::from_secs(60)),
            Duration::ZERO
        );
        // and recovery after the rollback doesn't double-count
        assert_eq!(
            c.observe(2 * 3600 * S + 60 * S, Duration::from_secs(120)),
            Duration::ZERO
        );
    }

    #[test]
    fn credit_accumulates_across_multiple_sleeps() {
        let mut c = SuspendCreditor::new(Duration::ZERO);
        c.observe(0, Duration::ZERO);
        c.observe(3600 * S, Duration::from_secs(60)); // 1h sleep
        let credit = c.observe(2 * 3600 * S, Duration::from_secs(120)); // another
        assert_eq!(credit, Duration::from_secs(2 * 3600 - 120));
    }
}
