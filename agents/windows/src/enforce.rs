//! Enforcement boundary (plan Task 4).
//!
//! [`Enforcer`] is the platform seam: the loop decides via the pure policy
//! state machine ([`crate::policy::decide`]) and enforces ONLY through this
//! trait. [`NoopEnforcer`] (dev / non-Windows) just logs. The real Windows
//! implementation lives in `enforce_windows.rs` behind `#[cfg(windows)]`.
//!
//! [`Dispatcher`] owns the re-assert-vs-transition semantics so every
//! platform impl stays dumb:
//! - `Lock` and `Gate` are re-asserted EVERY cycle — a kid can log back in
//!   or relaunch a gated process between polls.
//! - `Warn` fires only when the action changed since the previous cycle —
//!   the winddown countdown message changes every minute anyway; identical
//!   repeats would spam toasts.
//! - `Release` fires only on transition into it, INCLUDING the first cycle
//!   (clears anything left over from a crash), and is a no-op while already
//!   released.

use crate::policy::Action;

/// Platform enforcement primitives. Implementations must be best-effort and
/// non-panicking: a failed lock is logged, not fatal — the engine-side
/// network rung is the backstop (fail-safe doctrine).
pub trait Enforcer {
    /// Lock the workstation now.
    fn lock(&self);
    /// Surface a warning to the active user (toast on Windows).
    fn warn(&self, msg: &str);
    /// Deny the listed process image names (kill on sight).
    fn gate(&self, procs: &[String]);
    /// Drop all enforcement.
    fn release(&self);
}

/// Log-only enforcer for dev hosts and `cargo run` on macOS/Linux.
pub struct NoopEnforcer;

impl Enforcer for NoopEnforcer {
    fn lock(&self) {
        println!("[noop-enforcer] lock workstation");
    }
    fn warn(&self, msg: &str) {
        println!("[noop-enforcer] warn: {msg}");
    }
    fn gate(&self, procs: &[String]) {
        println!("[noop-enforcer] gate processes: {procs:?}");
    }
    fn release(&self) {
        println!("[noop-enforcer] release all enforcement");
    }
}

/// Maps each cycle's [`Action`] onto [`Enforcer`] calls with the
/// re-assert/dedupe semantics documented at module level.
#[derive(Debug, Default)]
pub struct Dispatcher {
    last: Option<Action>,
}

impl Dispatcher {
    pub fn new() -> Self {
        Self::default()
    }

    /// Enforce `action` for this cycle.
    pub fn dispatch(&mut self, enforcer: &dyn Enforcer, action: &Action) {
        match action {
            // Re-asserted every cycle: state can regress between polls.
            Action::Lock => enforcer.lock(),
            Action::Gate(procs) => enforcer.gate(procs),
            // Transition-only: identical repeats are suppressed.
            Action::Warn(msg) => {
                if self.last.as_ref() != Some(action) {
                    enforcer.warn(msg);
                }
            }
            Action::Release => {
                if !matches!(self.last, Some(Action::Release)) {
                    enforcer.release();
                }
            }
        }
        self.last = Some(action.clone());
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;

    #[derive(Default)]
    struct Recording {
        calls: RefCell<Vec<String>>,
    }

    impl Recording {
        fn calls(&self) -> Vec<String> {
            self.calls.borrow().clone()
        }
    }

    impl Enforcer for Recording {
        fn lock(&self) {
            self.calls.borrow_mut().push("lock".into());
        }
        fn warn(&self, msg: &str) {
            self.calls.borrow_mut().push(format!("warn:{msg}"));
        }
        fn gate(&self, procs: &[String]) {
            self.calls
                .borrow_mut()
                .push(format!("gate:{}", procs.join(",")));
        }
        fn release(&self) {
            self.calls.borrow_mut().push("release".into());
        }
    }

    #[test]
    fn lock_reasserted_every_cycle() {
        let rec = Recording::default();
        let mut d = Dispatcher::new();
        for _ in 0..3 {
            d.dispatch(&rec, &Action::Lock);
        }
        // Kid can log back in between polls: re-lock every cycle.
        assert_eq!(rec.calls(), ["lock", "lock", "lock"]);
    }

    #[test]
    fn gate_reasserted_every_cycle_with_process_list() {
        let rec = Recording::default();
        let mut d = Dispatcher::new();
        let gate = Action::Gate(vec!["steam.exe".into(), "epic.exe".into()]);
        d.dispatch(&rec, &gate);
        d.dispatch(&rec, &gate);
        // Gated processes can be relaunched between polls: re-kill each cycle.
        assert_eq!(
            rec.calls(),
            ["gate:steam.exe,epic.exe", "gate:steam.exe,epic.exe"]
        );
    }

    #[test]
    fn warn_deduped_while_message_unchanged() {
        let rec = Recording::default();
        let mut d = Dispatcher::new();
        let warn = Action::Warn("budget used up".into());
        d.dispatch(&rec, &warn);
        d.dispatch(&rec, &warn);
        d.dispatch(&rec, &warn);
        assert_eq!(rec.calls(), ["warn:budget used up"]);
    }

    #[test]
    fn warn_fires_again_when_message_changes() {
        let rec = Recording::default();
        let mut d = Dispatcher::new();
        d.dispatch(&rec, &Action::Warn("Screen locks in 15 min".into()));
        d.dispatch(&rec, &Action::Warn("Screen locks in 14 min".into()));
        // Winddown countdown: every minute's new message is delivered.
        assert_eq!(
            rec.calls(),
            ["warn:Screen locks in 15 min", "warn:Screen locks in 14 min"]
        );
    }

    #[test]
    fn warn_fires_again_after_interleaved_action() {
        let rec = Recording::default();
        let mut d = Dispatcher::new();
        let warn = Action::Warn("budget used up".into());
        d.dispatch(&rec, &warn);
        d.dispatch(&rec, &Action::Gate(vec!["steam.exe".into()]));
        d.dispatch(&rec, &warn);
        // Same text but a different episode: deliver it again.
        assert_eq!(
            rec.calls(),
            [
                "warn:budget used up",
                "gate:steam.exe",
                "warn:budget used up"
            ]
        );
    }

    #[test]
    fn release_fires_only_on_transition() {
        let rec = Recording::default();
        let mut d = Dispatcher::new();
        d.dispatch(&rec, &Action::Release);
        d.dispatch(&rec, &Action::Release);
        d.dispatch(&rec, &Action::Lock);
        d.dispatch(&rec, &Action::Release);
        d.dispatch(&rec, &Action::Release);
        assert_eq!(rec.calls(), ["release", "lock", "release"]);
    }

    #[test]
    fn first_cycle_release_clears_leftover_state() {
        // Fresh start (e.g. after a crash mid-curfew): the very first Release
        // must reach the platform to clear anything stale.
        let rec = Recording::default();
        let mut d = Dispatcher::new();
        d.dispatch(&rec, &Action::Release);
        assert_eq!(rec.calls(), ["release"]);
    }
}
