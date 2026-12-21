//! Session-activity heuristic (plan Task 4).
//!
//! Each 60s loop tick asks the platform for the time since the last user
//! input (`GetLastInputInfo` on Windows; no source off-Windows, where the
//! stub reports `None`). Idle below [`ACTIVE_IDLE_THRESHOLD`] means the
//! minute counts as active. Minutes accumulate until a beat SUCCEEDS, so an
//! engine outage never loses activity — the next successful beat carries the
//! backlog.

use std::time::Duration;

/// Plan Task 4: "`GetLastInputInfo` idle <60s ⇒ active".
pub const ACTIVE_IDLE_THRESHOLD: Duration = Duration::from_secs(60);

/// Whether the current minute counts as active. `None` (no input source, or
/// the platform call failed) counts as inactive — never invent activity.
pub fn is_active(idle_since_last_input: Option<Duration>) -> bool {
    matches!(idle_since_last_input, Some(idle) if idle < ACTIVE_IDLE_THRESHOLD)
}

/// Accumulates active minutes between successful beats.
#[derive(Debug, Default)]
pub struct ActivityTracker {
    pending_minutes: u32,
}

impl ActivityTracker {
    pub fn new() -> Self {
        Self::default()
    }

    /// Record one loop tick (one minute of wall time).
    pub fn tick(&mut self, active: bool) {
        if active {
            self.pending_minutes = self.pending_minutes.saturating_add(1);
        }
    }

    /// Minutes accumulated since the last successful beat.
    pub fn pending_minutes(&self) -> u32 {
        self.pending_minutes
    }

    /// Call ONLY after a beat succeeded: the engine has the minutes now.
    pub fn flushed(&mut self) {
        self.pending_minutes = 0;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: u64) -> Duration {
        Duration::from_secs(v)
    }

    #[test]
    fn active_iff_idle_strictly_below_threshold() {
        assert!(is_active(Some(Duration::ZERO)));
        assert!(is_active(Some(s(59))));
        assert!(!is_active(Some(s(60)))); // exactly the threshold is idle
        assert!(!is_active(Some(s(3600))));
    }

    #[test]
    fn no_input_source_is_inactive() {
        // Off-Windows stub / failed platform call: never invent activity.
        assert!(!is_active(None));
    }

    #[test]
    fn tracker_accumulates_only_active_ticks() {
        let mut t = ActivityTracker::new();
        assert_eq!(t.pending_minutes(), 0);
        t.tick(true);
        t.tick(false);
        t.tick(true);
        assert_eq!(t.pending_minutes(), 2);
    }

    #[test]
    fn tracker_keeps_backlog_across_failed_beats_and_resets_on_flush() {
        let mut t = ActivityTracker::new();
        t.tick(true);
        // Beat failed: no flush, backlog must survive into the next cycle.
        t.tick(true);
        assert_eq!(t.pending_minutes(), 2);
        // Beat succeeded.
        t.flushed();
        assert_eq!(t.pending_minutes(), 0);
        t.tick(true);
        assert_eq!(t.pending_minutes(), 1);
    }
}
