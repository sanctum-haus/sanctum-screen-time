//! Sanctum Screen Time v4 — Windows agent library.
//!
//! Pure, platform-agnostic logic lives here so it is fully unit-testable on
//! any host (the dev machine is macOS; the deploy target is Windows).
//! Windows-only enforcement lands behind `#[cfg(windows)]` in later tasks.

pub mod activity;
pub mod client;
pub mod config;
pub mod enforce;
#[cfg(windows)]
pub mod enforce_windows;
pub mod enroll;
pub mod policy;
