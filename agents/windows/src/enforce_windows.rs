//! Real Windows enforcement (plan Task 4).
//!
//! Compiles ONLY under `#[cfg(windows)]`; the cross-build to
//! `x86_64-pc-windows-gnu` is the compile gate (no unit tests possible on
//! the macOS dev host — all decision logic lives in the pure modules).
//!
//! Mapping:
//! - `lock`    → `LockWorkStation`
//! - `warn`    → WinRT toast notification (best-effort; stderr fallback)
//! - `gate`    → kill processes by image name via a Toolhelp32 snapshot
//! - `release` → no-op: locking is momentary, warns are toasts, and gating
//!   is enforced by re-killing every cycle — stopping IS the release
//! - `idle_duration` → `GetLastInputInfo` vs `GetTickCount`
//!
//! Everything is best-effort and non-panicking (fail-safe doctrine): a
//! failed call is logged and the loop moves on; the engine-side network
//! rung is the enforcement backstop.

use std::time::Duration;

use windows::core::HSTRING;
use windows::Data::Xml::Dom::XmlDocument;
use windows::Win32::Foundation::CloseHandle;
use windows::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
};
use windows::Win32::System::Shutdown::LockWorkStation;
use windows::Win32::System::SystemInformation::GetTickCount;
use windows::Win32::System::Threading::{OpenProcess, TerminateProcess, PROCESS_TERMINATE};
use windows::Win32::UI::Input::KeyboardAndMouse::{GetLastInputInfo, LASTINPUTINFO};
use windows::UI::Notifications::{ToastNotification, ToastNotificationManager};

use crate::enforce::Enforcer;

/// AppUserModelID for toast notifications. Registered in the kid's HKCU by
/// INSTALL.md step 3 (`reg add
/// HKCU\SOFTWARE\Classes\AppUserModelId\Sanctum.ScreenTime.Agent`); until it
/// is registered `Show` fails and the warn falls back to stderr — warn is
/// best-effort by design.
const TOAST_AUMID: &str = "Sanctum.ScreenTime.Agent";

pub struct WindowsEnforcer;

impl Enforcer for WindowsEnforcer {
    fn lock(&self) {
        // SAFETY: no pointers or handles; plain syscall.
        if let Err(e) = unsafe { LockWorkStation() } {
            // E.g. no interactive session attached — nothing to lock then.
            eprintln!("sanctum-agent: LockWorkStation failed: {e}");
        }
    }

    fn warn(&self, msg: &str) {
        if let Err(e) = show_toast(msg) {
            eprintln!("sanctum-agent: toast failed ({e}); warn was: {msg}");
        }
    }

    fn gate(&self, procs: &[String]) {
        kill_by_image_name(procs);
    }

    fn release(&self) {
        // Nothing persistent to undo (see module docs).
    }
}

/// Time since the last user input in this session, or `None` when the query
/// fails (e.g. running in session 0 with no interactive desktop).
pub fn idle_duration() -> Option<Duration> {
    let mut info = LASTINPUTINFO {
        cbSize: std::mem::size_of::<LASTINPUTINFO>() as u32,
        dwTime: 0,
    };
    // SAFETY: out-param struct with cbSize set as the API requires.
    if unsafe { GetLastInputInfo(&mut info) }.as_bool() {
        // Both are millisecond tick counts; wrapping_sub handles the 49.7
        // day tick rollover.
        let idle_ms = unsafe { GetTickCount() }.wrapping_sub(info.dwTime);
        Some(Duration::from_millis(u64::from(idle_ms)))
    } else {
        None
    }
}

/// Show a WinRT toast under [`TOAST_AUMID`].
fn show_toast(msg: &str) -> windows::core::Result<()> {
    let payload = format!(
        "<toast><visual><binding template=\"ToastGeneric\">\
         <text>Sanctum Screen Time</text><text>{}</text>\
         </binding></visual></toast>",
        xml_escape(msg)
    );
    let doc = XmlDocument::new()?;
    doc.LoadXml(&HSTRING::from(payload))?;
    let toast = ToastNotification::CreateToastNotification(&doc)?;
    let notifier =
        ToastNotificationManager::CreateToastNotifierWithId(&HSTRING::from(TOAST_AUMID))?;
    notifier.Show(&toast)
}

fn xml_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&apos;"),
            _ => out.push(c),
        }
    }
    out
}

/// Terminate every running process whose image name (e.g. `steam.exe`)
/// case-insensitively matches an entry in `image_names`. Best-effort per
/// process: one failure never stops the sweep.
fn kill_by_image_name(image_names: &[String]) {
    if image_names.is_empty() {
        return;
    }
    // SAFETY: Toolhelp32 walk with a correctly-sized PROCESSENTRY32W; the
    // snapshot handle is closed on every path.
    unsafe {
        let snapshot = match CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) {
            Ok(h) => h,
            Err(e) => {
                eprintln!("sanctum-agent: process snapshot failed: {e}");
                return;
            }
        };
        let mut entry = PROCESSENTRY32W {
            dwSize: std::mem::size_of::<PROCESSENTRY32W>() as u32,
            ..Default::default()
        };
        if Process32FirstW(snapshot, &mut entry).is_ok() {
            loop {
                let exe = utf16_until_nul(&entry.szExeFile);
                if image_names.iter().any(|n| n.eq_ignore_ascii_case(&exe)) {
                    terminate_pid(entry.th32ProcessID, &exe);
                }
                if Process32NextW(snapshot, &mut entry).is_err() {
                    break;
                }
            }
        }
        let _ = CloseHandle(snapshot);
    }
}

/// SAFETY: caller is inside the enforcement sweep; the handle opened here is
/// closed before returning.
unsafe fn terminate_pid(pid: u32, exe: &str) {
    match unsafe { OpenProcess(PROCESS_TERMINATE, false, pid) } {
        Ok(handle) => {
            if let Err(e) = unsafe { TerminateProcess(handle, 1) } {
                eprintln!("sanctum-agent: terminate {exe} (pid {pid}) failed: {e}");
            }
            let _ = unsafe { CloseHandle(handle) };
        }
        Err(e) => eprintln!("sanctum-agent: open {exe} (pid {pid}) failed: {e}"),
    }
}

fn utf16_until_nul(buf: &[u16]) -> String {
    let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    String::from_utf16_lossy(&buf[..len])
}
