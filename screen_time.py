"""Screen Time v2 — Smart curfew enforcement with device attribution.

Enforcement model:
  1. Personal devices: blocked at the owner's curfew. Always.
  2. Shared devices (gaming PCs, consoles): blocked during a child's curfew
     ONLY if that child's phone is still on WiFi. Once the phone goes dark
     for N minutes (child is in bed), shared devices unblock for parents.
  3. Screens (TVs/Sonos): hard curfew at a fixed time, regardless of who.
  4. Auto-discovery: new MACs are classified by OUI, logged, and parents
     are alerted. Gaming/streaming devices are auto-added to shared_devices.

Key concept — phone_presence drives shared-device enforcement:
  - Child phone ON WiFi after curfew → child is awake → block shared devices
  - Child phone OFF WiFi for 10 min  → child in bed  → unblock shared devices

Endpoints on Force Flow (:4077):
    GET  /screen/status    — who's online, what's blocked, attribution, next curfew
    POST /screen/override  — extend curfew: {"target":"jordan","minutes":30}
    POST /screen/block     — manual block: {"target":"jordan"|"shared"|"living_room_tv"}
    POST /screen/unblock   — manual unblock: {"target":"..."}
    GET  /screen/report    — usage summary: ?days=7
    GET  /screen/devices   — full device inventory with classification
    POST /screen/assign    — assign a discovered device: {"mac":"...","category":"shared"|"personal","owner":"jordan"}
    POST /screen/reload    — reload device registry from disk
"""
import asyncio
import hashlib
import json
import hmac
import logging
import math
import os
import pwd
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from functools import lru_cache
from datetime import datetime, timedelta
from datetime import datetime as _real_datetime, timedelta as _real_timedelta
from datetime import date as dt_date, time as dt_time
from pathlib import Path
from urllib.parse import quote, urlparse

import yaml
from aiohttp import (web, ClientSession, TCPConnector, ClientConnectorError,
                     ClientOSError, ServerDisconnectedError, ClientTimeout)

# Ensure the `activity` sibling package is importable regardless of whether
# screen_time.py is loaded via its canonical path or a symlink (force-flow's
# dir has a screen_time.py -> ~/.sanctum/screen-time/screen_time.py symlink).
_SCREEN_TIME_DIR = os.path.dirname(os.path.realpath(__file__))
if _SCREEN_TIME_DIR not in sys.path:
    sys.path.insert(0, _SCREEN_TIME_DIR)

import house_schedule  # noqa: E402 — the house file's schedule decision
import holds  # noqa: E402 — sibling module; same symlink-safe path as `activity`
import budgets  # noqa: E402 — sibling module; same symlink-safe path as `activity`
import psn_family  # noqa: E402 — PlayStation Family playtime
import nintendo_parental  # noqa: E402 — Nintendo Switch playtime
import xbox_family  # noqa: E402 — Xbox Family Safety playtime
import console_grant  # noqa: E402 — one-day extra time on those consoles
import apple_screen  # noqa: E402 — on-device FamilyControls/ManagedSettings contract
import apple_push  # noqa: E402 — zero-dep APNs HTTP/2 ES256 push sender

from activity import (  # noqa: E402
    SCHEMA_SQL as _ACTIVITY_SCHEMA_SQL,
    ThresholdAction as _ActivityAction,
    ThresholdDecision as _ActivityDecision,
    aggregate_minutes as _activity_aggregate_minutes,
    cap_minutes as _activity_cap_minutes,
    dispatch_decisions as _activity_dispatch_decisions,
    divided_attention_step as _activity_divided_step,
    divided_attention_now as _activity_divided_attention_now,
    evaluate_thresholds as _activity_evaluate_thresholds,
    current_session_minutes as _activity_session_minutes,
    record_batch as _activity_record_batch,
)
from activity.aggregator import member_total_minutes as _activity_member_total_minutes  # noqa: E402
from activity.category_map import (  # noqa: E402
    CATEGORY_GROUPS as _ACTIVITY_CATEGORY_GROUPS,
    CATEGORY_MAP as _ACTIVITY_CATEGORY_MAP,
    group_for as _activity_group_for,
)
from activity.firewalla_bridge_connector import FirewallaBridgeConnector  # noqa: E402
from activity.firewalla_flow_connector import FirewallaFlowConnector  # noqa: E402
from activity.earn import (  # noqa: E402
    accepted_steps as _earn_accepted_steps,
    parse_step_samples as _earn_parse_step_samples,
    steps_to_minutes as _earn_steps_to_minutes,
)

log = logging.getLogger("force-flow.screen-time")

# ── Build stamp ───────────────────────────────────────────────────
# What code did this process IMPORT? Without a stamp nobody can tell which
# build is running. Activation is import-time, so the stamp is taken
# once here and reported on GET /screen/status as "build" — the token-gated
# route, because /screen/liveness has an exact key allowlist that is an
# unauthenticated disclosure boundary (test_liveness_pager::test_no_pii_in_view)
# and `tree` names a home directory. The deploy writer and the sentinel compare
# this stamp to the tracked manifest; loopback callers on the box are
# authorized, so they can read it without a token.
_SHA40 = re.compile(r"[0-9a-f]{40}")


def _git_head_sha(tree):
    """Commit sha `tree` is checked out at, from plain file reads.

    No `git` subprocess: the daemon may run as a dedicated service user reading an operator-owned repo,
    so safe.directory never enters. Handles a detached HEAD, a symbolic ref
    (loose or packed) and a linked worktree (`.git` is a `gitdir:` file whose
    refs live under `commondir`). Returns None when anything is missing.
    """
    try:
        dot_git = os.path.join(tree, ".git")
        if os.path.isfile(dot_git):
            with open(dot_git, encoding="utf-8") as fh:
                line = fh.read().strip()
            if not line.startswith("gitdir:"):
                return None
            git_dir = os.path.normpath(os.path.join(tree, line[len("gitdir:"):].strip()))
        elif os.path.isdir(dot_git):
            git_dir = dot_git
        else:
            return None
        common = git_dir
        commondir = os.path.join(git_dir, "commondir")
        if os.path.isfile(commondir):
            with open(commondir, encoding="utf-8") as fh:
                common = os.path.normpath(os.path.join(git_dir, fh.read().strip()))
        with open(os.path.join(git_dir, "HEAD"), encoding="utf-8") as fh:
            head = fh.read().strip()
        if not head.startswith("ref:"):
            return head if _SHA40.fullmatch(head) else None
        ref = head[len("ref:"):].strip()
        loose = os.path.join(common, ref)
        if os.path.isfile(loose):
            with open(loose, encoding="utf-8") as fh:
                sha = fh.read().strip()
            return sha if _SHA40.fullmatch(sha) else None
        packed = os.path.join(common, "packed-refs")
        if os.path.isfile(packed):
            with open(packed, encoding="utf-8") as fh:
                for pline in fh:
                    parts = pline.split()
                    if len(parts) == 2 and parts[1] == ref and _SHA40.fullmatch(parts[0]):
                        return parts[0]
        return None
    except (OSError, UnicodeDecodeError):
        return None


def _src_sha256(path):
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def _build_stamp(tree=None):
    """Import-time provenance. It can only DECLINE to null values, never
    raise: force_flow.py swallows an import failure, so a stamp that raised
    would silently drop every /screen route (health green, curfew dead)."""
    tree = tree or _SCREEN_TIME_DIR
    stamp = {"git_sha": None,
             "src_sha256": {"screen_time": None, "holds": None, "budgets": None},
             "tree": tree, "loaded_at": None}
    try:
        stamp["git_sha"] = _git_head_sha(tree)
        stamp["src_sha256"] = {
            "screen_time": _src_sha256(os.path.join(tree, "screen_time.py")),
            "holds": _src_sha256(os.path.join(tree, "holds.py")),
            "budgets": _src_sha256(os.path.join(tree, "budgets.py")),
        }
    except Exception as e:  # noqa: BLE001 — declining is the contract
        log.error(f"_build_stamp declined: {e}")
    stamp["loaded_at"] = datetime.now().isoformat(timespec="seconds")
    return stamp


BUILD = _build_stamp()

# ── Paths & Config ────────────────────────────────────────────
_SCREEN_TIME_DATA_DIR = Path(
    os.environ.get("SANCTUM_SCREEN_TIME_DIR")
    or (Path.home() / ".sanctum" / "screen-time")
)
DEVICES_PATH = _SCREEN_TIME_DATA_DIR / "devices.yaml"
HOLIDAYS_PATH = _SCREEN_TIME_DATA_DIR / "holidays.yaml"
DB_PATH = _SCREEN_TIME_DATA_DIR / "usage.db"
BRIDGE_URL = os.environ.get("FIREWALLA_BRIDGE_URL", "http://127.0.0.1:1984")  # the Firewalla bridge on this Mac
# Canonical bridge token source-of-truth (also feeds the bridge's own launchd
# env). Reading it here means a token rotation no longer requires a force-flow
# restart — see _get_bridge_token.
BRIDGE_TOKEN_FILE = Path.home() / ".sanctum" / "secrets" / "firewalla-bridge-token"
FORCE_FLOW_URL = "http://127.0.0.1:4077"

# Liveness heartbeat (dead-man's-switch — emitter half). The enforcement loop
# writes this sentinel on every tick. When the Mac is off or Force Flow
# stops, nothing is enforced any more (docs/ENFORCEMENT-MODEL.md). This file is
# the honest tell —
# its mtime advances once per loop tick and its body carries the last tick time
# + active-curfew count. The OFF-BOX reader/pager that alerts when the mtime
# goes stale is deliberately NOT here (it must live off this host so a dead Mac
# can't also silence its own alarm). Writing the
# sentinel is cheap, fail-soft, and changes no enforcement decision.
HEARTBEAT_PATH = _SCREEN_TIME_DATA_DIR / "heartbeat.json"
# Accounts that may OPEN the heartbeat although it stays 0600. A secondary node's
# screen gate opens it as _sanctumgate (O_RDONLY|O_NOFOLLOW, then fstat for its mtime
# and owner; it never reads the content), and with a bare 0600 file that gate cannot
# see how old the heartbeat is. Each account that exists on this host gets one
# read-only ACL entry; the mode bits stay 0600, so nobody else gains access. A host
# without the account runs no chmod at all.
HEARTBEAT_ACL_READERS = ("_sanctumgate",)

# ── State ─────────────────────────────────────────────────────
_config = {}
_phone_presence = {}        # child_name -> bool
_phone_last_seen = {}       # child_name -> timestamp (last time phone was on WiFi)
_blocked_personal = {}      # target_key -> True
_blocked_shared = {}        # "shared" -> True (all shared devices blocked)
_blocked_screens = {}       # screen_key -> True
_console_curfew_backoff: dict[str, float] = {}  # screen_key -> retry-after epoch
_overrides = {}             # target_key -> datetime expiry
_manual_blocks = {}         # target -> expires_at ISO string. In-memory MIRROR of
# the `holds` table rows with a PIN kind (_PIN_KINDS: 'manual' Block Now and
# 'pause' group actions, holds.py, v4): parent-pinned blocks the
# reconciler/wake branches must NOT auto-revert. Kept in sync by _hold_set /
# _hold_release; the per-tick _reap_expired_holds() releases holds at expiry
# (every pin hold HAS one — nothing indefinite exists in v4). Survives a
# restart via _restore_blocked_state, restored WITH its expiry from the holds
# table — the v3 restore re-armed manual rows forever, the sticky-block class
# v4 kills.
_warnings_sent = {}         # date -> set of (target_key, warn_min)
_known_macs = set()         # all MACs we've ever seen
_discovered_devices = {}    # mac -> {name, category, manufacturer, first_seen, ...}
# Live Firewalla display name last seen per MAC (rename detection). Identity
# for curfew is ALWAYS the MAC — a rename must never drop enforcement.
_mac_live_names = {}        # mac -> last observed display name (str)
_bridge_token = ""
_all_hosts_cache = []       # latest poll result
_host_online_cache = set()  # MACs currently online
_holidays = {}              # loaded from holidays.yaml
_winddown_state = {}        # member -> {phase_idx: the curfew that the phase came before (datetime)}
_winddown_blocked_macs = {} # member -> set of MACs that had services blocked during wind-down
_homework_mode = {}         # member -> {"until": datetime}
_credit_balances = {}       # member -> available_minutes
_guest_devices = {}         # mac -> {name, curfew_applied, ...}
_digest_sent_date = None    # last date digest was sent
_schedule_hashes = {}       # target -> sha256 of its schedule CONFIG (for
# mirror-registry staleness). Recomputed at every _load_config; compared against
# the `schedule_hash` a devices.yaml `mirror:` block carried at stamp time.

# ── Layer 2: reconciler / reaper / drift alarm state ──────────
# _drift_state: screen_key -> {"since": datetime, "alarm_sent": bool, "escalated": bool}
#   alarm_sent — the warn-level drift alarm has fired this episode (once).
#   escalated  — Layer 3 fail-closed pause has fired this episode (once).
# Persisted to disk so a force-flow restart mid-curfew doesn't reset the drift
# counter to 0 (which would otherwise grant another 1200s grace before
# fail-closed could re-fire — a real, lived exposure window).
_drift_state = {}
_DRIFT_STATE_PATH = os.path.join(
    os.path.expanduser("~"), ".sanctum", "force-flow", "drift_state.json"
)


def _read_text_nofollow(path: Path, encoding: str = "utf-8") -> str:
    """Read a regular file without following a terminal symlink (O_NOFOLLOW)."""
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise OSError(f"refusing non-regular or symlinked file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path), flags)
    with os.fdopen(fd, "r", encoding=encoding) as fh:
        return fh.read()


def _acl_grant_read(path: str, readers) -> None:
    """Give each account in `readers` that exists here a read-only ACL entry on `path`.

    `chmod -h` acts on a symlink itself, never on what it points to. Best-effort: a
    failure is logged and the caller goes on (the heartbeat must never break a tick).
    """
    for user in readers:
        try:
            pwd.getpwnam(user)
        except KeyError:
            continue
        try:
            r = subprocess.run(["/bin/chmod", "-h", "+a", f"user:{user} allow read", path],
                               capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError) as e:
            log.warning(f"heartbeat ACL for {user} not set: {e}")
            continue
        if r.returncode != 0:
            log.warning(f"heartbeat ACL for {user} not set: chmod exit {r.returncode}: {(r.stderr or '').strip()[:200]}")


def _atomic_write_text(path: Path, content: str, *, mode: int = 0o600, allow_target_symlink: bool = False,
                       acl_readers=()) -> None:
    """Atomically write `content` via a 0600 sibling temp file + fsync + replace.

    `acl_readers`: accounts granted read through an ACL entry on the temp file before
    the replace, so the published file never exists without it (see _acl_grant_read)."""
    dest = path.resolve() if allow_target_symlink else path
    if not allow_target_symlink and path.is_symlink():
        raise OSError(f"refusing to write through symlink: {path}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    target_mode = mode
    if allow_target_symlink and dest.exists() and not dest.is_symlink():
        try:
            target_mode = stat.S_IMODE(dest.stat().st_mode) or mode
        except OSError:
            target_mode = mode
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, target_mode)
        if acl_readers:
            _acl_grant_read(tmp_name, acl_readers)
        if not allow_target_symlink and path.is_symlink():
            raise OSError(f"symlink appeared at {path}")
        os.replace(tmp_name, dest)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _drift_state_save():
    """Write _drift_state to disk after every reconciler tick that mutated it.
    Datetimes are serialized as ISO-8601. Best-effort: a write failure does
    not break enforcement — next mutation will retry."""
    try:
        serialized = {
            key: {
                "since": st["since"].isoformat() if isinstance(st.get("since"), datetime) else st.get("since"),
                "alarm_sent": bool(st.get("alarm_sent", False)),
                "escalated": bool(st.get("escalated", False)),
            }
            for key, st in _drift_state.items()
        }
        _atomic_write_text(Path(_DRIFT_STATE_PATH), json.dumps(serialized), mode=0o600)
    except Exception as e:
        log.warning(f"_drift_state_save: {e}")


def _drift_state_load():
    """Restore _drift_state from disk at startup. A drift in progress when
    force-flow died should resume where it left off — the grace timer keeps
    counting across the restart. Best-effort: a parse failure starts clean."""
    try:
        p = Path(_DRIFT_STATE_PATH)
        if not p.exists() and not p.is_symlink():
            return
        raw = json.loads(_read_text_nofollow(p))
        for key, st in raw.items():
            since_str = st.get("since")
            _drift_state[key] = {
                "since": datetime.fromisoformat(since_str) if since_str else datetime.now(),
                "alarm_sent": bool(st.get("alarm_sent", False)),
                "escalated": bool(st.get("escalated", False)),
            }
        if _drift_state:
            log.info(f"_drift_state_load: restored {len(_drift_state)} drift episode(s)")
    except Exception as e:
        log.warning(f"_drift_state_load: {e}")
        _drift_state.clear()
_reaper_last_run = None     # YYYY-MM-DD string of last reaper sweep
DRIFT_ALARM_SECONDS = 120   # alarm parents only after 2 min of persistent drift
REAPER_HOUR = 13            # nightly reaper runs at 13:00 local. Was 12:00 —
# but every curfew (evenings->mornings) is active at 04:00, so every managed
# screen was in _blocked_screens and skipped, and the stale-rule sweep never
# swept anything. Noon is clear of all curfews, so leftover block rules are
# visible and reapable.

# ── Layer 3: fail-closed escalation ───────────────────────────
# When an intended-blocked screen stays observed-NOT-blocked for longer than
# this grace, the reconciler escalates to a full-MAC pause as a last resort.
# CRITICAL: leave time for a passing fault on the box (a stuck rule write) to end
# BEFORE we pause the whole MAC,
# because an Apple TV can also be the HomeKit hub. 1200s = 20 min.
FAIL_CLOSED_GRACE_SECONDS = 1200

# No SSH to the box here: conf-present + dnsmasq-purge
# verify/clean via the bridge encipher policy API (GET /policies, POST /unrules)
# — no box SSH key, no hardcoded box IP, works on any Firewalla model.
# See _firewalla_conf_present / _purge_dnsmasq_residual.

_wake_verified = {}         # target -> {MAC.upper() -> date string}; per-MAC safety-net tracking
_activity_connectors = None  # Lazily constructed LIST of ActivityConnectors
                             # [byte-delta catch-all, content-aware /flows]
#: Per-day, per-member nudge state. Shape:
#:   {"2026-04-20": {"jordan": {"video_streaming": 60, "gaming": 90, ...}}}
#: Values are the highest nudge mark already fired today for that group.
_activity_nudge_marks = {}
#: Per-day, per-member count of divided-attention EPISODES: one per continuous
#: stretch of overlap, not one per tick.
#:   {"2026-04-20": {"jordan": 2}}
_activity_divided_events = {}
#: Per-member OPEN divided-attention episode (activity.thresholds
#: DividedAttentionEpisode). Without it, every ~70 s tick that sees the overlap
#: would go to the parents as a new event.
#: An episode is ONE event and one notice, plus one
#: reminder an hour while it lasts.
#: Keyed by member, NOT by day: an episode that runs past midnight is still
#: the same episode, so the day rollover neither announces nor counts it again.
#:   {"jordan": DividedAttentionEpisode(started, last_active, last_notified)}
_activity_divided_episode = {}
#: Per-day, per-member set of groups that already hit hard_stop today, so
#: we don't re-block every tick.
_activity_hard_stopped = {}
#: SHADOW MODE bookkeeping. While content-aware activity caps run in shadow
#: (config activity_caps_enforce falsy — the DEFAULT), a hit logs ONCE per day
#: what it WOULD have blocked and never actuates _block_services. Kept separate
#: from _activity_hard_stopped so flipping enforcement on mid-day still lets the
#: real block fire (a shadow log must never satisfy the real once-per-day guard).
#:   {"2026-06-27": {("jordan", "social"), ...}}
_activity_shadow_stopped = {}
#: Per-day, per-(member, group) redeemed-credit bonus minutes. When a kid
#: redeems credit against a content-aware category, handle_credit_redeem adds
#: the minutes here and _activity_effective_limits raises that group's cap by
#: the same amount — so the next evaluation tick doesn't immediately re-block a
#: kid who is still over the PRE-bonus cap right after redeem unblocked their
#: devices. Evicted at the day rollover by _activity_reset_state_for.
#:   {"2026-06-27": {("jordan", "social"): 30}}
_activity_bonus_minutes = {}
#: SHADOW earn bookkeeping. While educational-earn / activity-earn
#: run UNARMED, we LOG the reward-minutes we WOULD grant and never write the
#: credits ledger. Keyed by day so a stale would-grant cannot carry overnight.
#:   {"2026-06-27": {("jordan", "educational"): 12, ("jordan", "steps"): 8}}
_activity_earn_shadow = {}
#: SHADOW anti-binge bookkeeping. Per-day, per-(member, group)
#: highest continuous-session level already shadow-logged ("nudge"/"stop"),
#: so a sustained binge does not re-log every tick. Evicted at the rollover.
#:   {"2026-06-27": {("jordan", "video_streaming"): "stop"}}
_activity_binge_shadow = {}
#: SHADOW budget bookkeeping. While per-child cross-device
#: budgets run UNARMED (config budget_enforce falsy — the DEFAULT), an
#: exhausted budget logs ONCE per LOGICAL day (noon boundary, see
#: budgets.logical_day_start) what it would have done and never actuates.
#: Evicted when the logical day rolls (inside _evaluate_budgets).
#:   {"2026-07-17": {"jordan"}}
_budget_shadow_logged = {}
#: The groups that a spent budget closed, for each budget day (its end, a noon).
#: Like _activity_hard_stopped, whose day ends at midnight.
#:   {datetime(2026, 7, 18, 12): {("jordan", "gaming")}}
_budget_stopped = {}
#: Credits that were redeemed for a spent budget.
#:   {datetime(2026, 7, 18, 12): {"jordan": 30}}
_budget_bonus_minutes = {}

# ── Service rules: what holds on a device ─────────────────────
# The firewall keeps no owner for a rule, and each release (/unrules, /unpause) takes
# all of screen-time's rules of a device away. So the engine works out what still
# holds (_service_rules_held) and puts it back (_give_back_service_rules).
#
#: What closes services besides homework time (_homework_mode): the wind-down, a
#: spent limit ("day") and a spent budget. "macs" follows the settings (_closes_on). A
#: device that a parent opened moves to "opened". "lifted": a parent opened the child.
#:   {("budget", "jordan", "gaming"): {"macs": {...}, "opened": set(), "lifted": False,
#:                                     "services": [...], "until": datetime, "expire_at": 1784390400}}
_service_closures = {}
#: Devices whose rules on the firewall may not be right: a release took them away, or
#: the firewall refused. "clear": a rule that is over can still be there.
#:   {"AA:BB:CC:DD:EE:01": {"next": 1784390400.0, "pause": 60, "clear": False}}
_service_rules_due = {}
_service_locks = {}


def _cfg(key, default=None):
    """Safely get a config section, returning default if missing or None.
    YAML parses empty sections (comments only) as None, not {}."""
    val = _config.get(key)
    if val is None:
        return default if default is not None else {}
    return val


def _load_holidays():
    """Load holiday calendar from YAML."""
    global _holidays
    if not HOLIDAYS_PATH.exists():
        log.info("No holidays.yaml found — weekend detection only")
        _holidays = {"holidays": [], "custom": []}
        return
    try:
        loaded = yaml.safe_load(HOLIDAYS_PATH.read_text())
    except Exception as e:
        log.error(f"Failed to parse holidays.yaml: {e}")
        loaded = {}
    if not isinstance(loaded, dict):
        log.error("holidays.yaml loaded data is not a dictionary, using empty configuration")
        loaded = {}
    _holidays = loaded
    n = len(_holidays.get("holidays", [])) + len(_holidays.get("custom", []))
    log.info(f"Holidays loaded: {n} entries")


@lru_cache(maxsize=1024)
def _calendar_day(text):
    """The date of "YYYY-MM-DD". The curfew round asks for each calendar entry many times."""
    return _real_datetime.strptime(text, "%Y-%m-%d").date()


def _holiday_entry(date=None):
    """Return the matching holiday dict for `date`, or None when not a holiday."""
    if date is None:
        date = datetime.now()
    if isinstance(date, _real_datetime):
        date = date.date()
    elif hasattr(date, 'date') and callable(date.date):
        date = date.date()
    if isinstance(date, str):
        date = _real_datetime.strptime(date, "%Y-%m-%d").date()

    # Check ranged holidays. A single-day holiday added via POST /screen/holidays
    # has no "end" key (end defaults to start); guard every field so one
    # malformed entry is skipped (logged) rather than raising and crashing the
    # per-tick enforcement loop (which runs _is_holiday on every member).
    for h in _holidays.get("holidays", []):
        try:
            start = _calendar_day(h["start"])
            end = _calendar_day(h.get("end") or h["start"])
        except (KeyError, ValueError, TypeError):
            log.warning(f"_is_holiday: skipping malformed holiday entry {h!r}")
            continue
        if start <= date <= end:
            return h

    # Check custom one-off dates
    for d in _holidays.get("custom", []):
        try:
            if isinstance(d, str) and _calendar_day(d) == date:
                return {"name": "Custom holiday", "start": d, "end": d}
        except ValueError:
            log.warning(f"_is_holiday: skipping malformed custom date {d!r}")
            continue

    return None


def _is_holiday(date=None):
    """Check if a date falls on a school holiday or custom day off."""
    entry = _holiday_entry(date)
    if entry is None:
        return False, None
    return True, entry.get("name", "Holiday")


def _is_exam_holiday_name(name):
    """True for exam-period calendar entries (English or French).

    Exam days open the afternoon after the exam ends (early wake + exam-focus hold),
    NOT a late holiday bedtime on nights when exams are still ahead.
    """
    text = (name or "").strip().casefold()
    if text in (
        "période d'examens",
        "periode d'examens",
        "exam period",
        "exam week",
        "exams",
    ):
        return True
    return text.startswith("examen ") or text.startswith("exam ")


def _is_exam_holiday_entry(entry):
    """True when a holiday entry is marked kind='exam' or has an exam title."""
    if not isinstance(entry, dict):
        return False
    if str(entry.get("kind") or "").strip().casefold() == "exam":
        return True
    return _is_exam_holiday_name(entry.get("name"))


def _is_holiday_night(dt=None):
    """True if the logical night precedes a true school holiday day off."""
    if dt is None:
        dt = datetime.now()
    # 1. Resolve logical night (matches weekend detection)
    night = dt.date() if dt.hour >= 12 else (dt - _real_timedelta(days=1)).date()
    # 2. Sunday night is a holiday night if Monday (night + 1 day) is off
    next_day = night + _real_timedelta(days=1)
    entry = _holiday_entry(next_day)
    return bool(entry is not None and not _is_exam_holiday_entry(entry))


def _is_holiday_day(dt=None):
    """True when calendar day `dt` is a true day off. Exam days are not."""
    entry = _holiday_entry(dt)
    return bool(entry is not None and not _is_exam_holiday_entry(entry))


def _is_exam_day(dt=None):
    """True when calendar day `dt` falls in an exam-period entry."""
    if dt is None:
        dt = datetime.now()
    entry = _holiday_entry(dt)
    return bool(entry is not None and _is_exam_holiday_entry(entry))


def _is_exam_night(dt=None):
    """True when the logical night precedes an exam-period day (exams still ahead)."""
    if dt is None:
        dt = datetime.now()
    night = dt.date() if dt.hour >= 12 else (dt - _real_timedelta(days=1)).date()
    next_day = night + _real_timedelta(days=1)
    entry = _holiday_entry(next_day)
    return bool(entry is not None and _is_exam_holiday_entry(entry))


def _is_weekend_night(dt=None):
    """Check if this is a weekend NIGHT (Friday or Saturday evening) — by night,
    not by calendar day. Pre-noon hours belong to the night that STARTED the
    prior evening, so Sat 01:00 is still Friday night and Fri 06:00 is a school
    morning (a weekday night), not a weekend one. Safe as long as
    every curfew starts in the evening and ends before noon. By calendar day a
    Saturday-night curfew would end too early on Sunday, and a Friday school
    morning would get the weekend schedule."""
    if dt is None:
        dt = datetime.now()
    night = dt.date() if dt.hour >= 12 else (dt - timedelta(days=1)).date()
    return night.weekday() in (4, 5)  # Fri=4 evening, Sat=5 evening


def _get_effective_schedule(info, dt=None):
    """Resolve the effective curfew/wake times for a family member or screen.

    Supports both new format (schedule dict) and legacy (flat curfew/wake).
    Returns (curfew_str, wake_str, schedule_type).
    schedule_type is one of: 'study', 'weekday', 'weekend', 'holiday',
    'friday', 'saturday', 'sunday', 'legacy'.

    The decision lives in house_schedule. Precedence, highest first:
    study_mode, holiday night, friday/saturday/sunday, weekend night, weekday.
    A day off opens at the holiday wake until that evening's curfew.
    """
    if dt is None:
        dt = datetime.now()
    return house_schedule.effective_schedule(
        info,
        dt,
        _is_holiday_night(dt),
        exam_day=_is_exam_day(dt),
        exam_night=_is_exam_night(dt),
        holiday_day=_is_holiday_day(dt),
    )


def _wake_dt_on(info, day_noon):
    """Wake clock for the calendar day of day_noon, as a datetime that day.

    Read at 06:00: that morning still belongs to the night before. At noon the
    schedule already counts for the night to come. A day without a wake counts
    from 07:00, so that a pause "until the wake" always ends."""
    _, wake_str, _ = _get_effective_schedule(info, day_noon.replace(hour=6))
    wh, wm = _parse_time(wake_str or "07:00")
    return day_noon.replace(hour=wh, minute=wm, second=0, microsecond=0)


def _next_wake_datetime(info, dt):
    """The next wake of this target: today's, or tomorrow's when that is past.

    Each day has a wake of its own. On a Friday night it is the one of
    Saturday. On a Sunday morning, and on the last day off, it is the one of
    the school day: a block that starts now must not reach into that morning.
    """
    noon = dt.replace(hour=12, minute=0, second=0, microsecond=0)
    today = _wake_dt_on(info, noon)
    return today if today > dt else _wake_dt_on(info, noon + timedelta(days=1))


def _hours_close(infos, at):
    """True when the hours of one of these targets keep it closed at that
    moment. This is the rule of the curfew round."""
    for info in infos:
        curfew, wake, _layer = _get_effective_schedule(info, at)
        if curfew and wake and _window_blocks(curfew, wake, at):
            return True
    return False


def _next_change(infos, now, before=None):
    """The next moment when one of these targets closes. When one is closed
    now: the moment when all are open again. None when it does not come before
    `before` (8 days, if not given).

    The hours change only at midnight and at noon. So in each half of a day
    3 moments count: its start, the curfew and the wake.
    """
    limit = before or now + timedelta(days=8)
    was_closed, start = None, now
    while start < limit:
        midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
        end = midnight + timedelta(hours=12 if start.hour < 12 else 24)
        hours = [_get_effective_schedule(info, start)[:2] for info in infos]
        hours = [pair for pair in hours if all(pair)]
        if was_closed is None:
            was_closed = any(_window_blocks(*pair, now) for pair in hours)
        moments = {start}
        for clock in (clock for pair in hours for clock in pair):
            hour, minute = _parse_time(clock)
            moments.add(midnight.replace(hour=hour, minute=minute))
        for at in sorted(moments):
            if now < at < limit and start <= at < end:
                if any(_window_blocks(*pair, at) for pair in hours) != was_closed:
                    return at
        start = end
    return None


def _closes_at(info, now):
    """When this target closes next, if that comes before noon of tomorrow.
    None while its hours keep it closed.

    Never more than 24 hours ahead: the app gets a clock without a day."""
    if _hours_close([info], now):
        return None
    noon = (now + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    return _next_change([info], now, before=min(noon, now + timedelta(hours=24)))


def _next_wake_unix(info, dt=None, buffer_seconds=3600):
    """Unix timestamp of the next wake event for a given target, plus a buffer.

    Used as a TTL fence on Firewalla rules so blocks auto-release if the
    enforcer crashes. Falls back to now+24h+buffer when the target has no
    schedule.
    """
    if dt is None:
        dt = datetime.now()
    try:
        wake_target = _next_wake_datetime(info, dt)
    except Exception:
        wake_target = dt + timedelta(hours=24)
    return int(wake_target.timestamp()) + int(buffer_seconds)


PHONEBOOK_PATH = Path.home() / ".sanctum" / "state" / "phonebook.json"
_phonebook_cache = {"ts": 0.0, "book": {}}

COLUMBO_SCRIPT = Path.home() / ".sanctum" / "bin" / "columbo" / "phonebook.py"
_columbo_nudge = {"ts": 0.0}
_COLUMBO_NUDGE_COOLDOWN_S = 120  # a burst of new devices = one extra pass, not a storm


def _nudge_columbo(reason):
    """Fire-and-forget an immediate columbo pass and bust the phonebook TTL,
    so a just-joined console gets pinned (and therefore curfew-enforced) in
    seconds instead of waiting out columbo's 120s launchd interval. Columbo's
    writes are atomic and single-writer-safe, so an extra overlapping pass is
    harmless. No-op when the script is absent (dev boxes, tests)."""
    now = time.time()
    if now - _columbo_nudge["ts"] < _COLUMBO_NUDGE_COOLDOWN_S:
        return False
    if not COLUMBO_SCRIPT.exists():
        return False
    _columbo_nudge["ts"] = now
    try:
        subprocess.Popen(
            [sys.executable if "homebrew" in sys.executable else "/opt/homebrew/bin/python3",
             str(COLUMBO_SCRIPT)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
    except Exception as e:
        log.warning(f"columbo nudge failed ({reason}): {e}")
        return False
    # ts=0 makes every phonebook read reload from disk until fresh pins land
    # (~20-25s) — a cheap json read per tick, bounded by the next real write.
    _phonebook_cache["ts"] = 0.0
    log.info(f"COLUMBO NUDGE: immediate pass requested — {reason}")
    return True


def _phonebook_load():
    """Refresh (60s TTL) and return the columbo phonebook dict.

    LAST-KNOWN-GOOD: a read/parse failure NEVER discards a previously loaded
    book (to replace it with {} would silently remove every pinned
    console MAC from the enforce/hold/wake sets for the whole failure window:
    too little enforcement at wake boundaries, and a pure-pinned screen loses its
    only unblock path). On failure the stale book is served, a retry happens
    on a short 15s TTL, and the failure onset is tracked so status/alerts can
    surface prolonged blindness. Only a never-loaded cache starts empty."""
    now = time.time()
    ttl = 15 if _phonebook_cache.get("failed_since") else 60
    if now - _phonebook_cache["ts"] > ttl:
        try:
            _phonebook_cache["book"] = json.loads(PHONEBOOK_PATH.read_text())
            if _phonebook_cache.pop("failed_since", None):
                log.info("phonebook read recovered — pins fresh again")
        except Exception as e:
            if not _phonebook_cache.get("failed_since"):
                _phonebook_cache["failed_since"] = now
                log.warning(f"phonebook read failed ({e}) — serving last-known-good "
                            f"pins until it recovers")
        _phonebook_cache["ts"] = now
    return _phonebook_cache["book"]


_MEMBER_PIN_PREV_DAYS = 14  # keep rotated-away MACs enforceable this long


def _phonebook_member_macs(member):
    """Live MACs for a member from the columbo phonebook
    (~/.sanctum/state/phonebook.json). This is what makes curfew survive iOS
    Private Wi-Fi Address rotation: columbo re-pins name->MAC whenever the
    device advertises, so static MAC lists in devices.yaml are only a
    fallback. Keys follow the '<member>_<device>' convention (jordan_iphone,
    taylor_ipad, ...). Cached 60s; missing/corrupt phonebook -> empty set
    (fail-open to the static lists).

    Returns the current pin PLUS previous MACs seen within
    _MEMBER_PIN_PREV_DAYS, mirroring _phonebook_screen_macs: a phone that
    rotates mid-curfew must keep its just-demoted MAC in the enforce set, or
    the wake sweep never unblocks it and it stays paused until a human
    notices. (Older records have no prev key.)"""
    macs = set()
    horizon = time.time() - _MEMBER_PIN_PREV_DAYS * 86400
    for key, rec in _phonebook_load().items():
        if not key.startswith(f"{member.lower()}_") or not isinstance(rec, dict):
            continue
        if rec.get("mac"):
            macs.add(rec["mac"].upper())
        for prev in rec.get("prev") or []:
            if isinstance(prev, dict) and prev.get("mac") \
                    and prev.get("last_seen", 0) >= horizon:
                macs.add(prev["mac"].upper())
    return macs


_SCREEN_PIN_PREV_DAYS = 14  # keep rotated-away MACs enforceable this long


def _phonebook_screen_macs(screen_key):
    """Live MACs for a screen/console from the columbo phonebook's `_screens`
    section (DHCP-hostname-pinned identities — consoles don't advertise mDNS
    device-info, but their lease hostnames are stable: XboxOne, PS5-000A10,
    steamdeck). Columbo re-pins hostname->MAC every pass, so consoles survive
    MAC rotation, extender re-translation, and board swaps without config
    edits. Returns the current pin PLUS previous MACs seen within
    _SCREEN_PIN_PREV_DAYS — wake paths must keep unblocking a rotated-away
    MAC until it ages out, or a rotation mid-curfew strands the old address
    paused forever. Same 60s cache and fail-open-to-static as members."""
    rec = (_phonebook_load().get("_screens") or {}).get(screen_key)
    if not isinstance(rec, dict):
        return set()
    macs = set()
    if rec.get("mac"):
        macs.add(rec["mac"].upper())
    horizon = time.time() - _SCREEN_PIN_PREV_DAYS * 86400
    for prev in rec.get("prev", []):
        if isinstance(prev, dict) and prev.get("mac") \
                and prev.get("last_seen", 0) >= horizon:
            macs.add(prev["mac"].upper())
    return macs


def _screen_enforce_macs(screen_key, screen):
    """The full MAC set enforcement acts on for a screen: the static
    devices.yaml list UNION live phonebook pins. Static entries are the
    floor (never removed by a bad pin); pins are the rotation-following
    ceiling. Sorted for deterministic logs and tests."""
    macs = {m.upper() for m in (screen.get("macs") or [])}
    macs |= _phonebook_screen_macs(screen_key)
    return sorted(macs)


def _fold_label(s):
    """Accent-fold + lowercase a device/host label for comparison."""
    import unicodedata
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().strip()


def _ensure_alias_schema(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS device_aliases ("
        "mac TEXT NOT NULL, alias TEXT NOT NULL, "
        "first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, "
        "PRIMARY KEY (mac, alias))"
    )


# The alias table is read from memory. usage.db is in WAL mode: the last close
# deletes the -wal and -shm files, and the next open makes them again. That is
# 50 KB of new pages and 32 KB written to the SSD for each call. With 1 open per
# MAC, per screen and per host, a house with many devices makes thousands of
# opens per tick: several MB per second, day and night.
_ALIAS_CACHE_S = 300      # a row changed by hand shows within 5 minutes
_ALIAS_REWRITE_S = 3600   # last_seen moves once an hour, not once a tick
_alias_cache = {"db": None, "ts": 0.0, "by_mac": {}}
_alias_written = {}       # (db path, MAC, alias) -> monotonic time of the write


def _remember_alias(mac, alias):
    """Record a display name / hostname for a MAC. Idempotent; never removes."""
    mac = (mac or "").upper()
    alias = (alias or "").strip()
    if not mac or not alias or len(alias) < 2:
        return
    key = (str(DB_PATH), mac, alias)
    # Skip the write only while the table still holds the row. A row that
    # disappeared (another usage.db copied over this one) comes back.
    if (time.monotonic() - _alias_written.get(key, float("-inf")) < _ALIAS_REWRITE_S
            and alias in _aliases_for_mac(mac)):
        return
    now = datetime.now().isoformat()
    try:
        db = sqlite3.connect(str(DB_PATH))
        _ensure_alias_schema(db)
        db.execute(
            "INSERT INTO device_aliases (mac, alias, first_seen, last_seen) "
            "VALUES (?,?,?,?) "
            "ON CONFLICT(mac, alias) DO UPDATE SET last_seen=excluded.last_seen",
            (mac, alias, now, now),
        )
        db.commit()
        db.close()
        _alias_written[key] = time.monotonic()
        _alias_cache["db"] = None   # the next read must see this alias
    except Exception as e:
        log.debug(f"remember_alias {mac}: {e}")


def _aliases_for_mac(mac):
    """All remembered aliases for a MAC (folded set is built by callers)."""
    mac = (mac or "").upper()
    if not mac:
        return []
    if (_alias_cache["db"] != str(DB_PATH)
            or time.monotonic() - _alias_cache["ts"] > _ALIAS_CACHE_S):
        try:
            db = sqlite3.connect(str(DB_PATH))
            _ensure_alias_schema(db)
            rows = db.execute(
                "SELECT mac, alias FROM device_aliases ORDER BY mac, alias"
            ).fetchall()
            db.close()
        except Exception:
            return []
        by_mac = {}
        for row_mac, row_alias in rows:
            if row_alias:
                by_mac.setdefault(row_mac, []).append(row_alias)
        _alias_cache.update(db=str(DB_PATH), ts=time.monotonic(), by_mac=by_mac)
    return list(_alias_cache["by_mac"].get(mac, ()))


def _screen_identity_labels(screen_key, screen=None):
    """All labels that identify a screen: config name, also_known_as,
    hostname_patterns (as plain strings), and remembered aliases of its
    static MACs. Used so a rename (Living Room → Den Room) cannot break
    hostname-based rotation matching."""
    scr = screen if screen is not None else (_cfg("screens") or {}).get(screen_key) or {}
    labels = []
    name = scr.get("name")
    if name:
        labels.append(str(name))
    for a in (scr.get("also_known_as") or []):
        if a:
            labels.append(str(a))
    for pat in (scr.get("hostname_patterns") or []):
        # only non-glob plain tokens help equality matching
        p = str(pat)
        if "*" not in p and "?" not in p and "[" not in p:
            labels.append(p)
    for mac in (scr.get("macs") or []):
        labels.extend(_aliases_for_mac(mac))
    return labels


def _hostname_matches_screen(hostname):
    """Screen key whose identity matches this hostname, else None.

    Match order (any hit wins):
      1. hostname_patterns globs (columbo parity)
      2. equality / substring against screen name + also_known_as + aliases
         of the screen's static MACs (rename-resilient)

    Enforcement itself is still MAC-keyed; this only keeps *rotation pinning*
    and discovery classification attached after a display-name change."""
    if not hostname:
        return None
    import fnmatch
    h = _fold_label(hostname)
    if not h:
        return None
    for skey, scr in (_cfg("screens") or {}).items():
        for pat in (scr.get("hostname_patterns") or []):
            if fnmatch.fnmatch(h, str(pat).lower()):
                return skey
        for label in _screen_identity_labels(skey, scr):
            fl = _fold_label(label)
            if not fl:
                continue
            if h == fl or h in fl or fl in h:
                return skey
    return None


def _flow_host_matches(host, patterns):
    """True if flow DNS host matches any identity pattern (substring).

    Patterns are plain needles (e.g. 'oculus.com'). Leading '*.' is stripped.
    Case-insensitive. Empty host/patterns → False."""
    h = (host or "").lower().rstrip(".")
    if not h or not patterns:
        return False
    for raw in patterns:
        p = str(raw or "").lower().strip()
        if p.startswith("*."):
            p = p[2:]
        p = p.lstrip("*").lstrip(".")
        if not p:
            continue
        if h == p or h.endswith("." + p) or p in h:
            return True
    return False


def _set_columbo_override(mac, name):
    """Persist authoritative Firewalla display name for Columbo (device-canon).

    Columbo ranks override above DHCP/mDNS, so a private-MAC Quest that
    advertises nothing keeps the human name across reboots."""
    mac_l = (mac or "").lower()
    name = (name or "").strip()
    if not mac_l or not name:
        return
    # Live path is the symlink target (~/.sanctum/firewalla/device-canon.json)
    ov_path = Path.home() / ".sanctum" / "state" / "columbo-overrides.json"
    try:
        data = {}
        if ov_path.exists():
            data = json.loads(ov_path.read_text() or "{}") or {}
        if data.get(mac_l) == name:
            return
        data[mac_l] = name
        _atomic_write_text(ov_path, json.dumps(data, indent=4) + "\n",
                           mode=0o644, allow_target_symlink=True)
        log.info(f"Columbo override: {mac_l} → {name}")
    except Exception as e:
        log.warning(f"columbo override write failed ({mac_l}): {e}")


async def _bridge_rename_host(session, mac, name):
    """Best-effort Firewalla display rename via bridge POST /host/:mac/name."""
    mac_u = (mac or "").upper()
    name = (name or "").strip()
    if not mac_u or not name:
        return False
    try:
        result = await _bridge_post(session, f"/host/{mac_u}/name", {"name": name})
        return bool(result)
    except Exception as e:
        log.debug(f"bridge rename {mac_u}: {e}")
        return False


def _mac_is_protected_from_screen_adopt(mac):
    """True if this MAC must never be enrolled as a kid screen.

    A server can open the same web addresses as a console. If it were adopted
    as a screen, the curfew would pause the Mac that runs the curfew.
    Infrastructure prefixes and
    this box's own NICs are not screens — classify them, do not curfew them.
    """
    mac_u = (mac or "").upper()
    if not mac_u or ":" not in mac_u:
        return True
    if mac_u in _SELF_MACS:
        return True
    category, _manu = _classify_mac(mac_u)
    return category == "infrastructure"


# ── Self-advertised identity guard ───────────────────────────────────────────
# The adopter judged a device only by flow hosts and by Firewalla `name` — the
# label this engine and Columbo WRITE — so one wrong adoption became evidence
# for the next. One page load from a game store could enroll a parent's
# laptop as a console and put it under a curfew.
#
# Columbo's phonebook reads what every device says about ITSELF (dhcpName,
# then bonjourName under the same trust rules as its member pins) from the
# Firewalla every 5 min and writes fw-identity.json. A phone, tablet, watch,
# Mac or speaker is never a kid screen, so it is never auto-adopted into one.
# Declining an adoption costs nothing; a wrong adoption curfews an adult's
# laptop. Missing/stale file -> the guard is blind and says so hourly, and
# adoption behaves as before (a stale oracle must not silently stop a rotated
# console from following its curfew). A screen that genuinely IS one of these
# classes opts in with `accepts_classes: [<class>]` in devices.yaml.
FW_IDENTITY_PATH = Path.home() / ".sanctum" / "state" / "fw-identity.json"
FW_IDENTITY_MAX_AGE_S = 3600
_ADOPT_REFUSE_CLASSES = frozenset({"iphone", "ipad", "watch", "mac", "homepod", "sonos"})
_fw_identity_cache = {"mtime": None, "doc": None}
_identity_throttle = {}


def _identity_throttled(key, every_s):
    """True (and stamps) if `key` has not fired within `every_s` seconds."""
    now = time.time()
    if now - _identity_throttle.get(key, 0) < every_s:
        return False
    _identity_throttle[key] = now
    return True


def _fw_identity():
    """(hosts, age_s) from Columbo's fw-identity.json; ({}, None) = blind.

    Blind on anything that is not a well-formed, recent document: unreadable,
    not a JSON object, `hosts` not an object, or a `_generated` that is
    non-finite or in the future (milliseconds, clock skew). Age is the OLDER of
    the stamp and the file mtime, so a stuck writer cannot look fresh forever."""
    import math
    try:
        mtime = FW_IDENTITY_PATH.stat().st_mtime
    except OSError:
        return {}, None
    if _fw_identity_cache["mtime"] != mtime:
        try:
            doc = json.loads(FW_IDENTITY_PATH.read_text())
        except Exception:
            return {}, None
        _fw_identity_cache.update(mtime=mtime, doc=doc)
    doc = _fw_identity_cache["doc"]
    # An EMPTY host map is blind, not "nothing to refuse": a Firewalla read
    # that failed must never look like a fresh oracle.
    if not isinstance(doc, dict) or not isinstance(doc.get("hosts"), dict) \
            or not doc["hosts"]:
        return {}, None
    try:
        generated = float(doc.get("_generated"))
    except (TypeError, ValueError):
        return {}, None
    now = time.time()
    if not math.isfinite(generated) or generated > now + 300:
        return {}, None
    return doc["hosts"], max(now - generated, now - mtime)


def _screen_accepts(scr):
    return {str(c).lower() for c in ((scr or {}).get("accepts_classes") or [])}


def _self_class_refusal(mac, scr):
    """Why this MAC's own advertisement says it is not this screen, else None."""
    hosts, age = _fw_identity()
    if age is None or age > FW_IDENTITY_MAX_AGE_S:
        if _identity_throttled("identity-blind", 3600):
            state = "missing/unreadable" if age is None else f"{age / 60:.0f} min old"
            log.error(
                f"SCREEN IDENTITY GUARD BLIND: {FW_IDENTITY_PATH} is {state} — "
                f"auto-adopt cannot see what devices say they are "
                f"(is haus.sanctum.columbo-phonebook running?)"
            )
        return None
    rec = hosts.get((mac or "").lower())
    if not isinstance(rec, dict):
        return None
    cls = str(rec.get("cls") or "").lower()
    if cls in _ADOPT_REFUSE_CLASSES and cls not in _screen_accepts(scr):
        return f"it self-advertises as {cls} ({rec.get('evidence') or 'no evidence recorded'})"
    return None


def _identity_blind():
    hosts, age = _fw_identity()
    return age is None or age > FW_IDENTITY_MAX_AGE_S


COLUMBO_CORRELATIONS_PATH = Path.home() / ".sanctum" / "state" / "columbo-correlations.json"
COLUMBO_CORRELATIONS_MAX_AGE_S = 7200
_columbo_corr_cache = {"mtime": None, "doc": None}

# Firewalla group names (lowercased) that exempt an unassigned host from the
# curfew stranger auto-pause. Server-side Firewalla/Columbo taxonomy — never
# client-spoofable. Fail-closed: if ANY tag on the host is in _FW_CURFEW_GROUPS
# (including Firewalla's default Quarantine bucket), exemption is refused.
_FW_STRANGER_EXEMPT_GROUPS = frozenset({
    "parents", "adults", "iot", "infra", "tools", "wearables",
})
_FW_CURFEW_GROUPS = frozenset({
    "kids", "children", "console", "tv", "guests", "quarantine", "vr",
})
_FW_TAGS_TTL_S = 300
_FW_TAGS_RETRY_S = 60
_fw_tags_cache = {"ts": 0.0, "last_attempt": 0.0, "id_to_name": {}}

# Grace window holding ONLY the parent alert (never the pause — fail-closed!)
# for a brand-new unnamed private MAC, giving a nudged Columbo phonebook pass
# (~20s) time to resolve a family rotation and auto-unblock silently.
_COLUMBO_GRACE_SECONDS = 45
# Repeat pause alerts for the exact same unreviewed MAC downgrade to info
# within this window (the MAC is still auto-paused on every curfew rejoin).
_STRANGER_ALERT_REPEAT_S = 7 * 86400
_stranger_alert_cache = {}  # MAC_UPPER -> last_alerted_ts (mirrored in usage.db)


def _columbo_correlations():
    """(hosts, age_s) from Columbo's columbo-correlations.json; ({}, None) = unavailable."""
    import math
    try:
        mtime = COLUMBO_CORRELATIONS_PATH.stat().st_mtime
    except OSError:
        return {}, None
    if _columbo_corr_cache["mtime"] != mtime:
        try:
            doc = json.loads(COLUMBO_CORRELATIONS_PATH.read_text())
        except Exception:
            return {}, None
        _columbo_corr_cache.update(mtime=mtime, doc=doc)
    doc = _columbo_corr_cache["doc"]
    if not isinstance(doc, dict) or not isinstance(doc.get("hosts"), dict):
        return {}, None
    try:
        generated = float(doc.get("_generated"))
    except (TypeError, ValueError):
        return {}, None
    now = time.time()
    if not math.isfinite(generated) or generated > now + 300:
        return {}, None
    return doc["hosts"], max(now - generated, now - mtime)


async def _refresh_fw_tags(session):
    """Refresh cached Firewalla tag-uid -> group-name map (5-min TTL, fail-closed)."""
    if session is None:
        return _fw_tags_cache["id_to_name"]
    now = time.time()
    if _fw_tags_cache["id_to_name"] and now - _fw_tags_cache["ts"] < _FW_TAGS_TTL_S:
        return _fw_tags_cache["id_to_name"]
    if not _fw_tags_cache["id_to_name"] and now - _fw_tags_cache.get("last_attempt", 0.0) < _FW_TAGS_RETRY_S:
        return _fw_tags_cache["id_to_name"]
    _fw_tags_cache["last_attempt"] = now
    try:
        data = await _bridge_get(session, "/tags")
        raw_tags = (data or {}).get("tags") if isinstance(data, dict) else None
        if isinstance(raw_tags, dict) and raw_tags:
            mapping = {}
            for uid, info in raw_tags.items():
                if isinstance(info, dict):
                    nm = str(info.get("name") or "").strip()
                    if nm:
                        mapping[str(uid)] = nm
            if mapping:
                _fw_tags_cache["id_to_name"] = mapping
                _fw_tags_cache["ts"] = now
    except Exception as e:
        log.debug(f"fw tags refresh failed (keeping cached): {e}")
    return _fw_tags_cache["id_to_name"]


def _fw_host_group_names(host):
    """Set of human-readable Firewalla group names assigned to `host`."""
    if not isinstance(host, dict):
        return set()
    pol = host.get("policy") or {}
    if not isinstance(pol, dict):
        return set()
    raw_ids = []
    for k in ("tags", "userTags"):
        vals = pol.get(k)
        if isinstance(vals, list):
            raw_ids.extend(str(x) for x in vals)
    id_to_name = _fw_tags_cache.get("id_to_name") or {}
    names = set()
    for tid in raw_ids:
        nm = id_to_name.get(tid)
        if nm:
            names.add(nm)
    return names


def _fw_host_exempt_group(host):
    """Return exempt Firewalla group name if `host` is exclusively in trusted
    non-curfew group(s), else None (fail-closed on Quarantine/child/unknown)."""
    names = _fw_host_group_names(host)
    if not names:
        return None
    lower_map = {n.lower(): n for n in names}
    if any(k in _FW_CURFEW_GROUPS for k in lower_map):
        return None
    for k in sorted(lower_map):
        if k in _FW_STRANGER_EXEMPT_GROUPS:
            return lower_map[k]
    return None


def _columbo_host_lead(mac, host=None):
    """Compact advisory clue string from Columbo + Firewalla for alerts/UI.

    Advisory ONLY — never auto-enrolls or exempts from curfew by itself.
    """
    mac_u = (mac or "").upper()
    mac_l = mac_u.lower()
    parts = []
    if _is_private_mac(mac_u):
        parts.append("private MAC")
    fwi_hosts, fwi_age = _fw_identity()
    if fwi_age is not None and fwi_age <= FW_IDENTITY_MAX_AGE_S:
        fwi = fwi_hosts.get(mac_l)
        if isinstance(fwi, dict):
            lead = (fwi.get("ua_lead") or "").strip()
            if lead:
                parts.append(lead)
            elif fwi.get("cls"):
                parts.append(f"self-adv {fwi['cls']}")
    if host is not None:
        groups = sorted(_fw_host_group_names(host))
        if groups:
            parts.append("FW: " + "/".join(groups))
    corr_hosts, corr_age = _columbo_correlations()
    if corr_age is not None and corr_age <= COLUMBO_CORRELATIONS_MAX_AGE_S:
        crec = corr_hosts.get(mac_l)
        if isinstance(crec, dict) and crec.get("summary"):
            parts.append(crec["summary"])
    return "; ".join(parts)


def _stranger_alert_is_repeat(mac, now):
    """True if a parent was told about this MAC within the last 7 days."""
    mac_u = (mac or "").upper()
    last_ts = _stranger_alert_cache.get(mac_u)
    if last_ts is None:
        try:
            db = sqlite3.connect(str(DB_PATH))
            row = db.execute(
                "SELECT last_alerted_at FROM stranger_alert_history WHERE mac=?",
                (mac_u,),
            ).fetchone()
            db.close()
            if row and row[0]:
                last_ts = float(row[0])
                _stranger_alert_cache[mac_u] = last_ts
        except Exception:
            pass
    return last_ts is not None and (now - last_ts) < _STRANGER_ALERT_REPEAT_S


def _stranger_alert_record(mac, now):
    """Remember that a parent was told about this MAC."""
    mac_u = (mac or "").upper()
    _stranger_alert_cache[mac_u] = now
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.execute(
            "INSERT INTO stranger_alert_history (mac, first_alerted_at, last_alerted_at, alert_count) "
            "VALUES (?, ?, ?, 1) "
            "ON CONFLICT(mac) DO UPDATE SET last_alerted_at=excluded.last_alerted_at, "
            "alert_count=stranger_alert_history.alert_count + 1",
            (mac_u, now, now),
        )
        db.commit()
        db.close()
    except Exception as e:
        log.debug(f"stranger_alert_history write {mac_u}: {e}")


def _stranger_alert_record_and_severity(mac, now_ts=None):
    """Return (severity, is_repeat) for a SUCCESSFUL stranger curfew pause.

    First pause for a MAC (or >7d since last alert) -> ("warn", False):
    reaches Signal + iPhone without piercing DND or blasting Sonos for an
    already-neutralized pause. Repeat pauses of the same unreviewed MAC within
    7 days -> ("info", True): dashboard/log only, zero repeat buzzes.
    Persisted in usage.db so 24h guest_devices expiry never resets alert memory.
    """
    now = time.time() if now_ts is None else now_ts
    is_repeat = _stranger_alert_is_repeat(mac, now)
    if not is_repeat:
        _stranger_alert_record(mac, now)
    return ("info" if is_repeat else "warn"), is_repeat


async def _page_once(session, key, every_s, title, message, severity="warn"):
    """Notify a parent at most once per `every_s` per key — stamped only when
    the page was actually delivered, so a Force Flow outage retries next tick."""
    if time.time() - _identity_throttle.get(key, 0) < every_s:
        return False
    ok = await _notify_parents(session, title, message, severity=severity)
    if ok is not False:
        _identity_throttle[key] = time.time()
    return ok is not False


async def _refused_adoption(session, skey, scr, mac_u, why, signal):
    """A device matched a screen's identity but says it is a phone/Mac/speaker.

    Not enrolled. But the name is the kid's to set (a Deck renamed "iPad" on a
    fresh MAC says "ipad"), so a refusal must not become a silent curfew
    bypass: a device enrolled NOWHERE that hits the screen's
    identity during that screen's curfew is paused exactly like a curfew
    stranger, without a permanent mis-enrollment, and a parent is told once a
    day. A device
    already enrolled elsewhere (a parent's laptop) is only logged."""
    display = (scr or {}).get("name") or skey
    if _identity_throttled(f"refuse:{skey}:{mac_u}", 6 * 3600):
        log.warning(f"SCREEN IDENTITY ADOPT REFUSED {mac_u} → {skey} ({display}): "
                    f"{why}; signal was {signal}")
    if _is_yaml_or_pin_enrolled(mac_u):
        return False
    # Only BEHAVIOUR earns the backstop: a label match is the unreliable signal
    # this guard exists to distrust. A speaker, a phone or a Mac with a stale
    # label would match its old screen, and the backstop would pause a device
    # that is no screen at all. A renamed console still gets
    # caught by what it DOES — its Steam/Nintendo/Oculus flows reach here as
    # "flow_host …"; a speaker named "Living Room Sonos" never will.
    if not str(signal).startswith("flow_host"):
        return False
    paused = False
    if _target_curfew_active(skey) or skey in _blocked_screens:
        paused = await _auto_pause_stranger_curfew(
            session, mac_u, mac_u, "?",
            f"matched {skey} identity during its curfew but not adopted: {why}")
    await _page_once(
        session, f"refuse-page:{skey}:{mac_u}", 86400,
        f"Device looks like {display} but says otherwise",
        f"{mac_u} matched {display} ({signal}), but {why}, so it was NOT added "
        f"to {display}'s curfew."
        + (" It is paused until the curfew ends, like any unknown device." if paused else "")
        + f" If it really is {display}, enroll it on purpose; if it is a family "
          f"device, assign it to its owner.",
        severity="warn")
    return paused


def _audit_screen_self_class():
    """[(skey, MAC, cls, evidence)] for ENROLLED screen MACs whose own
    advertisement contradicts the screen. A bell, never a gavel: removing a
    MAC from a curfew automatically would let a kid rename a console's
    hostname to 'iPhone' and walk out of enforcement. A parent decides."""
    hosts, age = _fw_identity()
    if age is None or age > FW_IDENTITY_MAX_AGE_S:
        return []
    bad = []
    for skey, scr in (_cfg("screens") or {}).items():
        if not isinstance(scr, dict):
            continue
        accepts = _screen_accepts(scr)
        for m in (scr.get("macs") or []):
            rec = hosts.get(str(m).lower())
            if not isinstance(rec, dict):
                continue
            cls = str(rec.get("cls") or "").lower()
            if cls in _ADOPT_REFUSE_CLASSES and cls not in accepts:
                bad.append((skey, str(m).upper(), cls, rec.get("evidence") or ""))
    return bad


_ARTICLE = {"iphone": "an iPhone", "ipad": "an iPad", "watch": "a Watch", "mac": "a Mac",
            "homepod": "a HomePod", "sonos": "a Sonos"}


async def _alert_screen_self_class(session):
    # The guard itself going blind is worth one page per episode, not just a log
    # line: blind means that a parent's laptop can be adopted as a console again.
    if _identity_blind():
        await _page_once(
            session, "identity-blind-page", 7 * 86400,
            "Device identity check is offline",
            f"{FW_IDENTITY_PATH.name} is missing or over an hour old, so screen "
            f"auto-adopt cannot see what devices say they are. Check "
            f"haus.sanctum.columbo-phonebook.", severity="warn")
        return
    _identity_throttle.pop("identity-blind-page", None)   # episode over: re-arm
    for skey, mac, cls, ev in _audit_screen_self_class():
        name = ((_cfg("screens") or {}).get(skey) or {}).get("name") or skey
        if _identity_throttled(f"audit-log:{skey}:{mac}", 86400):
            log.error(
                f"SCREEN IDENTITY CONFLICT: {mac} is enrolled as {skey} ({name}) "
                f"but self-advertises as {cls} ({ev}) — it follows {name}'s curfew")
        # Counter-evidence, not an instruction: a kid can rename a real console
        # "iPhone", so this page must not read as "delete it" (review nit).
        await _page_once(
            session, f"audit:{skey}:{mac}", 86400,
            f"Check a device on {name}'s curfew",
            f"{mac} is enrolled as {name} but currently calls itself "
            f"{_ARTICLE.get(cls, cls)} ({ev}). Names are easy to change, so check "
            f"the hardware before removing it from {name}'s curfew.",
            severity="warn")


async def _adopt_mac_to_screen(session, skey, mac, evidence="", reason=""):
    """Enroll MAC into a screen's static list + Columbo name + optional curfew.

    Used for NIC siblings, flow-based Quest identity, and similar durable
    identity pins. Returns True if the MAC was newly added to the screen.
    """
    mac_u = (mac or "").upper()
    if not mac_u or not skey:
        return False
    if _mac_is_protected_from_screen_adopt(mac_u):
        log.error(
            f"SCREEN IDENTITY ADOPT REFUSED {mac_u} → {skey}: "
            f"infrastructure or enforcement-host MAC "
            f"(never a screen)"
        )
        return False
    screens = _config.setdefault("screens", {}) if _config is not None else {}
    scr = screens.get(skey) or (_cfg("screens") or {}).get(skey) or {}
    if not scr and _config is not None:
        return False
    display = scr.get("name") or skey
    macs = [m.upper() for m in (scr.get("macs") or [])]
    newly = mac_u not in macs

    # A phone / tablet / watch / Mac / speaker is never a kid screen — ask the
    # device, not our own label (see _self_class_refusal).
    if newly:
        why = _self_class_refusal(mac_u, scr)
        if why:
            await _refused_adoption(session, skey, scr, mac_u, why,
                                    reason or evidence or "identity")
            return False

    # Refuse to steal a MAC enrolled under a different yaml slot
    if newly:
        slot = _all_known_macs(_config or {}).get(mac_u)
        if slot and not slot.startswith(f"screens.{skey}"):
            log.info(
                f"screen adopt skip {mac_u} → {skey}: already enrolled at {slot}"
            )
            return False
        macs.append(mac_u)
        scr = dict(scr)
        scr["macs"] = macs
        if _config is not None:
            _config.setdefault("screens", {})[skey] = scr
            try:
                _save_config()
            except Exception as e:
                log.error(f"screen adopt save failed ({skey}/{mac_u}): {e}")
                return False
        _known_macs.add(mac_u)

    _remember_alias(mac_u, display)
    if evidence and evidence not in (display, mac_u):
        _remember_alias(mac_u, str(evidence)[:80])
    _set_columbo_override(mac_u, display)
    await _bridge_rename_host(session, mac_u, display)

    if mac_u in _discovered_devices:
        _discovered_devices[mac_u]["name"] = display
        if skey == "meta_quest" or "quest" in skey:
            _discovered_devices[mac_u]["category"] = "vr"
            _discovered_devices[mac_u]["manufacturer"] = "Meta Quest"

    # Drop stranger-guest state so curfew guest path does not re-pause an
    # enrolled screen as an "unknown friend".
    for gkey in (mac_u, mac_u.lower()):
        if gkey in _guest_devices:
            gi = _guest_devices.pop(gkey, None) or {}
            if gi.get("auto_paused_curfew"):
                await _unblock_mac(session, mac_u, f"screen adopt clear guest: {skey}")
            try:
                _persist_remove_guest(mac_u)
            except Exception:
                pass

    if newly:
        log.warning(
            f"SCREEN IDENTITY ADOPT: {mac_u} → {skey} ({display}) "
            f"via {reason or evidence or 'identity'}"
        )
        await _notify_parents(
            session,
            f"Device identified: {display}",
            f"{mac_u} tagged as {display}"
            + (f" (signal: {evidence})" if evidence else "")
            + f". Now follows that screen's curfew.",
            severity="info",
        )
        if _target_curfew_active(skey) or skey in _blocked_screens:
            await _block_mac(session, mac_u, f"curfew ({skey} identity-adopt)")
            log.warning(
                f"SCREEN IDENTITY {mac_u} adopted during active '{skey}' "
                f"curfew — paused immediately"
            )
    return newly


def _mac_matches_oui_prefixes(mac, prefixes):
    """True if MAC starts with any configured OUI prefix (AA:BB:CC form)."""
    mac_u = (mac or "").upper()
    if not mac_u or not prefixes:
        return False
    for raw in prefixes:
        p = str(raw or "").upper().replace("-", ":").strip()
        if not p:
            continue
        if mac_u.startswith(p):
            return True
        p_hex = p.replace(":", "")
        if len(p_hex) >= 6 and mac_u.replace(":", "").startswith(p_hex[:6]):
            return True
    return False


def _screens_matching_identity(mac="", hostname="", vendor="", flow_host=""):
    """[(score, skey, scr), …] for screens that claim this signal, best first."""
    mac_u = (mac or "").upper()
    host_l = (hostname or "").strip()
    vend_l = (vendor or "").lower()
    flow_l = (flow_host or "").lower()
    host_key = _hostname_matches_screen(host_l) if host_l else None
    out = []
    for skey, scr in (_cfg("screens") or {}).items():
        if not isinstance(scr, dict):
            continue
        score = 0
        if host_key == skey:
            score += 100
        pats = scr.get("flow_host_patterns") or []
        if flow_l and pats and _flow_host_matches(flow_l, pats):
            score += 50
        if mac_u and _mac_matches_oui_prefixes(mac_u, scr.get("oui_prefixes") or []):
            score += 40
        for tok in (scr.get("vendor_tokens") or []):
            if vend_l and str(tok).lower() in vend_l:
                score += 30
        if score:
            out.append((score, skey, scr))
    out.sort(key=lambda t: (-t[0], t[1]))
    return out


def _resolve_identity_screen(matches, mac, hostname=""):
    """Pick one screen among identity matches (handles 2× Switch).

    Priority:
      1. Already enrolled on a matching screen
      2. hostname_patterns exclusive hit
      3. NIC sibling of an enrolled MAC on a matching screen
      4. Unfilled matching screen (empty macs) — Switch 2 slot first-fill
      5. Sole matching screen (Steam Deck / Quest)
      6. None if multi-filled ambiguous (log; parent assigns)
    """
    if not matches:
        return None
    mac_u = (mac or "").upper()
    for _score, skey, scr in matches:
        enrolled = {m.upper() for m in (scr.get("macs") or [])}
        if mac_u and mac_u in enrolled:
            return skey
    if hostname:
        hit = _hostname_matches_screen(hostname)
        if hit and any(skey == hit for _s, skey, _scr in matches):
            return hit
    if mac_u:
        sib = _screen_for_nic_sibling(mac_u)
        if sib and any(skey == sib for _s, skey, _scr in matches):
            return sib
    unfilled = [
        (skey, scr) for _s, skey, scr in matches
        if not (scr.get("macs") or [])
    ]
    if unfilled:
        return sorted(unfilled, key=lambda t: t[0])[0][0]
    if len(matches) == 1:
        return matches[0][1]
    return None


async def _refresh_or_adopt_screen(session, skey, scr, mac, evidence, reason):
    """Refresh Columbo name if enrolled; else adopt. Returns True if newly adopted."""
    mac_u = (mac or "").upper()
    display = (scr or {}).get("name") or skey
    if mac_u in _screen_enforce_macs(skey, scr or {}):
        _set_columbo_override(mac_u, display)
        # Each rename makes the firewall read its whole list of devices, and this runs
        # every round: only a name that differs is worth it.
        shown = next((str(h.get("name") or "").strip() for h in _all_hosts_cache
                      if str(h.get("mac") or "").upper() == mac_u), None)
        if shown != display:
            await _bridge_rename_host(session, mac_u, display)
        if mac_u in _discovered_devices:
            _discovered_devices[mac_u]["name"] = display
        return False
    return await _adopt_mac_to_screen(
        session, skey, mac_u, evidence=evidence, reason=reason,
    )


async def _scan_flow_screen_identity(session):
    """Re-identify screens by distinctive outbound DNS hosts.

    Meta Quest private MACs, Steam Deck, and Switches often lack a stable
    DHCP name; graph.oculus.com / steampowered.com / nintendo.net on a flow
    are reliable adoption signals. Multi-Switch ambiguity is resolved by
    _resolve_identity_screen (empty slot → Switch 2).
    """
    raw = await _activity_fetch_flows()
    flows = raw
    if isinstance(raw, dict):
        flows = raw.get("flows") or raw.get("data") or []
        if isinstance(flows, dict):
            flows = flows.get("flows") or []
    if not isinstance(flows, list) or not flows:
        return 0

    adopted = 0
    seen = set()
    for f in flows:
        if not isinstance(f, dict):
            continue
        host = f.get("host") or ""
        mac = (f.get("device") or f.get("mac") or "").upper()
        if not mac or ":" not in mac or not host:
            continue
        if mac in seen:
            continue
        if _mac_is_protected_from_screen_adopt(mac):
            continue
        matches = _screens_matching_identity(mac=mac, flow_host=host)
        matches = [m for m in matches if m[0] >= 50]
        if not matches:
            continue
        skey = _resolve_identity_screen(matches, mac, hostname="")
        if not skey:
            if len(matches) > 1:
                log.warning(
                    f"AMBIGUOUS flow identity {mac} host={host}: "
                    f"{[m[1] for m in matches]} — not auto-adopting"
                )
            continue
        seen.add(mac)
        scr = (_cfg("screens") or {}).get(skey) or {}
        if await _refresh_or_adopt_screen(
            session, skey, scr, mac, evidence=host,
            reason=f"flow_host {host}",
        ):
            adopted += 1
    if adopted:
        log.info(f"flow screen identity: adopted {adopted} MAC(s)")
    return adopted



def _enrolled_display_name(mac):
    """Authoritative display name for a MAC from devices.yaml, or None."""
    mac_u = (mac or "").upper()
    if not mac_u:
        return None
    for sk, scr in (_cfg("screens") or {}).items():
        if not isinstance(scr, dict):
            continue
        if mac_u in {m.upper() for m in (scr.get("macs") or []) if m}:
            return scr.get("name") or sk
    for member, info in (_cfg("family") or {}).items():
        if not isinstance(info, dict):
            continue
        if (info.get("phone_mac") or "").upper() == mac_u:
            for d in info.get("personal_devices") or []:
                if (d.get("mac") or "").upper() == mac_u and d.get("name"):
                    return d["name"]
            return f"{str(member).title()}'s phone"
        for d in info.get("personal_devices") or []:
            if (d.get("mac") or "").upper() == mac_u:
                return d.get("name") or f"{member} device"
    for slug, dev in (_cfg("shared_devices") or {}).items():
        if isinstance(dev, dict) and (dev.get("mac") or "").upper() == mac_u:
            return dev.get("name") or slug
    return None


async def _reconcile_enrolled_labels(session, hosts):
    """Force Firewalla + Columbo labels to match devices.yaml for enrolled MACs.

    Runs every discovery tick so a bad DHCP/Bonjour name cannot stick on a
    device Sanctum already owns (the Apple-TV-as-phone class of bug).
    """
    if not hosts:
        return 0
    fixed = 0
    for h in hosts:
        if not isinstance(h, dict):
            continue
        mac = (h.get("mac") or "").upper()
        if not mac:
            continue
        want = _enrolled_display_name(mac)
        if not want:
            continue
        vendor = h.get("macVendor") or h.get("vendor") or h.get("nicVendor") or ""
        if _vendor_label_lie(want, vendor):
            # Columbo names this NIC. Painting the enrollment back would show a
            # Sonos as an Apple TV. The MAC stays enrolled.
            log.warning(
                f"LABEL RECONCILE SKIP: {mac} enrollment {want!r} "
                f"contradicts NIC {vendor!r}"
            )
            continue
        have = (h.get("name") or "").strip()
        if have == want:
            # still refresh canon
            _set_columbo_override(mac, want)
            continue
        _set_columbo_override(mac, want)
        ok = await _bridge_rename_host(session, mac, want)
        if ok:
            fixed += 1
            log.info(f"LABEL RECONCILE: {mac} {have!r} → {want!r}")
            if mac in _discovered_devices:
                _discovered_devices[mac]["name"] = want
    if fixed:
        log.info(f"enrolled label reconcile: {fixed} rename(s)")
    return fixed


async def _scan_host_screen_identity(session, hosts):
    """Re-identify screens by hostname, OUI, and vendor on the live host list.

    Catches Steam Deck (Valve OUI / steamdeck hostname) and Switches
    (Nintendo OUI / switch hostname) even with no recent distinctive flow.
    """
    if not hosts:
        return 0
    adopted = 0
    for h in hosts:
        if not isinstance(h, dict):
            continue
        mac = (h.get("mac") or "").upper()
        if not mac or ":" not in mac:
            continue
        if _mac_is_protected_from_screen_adopt(mac):
            continue
        hostname = (h.get("name") or "").strip()
        vendor = (
            h.get("macVendor") or h.get("vendor") or h.get("nicVendor") or ""
        )
        matches = _screens_matching_identity(
            mac=mac, hostname=hostname, vendor=vendor,
        )
        if not matches:
            continue
        skey = _resolve_identity_screen(matches, mac, hostname=hostname)
        if not skey:
            if len(matches) > 1:
                log.warning(
                    f"AMBIGUOUS host identity {mac} name={hostname!r}: "
                    f"{[m[1] for m in matches]} — not auto-adopting"
                )
            continue
        scr = (_cfg("screens") or {}).get(skey) or {}
        evidence = hostname or vendor or mac[:8]
        if await _refresh_or_adopt_screen(
            session, skey, scr, mac, evidence=evidence,
            reason="host/oui identity",
        ):
            adopted += 1
    if adopted:
        log.info(f"host screen identity: adopted {adopted} MAC(s)")
    return adopted




def _is_known_mac(mac):
    """Config-known OR phonebook-pinned. The static _known_macs set is built
    at config load; columbo pins land between loads, and a freshly-rotated
    family MAC must not be treated as a stranger (unknown-device-during-
    curfew would auto-pause it under the wrong label).

    Horizon-aware: screen pins count only within the
    enforce horizon (_phonebook_screen_macs applies it), and member pins only
    if confirmed within 30 days — a MAC outside every enforce set must NOT
    stay whitelisted from the stranger backstop forever."""
    mac = mac.upper()
    if mac in _known_macs:
        return True
    book = _phonebook_load()
    for key in (book.get("_screens") or {}):
        if mac in _phonebook_screen_macs(key):
            return True
    member_horizon = time.time() - 30 * 86400
    prev_horizon = time.time() - _MEMBER_PIN_PREV_DAYS * 86400
    for key, rec in book.items():
        if key.startswith("_") or not isinstance(rec, dict):
            continue
        if (rec.get("mac") or "").upper() == mac \
                and rec.get("last_confirmed", 0) >= member_horizon:
            return True
        for prev in rec.get("prev") or []:
            if isinstance(prev, dict) and (prev.get("mac") or "").upper() == mac \
                    and prev.get("last_seen", 0) >= prev_horizon:
                return True
    return False


def _schedule_hash(info):
    """sha256 hex of a target's schedule CONFIG (for the mirror registry).

    Hashes the full 4-layer `schedule` dict (weekday/weekend/holiday/
    study_mode) as sorted-keys JSON — NOT the day-resolved effective times,
    which flip every weekend and would false-alarm staleness. Legacy flat
    format hashes its {curfew, wake} pair. Any layer edit changes the hash,
    which is exactly the moment a platform-native mirror (Apple Downtime,
    Switch/Quest/Steam family apps) stops matching what we enforce.

    Works on both PyYAML-loaded plain dicts (_config) and ruamel round-trip
    trees (the yaml-write pipeline): CommentedMap/ScalarString are dict/str
    subclasses, so the canonical JSON is identical from either reader.
    default=str covers date objects from unquoted YAML dates.
    """
    sched = info.get("schedule")
    if sched:
        payload = sched
    else:
        payload = {"curfew": info.get("curfew", ""), "wake": info.get("wake", "")}
    canon = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def _load_config():
    """Load device registry from YAML."""
    global _config, _known_macs, _schedule_hashes
    if not DEVICES_PATH.exists():
        log.error(f"Device registry not found: {DEVICES_PATH}")
        return
    _config = yaml.safe_load(DEVICES_PATH.read_text()) or {}

    # A MAC may belong to exactly ONE enforcement target. Screens win over
    # shared_devices; see _dedupe_shared_against_screens for why a duplicate is
    # actively harmful rather than merely untidy. Runs before _known_macs is
    # built so the rest of load sees the deduped tree.
    try:
        _dedupe_shared_against_screens()
    except Exception as e:
        log.error(f"shared/screen dedupe skipped: {e}")

    # Build set of all known MACs
    _known_macs = set()
    for member, info in _cfg("family").items():
        for dev in info.get("personal_devices", []):
            _known_macs.add(dev["mac"].upper())
        phone = info.get("phone_mac", "")
        if phone:
            _known_macs.add(phone.upper())
    for dev_info in _cfg("shared_devices").values():
        _known_macs.add(dev_info["mac"].upper())
    for screen in _cfg("screens").values():
        for mac in screen.get("macs", []):
            _known_macs.add(mac.upper())

    # Per-target schedule hashes, stored at config load — the
    # current-side of the mirror-staleness comparison in /screen/status.
    _schedule_hashes = {}
    for member, info in _cfg("family").items():
        _schedule_hashes[member] = _schedule_hash(info)
    for key, screen in _cfg("screens").items():
        _schedule_hashes[key] = _schedule_hash(screen)

    # A limit with a mistake closes nothing. Say it here, 1 time, and not in each round.
    for member, info in _cfg("family").items():
        limits = info.get("activity_limits")
        if limits and not isinstance(limits, dict):
            log.warning(f"activity_limits of {member} closes nothing, because it is no table: {limits!r}")
        for group, row in limits.items() if isinstance(limits, dict) else ():
            has_cap = not isinstance(row, dict) or row.get("hard_stop_at") or row.get("daily_minutes")
            if group != "divided_attention" and has_cap and _activity_cap_minutes(row) is None:
                log.warning(f"activity_limits of {member}: {group} closes nothing, "
                            f"because it is no number of minutes: {row!r}")

    n_family = len(_cfg("family"))
    n_shared = len(_cfg("shared_devices"))
    n_screens = len(_cfg("screens"))
    log.info(f"Registry loaded: {n_family} members, {n_shared} shared devices, {n_screens} screens, {len(_known_macs)} known MACs")
    # Seed Columbo overrides for screens with static MACs (Quest private MAC
    # has no DHCP name — override is the only durable FW display name).
    try:
        for skey, scr in (_config.get("screens") or {}).items():
            disp = (scr or {}).get("name") or skey
            for m in (scr or {}).get("macs") or []:
                if m:
                    _set_columbo_override(m, disp)
    except Exception as e:
        log.debug(f"seed columbo overrides: {e}")


def _save_config():
    """Persist device registry back to YAML atomically (preserving target symlink if any)."""
    payload = yaml.dump(_config, default_flow_style=False, sort_keys=False, allow_unicode=True)
    _atomic_write_text(DEVICES_PATH, payload, mode=0o600, allow_target_symlink=True)
    log.info("Device registry saved to disk")


def _init_db():
    """Create usage tracking database with private 0600 permissions."""
    if DB_PATH.is_symlink():
        raise RuntimeError(f"Refusing to open symlinked database path: {DB_PATH}")
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(DB_PATH))
    try:
        os.chmod(DB_PATH, 0o600)
    except OSError:
        pass
    db.execute("PRAGMA journal_mode=WAL;")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS presence_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            member TEXT NOT NULL,
            online BOOLEAN NOT NULL
        );
        CREATE TABLE IF NOT EXISTS paused_macs (
            -- Ledger of MACs THIS ENGINE has paused and not yet verifiably
            -- unpaused. Wake/override paths unblock the
            -- currently-resolvable enforce set; this ledger is what lets the
            -- orphan sweep release MACs that have since rotated away, aged
            -- out of the phonebook, or been evicted from a pin's history —
            -- box pauses have no expiry, so without this a forgotten MAC
            -- stayed blocked forever. Only ever contains our own pauses, so
            -- sweeping it can never release a parent's Firewalla-app block.
            mac TEXT PRIMARY KEY,
            target TEXT,
            reason TEXT,
            paused_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS enforcement_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            target TEXT NOT NULL,
            action TEXT NOT NULL,
            reason TEXT NOT NULL,
            macs TEXT
        );
        CREATE TABLE IF NOT EXISTS device_activity (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            mac TEXT NOT NULL,
            device_name TEXT,
            owner TEXT,
            online BOOLEAN NOT NULL
        );
        CREATE TABLE IF NOT EXISTS discovery_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            mac TEXT NOT NULL,
            name TEXT,
            category TEXT,
            manufacturer TEXT,
            auto_action TEXT
        );
        -- Former/current display names + hostnames for a MAC. Renames (Firewalla
        -- app, AirPlay, DHCP) must NOT circumvent curfew: enforcement is
        -- MAC-keyed; aliases keep rotation matching + human labels working.
        CREATE TABLE IF NOT EXISTS device_aliases (
            mac TEXT NOT NULL,
            alias TEXT NOT NULL,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            PRIMARY KEY (mac, alias)
        );
        CREATE TABLE IF NOT EXISTS credits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            member TEXT NOT NULL,
            reason TEXT NOT NULL,
            minutes INTEGER NOT NULL,
            granted_by TEXT DEFAULT 'parent',
            redeemed BOOLEAN DEFAULT 0,
            redeemed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS guest_devices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mac TEXT NOT NULL UNIQUE,
            name TEXT,
            ip TEXT,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            auto_paused_curfew BOOLEAN DEFAULT 0,
            parent_approved BOOLEAN DEFAULT 0,
            unpaused_at TEXT
        );
        CREATE TABLE IF NOT EXISTS stranger_alert_history (
            mac TEXT PRIMARY KEY,
            first_alerted_at REAL NOT NULL,
            last_alerted_at REAL NOT NULL,
            alert_count INTEGER DEFAULT 1
        );
        CREATE INDEX IF NOT EXISTS idx_presence_ts ON presence_log(timestamp);
        CREATE INDEX IF NOT EXISTS idx_enforce_ts ON enforcement_log(timestamp);
        CREATE INDEX IF NOT EXISTS idx_activity_ts ON device_activity(timestamp);
        CREATE INDEX IF NOT EXISTS idx_discovery_ts ON discovery_log(timestamp);
        CREATE INDEX IF NOT EXISTS idx_credits_member ON credits(member);
        CREATE TABLE IF NOT EXISTS blocked_state (
            target TEXT PRIMARY KEY,
            category TEXT NOT NULL,
            blocked_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS overrides (
            target TEXT PRIMARY KEY,
            expires_at TEXT NOT NULL
        );
    """)
    db.executescript(_ACTIVITY_SCHEMA_SQL)
    holds.init_schema(db)  # v4 holds + audit_log tables (idempotent)
    # Paired device agents (sha256 of the agent token only — the
    # raw token is returned exactly once at register and never stored).
    db.executescript("""
        CREATE TABLE IF NOT EXISTS agent_devices (
            device TEXT PRIMARY KEY,
            platform TEXT,
            token_sha256 TEXT NOT NULL,
            created_at TEXT NOT NULL,
            last_seen TEXT
        );
        CREATE TABLE IF NOT EXISTS apple_agent_state (
            device TEXT PRIMARY KEY,
            shielded INTEGER,
            authorization TEXT,
            apns_token TEXT,
            apns_env TEXT,
            last_push_id TEXT,
            last_push_sent_at TEXT,
            last_push_acked_id TEXT,
            last_push_acked_at TEXT,
            last_source TEXT,
            schedule_count INTEGER,
            app_version TEXT,
            reported_at TEXT
        );
    """)
    for col, col_type in [
        ("apns_token", "TEXT"),
        ("apns_env", "TEXT"),
        ("last_push_id", "TEXT"),
        ("last_push_sent_at", "TEXT"),
        ("last_push_acked_id", "TEXT"),
        ("last_push_acked_at", "TEXT"),
        ("last_source", "TEXT"),
        ("schedule_count", "INTEGER"),
        ("app_version", "TEXT"),
    ]:
        try:
            db.execute(f"ALTER TABLE apple_agent_state ADD COLUMN {col} {col_type}")
            db.commit()
        except sqlite3.OperationalError:
            pass  # already exists
    for col, col_type in [("ip", "TEXT"), ("auto_paused_curfew", "BOOLEAN DEFAULT 0"), ("unpaused_at", "TEXT")]:
        try:
            db.execute(f"ALTER TABLE guest_devices ADD COLUMN {col} {col_type}")
            db.commit()
        except sqlite3.OperationalError:
            pass # already exists
    try:
        db.execute("ALTER TABLE overrides ADD COLUMN kind TEXT")
        db.commit()
    except sqlite3.OperationalError:
        pass  # already exists
    db.close()


def _persist_block(target, category):
    """Record that a target is blocked (survives restarts)."""
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.execute(
            "INSERT OR REPLACE INTO blocked_state (target, category, blocked_at) VALUES (?,?,?)",
            (target, category, datetime.now().isoformat()))
        db.commit()
        db.close()
    except Exception as e:
        log.error(f"persist_block DB: {e}")


def _persist_unblock(target):
    """Remove a target from persisted blocked state."""
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.execute("DELETE FROM blocked_state WHERE target=?", (target,))
        db.commit()
        db.close()
    except Exception as e:
        log.error(f"persist_unblock DB: {e}")


def _persist_override(target, expires_at: datetime, kind: str = "minutes"):
    """Record an override/unblock in DB (survives restarts).

    kind "until" is a parent clock-time grant. Anything else, including the
    default, is a minute grant and restores under the 120-minute ceiling.
    """
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.execute(
            "INSERT OR REPLACE INTO overrides (target, expires_at, kind) VALUES (?,?,?)",
            (target, expires_at.isoformat(), kind))
        db.commit()
        db.close()
    except Exception as e:
        log.error(f"persist_override DB: {e}")


def _persist_remove_override(target):
    """Remove an override from DB."""
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.execute("DELETE FROM overrides WHERE target=?", (target,))
        db.commit()
        db.close()
    except Exception as e:
        log.error(f"persist_remove_override DB: {e}")


# ── v4 Holds (holds.py integration) ───────────────────────────
# The `holds` table is the single source of truth for WHY a target is held
# and until WHEN. Every put/release below ALSO dual-writes the v3
# `blocked_state` row so a rollback to the old binary restores the same view
# (for a safe rollback: the old code reads blocked_state).

_HOLD_PRIORITY = ("manual", "pause", "homework", "curfew")  # surfaced order
_PIN_KINDS = ("manual", "pause")  # parent-pinned kinds the wake branches honor
# via the _manual_blocks mirror — a paused target must survive the wake
# branches exactly like a manual Block Now until its expiry reaps it.


def _next_wake_dt(target, dt=None):
    """Next wake datetime for a target key (logical-night aware through
    _get_effective_schedule: pre-wake hours resolve to today's wake, post-wake
    hours to tomorrow's). 'shared' takes the LATEST wake across children —
    shared devices unblock only when NO child curfew remains. Fallback on any
    doubt: now+24h (fail-open; the worst case is extra screen time, never a
    sticky block)."""
    if dt is None:
        dt = datetime.now()

    def _wake_for(info):
        return _next_wake_datetime(info, dt)

    try:
        if target == "shared":
            wakes = [_wake_for(info) for _m, info in _cfg("family").items()
                     if info.get("role") == "child"]
            if wakes:
                return max(wakes)
        elif target in _cfg("screens"):
            return _wake_for(_cfg("screens")[target])
        elif target in _cfg("family"):
            return _wake_for(_cfg("family")[target])
    except Exception as e:
        log.warning(f"_next_wake_dt({target}): {e} — falling back to +24h")
    return dt + timedelta(hours=24)


def _children():
    """The settings of each child. The shared devices close with any of them."""
    return [info for info in _cfg("family").values() if info.get("role") == "child"]


def _shared_opens_at(now):
    """When the shared devices open again: as soon as no child is in a curfew,
    which is the rule of the curfew round.

    `_next_wake_dt("shared")` is the end of a parent's block. It waits for every
    child, also for one who is awake already and next opens tomorrow."""
    try:
        children = _children()
        opens = _next_change(children, now) if _hours_close(children, now) else None
        if opens:
            return opens
    except Exception as e:
        log.warning(f"_shared_opens_at: {e}")
    return _next_wake_dt("shared", now)


def _curfew_fields(target, info, now):
    """The hours of a child or a screen, as the parents' screens show them.

    `curfew` and `wake` are 1 pair: the curfew that runs, or the next one when
    it comes before noon of tomorrow, and the clock when it ends. Both are None
    when none comes. `next_wake` is a full time: in a curfew its end, else the
    end of a block "until the wake".
    """
    fields = {
        "curfew": None, "wake": None, "next_wake": _next_wake_dt(target, now).isoformat(),
        "schedule_type": None, "curfew_active": False, "minutes_until_curfew": 0,
    }
    try:
        curfew, wake, fields["schedule_type"] = _get_effective_schedule(info, now)
        active = bool(curfew and wake) and _is_curfew_active(curfew, wake)
        closes = None if active else _closes_at(info, now)
        opens = _next_change([info], closes or now) if active or closes else None
        if active:
            fields.update(curfew=_public_clock(curfew), curfew_active=True)
            if opens:
                fields["next_wake"] = opens.isoformat()
        elif closes:
            fields.update(curfew=f"{closes:%H:%M}",
                          minutes_until_curfew=round((closes - now).total_seconds() / 60, 1))
        if opens:
            fields["wake"] = f"{opens:%H:%M}"
    except (TypeError, ValueError, AttributeError) as e:
        log.error(f"hours of {target}: {e}")
    return fields


def _v3_blocked_category(target, kind):
    """The category the v3 binary wrote to blocked_state for this hold —
    the dual-write keeps rollback safe (old code reads blocked_state and maps
    'manual' back into its own _manual_blocks)."""
    if kind != "curfew":
        return "manual"
    if target == "shared":
        return "shared"
    if target in _cfg("screens"):
        return "screen"
    return "personal"


def _recompute_pin_mirror(target, target_holds):
    """Recompute the _manual_blocks mirror entry for a target from its hold
    rows: the TOP-PRIORITY pin's expiry owns the value (manual > pause), so
    pausing an already-manually-blocked target never shortens the mirrored
    expiry. No pin among the rows → entry removed.
    Callers decide which rows to pass (active-only for set/release; restore
    passes expired pins too — flags reflect box-side truth until the
    first-tick reaper resolves them)."""
    pins = [h for h in target_holds if h.kind in _PIN_KINDS]
    if pins:
        top_pin = min(pins, key=lambda h: _HOLD_PRIORITY.index(h.kind))
        _manual_blocks[target] = top_pin.expires_at
    else:
        _manual_blocks.pop(target, None)


def _hold_set(target, kind, reason, created_by, minutes=None):
    """Create/refresh a hold; returns the ISO expires_at (None for curfew).

    Expiry policy (v4 doctrine — nothing indefinite): explicit positive
    `minutes` wins; otherwise (None or 'wake') a non-curfew hold defaults to
    the target's next wake. kind='curfew' is schedule-owned (expires_at NULL).
    Side effects: _manual_blocks mirror (pin kinds 'manual'/'pause',
    recomputed priority-correctly across coexisting pins) + v3 blocked_state
    dual-write.
    """
    now = datetime.now()
    if kind == "curfew":
        expires_at = None
    elif (isinstance(minutes, (int, float)) and not isinstance(minutes, bool)
          and minutes > 0):
        expires_at = (now + timedelta(minutes=minutes)).isoformat()
    else:
        expires_at = _next_wake_dt(target, now).isoformat()
    hold = holds.Hold(target=target, kind=kind, reason=reason,
                      created_by=created_by, created_at=now.isoformat(),
                      expires_at=expires_at)
    mirror_synced = False
    try:
        db = sqlite3.connect(str(DB_PATH))
        holds.put_hold(db, hold)
        if kind in _PIN_KINDS:
            _recompute_pin_mirror(
                target, holds.active_holds(db, now, target=target))
            mirror_synced = True
        db.close()
    except Exception as e:
        log.error(f"hold_set DB ({target}/{kind}): {e}")
    if kind in _PIN_KINDS and not mirror_synced:
        # DB write failed — the pin must still pin (the wake branches honor
        # the mirror even when the row didn't land; fail toward enforcing
        # the parent's action, never toward silently dropping it).
        _manual_blocks[target] = expires_at
    _persist_block(target, _v3_blocked_category(target, kind))
    return expires_at


def _hold_release(target, kind):
    """Release one hold, recompute the pin mirror from whatever pin holds
    remain, and recompute the v3 blocked_state dual-write from the remaining
    active holds (none left → row deleted, exactly what _persist_unblock did).
    Returns True when a hold row was actually removed."""
    removed = False
    remaining = []
    try:
        db = sqlite3.connect(str(DB_PATH))
        removed = holds.release_hold(db, target, kind)
        remaining = holds.active_holds(db, datetime.now(), target=target)
        db.close()
    except Exception as e:
        log.error(f"hold_release DB ({target}/{kind}): {e}")
    _recompute_pin_mirror(target, remaining)
    if remaining:
        top = min(remaining, key=lambda h: _HOLD_PRIORITY.index(h.kind))
        _persist_block(target, _v3_blocked_category(target, top.kind))
    else:
        _persist_unblock(target)
    return removed


def _blocked_by_a_parent(target, now):
    """A parent blocked this target itself. A pause is no such block: a pause
    for 1 child stops the shared screens and the consoles for everybody. A pin
    whose row cannot be read counts as a block."""
    if target not in _manual_blocks:
        return False
    try:
        db = sqlite3.connect(str(DB_PATH))
        kinds = {h.kind for h in holds.active_holds(db, now, target=target)}
        db.close()
    except Exception as e:
        log.error(f"the holds on {target}: {e}")
        return True
    return "manual" in kinds or "pause" not in kinds


def _target_hold_macs(target):
    """MACs a hold on this target enforces. Member targets resolve to the
    child's macpause-opted personal devices — the same set §1c curfews."""
    if target == "shared":
        return [d["mac"].upper() for d in _cfg("shared_devices").values()]
    if target in _cfg("screens"):
        return _screen_enforce_macs(target, _cfg("screens")[target])
    info = _cfg("family").get(target)
    if info:
        return _personal_enforce_macs(info, member=target)
    return []


def _mac_held_elsewhere(mac, releasing_target):
    """Return the key of ANOTHER target whose active hold still claims this
    MAC, or None.

    Wake paths must consult this before unpausing: a MAC can belong to two
    targets with different schedules (a console that is both a shared device
    and a screen of its own). One target's wake must
    never open a box another target's hold still closes.

    Fail-closed: on a DB error, report the MAC as held ("?" sentinel) — the
    wake branches retry every tick, so a transient blip delays a wake by one
    tick instead of risking an early open.
    """
    mac = mac.upper()
    try:
        db = sqlite3.connect(str(DB_PATH))
        active = holds.active_holds(db, datetime.now())
        db.close()
    except Exception as e:
        log.error(f"mac_held_elsewhere DB ({mac}): {e}")
        return "?"
    for h in active:
        if h.target == releasing_target:
            continue
        try:
            if mac in _target_hold_macs(h.target):
                return h.target
        except Exception:
            continue
    return None


def _target_curfew_active(target):
    """Is the schedule-owned curfew currently active for this target?
    'shared' mirrors the shared-device enforcement (any child curfew)."""
    try:
        if target == "shared":
            return _is_any_child_curfew_active()
        info = _cfg("screens").get(target) or _cfg("family").get(target)
        if not info:
            return False
        curfew, wake, _ = _get_effective_schedule(info)
        return bool(curfew and wake) and _is_curfew_active(curfew, wake)
    except Exception as e:
        log.warning(f"_target_curfew_active({target}): {e}")
        return False


def _set_blocked_flag(target):
    """Flip the per-type in-memory blocked flag for a hold target."""
    if target == "shared":
        _blocked_shared["shared"] = True
    elif target in _cfg("screens"):
        _blocked_screens[target] = True
    else:
        _blocked_personal[target] = True


def _clear_blocked_flag(target):
    if target == "shared":
        _blocked_shared.pop("shared", None)
    elif target in _cfg("screens"):
        _blocked_screens.pop(target, None)
    else:
        _blocked_personal.pop(target, None)


def _hold_status_fields(holds_by_target, target, infos):
    """The hold fields /screen/status exposes per target. The highest-
    priority active hold wins the surface (manual > pause > homework >
    curfew). All None when the target carries no hold — the fields are always
    present: no invisible state, ever.

    `then_curfew_until`: the hold ends while the hours of `infos` keep the
    target closed, and they open it at this moment. Else None, also when more
    time runs past the end of the hold."""
    fields = {"hold_kind": None, "held_by": None, "held_since": None,
              "hold_expires_at": None, "hold_reason": None, "then_curfew_until": None}
    hs = holds_by_target.get(target) or []
    if not hs:
        return fields
    top = min(hs, key=lambda h: _HOLD_PRIORITY.index(h.kind))
    fields.update(hold_kind=top.kind, held_by=top.created_by, held_since=top.created_at,
                  hold_expires_at=top.expires_at, hold_reason=top.reason)
    try:
        end = datetime.fromisoformat(top.expires_at) if top.expires_at else None
        if end and _overrides.get(target, end) <= end and _hours_close(infos, end):
            opens = _next_change(infos, end)
            fields["then_curfew_until"] = opens.isoformat() if opens else None
    except (TypeError, ValueError, AttributeError) as e:
        log.error(f"the end of the hold on {target}: {e}")
    return fields


def _mirror_payload(info, target):
    """The /screen/status `mirror` object for a target, or None when no
    mirror is configured (absent config = feature off = no key, matching the
    budget pattern).

    stale = the schedule config changed since the platform mirror was
    stamped: the hash the mirror block carried at stamp time no longer
    matches the target's current schedule hash. A hand-authored mirror entry
    with no schedule_hash is honestly stale — we cannot prove the platform's
    copy matches anything.
    """
    mirror = info.get("mirror")
    if not isinstance(mirror, dict) or not mirror.get("platform"):
        return None
    # Stored-at-load hash; direct in-memory _config edits (tests, hot paths)
    # fall back to computing from the entry itself.
    current = _schedule_hashes.get(target) or _schedule_hash(info)
    configured_at = mirror.get("configured_at")
    carried = mirror.get("schedule_hash")
    return {
        "platform": str(mirror["platform"]),
        "configured_at": str(configured_at) if configured_at is not None else None,
        "stale": carried != current,
    }


async def _reap_expired_holds(session):
    """Per-tick hold reaper — runs FIRST in the tick order (before
    _enforce_curfews) so an expired manual/pause hold is released before the
    wake-unblock guards consult the _manual_blocks mirror.

    An expired hold is ALWAYS released (the invisible-state class dies here).
    Whether the target then unblocks depends on what honestly remains: curfew
    active → the block converts to an honest kind='curfew' hold and the MACs
    stay paused; a surviving pin hold (manual Block Now alongside an expired
    pause, or vice versa) → the MACs stay paused for the survivor (the
    reaper must never defeat a parent's still-active
    pin); otherwise the MACs are unblocked through the existing paths, with
    failures logged honestly — the curfew engine's wake branches retry, since
    the mirror entry is already gone.
    """
    now = datetime.now()
    try:
        db = sqlite3.connect(str(DB_PATH))
        expired = holds.expired_holds(db, now)
        active = holds.active_holds(db, now)
        db.close()
    except Exception as e:
        log.error(f"reap_expired_holds DB: {e}")
        return
    for hold in expired:
        target = hold.target
        _hold_release(target, hold.kind)
        log.info(f"HOLD EXPIRED: {target} kind={hold.kind} "
                 f"(expires_at={hold.expires_at}) — released")
        if _target_curfew_active(target):
            # Curfew keeps it blocked — record the truth as a curfew hold so
            # status still shows WHY the target stays blocked.
            _hold_set(target, "curfew",
                      f"curfew active at {hold.kind}-hold expiry", "system")
            _log_enforcement(target, "hold_expired",
                             f"{hold.kind} hold expired; curfew keeps blocked", [])
            continue
        if target in _manual_blocks:
            # A surviving pin hold still pins this target — _hold_release
            # above recomputed the mirror from the remaining ACTIVE pins, so
            # membership here is truth. The expired hold is honestly gone;
            # the box stays closed for the survivor (same guard the resume
            # path applies to a manual hold).
            _log_enforcement(target, "hold_expired",
                             f"{hold.kind} hold expired; surviving pin hold "
                             f"keeps blocked", [])
            log.info(f"HOLD EXPIRY {target}: kind={hold.kind} released; "
                     f"surviving pin hold keeps blocked "
                     f"(until {_manual_blocks[target]})")
            continue
        macs = _target_hold_macs(target)
        if not macs:
            _clear_blocked_flag(target)
            await _release_console_locks([target])
            await _apple_notify_targets(
                [target], "allow", expires_at=None, reason=f"{hold.kind}_expired",
            )
            if console_grant.grant_keys(target, _cfg("screens"), _cfg("family")):
                _log_enforcement(target, "unblock", f"{hold.kind} hold expired (console)", [])
                log.info(f"HOLD EXPIRY UNBLOCK: {target} — console lock released")
            else:
                # Target no longer resolves in config — nothing to unblock; drop
                # the stale flag so status is honest.
                log.warning(f"HOLD EXPIRY {target}: no MACs resolve (target gone "
                            f"from config?) — hold released, flag cleared")
            continue
        outcomes = await _apply_unblock_macs(session, macs,
                                             f"{hold.kind} hold expired")
        if all(o["ok"] for o in outcomes):
            _clear_blocked_flag(target)
            await _release_console_locks([target])
            await _apple_notify_targets(
                [target], "allow", expires_at=None, reason=f"{hold.kind}_expired",
            )
            _log_enforcement(target, "unblock", f"{hold.kind} hold expired", macs)
            log.info(f"HOLD EXPIRY UNBLOCK: {target} — {len(macs)} MAC(s) released")
        else:
            stuck = [o["mac"] for o in outcomes if not o["ok"]]
            log.warning(f"HOLD EXPIRY UNBLOCK {target}: {len(stuck)}/{len(macs)} "
                        f"MAC(s) still paused {stuck} — flags kept; the wake "
                        f"path retries next tick")

    # Orphaned schedule-holds: the wake branches iterate DEVICES, not holds,
    # so a curfew hold on a target that resolves zero enforce-MACs (e.g. a
    # migrated v3 hold for a child with no macpause devices) is unreachable
    # by any release path and shows the
    # child as blocked forever. When its curfew is not active, release it for
    # status honesty. With no MACs there is nothing paused, so this can never
    # open a box.
    for h in active:
        if (h.kind == "curfew" and not _target_hold_macs(h.target)
                and not _target_curfew_active(h.target)):
            _hold_release(h.target, "curfew")
            _clear_blocked_flag(h.target)
            await _release_console_locks([h.target])
            _log_enforcement(h.target, "hold_orphan_released",
                             "curfew hold with no enforce-MACs, curfew inactive", [])
            log.info(f"HOLD ORPHAN RELEASED: {h.target} — curfew hold resolves "
                     f"no enforce-MACs and curfew is inactive (migration artifact)")


def _override_restore_cap(now: datetime, kind: str | None) -> datetime:
    """Latest expiry a restart may keep for this row.

    Minute grants, and any row with no kind (v3 and other foreign writers),
    stop at override_max_minutes. A parent clock-time grant (kind "until")
    stops at override_until_max_hours. A migrated v3 row can
    carry a 12h override; those rows have
    no kind, so they still clamp to the minute cap.
    """
    notes = _cfg("notifications") or {}
    if kind == "until":
        hours = int(notes.get("override_until_max_hours", 10) or 10)
        return now + timedelta(hours=hours)
    minutes = int(notes.get("override_max_minutes", 120) or 120)
    return now + timedelta(minutes=minutes)


def _restore_overrides():
    """Restore active overrides from DB on startup, pruning expired ones.

    See _override_restore_cap for which ceiling applies.
    """
    db = None
    try:
        db = sqlite3.connect(str(DB_PATH))
        cols = {row[1] for row in db.execute("PRAGMA table_info(overrides)")}
        if "kind" in cols:
            rows = db.execute(
                "SELECT target, expires_at, kind FROM overrides").fetchall()
        else:
            rows = [
                (target, expires_at, None)
                for target, expires_at in db.execute(
                    "SELECT target, expires_at FROM overrides")
            ]
        now = datetime.now()
        to_delete = []
        clamped = False
        for target, expires_at_str, kind in rows:
            try:
                expires_at = datetime.fromisoformat(expires_at_str)
                if expires_at > now:
                    cap = _override_restore_cap(now, kind)
                    if expires_at > cap:
                        log.warning(
                            f"RESTORED override for {target} expires "
                            f"{expires_at.strftime('%H:%M')} — beyond the "
                            f"cap (foreign/v3 row); clamping")
                        expires_at = cap
                        db.execute(
                            "UPDATE overrides SET expires_at=? WHERE target=?",
                            (expires_at.isoformat(), target))
                        clamped = True
                    _overrides[target] = expires_at
                    log.info(f"RESTORED override: {target} until {expires_at.strftime('%H:%M')}")
                else:
                    to_delete.append(target)
            except ValueError as e:
                log.error(f"Failed to parse override expires_at for {target}: {expires_at_str} - {e}")
                to_delete.append(target)
        if to_delete:
            db.executemany("DELETE FROM overrides WHERE target=?", [(t,) for t in to_delete])
        if to_delete or clamped:
            db.commit()
    except Exception as e:
        log.error(f"restore_overrides DB: {e}")
    finally:
        if db:
            db.close()



def _persist_guest(mac, info):
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.execute(
            "INSERT OR REPLACE INTO guest_devices "
            "(mac, name, ip, first_seen, last_seen, auto_paused_curfew, parent_approved, unpaused_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (mac.upper(), info.get("name"), info.get("ip"), info.get("first_seen"),
             info.get("last_seen"), 1 if info.get("auto_paused_curfew") else 0,
             1 if info.get("parent_approved") else 0, info.get("unpaused_at"))
        )
        db.commit()
        db.close()
    except Exception as e:
        log.error(f"persist_guest DB: {e}")


def _persist_remove_guest(mac):
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.execute("DELETE FROM guest_devices WHERE mac=?", (mac.upper(),))
        db.commit()
        db.close()
    except Exception as e:
        log.error(f"persist_remove_guest DB: {e}")


def _restore_guest_devices():
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM guest_devices").fetchall()
        db.close()
        for r in rows:
            mac = r["mac"].upper()
            _guest_devices[mac] = {
                "name": r["name"],
                "ip": r["ip"],
                "first_seen": r["first_seen"],
                "last_seen": r["last_seen"],
                "auto_paused_curfew": bool(r["auto_paused_curfew"]),
                "parent_approved": bool(r["parent_approved"]),
                "unpaused_at": r["unpaused_at"]
            }
        if rows:
            log.info(f"Restored {len(rows)} guest device(s) from DB")
    except Exception as e:
        log.error(f"restore_guest_devices DB: {e}")


async def _sweep_guest_devices(session):
    """Ensure no guest devices remain stuck in paused state if curfew is off."""
    if not _is_any_child_curfew_active():
        for mac, gi in list(_guest_devices.items()):
            if gi.get("auto_paused_curfew"):
                log.info(f"GUEST SWEEPER: unpausing stuck guest device {mac} on startup")
                res = await _unblock_mac(session, mac, "guest auto-unpause: startup sweeper")
                if res is not None:
                    gi["auto_paused_curfew"] = False
                    gi["unpaused_at"] = datetime.now().isoformat()
                    _persist_guest(mac, gi)


def _load_discovered_devices():
    """Restore the discovered-device registry from discovery_log on startup.

    The registry was in-memory only: every restart re-classified the ENTIRE
    established network as "new". A restart during an
    active curfew would make the unknown-device auto-pause mac-block known
    devices, even the host that runs Sanctum. discovery_log was already written on every
    discovery; this is the missing read-back, same pattern as
    _restore_blocked_state.
    """
    try:
        db = sqlite3.connect(str(DB_PATH))
        rows = db.execute(
            "SELECT mac, name, category, manufacturer, MIN(timestamp), MAX(timestamp) "
            "FROM discovery_log WHERE mac IS NOT NULL AND mac != '' GROUP BY mac"
        ).fetchall()
        db.close()
    except Exception as e:
        log.warning(f"load_discovered_devices DB: {e} (first boot is fine)")
        return
    restored = 0
    for mac, name, category, manufacturer, first_seen, last_seen in rows:
        mac = mac.upper()
        _known_macs.add(mac)
        if mac not in _discovered_devices:
            _discovered_devices[mac] = {
                "mac": mac,
                "name": name or f"Unknown ({mac[-8:]})",
                "ip": "",
                "category": category or "unknown",
                "manufacturer": manufacturer or "Unknown",
                "first_seen": first_seen,
                "last_seen": last_seen,
                "online": False,
                "auto_assigned": False,
            }
        restored += 1
    if restored:
        log.info(f"Discovery registry restored: {restored} previously-seen MACs (restart amnesia closed)")


def _restore_blocked_state():
    """Restore in-memory blocked state on startup — v4: from the HOLDS table.

    Expiry SURVIVES restart: a manual hold with 20 minutes left still has 20
    minutes left after a restart. (The v3 restore re-armed manual rows forever
    — the sticky-block class v4 kills.) On the FIRST v4 boot (holds table
    empty) the v3 blocked_state rows are migrated in: manual → manual with a
    mandatory next-wake expiry, curfew categories → schedule-owned curfew
    holds, orphan targets not in config reaped + logged. The migration never
    re-runs once holds exist, so an explicit short expiry can't be clobbered
    back to next-wake by a restart.
    """
    try:
        db = sqlite3.connect(str(DB_PATH))
        holds.init_schema(db)  # idempotent — direct callers may pre-date _init_db
        now = datetime.now()
        if db.execute("SELECT COUNT(*) FROM holds").fetchone()[0] == 0:
            known = {"shared"} | set(_cfg("screens")) | set(_cfg("family"))
            holds.migrate_blocked_state(
                db, known, lambda t: _next_wake_dt(t, now), now, log.info)
        all_holds = holds.active_holds(db, now) + holds.expired_holds(db, now)
        by_target = {}
        for hold in all_holds:
            # Flags reflect box-side truth: even an EXPIRED hold means the
            # MACs are still paused on the box — the first-tick reaper
            # (_reap_expired_holds) releases and unblocks them.
            by_target.setdefault(hold.target, []).append(hold)
            _set_blocked_flag(hold.target)
            log.info(f"RESTORED hold: {hold.target} kind={hold.kind} "
                     f"expires_at={hold.expires_at}")
        for target, target_holds in by_target.items():
            # Top-priority pin owns the mirror value — rows come back
            # ORDER BY kind ('manual' < 'pause'), so a last-write mirror
            # would let a coexisting pause clobber the manual expiry.
            _recompute_pin_mirror(target, target_holds)
        # Post-rollback edge: a v3 binary run AFTER holds existed may have
        # written blocked_state rows with no matching hold (the empty-table
        # migration gate skips them). Restore their flags v3-style — WITHOUT
        # a mirror entry, so the wake path clears them honestly instead of
        # holding forever.
        held = {h.target for h in all_holds}
        for target, category in db.execute(
                "SELECT target, category FROM blocked_state").fetchall():
            if target in held:
                continue
            _set_blocked_flag(target)
            log.warning(f"RESTORED blocked state without hold: {target} "
                        f"({category}) — v3-era row; wake path will resolve it")
        db.close()
    except Exception as e:
        log.error(f"restore_blocked_state DB: {e}")


def _restore_credit_balances():
    """Rehydrate the in-memory credit cache from the DB on startup. Without this,
    a restart zeroes every kid's banked credits and redeem rejects with
    'Insufficient credits: 0 available' despite a real ledger balance."""
    try:
        db = sqlite3.connect(str(DB_PATH))
        rows = db.execute(
            "SELECT member, COALESCE(SUM(minutes), 0) FROM credits "
            "WHERE redeemed=0 GROUP BY member"
        ).fetchall()
        db.close()
        for member, bal in rows:
            _credit_balances[member] = bal or 0
        if rows:
            log.info(f"Credit balances restored for {len(rows)} member(s)")
    except Exception as e:
        log.error(f"restore_credit_balances DB: {e}")


# ── Bridge Token ──────────────────────────────────────────────

def _get_bridge_token(force_refresh=False, allow_scrape=True):
    """Resolve the Firewalla bridge bearer token from the canonical source.

    Order: env override → secret file (BRIDGE_TOKEN_FILE, the source of truth
    that also feeds the bridge's own launchd env) → a last-resort scrape of the
    running bridge's env. Cached after first success; pass force_refresh=True
    (done automatically on a 401/403) to re-read — the cache must never outlive
    a token rotation, or every call answers HTTP 401.
    """
    global _bridge_token
    if _bridge_token and not force_refresh:
        return _bridge_token
    _bridge_token = os.environ.get("FIREWALLA_BRIDGE_TOKEN", "").strip()
    if not _bridge_token:
        try:
            _bridge_token = _read_text_nofollow(Path(BRIDGE_TOKEN_FILE)).strip()
        except Exception:
            _bridge_token = ""
    if not _bridge_token and allow_scrape:
        # Last-resort: scrape the bearer token out of the running bridge's
        # process environment via `ps eww`. It only fires when BOTH the env override and the
        # secret file are absent (a misconfigured host). Surface it honestly so
        # the operator fixes the source-of-truth instead of silently leaning on
        # the scrape: any process of the same user can read a token there.
        log.warning(
            "_get_bridge_token: env + %s both absent, reading the token from "
            "the running bridge instead, which is INSECURE. Create %s to stop this.",
            BRIDGE_TOKEN_FILE, BRIDGE_TOKEN_FILE,
        )
        try:
            pgrep = subprocess.check_output(["pgrep", "-f", "firewalla-bridge.js"], text=True, timeout=5).strip().split("\n")[0]
            result = subprocess.run(["ps", "eww", "-o", "command=", "-p", pgrep], capture_output=True, text=True, timeout=5)
            for part in result.stdout.split():
                if part.startswith("FIREWALLA_BRIDGE_TOKEN="):
                    _bridge_token = part.split("=", 1)[1].strip()
                    break
        except Exception:
            pass
    if not _bridge_token:
        log.error("No FIREWALLA_BRIDGE_TOKEN (env, %s, or bridge scrape) — enforcement disabled", BRIDGE_TOKEN_FILE)
    return _bridge_token


# ── Bridge circuit breaker ────────────────────────────────────
# The reconciler calls the bridge every 30 s. When the bridge is unreachable
# or rejecting auth (a wrong token, another process on the port),
# plain helpers would retry and send an alert every tick forever. The breaker bounds
# that: after CB_FAIL_THRESHOLD consecutive *classified* failures it OPENS,
# the helpers short-circuit to None, and exactly ONE parent alert fires —
# whose words match the cause (auth vs no-token vs transport vs global 5xx).
# After CB_OPEN_SECONDS it half-opens for a single probe; a success CLOSES
# it and fires one "restored" that echoes the same cause. Doctrine: an
# outage is loud ONCE and honest, and the recovery is equally honest.
# HTTP 5xx from :1984 means the local Node process answered. Box-side
# blips ("Initializing Firewalla Device, please try later", ENETUNREACH
# to the box's encipher port, ECONNRESET) all surface as 500. Those must not open
# this breaker or page "unreachable". Only a dead/auth-rejecting local
# process (connect refused to loopback :1984, or 401 after refresh) is
# an enforcement outage.
CB_FAIL_THRESHOLD = 3
_CB_OPEN_SECONDS_DEFAULT = 300     # 5-min backoff while open
CB_OPEN_SECONDS = _CB_OPEN_SECONDS_DEFAULT
# A flapping bridge would re-arm the "ONE critical"
# on every open/close cycle.
# Within this window a re-open pages once at WARN (silent channels) instead.
CB_CRITICAL_REALERT_S = 4 * 3600
# Boot settle: force-flow and firewalla LaunchDaemons start in the
# same second, but :1984 is not accept()ing yet. Without grace, 3 connect
# failures in ~8s open the breaker and page CRITICAL "enforcement DOWN" +
# parachute churn on every reboot — the opposite of pristine. During grace we
# still open the breaker (stop hammering) but suppress parent pages; recovery
# after a boot-suppressed open is also silent. Override: FORCE_FLOW_BOOT_GRACE_S=0
# to disable (tests set this via module attr).
_PROCESS_START_MONO = time.monotonic()
BOOT_GRACE_SECONDS = int(os.environ.get("FORCE_FLOW_BOOT_GRACE_S", "300"))
# Firewalla /hosts under boot storm or concurrent reconciler load routinely
# exceeds 15s while /health still answers at once. 30s absorbs slow box SDK
# calls without tripping the breaker on a
# single heavy poll.
BRIDGE_HTTP_TIMEOUT = float(os.environ.get("FORCE_FLOW_BRIDGE_TIMEOUT_S", "30"))
_bridge_cb = {
    "consecutive_failures": 0,
    "open_until": 0.0,
    "opened_at": 0.0,
    "alerted": False,
    "last_critical_ts": 0.0,
    "suppressed_criticals": 0,
    "boot_suppressed": False,  # True when open during boot grace (no parent page)
    # Severity of the last parent-paged DOWN (None if boot-suppressed / never).
    # Recovery uses this so a CRITICAL self-heal forces Signal delivery.
    "paged_severity": None,
    # Classified cause of the failures that opened the breaker. Restore copy
    # must echo this — never claim "unreachable" unless kind is unreachable.
    "last_cause": None,
}


def _bridge_path_is_per_host(path):
    """True for `/host/{mac}...`. A 5xx here is that host's call failing."""
    p = (path or "").split("?", 1)[0]
    return p.startswith("/host/") and p != "/host/"


def _bridge_exc_is_local_down(exc):
    """True when we cannot establish TCP to the Node bridge on :1984.

    Timeouts, mid-request disconnects, and HTTP 5xx mean :1984 answered
    (or started to) — the Firewalla box behind it blipped. Those must
    not open the enforcement breaker.
    """
    return isinstance(exc, ClientConnectorError)


def _bridge_make_cause(kind, method=None, path=None, status=None, exc=None):
    """Build the cause dict stored on the breaker and rendered into pages."""
    mp = f"{method} {path}" if method and path else None
    if kind == "no_token":
        detail = "no bridge token (config fault, not an outage)"
    elif kind == "auth":
        detail = f"HTTP {status} on {mp or 'bridge call'} after token refresh"
    elif kind == "http_5xx":
        detail = f"HTTP {status} on {mp or 'bridge call'}"
    elif kind == "unreachable":
        name = type(exc).__name__ if exc is not None else "error"
        extra = str(exc) if exc else ""
        detail = f"{name} on {mp or 'bridge call'}"
        if extra:
            detail = f"{detail}: {extra}"
    else:
        detail = mp or "unclassified bridge failure"
    return {
        "kind": kind,
        "detail": detail,
        "method": method,
        "path": path,
        "status": status,
    }


def _bridge_down_page(cause):
    """Title, message, severity for a breaker-open parent page.

    "Unreachable" is reserved for transport failures. HTTP 5xx is a box-side
    error, not unreachability. Missing token is a config fault, not an outage.
    """
    cause = cause or {}
    kind = cause.get("kind") or "unknown"
    detail = cause.get("detail") or "unclassified bridge failure"
    n = int(CB_OPEN_SECONDS)
    if kind == "no_token":
        return (
            "Screen-time enforcement DISABLED",
            f"{detail}. Curfew writes are not reaching the box.",
            "critical",
        )
    if kind == "auth":
        return (
            "Screen-time enforcement DOWN",
            f"Firewalla bridge is rejecting auth ({detail}). "
            f"Curfew writes paused {n}s.",
            "critical",
        )
    if kind == "http_5xx":
        return (
            "Screen-time writes failing",
            f"Firewalla returned {detail} "
            f"({CB_FAIL_THRESHOLD} consecutive). The bridge process answered. "
            f"Curfew writes paused {n}s.",
            "warn",
        )
    if kind == "unreachable":
        return (
            "Screen-time enforcement DOWN",
            f"Firewalla bridge is unreachable ({detail}). "
            f"Curfew writes paused {n}s.",
            "critical",
        )
    return (
        "Screen-time enforcement DOWN",
        f"Bridge calls failing ({detail}). Curfew writes paused {n}s.",
        "critical",
    )


def _bridge_restore_page(cause, paged_severity):
    """Title, message, severity, force_channels for breaker-close."""
    cause = cause or {}
    kind = cause.get("kind") or "unknown"
    detail = cause.get("detail")
    if kind == "no_token":
        message = "Bridge token is readable again. Curfew enforcement resumed."
    elif kind == "auth":
        message = (
            f"Bridge accepted a request after {detail}. "
            f"Auth is working again. Curfew enforcement resumed."
        )
    elif kind == "http_5xx":
        message = (
            f"Bridge accepted a request after {detail}. "
            f"Curfew writes resumed."
        )
    elif kind == "unreachable":
        message = (
            f"Firewalla bridge is reachable again after {detail}. "
            f"Curfew enforcement resumed."
        )
    else:
        message = "Bridge calls succeeding again. Curfew enforcement resumed."
    if paged_severity == "critical":
        # Close-the-loop: critical DOWN forces Signal on restore.
        return (
            "Screen-time enforcement restored",
            message + " Back to normal.",
            "info",
            ["signal", "dashboard"],
        )
    return (
        "Screen-time enforcement restored",
        message,
        "warn",
        None,
    )


def _in_boot_grace() -> bool:
    """True for the first BOOT_GRACE_SECONDS after process start."""
    if BOOT_GRACE_SECONDS <= 0:
        return False
    return (time.monotonic() - _PROCESS_START_MONO) < BOOT_GRACE_SECONDS


def _bridge_req_timeout():
    """aiohttp ClientTimeout for bridge HTTP (total wall clock)."""
    return ClientTimeout(total=BRIDGE_HTTP_TIMEOUT)


def _bridge_circuit_open():
    """True while the breaker is OPEN and the backoff window has not elapsed.
    Once the window elapses the breaker is 'half-open' (returns False so a
    single probe is allowed through)."""
    return time.time() < _bridge_cb["open_until"]


# ── Content-feed circuit breaker ─────
# CRITICAL ISOLATION. The content-aware activity feed polls the bridge's /hosts
# endpoint on its own ~60s cadence. It MUST NOT share the enforcement breaker
# (_bridge_cb) or _bridge_request — otherwise a feed-only outage (slow /hosts,
# transient 5xx) would increment the ENFORCEMENT failure count, OPEN the
# enforcement breaker, and SILENTLY no-op real curfew / wind-down / hard-stop
# blocks. The feed gets its OWN breaker + its OWN GET choke point
# (_feed_bridge_get) so feed health and enforcement health are decoupled in BOTH
# directions. The feed NEVER pages parents: "enforcement DOWN" is reserved for
# the enforcement path, and a stale feed is not an enforcement outage (the
# circuit breaker of the bridge tells the parents about that).
FEED_CB_FAIL_THRESHOLD = 3
_FEED_CB_OPEN_SECONDS_DEFAULT = 120     # feed cadence ~60s; back off ~2 ticks
FEED_CB_OPEN_SECONDS = _FEED_CB_OPEN_SECONDS_DEFAULT
# Staleness floor: how old the last good feed poll may be before the feed is
# treated as STALE. When stale (or never-seen) the content-aware activity caps
# simply stop growing — they NEVER relax the raw curfew / daily-cap enforcement,
# which runs every tick on the independent enforcement path. Fail-closed: a dead
# feed degrades to raw enforcement, never to "unlimited".
FEED_STALE_SECONDS = 300
_feed_cb = {
    "consecutive_failures": 0,
    "open_until": 0.0,
    "opened_at": 0.0,
    "alerted": False,
}
_feed_last_success_ts = 0.0     # wall-clock of the last 200 from the feed path


def _feed_circuit_open():
    """True while the feed breaker is OPEN and its backoff window is unelapsed."""
    return time.time() < _feed_cb["open_until"]


def _feed_is_stale(now=None):
    """True when the feed has not delivered fresh data within FEED_STALE_SECONDS
    (or has never delivered any). Callers treat stale == 'no content signal' and
    fall back to raw enforcement; staleness must NEVER be used to grant time."""
    now = time.time() if now is None else now
    if _feed_last_success_ts <= 0.0:
        return True
    return (now - _feed_last_success_ts) > FEED_STALE_SECONDS


def _feed_note_success():
    """Record a healthy feed poll: reset the feed breaker + stamp freshness."""
    global _feed_last_success_ts
    _feed_cb["consecutive_failures"] = 0
    _feed_cb["open_until"] = 0.0
    _feed_cb["alerted"] = False
    _feed_last_success_ts = time.time()


def _feed_note_failure():
    """Record a failed feed poll; open the feed breaker at threshold. Bounds
    logging to ONE warn per open. NEVER pages parents (not an enforcement
    outage) and NEVER touches the enforcement breaker."""
    _feed_cb["consecutive_failures"] += 1
    if (_feed_cb["consecutive_failures"] >= FEED_CB_FAIL_THRESHOLD
            and not _feed_cb["alerted"]):
        now = time.time()
        _feed_cb["open_until"] = now + FEED_CB_OPEN_SECONDS
        _feed_cb["opened_at"] = now
        _feed_cb["alerted"] = True
        log.warning(
            "Content-feed circuit OPEN after %d consecutive failures — "
            "activity caps paused; raw curfew/daily-cap enforcement UNAFFECTED. "
            "Backing off %ds.",
            _feed_cb["consecutive_failures"], int(FEED_CB_OPEN_SECONDS),
        )
    elif _feed_cb["open_until"] > 0 and not _feed_circuit_open():
        # half-open probe failed → re-arm the backoff window (no repeat log).
        _feed_cb["open_until"] = time.time() + FEED_CB_OPEN_SECONDS


async def _feed_bridge_get(session, path):
    """GET choke point for the content-activity feed ONLY. Mirrors the auth +
    token-refresh behaviour of the enforcement _bridge_request but touches ONLY
    the feed breaker (_feed_cb) + freshness stamp — never _bridge_cb. This is the
    isolation that guarantees a feed outage can never disable enforcement.
    Returns parsed JSON on 200, else None."""
    if _feed_circuit_open():
        return None
    token = _get_bridge_token()
    if not token:
        _feed_note_failure()
        return None
    refreshed = False
    while True:
        headers = {"Authorization": f"Bearer {token}"}
        try:
            async with session.request(
                "GET", f"{BRIDGE_URL}{path}", headers=headers,
                timeout=_bridge_req_timeout(),
            ) as resp:
                if resp.status == 200:
                    _feed_note_success()
                    return await resp.json()
                if resp.status in (401, 403) and not refreshed:
                    refreshed = True
                    token = _get_bridge_token(force_refresh=True)
                    if token:
                        continue
                if resp.status in (401, 403) or resp.status >= 500:
                    # real bridge-health failure → count toward the feed breaker.
                    if not _feed_cb["alerted"]:
                        log.warning("Feed GET %s: HTTP %s", path, resp.status)
                    _feed_note_failure()
                else:
                    # benign (e.g. 404): bridge alive+authed but no data — clear
                    # the failure streak, but do NOT stamp freshness (no data).
                    _feed_cb["consecutive_failures"] = 0
                    _feed_cb["open_until"] = 0.0
                    _feed_cb["alerted"] = False
                return None
        except Exception as e:
            if not _feed_cb["alerted"]:
                log.warning("Feed GET %s: %s: %s", path, type(e).__name__, e)
            _feed_note_failure()
            return None


# ── Shared HTTP session ──────────────────────────────────────
# One keep-alive session for all loopback HTTP (bridge, self-notify).
# Rationale: a new ClientSession for each call opens fresh loopback connections
# in every reconciler burst. When the computer runs out of ports, the connects
# fail with EADDRNOTAVAIL and the breaker opens for nothing.

_http_session = None


class _SharedSessionCtx:
    """Async-with drop-in for `ClientSession()` that yields the shared
    session and — deliberately — does NOT close it on exit; it is closed
    once at app cleanup (_close_shared_session)."""

    async def __aenter__(self):
        global _http_session
        if _http_session is None or _http_session.closed:
            # keepalive_timeout MUST stay below the node bridge's 5s
            # keepAliveTimeout, or we reuse sockets the bridge already
            # closed (ServerDisconnectedError race on every idle >5s).
            _http_session = ClientSession(
                connector=TCPConnector(limit=16, keepalive_timeout=4))
        return _http_session

    async def __aexit__(self, *exc):
        return False


def _shared_session():
    return _SharedSessionCtx()


async def _close_shared_session(app=None):
    global _http_session
    if _http_session is not None and not _http_session.closed:
        await _http_session.close()
    _http_session = None


# ── Bridge HTTP Helpers ───────────────────────────────────────

async def _bridge_request(session, method, path, data=None):
    """Single choke-point for all bridge HTTP. Owns auth-refresh-on-401 and the
    circuit breaker. Returns parsed JSON on 200, else None.

    - Breaker OPEN (within backoff): return None immediately — no HTTP, no log.
    - 401/403: refresh the token from source once and retry (recovers from a
      rotated or poisoned-cache token without a process restart).
    - Counts consecutive classified failures (auth / no-token / local
      connect-refused); at the threshold opens the breaker and fires ONE
      parent alert whose words match the cause. HTTP 5xx and box-side
      timeouts do not count — :1984 answered. A later success closes the
      breaker and fires ONE "restored" that echoes the same cause.
    """
    if _bridge_circuit_open():
        return None
    token = _get_bridge_token()
    if not token:
        await _bridge_note_failure(session, _bridge_make_cause("no_token"))
        return None

    refreshed = False
    retried_transient = False
    while True:
        headers = {"Authorization": f"Bearer {token}"}
        if method == "POST":
            headers["Content-Type"] = "application/json"
        try:
            async with session.request(
                method, f"{BRIDGE_URL}{path}", headers=headers,
                json=(data or {}) if method == "POST" else None,
                timeout=_bridge_req_timeout(),
            ) as resp:
                if resp.status == 200:
                    await _bridge_note_success(session)
                    return await resp.json()
                if resp.status in (401, 403) and not refreshed:
                    refreshed = True
                    token = _get_bridge_token(force_refresh=True)
                    if token:
                        continue
                # Distinguish local-bridge HEALTH from box-side blips:
                #   401/403 after refresh → auth; counts, pages "rejecting auth".
                #   HTTP 5xx → :1984 answered; the box behind it blipped
                #     (Initializing / encipher timeout / ENETUNREACH). Log and
                #     return None; do NOT open the breaker or page parents.
                #   other 4xx (e.g. 404 host-not-found) → alive AND authed.
                if resp.status in (401, 403) or resp.status >= 500:
                    if resp.status >= 500:
                        if not _bridge_cb["alerted"]:
                            _blog = log.warning if _in_boot_grace() else log.error
                            _blog(f"Bridge {method} {path}: HTTP {resp.status} "
                                  f"(box-side; not a local-bridge outage)")
                        return None
                    if not _bridge_cb["alerted"]:
                        _blog = log.warning if _in_boot_grace() else log.error
                        _blog(f"Bridge {method} {path}: HTTP {resp.status}")
                    await _bridge_note_failure(
                        session,
                        _bridge_make_cause("auth", method, path, status=resp.status),
                    )
                else:
                    await _bridge_note_success(session)
                return None
        except Exception as e:
            # str(e) is empty for TimeoutError — always log the class, or the
            # log shows "Bridge POST /host/..: " and hides the actual failure.
            transient = isinstance(e, (asyncio.TimeoutError, ClientConnectorError,
                                       ClientOSError, ServerDisconnectedError,
                                       ConnectionResetError))
            if transient and not retried_transient:
                # One retry before scoring the breaker: EADDRNOTAVAIL bursts
                # (loopback port pressure) and single slow requests recover in
                # seconds. Without this they would open the breaker and send
                # the parents a false "enforcement DOWN".
                retried_transient = True
                await asyncio.sleep(1.5)
                continue
            if not _bridge_cb["alerted"]:
                _blog = log.warning if _in_boot_grace() else log.error
                _blog(f"Bridge {method} {path}: {type(e).__name__}: {e}")
            # Timeouts / resets / mid-request disconnects: :1984 started the
            # call; the box behind it blipped. Do not disarm enforcement.
            # Unexpected exceptions (ValueError, etc.) still score — fail
            # closed on a bug. Only ClientConnectorError is local-bridge-down.
            box_side = isinstance(e, (asyncio.TimeoutError,
                                      ServerDisconnectedError,
                                      ConnectionResetError)) or (
                isinstance(e, ClientOSError)
                and not isinstance(e, ClientConnectorError)
            )
            if box_side:
                return None
            await _bridge_note_failure(
                session,
                _bridge_make_cause("unreachable", method, path, exc=e),
            )
            return None


async def _bridge_note_success(session):
    """Record a healthy bridge response; close the breaker if it was open."""
    was_alerted = _bridge_cb["alerted"]
    boot_suppressed = bool(_bridge_cb.get("boot_suppressed"))
    paged_severity = _bridge_cb.get("paged_severity")
    last_cause = _bridge_cb.get("last_cause")
    _bridge_cb["consecutive_failures"] = 0
    _bridge_cb["open_until"] = 0.0
    if was_alerted:
        _bridge_cb["alerted"] = False
        _bridge_cb["boot_suppressed"] = False
        _bridge_cb["paged_severity"] = None
        _bridge_cb["last_cause"] = None
        log.info("Bridge recovered — screen-time enforcement restored")
        # Never page "restored" for a boot-settle open we never paged as DOWN.
        if boot_suppressed:
            return
        try:
            title, message, severity, force = _bridge_restore_page(
                last_cause, paged_severity)
            await _notify_parents(
                session, title, message, severity, force_channels=force)
        except Exception:
            pass


async def _bridge_note_failure(session, cause=None):
    """Record a failed bridge call; open the breaker + alert once at threshold.

    ``cause`` is a dict from ``_bridge_make_cause``. The parent page is
    rendered from it so we never claim unreachability for auth / 5xx /
    missing-token failures.
    """
    if cause is None:
        cause = _bridge_make_cause("unknown")
    _bridge_cb["last_cause"] = cause
    _bridge_cb["consecutive_failures"] += 1
    if (_bridge_cb["consecutive_failures"] >= CB_FAIL_THRESHOLD
            and not _bridge_cb["alerted"]):
        now = time.time()
        _bridge_cb["open_until"] = now + CB_OPEN_SECONDS
        _bridge_cb["opened_at"] = now
        _bridge_cb["alerted"] = True
        # Boot settle: open the breaker so we stop hammering a cold bridge, but
        # do NOT page parents. Every reboot otherwise produces a false critical
        # "enforcement DOWN" within ~8s of force-flow start.
        if _in_boot_grace():
            remaining = max(0.0, BOOT_GRACE_SECONDS - (time.monotonic() - _PROCESS_START_MONO))
            _bridge_cb["boot_suppressed"] = True
            _bridge_cb["paged_severity"] = None
            log.warning(
                "Bridge circuit OPEN after %d consecutive failures during boot "
                "grace (%.0fs remaining) — parent page suppressed; backing off "
                "%ds (check :1984 when settle completes).",
                _bridge_cb["consecutive_failures"], remaining, int(CB_OPEN_SECONDS),
            )
            return
        _bridge_cb["boot_suppressed"] = False
        title, message, kind_severity = _bridge_down_page(cause)
        log.error(
            f"Bridge circuit OPEN after {_bridge_cb['consecutive_failures']} "
            f"consecutive failures ({cause.get('kind')}: {cause.get('detail')}) "
            f"— backing off {int(CB_OPEN_SECONDS)}s."
        )
        # Re-alert hysteresis: a flapping bridge pages critical ONCE per
        # CB_CRITICAL_REALERT_S; re-opens inside the window go out at warn
        # (silent channels) with a flap counter, so the dashboard stays honest
        # without re-blasting iphone_critical/sonos/signal every cycle.
        last_crit = _bridge_cb.get("last_critical_ts", 0.0)
        in_cooldown = last_crit > 0 and (now - last_crit) < CB_CRITICAL_REALERT_S
        if in_cooldown:
            _bridge_cb["suppressed_criticals"] = _bridge_cb.get("suppressed_criticals", 0) + 1
            severity = "warn"
            suffix = (f" (flap #{_bridge_cb['suppressed_criticals'] + 1} within "
                      f"{int(CB_CRITICAL_REALERT_S / 3600)}h — critical re-page suppressed)")
        else:
            severity = kind_severity
            suffix = ""
            if severity == "critical":
                _bridge_cb["last_critical_ts"] = now
                _bridge_cb["suppressed_criticals"] = 0
        _bridge_cb["paged_severity"] = severity
        try:
            await _notify_parents(session, title, message + suffix, severity)
        except Exception:
            pass
    elif _bridge_cb["open_until"] > 0 and not _bridge_circuit_open():
        # half-open probe failed → re-arm the backoff window (no repeat alert).
        _bridge_cb["open_until"] = time.time() + CB_OPEN_SECONDS


async def _bridge_get(session, path):
    return await _bridge_request(session, "GET", path)


async def _bridge_post(session, path, data=None):
    return await _bridge_request(session, "POST", path, data)


async def _bridge_delete(session, path):
    return await _bridge_request(session, "DELETE", path)


# ── OUI Classification ───────────────────────────────────────

# ── vendor identity: the last line before "unknown" ──────────────────────────
# Hostname hints only fire when a device advertises a name. Half the shared
# hardware in a home does not: an Apple TV that took its lease before anyone
# renamed it, an AV receiver, a Sonos unit not in infrastructure_prefixes, a
# printer behind a Wi-Fi module whose OUI belongs to the module maker. Those all
# fell through to "unknown" — and an "unknown" device that appears during curfew
# is auto-paused as a presumed friend's phone (see the discovery handler). So a
# nameless family TV that joins then would be MAC-blocked and a
# parent would get a "device PAUSED during curfew" alert.
#
# Vendor string is the signal of last resort: unlike a hostname it is present on
# every device, and unlike an OUI prefix list it survives a vendor shipping a
# new block. Deliberately ordered AFTER oui_categories and hostname hints, so
# config and self-advertised names still win.
#
# Keys are matched as substrings of the Firewalla-reported vendor, lowercased.
_VENDOR_CLASS = (
    # (vendor substring, category, manufacturer)
    ("sony interactive",      "gaming",    "Sony PlayStation"),
    ("nintendo",              "gaming",    "Nintendo"),
    ("valve corp",            "valve",     "Valve Steam Deck"),
    ("roku",                  "streaming", "Roku"),
    ("amazon technologies",   "streaming", "Amazon Fire"),
    ("google",                "streaming", "Google"),
    ("d&m holdings",          "tv",        "Denon/Marantz"),
    ("denon",                 "tv",        "Denon"),
    ("marantz",               "tv",        "Marantz"),
    ("yamaha",                "tv",        "Yamaha"),
    ("onkyo",                 "tv",        "Onkyo"),
    ("vizio",                 "tv",        "Vizio"),
    ("hisense",               "tv",        "Hisense"),
    ("tcl",                   "tv",        "TCL"),
    ("skyworth",              "tv",        "TCL/Skyworth"),
    ("lg electronics",        "tv",        "LG"),
    ("samsung",               "tv",        "Samsung"),
    ("sonos",                 "speaker",   "Sonos"),
    ("brother",               "printer",   "Brother"),
    ("seiko epson",           "printer",   "Epson"),
    ("canon",                 "printer",   "Canon"),
    ("hewlett",               "printer",   "HP"),
    ("oculus",                "vr",        "Meta Quest"),
    ("meta platforms",        "vr",        "Meta Quest"),
)


def _vendor_class(vendor):
    """(category, manufacturer) from a vendor string, or (None, None).

    'Apple, Inc.' is deliberately absent: Apple ships the Apple TV *and* every
    phone, laptop and watch in the house, so the vendor alone cannot tell a
    shared screen from a kid's pocket. Apple hardware is separated by OUI
    (oui_categories.streaming) and by hostname, never by vendor."""
    v = (vendor or "").lower()
    if not v or v == "unknown":
        return None, None
    for needle, cat, manu in _VENDOR_CLASS:
        if needle in v:
            return cat, manu
    return None, None


def _classify_mac(mac, hostname="", vendor=""):
    """Classify a MAC address by OUI prefix, hostname hints, then vendor."""
    mac_upper = mac.upper()
    infra_prefixes = _config.get("infrastructure_prefixes", [])
    for prefix in infra_prefixes:
        if mac_upper.startswith(prefix.upper()):
            return "infrastructure", "IoT/Infrastructure"

    oui = _cfg("oui_categories")
    for category, prefixes in oui.items():
        for prefix in prefixes:
            if mac_upper.startswith(prefix.upper()):
                return category, _oui_manufacturer(prefix, category)

    # Hostname hints
    hn = hostname.lower()
    if any(k in hn for k in ["switch", "nintendo"]):
        return "gaming", "Nintendo"
    if any(k in hn for k in ["xbox", "microsoft"]):
        return "gaming", "Microsoft Xbox"
    if any(k in hn for k in ["playstation", "ps5", "ps4"]):
        return "gaming", "Sony PlayStation"
    if any(k in hn for k in ["steam", "deck", "valve"]):
        return "gaming", "Valve Steam Deck"
    if any(k in hn for k in ["roku", "firetv", "fire tv", "fire-tv", "chromecast",
                             "appletv", "apple-tv", "googletv", "google-tv",
                             "amazon-", "shield"]):
        return "streaming", "Streaming Device"
    if any(k in hn for k in ["lgwebostv", "webos", "bravia", "smarttv", "smart-tv",
                             "hisense", "vizio", "tcl-", "tcl_"]):
        # Smart-TV panels stream by themselves — same governance as consoles.
        return "tv", "Smart TV"
    # Meta Quest hostnames / tokens. NOT "realitydevice" — that is Apple
    # Vision Pro's default name (a personal device, not a console).
    if any(k in hn for k in ["quest", "oculus", "vive"]):
        return "vr", "VR Headset"
    if "realitydevice" in hn or "vision pro" in hn or hn in ("avp", "apple vision pro"):
        return "apple_device", "Apple Vision Pro"
    # Printers advertise themselves clearly but their VENDOR is often the Wi-Fi
    # module maker, not the brand: a printer can report the maker of its
    # Wi-Fi module. Name first, vendor later, or it stays "unknown" and
    # gets guest-quarantined the first time someone prints during curfew.
    if any(k in hn for k in ["brother", "mfc", "laserjet", "officejet",
                             "epson", "canon", "printer", "deskjet"]):
        return "printer", "Printer"
    # A family names its TVs "<Room> TV". Word-boundary so "tv" inside another
    # word can't sweep an unrelated device in. This is the only thing that
    # identifies an Apple TV: Apple's vendor string is shared with every phone
    # and laptop in the house, so it is deliberately not a vendor signal.
    if re.search(r"\b(tv|television|téléviseur)\b", hn):
        return "tv", "Smart TV"
    if any(k in hn for k in ["iphone", "ipad", "macbook", "mac mini", "imac",
                             "ipod", "watch"]):
        return "apple_device", "Apple"
    if any(k in hn for k in ["galaxy", "pixel", "android", "oneplus"]):
        return "android_device", "Android"
    if any(k in hn for k in ["laptop", "-pc", "desktop"]):
        return "computer", "Computer"

    # Last resort before "unknown" — see _VENDOR_CLASS. Only reached when the
    # device advertised no usable name and its OUI is not in config.
    cat, manu = _vendor_class(vendor)
    if cat:
        return cat, manu

    return "unknown", "Unknown"


# ── NIC siblings: the console's OTHER network card ───────────────────────────
# Every console ships two NICs (Wi-Fi + Ethernet) with adjacent factory MACs,
# and only the one carrying traffic takes a DHCP lease. The idle one advertises
# no hostname at all, so `hostname_patterns` can never match it and columbo can
# never pin it — it is invisible to every identity path we have EXCEPT its OUI
# and its numeric adjacency to its twin.
#
# Left unhandled it becomes a curfew bypass: the second NIC of a console would be
# auto-filed into shared_devices, which follows the earliest-child schedule
# rather than the screen's own one, so a change from Wi-Fi to Ethernet would
# change which schedule governs it. Adopting the sibling into its twin's screen keeps
# ONE physical box under ONE schedule no matter which cable the kid picks.
_NIC_SIBLING_MAX_DELTA = 4   # vendors allocate a device's NICs a few apart


def _mac_int(mac):
    """Low 24 bits of a MAC as an int, or None if unparseable."""
    try:
        return int((mac or "").upper().replace(":", "").replace("-", "")[6:12], 16)
    except (ValueError, TypeError):
        return None


def _are_nic_siblings(mac_a, mac_b):
    """True when two MACs are plausibly two NICs of the SAME physical device.

    Requires identical OUI, a small numeric gap, and that neither address is
    locally-administered — randomized/private MACs are drawn from noise, so
    adjacency between them means nothing and would let an unrelated device
    inherit a console's curfew."""
    a, b = (mac_a or "").upper(), (mac_b or "").upper()
    if not a or not b or a == b:
        return False
    if a[:8] != b[:8]:
        return False
    if _is_private_mac(a) or _is_private_mac(b):
        return False
    ia, ib = _mac_int(a), _mac_int(b)
    if ia is None or ib is None:
        return False
    return abs(ia - ib) <= _NIC_SIBLING_MAX_DELTA


def _screen_for_nic_sibling(mac):
    """Screen key already enrolling a NIC sibling of this MAC, else None.

    Checks the static devices.yaml MACs only, never phonebook pins: a pin is a
    rotation guess, and adopting a second MAC off a guess would compound one
    wrong identity into two."""
    for skey, scr in (_cfg("screens") or {}).items():
        for enrolled in (scr.get("macs") or []):
            if _are_nic_siblings(mac, enrolled):
                return skey
    return None


def _dedupe_shared_against_screens(save=True):
    """Drop shared_devices entries whose MAC a screen already enforces.

    A MAC in both targets is not redundancy, it is a tug-of-war: the two
    schedules differ, both sides block and wake independently, so the
    wake of one can open a console while the curfew of the other still runs.
    Worse, columbo's `protected_macs()` refuses to pin any
    MAC listed under shared_devices — so a duplicated console MAC silently
    disabled that console's rotation-following pin entirely.

    Screens win: they are the more specific target and own a real schedule.
    Returns the list of (slug, mac, screen_key) removed."""
    shared = _cfg("shared_devices") or {}
    if not shared:
        return []
    screen_macs = {}
    for skey, scr in (_cfg("screens") or {}).items():
        for m in (scr.get("macs") or []):
            screen_macs[m.upper()] = skey
    dropped = []
    for slug, dev in list(shared.items()):
        mac = (dev.get("mac") or "").upper()
        if not mac:
            continue
        skey = screen_macs.get(mac)
        if skey:
            dropped.append((slug, mac, skey, "duplicate"))
            del _config["shared_devices"][slug]
            continue
        # Self-heal the state discovery already got wrong. A console's silent
        # second NIC that was filed into shared_devices BEFORE the sibling rule
        # existed stays there forever otherwise — discovery only fires on
        # first sight, and this MAC has long since been seen. Migrating it is
        # what puts one physical console back under one schedule.
        sib = _screen_for_nic_sibling(mac)
        if sib and _self_class_refusal(mac, (_cfg("screens") or {}).get(sib) or {}):
            sib = None   # a phone/Mac/speaker is never migrated into a screen
        if sib:
            scr = (_cfg("screens") or {}).get(sib) or {}
            macs = list(scr.get("macs") or [])
            if mac not in {m.upper() for m in macs}:
                macs.append(mac)
                scr["macs"] = macs
                if _config.get("screens") is not None:
                    _config["screens"][sib] = scr
            dropped.append((slug, mac, sib, "nic-sibling"))
            del _config["shared_devices"][slug]
    if dropped:
        for slug, mac, skey, why in dropped:
            if why == "duplicate":
                log.warning(f"CONFIG DEDUPE: shared_devices/{slug} ({mac}) is "
                            f"already enforced by screen '{skey}' — removing the "
                            f"shared duplicate (screen schedule wins; unblocks "
                            f"columbo pinning)")
            else:
                log.warning(f"CONFIG MIGRATE: shared_devices/{slug} ({mac}) is the "
                            f"second NIC of screen '{skey}' — moved into that "
                            f"screen so both cards share one curfew")
        if save:
            try:
                _save_config()
            except Exception as e:
                log.error(f"dedupe save failed: {e}")
    return dropped


def _oui_manufacturer(prefix, category):
    """Best-effort manufacturer name from prefix."""
    p = prefix.upper()
    if category == "gaming":
        if p.startswith(("7C:BB:8A", "98:B6:E9", "D8:6B:F7", "58:2F:40", "E8:4E:CE", "04:03:D6", "DC:68:EB")):
            return "Nintendo"
        if p.startswith(("00:D9:D1", "A8:E3:EE", "F8:46:1C", "28:3F:69", "00:04:1F", "FC:0F:E7", "28:0D:FC", "BC:60:A7", "78:C8:81")):
            return "Sony PlayStation"
        if p.startswith(("58:82:A8", "B4:09:31", "7C:ED:8D", "C8:3F:26", "60:45:BD", "2C:54:91", "98:5F:D3")):
            return "Microsoft Xbox"
    if category == "valve":
        return "Valve Steam Deck"
    if category == "streaming":
        if p.startswith(("B0:A7:32", "B0:A7:37", "D8:31:34", "84:D6:D0", "DC:B5:4F", "CC:6D:A0", "B8:3E:59", "AC:3A:7A", "88:DE:A9")):
            return "Roku"
        if p.startswith(("44:D9:E7", "FC:65:DE", "F0:F0:A4")):
            return "Amazon Fire"
        if p.startswith(("F0:72:EA", "54:60:09", "6C:AD:F8", "F4:F5:D8", "44:0F:B4")):
            return "Google"
    if category == "tv":
        if p.startswith(("8C:79:F5", "44:6D:57", "FC:03:9F")):
            return "Samsung"
        if p.startswith(("A8:23:FE", "00:E0:91", "58:FD:B1", "CC:A2:23")):
            return "LG"
        if p.startswith(("90:48:6C",)):
            return "TCL"
    return category.capitalize()


# ── Auto-Discovery ────────────────────────────────────────────

def _is_private_mac(mac):
    """Check if a MAC is a locally-administered (private/random) address.
    Bit 1 of the first octet is set in private MACs."""
    try:
        first_byte = int(mac.split(":")[0], 16)
        return bool(first_byte & 0x02)
    except (ValueError, IndexError):
        return False


# Generic Apple device-type hostnames carry NO owner signal — iOS/macOS
# broadcasts these bare words once Private Wi-Fi Address / Limit IP Address
# Tracking hides the device's real name. Matching one by substring against
# ANY family member's device label means whichever member is listed FIRST
# in devices.yaml silently "wins" ownership of every anonymous device in
# the house. A parent's tablet that reports only "iPad" would land in
# the personal_devices of a child and follow that curfew. A bare generic hostname must
# resolve to NO owner, never a guessed one; the normal new-device/discovery
# path then surfaces it for a human to /screen/assign.
_GENERIC_APPLE_HOSTNAMES = {
    "ipad", "ipad (private)", "iphone", "iphone (private)",
    "ipod", "ipod (private)", "watch", "watch (private)",
    "apple watch", "apple watch (private)",
    "mac", "mac (private)", "macbook", "macbook (private)",
    "macbook air", "macbook air (private)",
    "macbook pro", "macbook pro (private)",
    "imac", "imac (private)", "mac mini", "mac mini (private)",
}

# Same predicate as columbo.vendor_name_mismatch. An Apple-word label on a
# known non-Apple NIC is a lie (a speaker named "Living Room Apple TV"). A private
# MAC has vendor Unknown and is NOT a lie: a kid can rename a console, and
# that enrollment stays until a person removes it.
_APPLE_LABEL_WORDS = ("iphone", "ipad", "macbook", "imac", "apple tv", "appletv",
                      "airpods", "watch", "realitydevice", "vision pro")


def _vendor_label_lie(name, vendor):
    n = (name or "").lower()
    v = (vendor or "").lower()
    if not n or not v or v in ("unknown", "n/a", ""):
        return False
    return any(w in n for w in _APPLE_LABEL_WORDS) and "apple" not in v


def _label_is_enrolled_screen_name(hostname):
    """True when the display name is exactly an enrolled screen's name.

    A rotated phone advertises its own name. The box still saying "Basement
    Apple TV" is the screen's label, not a person's, and must not auto-enroll.
    """
    hn = _fold_label(hostname)
    if not hn:
        return False
    for scr in (_cfg("screens") or {}).values():
        if isinstance(scr, dict) and _fold_label(scr.get("name")) == hn:
            return True
    return False


def _find_owner_by_hostname(hostname):
    """Match a hostname to a known family member's device.
    Handles MAC randomization: same person, different MAC, same hostname
    — and renames: also_known_as + remembered aliases of enrolled MACs
    still identify the owner so a renamed phone cannot escape curfew
    matching when its Private Wi-Fi Address rotates.

    A bare generic device-type hostname (_GENERIC_APPLE_HOSTNAMES) never
    resolves to an owner, no matter what it's compared against — it is a
    device TYPE every family member owns at least one of, not an identity."""
    if not hostname:
        return None, None
    hn = _fold_label(hostname)
    if not hn:
        return None, None
    if hn in _GENERIC_APPLE_HOSTNAMES:
        return None, None
    # Token-bounded, not raw substring: a short name can stand inside a longer
    # word, and the device would go to the wrong person. Apostrophes drop
    # before tokenizing, so the DHCP form
    # "Jordans-iPhone" still equals "Jordan's iPhone" token for token.
    ht = _label_tokens(hostname)

    def _label_hit(label):
        fl = _fold_label(label)
        if not fl:
            return False
        if fl in _GENERIC_APPLE_HOSTNAMES:
            # A stored label that is itself just a placeholder from a past
            # ambiguous auto-add (e.g. "iPad (private)") must not be used
            # to claim a new device either — same bug, other direction.
            return hn == fl
        lt = _label_tokens(label)
        return hn == fl or _tokens_contain(lt, ht) or _tokens_contain(ht, lt)

    for member, info in _cfg("family").items():
        for dev in info.get("personal_devices", []):
            labels = [dev.get("name", "")]
            labels.extend(dev.get("also_known_as") or [])
            mac = (dev.get("mac") or "").upper()
            if mac:
                labels.extend(_aliases_for_mac(mac))
            for lab in labels:
                if _label_hit(lab):
                    return member, dev.get("mac", "")
        # Also check member name directly (e.g., "Jordan's iPhone" names
        # "jordan"). A token must START with the member name — DHCP sanitizes
        # "Jordan's iPhone" to "Jordans-iPhone" and some devices run the words
        # together ("JordansiPad"), so a trailing remainder is fine — but a
        # name buried inside another word is not.
        m = _fold_label(member)
        if m and any(t.startswith(m) for t in ht):
            return member, None
    return None, None


def _label_tokens(s):
    """Accent-folded lowercase alphanumeric tokens, apostrophes removed first."""
    f = _fold_label(s).replace("'", "").replace("’", "")
    return [t for t in re.split(r"[^a-z0-9]+", f) if t]


def _tokens_contain(big, small):
    """True if `small` is a contiguous run of whole tokens inside `big`."""
    n = len(small)
    return n > 0 and any(big[i:i + n] == small for i in range(len(big) - n + 1))


def _reconcile_known_identity_names(hosts):
    """Keep identity attached across renames.

    Curfew identity is the MAC. When Firewalla (or the device itself) changes
    the display name, we:
      1. Remember old + new as aliases (rotation / discovery still match)
      2. Soft-update in-memory config display names (Holocron stays truthful)
      3. NEVER remove the MAC from known/enforce sets

    A kid renaming "Living Room Apple TV" → "Den Room" (or anything else)
    therefore cannot drop the device out of curfew."""
    if not hosts:
        return
    renames = []
    for h in hosts:
        mac = (h.get("mac") or "").upper()
        if not mac or not _is_known_mac(mac):
            continue
        live = (h.get("name") or "").strip()
        if not live:
            continue
        _remember_alias(mac, live)
        prev = _mac_live_names.get(mac)
        if prev and _fold_label(prev) != _fold_label(live):
            _remember_alias(mac, prev)
            renames.append((mac, prev, live))
            # Soft-update in-memory display names so status API tracks rename
            # without rewriting devices.yaml (operator durability stays manual).
            for skey, scr in (_cfg("screens") or {}).items():
                smacs = {m.upper() for m in (scr.get("macs") or [])}
                if mac not in smacs:
                    continue
                old_name = scr.get("name") or ""
                aka = list(scr.get("also_known_as") or [])
                if old_name and _fold_label(old_name) != _fold_label(live):
                    if old_name not in aka:
                        aka.append(old_name)
                    scr["also_known_as"] = aka
                    scr["name"] = live
                elif not old_name:
                    scr["name"] = live
            for skey, sdev in (_cfg("shared_devices") or {}).items():
                if (sdev.get("mac") or "").upper() == mac:
                    old_name = sdev.get("name") or ""
                    if old_name and _fold_label(old_name) != _fold_label(live):
                        aka = list(sdev.get("also_known_as") or [])
                        if old_name not in aka:
                            aka.append(old_name)
                        sdev["also_known_as"] = aka
                        sdev["name"] = live
            for member, info in (_cfg("family") or {}).items():
                for dev in info.get("personal_devices") or []:
                    if (dev.get("mac") or "").upper() != mac:
                        continue
                    old_name = dev.get("name") or ""
                    if old_name and _fold_label(old_name) != _fold_label(live):
                        aka = list(dev.get("also_known_as") or [])
                        if old_name not in aka:
                            aka.append(old_name)
                        dev["also_known_as"] = aka
                        dev["name"] = live
            if mac in _discovered_devices:
                _discovered_devices[mac]["name"] = live
        _mac_live_names[mac] = live
    for mac, prev, live in renames:
        log.info(
            f"RENAME (identity preserved): {mac} '{prev}' → '{live}' "
            f"— curfew still enforces this MAC; alias recorded"
        )


async def _try_promote_columbo_personal_mac(session, mac, live_name="", vendor=""):
    """Promote a rotated private MAC in _discovered_devices to its family owner
    once Columbo resolves its identity (phonebook member pin or fw-identity
    personal class + matching family device label).

    Closes the delayed-Bonjour gap:
    on the first poll after Wi-Fi association, Firewalla's host name is often
    empty so first-discovery puts the private MAC into _discovered_devices as
    'unknown'. Minutes later Columbo identifies it from Bonjour/DHCP, but
    without delayed promotion it stayed in _discovered_devices and was
    auto-paused as a stranger on its next curfew wake edge.

    Spoof-safe: for a MAC already in _discovered_devices, a bare Firewalla
    display label `live_name` is ONLY trusted when Columbo's fw-identity
    oracle confirms a personal self-advertised class (iphone/ipad/watch/mac).
    """
    mac_u = (mac or "").upper()
    if not mac_u or not _is_private_mac(mac_u):
        return False
    if mac_u in _all_known_macs(_config or {}):
        return True

    family = _cfg("family") or {}
    owner = None
    label = (live_name or "").strip()
    # A Firewalla display name is not identity when the NIC proves it is an
    # Apple-word lie, or when it is exactly an enrolled screen's name. A
    # phonebook pin below is still trusted. dhcp/Bonjour still are.
    if _vendor_label_lie(label, vendor) or _label_is_enrolled_screen_name(label):
        label = ""

    # 1. Authoritative Columbo phonebook member pin (e.g. morgan_macbook, morgan_iphone)
    book = _phonebook_load()
    member_horizon = time.time() - 30 * 86400
    for key, rec in book.items():
        if key.startswith("_") or not isinstance(rec, dict):
            continue
        if (rec.get("mac") or "").upper() == mac_u \
                and rec.get("last_confirmed", 0) >= member_horizon:
            cand_owner = key.split("_", 1)[0].lower()
            if cand_owner in family:
                owner = cand_owner
                label = label or (rec.get("name") or "").strip() or key
                break

    # 2. Columbo fw-identity.json personal class + known family hostname match
    if not owner:
        hosts_fwi, age = _fw_identity()
        fwi = hosts_fwi.get(mac_u.lower()) if (age is not None and age <= FW_IDENTITY_MAX_AGE_S) else None
        if isinstance(fwi, dict) and str(fwi.get("cls") or "").lower() in {"iphone", "ipad", "watch", "mac"}:
            for cand_name in (fwi.get("bonjour"), fwi.get("dhcp"), label):
                if not cand_name:
                    continue
                cand_owner, _ = _find_owner_by_hostname(cand_name)
                if cand_owner and cand_owner in family:
                    owner = cand_owner
                    label = label or cand_name
                    break

    if not owner or owner not in family:
        return False

    devices = family[owner].setdefault("personal_devices", [])
    if not any((d.get("mac") or "").upper() == mac_u for d in devices if isinstance(d, dict)):
        disp = label if label.endswith("(private)") else f"{label or mac_u} (private)"
        devices.append({"name": disp, "mac": mac_u})
        _save_config()
        log.info(f"COLUMBO MAC ROTATION PROMOTED: {disp} ({mac_u}) → {owner}")

    _known_macs.add(mac_u)
    _discovered_devices.pop(mac_u, None)

    g = _guest_devices.pop(mac_u, None)
    if g and g.get("auto_paused_curfew"):
        role = str(family[owner].get("role", "")).lower()
        if role != "child" or not _target_curfew_active(owner):
            await _unblock_mac(session, mac_u, f"columbo identified {owner} personal device")
            log.info(f"COLUMBO STRANGER UNPAUSE: {mac_u} belongs to {owner} — unblocked")
    return True


async def _maybe_flush_pending_stranger_alert(session, mac, rec, host):
    """Deliver a deferred first-discovery stranger-pause alert once Columbo's
    grace window has elapsed and the MAC is still paused & unidentified."""
    pending = rec.get("pending_curfew_alert")
    if not isinstance(pending, dict):
        return False
    if time.time() < float(pending.get("until") or 0):
        return False
    rec.pop("pending_curfew_alert", None)
    mac_u = (mac or "").upper()
    g = _guest_devices.get(mac_u) or {}
    if not g.get("auto_paused_curfew") or g.get("parent_approved"):
        return False
    if _is_yaml_or_pin_enrolled(mac_u) or _fw_host_exempt_group(host):
        return False
    name = (host.get("name") or "").strip() or rec.get("name") or mac_u
    ip = host.get("ip") or rec.get("ip") or "?"
    lead = _columbo_host_lead(mac_u, host)
    lead_txt = f" [{lead}]" if lead else ""
    sev, _rep = _stranger_alert_record_and_severity(mac_u)
    await _notify_parents(
        session,
        "Unknown device PAUSED during curfew",
        f"'{name}' ({ip}) joined during curfew — auto-paused.{lead_txt} "
        f"Will auto-unblock at wake; move out of Firewalla Quarantine or "
        f"assign via /screen/assign.",
        severity=sev,
    )
    return True


async def _maybe_release_fw_exempt_guest(session, mac, host):
    """If Firewalla/Columbo moved a curfew-paused stranger into a trusted group
    (e.g. Family, IoT, Wearables, Infra), release the guest pause cleanly."""
    exempt_grp = _fw_host_exempt_group(host)
    if not exempt_grp:
        return None
    mac_u = (mac or "").upper()
    g = _guest_devices.get(mac_u)
    if g and g.get("auto_paused_curfew"):
        res = await _unblock_mac(session, mac_u, f"firewalla group '{exempt_grp}' — unblocked")
        if res is not None:
            _guest_devices.pop(mac_u, None)
            _persist_remove_guest(mac_u)
            log.info(f"FIREWALLA GROUP UNPAUSE: {mac_u} tagged '{exempt_grp}' — unblocked")
    return exempt_grp


async def _check_new_devices(session, hosts):
    """Detect new devices, classify, and handle them.
    Handles MAC randomization by matching hostnames to known devices."""
    now = datetime.now()
    await _refresh_fw_tags(session)
    # Renames on known MACs first — identity is MAC, never drop on name change.
    _reconcile_known_identity_names(hosts)
    for h in hosts:
        mac = h.get("mac", "").upper()
        if mac:
            exempt_grp = await _maybe_release_fw_exempt_guest(session, mac, h)
        else:
            exempt_grp = None
        if not mac or _is_known_mac(mac):
            # Still refresh discovery registry name if we track it.
            # Also: previously-seen unknowns are in _known_macs via the
            # discovery_log restore — they never re-enter first-discovery.
            # Catch offline→online during curfew here (Quest rejoin gap).
            if mac and mac in _discovered_devices:
                rec = _discovered_devices[mac]
                prev_online = bool(rec.get("online"))
                live = (h.get("name") or "").strip()
                if live:
                    rec["name"] = live
                if h.get("ip"):
                    rec["ip"] = h.get("ip")
                rec["last_seen"] = now.isoformat()
                rec["fw_groups"] = sorted(_fw_host_group_names(h))
                rec["fw_exempt_group"] = exempt_grp
                if await _try_promote_columbo_personal_mac(
                    session, mac, live or rec.get("name", ""),
                    vendor=h.get("macVendor") or h.get("vendor") or "",
                ):
                    continue
                if exempt_grp:
                    rec.pop("pending_curfew_alert", None)
                    rec["online"] = h.get("online", False)
                    continue
                await _maybe_flush_pending_stranger_alert(session, mac, rec, h)
                await _maybe_pause_stranger_online_edge(
                    session, mac, rec, h, prev_online)
                rec["online"] = h.get("online", False)
            continue
        if mac in _discovered_devices:
            rec = _discovered_devices[mac]
            prev_online = bool(rec.get("online"))
            live = (h.get("name") or "").strip()
            if live:
                rec["name"] = live
            if h.get("ip"):
                rec["ip"] = h.get("ip")
            rec["last_seen"] = now.isoformat()
            rec["fw_groups"] = sorted(_fw_host_group_names(h))
            rec["fw_exempt_group"] = exempt_grp
            if await _try_promote_columbo_personal_mac(
                session, mac, live or rec.get("name", ""),
                vendor=h.get("macVendor") or h.get("vendor") or "",
            ):
                continue
            if exempt_grp:
                rec.pop("pending_curfew_alert", None)
                rec["online"] = h.get("online", False)
                continue
            await _maybe_flush_pending_stranger_alert(session, mac, rec, h)
            await _maybe_pause_stranger_online_edge(
                session, mac, rec, h, prev_online)
            rec["online"] = h.get("online", False)
            continue

        # New MAC — check if it's a private MAC for a known device
        hostname = h.get("name", "") or ""
        is_private = _is_private_mac(mac)
        vendor = h.get("macVendor") or h.get("vendor") or ""

        if is_private:
            if await _try_promote_columbo_personal_mac(session, mac, hostname, vendor=vendor):
                continue
            if hostname:
                # A vendor-proven lie, or the screen's own name, is not a person.
                if (not _vendor_label_lie(hostname, vendor)
                        and not _label_is_enrolled_screen_name(hostname)):
                    owner, known_mac = _find_owner_by_hostname(hostname)
                    if owner:
                        # This is a known person's device with a rotated MAC
                        log.info(f"MAC ROTATION: {hostname} ({mac}) → {owner} (private addr)")
                        # Add this MAC to the person's device list in config
                        family = _cfg("family")
                        if owner in family:
                            devices = family[owner].get("personal_devices", [])
                            if not any(d["mac"].upper() == mac for d in devices):
                                devices.append({"name": f"{hostname} (private)", "mac": mac})
                                _save_config()
                                log.info(f"AUTO-ADDED private MAC {mac} to {owner}")
                        _known_macs.add(mac)
                        continue
            else:
                _nudge_columbo(f"new unnamed private MAC {mac}")

        category, manufacturer = _classify_mac(
            mac, hostname, h.get("macVendor") or h.get("vendor") or "")

        if category == "infrastructure":
            _known_macs.add(mac)
            continue

        device_info = {
            "mac": mac,
            "name": hostname or f"Unknown ({mac[-8:]})",
            "ip": h.get("ip", ""),
            "category": category,
            "manufacturer": manufacturer,
            "first_seen": now.isoformat(),
            "last_seen": now.isoformat(),
            "online": h.get("online", False),
            "auto_assigned": False,
            "fw_groups": sorted(_fw_host_group_names(h)),
            "fw_exempt_group": exempt_grp,
        }
        _discovered_devices[mac] = device_info
        _known_macs.add(mac)

        log.info(f"NEW DEVICE: {hostname or mac} [{category}/{manufacturer}] IP={h.get('ip', '?')}")

        # Auto-assign gaming/streaming devices as shared — UNLESS the hostname
        # matches a screen's hostname_patterns: that's a known console whose
        # MAC rotated before columbo's next pass. Adding it to shared_devices
        # would permanently pollute config with dead MACs and hand the screen's
        # schedule fight to the shared target. Columbo
        # pins it to its screen within ~2 min; enforcement follows the pin.
        _screen_class = category in ("gaming", "valve", "streaming", "tv")
        # Sibling evidence is NOT gated on category. Matching an enrolled
        # screen's OUI *and* landing within a few addresses of it is stronger
        # evidence than any classifier verdict — and it is exactly the case
        # where the classifier has least to work with, because the idle NIC
        # advertises no name. A nameless Apple TV second card classifies
        # "unknown" (Apple vendor is ambiguous by design, see _vendor_class);
        # without this it would fall through to the guest-quarantine path and
        # get MAC-blocked as a presumed friend's phone.
        _sibling_key = _screen_for_nic_sibling(mac)
        # Same self-class guard as _adopt_mac_to_screen:
        # a phone/Mac/speaker is never written into a screen by ANY path.
        if _sibling_key and _self_class_refusal(
                mac, (_cfg("screens") or {}).get(_sibling_key) or {}):
            log.warning(f"NIC SIBLING REFUSED: {mac} ({hostname or manufacturer}) "
                        f"resembles screen '{_sibling_key}' hardware but "
                        f"{_self_class_refusal(mac, (_cfg('screens') or {}).get(_sibling_key) or {})}")
            _sibling_key = None

        if _screen_class and _hostname_matches_screen(hostname):
            skey = _hostname_matches_screen(hostname)
            log.info(f"NEW DEVICE {mac} ({hostname}): matches screen "
                     f"'{skey}' hostname_patterns — deferring to columbo pin, "
                     f"NOT auto-adding to shared_devices")
            # Don't WAIT for columbo's 120s timer: a console joining
            # mid-curfew on a fresh MAC would otherwise enjoy ~2-4 min of
            # internet before the pin lands. Nudge an immediate pass; the pin then flows through
            # the NORMAL curfew path (holds, notifications, ledger) on the
            # next tick — no new enforcement machinery, just less waiting.
            _nudge_columbo(f"new {skey}-pattern device {mac} during "
                           f"{'curfew' if _is_any_child_curfew_active() else 'daytime'}")
        elif _sibling_key:
            # The enrolled console's OTHER NIC. It has no hostname to match and
            # columbo can never pin it, so — unlike the rotation case above — we
            # DO write the MAC into the screen's static list. That is the only
            # place it can ever be enforced from, and it makes the second NIC
            # inherit its twin's schedule, holds and wake instead of landing in
            # shared_devices under a different one.
            scr = (_cfg("screens") or {}).get(_sibling_key) or {}
            macs = list(scr.get("macs") or [])
            if mac not in {m.upper() for m in macs}:
                macs.append(mac)
                scr["macs"] = macs
                if _config.get("screens") is not None:
                    _config["screens"][_sibling_key] = scr
                    try:
                        _save_config()
                    except Exception as e:
                        log.error(f"NIC-sibling adopt save failed ({mac}): {e}")
            _known_macs.add(mac)
            _remember_alias(mac, hostname)
            log.warning(
                f"NIC SIBLING ADOPTED: {mac} ({hostname or manufacturer}) is the "
                f"second network card of screen '{_sibling_key}' — enrolled there "
                f"under that screen's schedule, NOT auto-added to shared_devices "
                f"(a console must not change curfew by changing cable)"
            )
            await _notify_parents(
                session,
                "Console second NIC enrolled",
                f"'{hostname or manufacturer}' ({mac}) matches the hardware of "
                f"{_friendly_name(_sibling_key)} — it is that console's other "
                f"network card and now follows the same curfew.",
                severity="info",
            )
            # If it appeared mid-curfew it must be shut immediately, not at the
            # next onset — the screen is already blocked and this MAC is not.
            if _target_curfew_active(_sibling_key) or _sibling_key in _blocked_screens:
                await _block_mac(session, mac, f"curfew ({_sibling_key} NIC sibling)")
                log.warning(f"NIC SIBLING {mac} adopted DURING an active "
                            f"'{_sibling_key}' block — paused immediately")
        elif _screen_class:
            slug = _slugify(hostname or manufacturer, mac)
            if _config.get("shared_devices") is None:
                _config["shared_devices"] = {}
            _config["shared_devices"][slug] = {
                "name": hostname or f"{manufacturer} ({mac[-8:]})",
                "mac": mac,
            }
            _save_config()
            device_info["auto_assigned"] = True
            log.info(f"AUTO-ASSIGNED: {mac} → shared_devices/{slug}")

            # Alert parents
            await _notify_parents(
                session,
                "New gaming device detected",
                f"{manufacturer} device '{hostname or mac}' joined the network and was auto-added to shared devices.",
                severity="info",
            )
        elif category in _CURFEW_STRANGER_CATEGORIES and h.get("online"):
            # Private-MAC / OUI-miss rotation of an *enrolled* screen must
            # never be treated as an intruder (also not when the OUI
            # classifier says "unknown" after a rotation).
            # Match hostname against screen identity labels /
            # patterns — same path as gaming/tv + hostname_patterns above —
            # pin the MAC, do NOT guest-pause.
            skey = _hostname_matches_screen(hostname) if hostname else None
            # The label matcher is a substring test ("iPhone" ⊂ "Jordans-iPhone"):
            # ask the device before pinning it. A refused
            # MAC falls through to the stranger branch below — paused mid-curfew,
            # reviewed off-curfew — exactly like any unknown device.
            if skey:
                _why = _self_class_refusal(mac, (_cfg("screens") or {}).get(skey) or {})
                if _why:
                    log.warning(f"KNOWN SCREEN ROTATION REFUSED: {mac} '{hostname}' "
                                f"→ '{skey}': {_why} — treating as an unknown device")
                    skey = None
            if skey:
                log.info(
                    f"KNOWN SCREEN ROTATION (unknown OUI): {mac} "
                    f"'{hostname}' → screen '{skey}' — not an intruder; "
                    f"pinning MAC, skipping guest quarantine"
                )
                scr = (_cfg("screens") or {}).get(skey) or {}
                macs = list(scr.get("macs") or [])
                if mac not in {m.upper() for m in macs}:
                    macs.append(mac)
                    scr["macs"] = macs
                    if _config.get("screens") is not None:
                        _config["screens"][skey] = scr
                        try:
                            _save_config()
                        except Exception as e:
                            log.warning(f"pin screen MAC save failed: {e}")
                _known_macs.add(mac)
                _remember_alias(mac, hostname)
                _nudge_columbo(f"known-screen rotation {skey} {mac}")
            # Two modes, gated by whether any child curfew is active.
            #
            # Off-curfew: dashboard-only review queue, not a phone-buzzing
            # alert. Operator reviews via Holocron at their leisure + assigns
            # via /screen/assign.
            #
            # During-curfew: an unknown MAC joining mid-curfew is assumed
            # to belong to a visitor and
            # auto-paused at the iptables MAC level (so DoH / Private Relay
            # / VPN can't bypass). Tracked in _guest_devices with
            # `auto_paused_curfew=True` so the wake-time sweep can unpause
            # automatically — a real guest just experiences a curfew-window
            # blip, no permanent damage; a real bypass attempt is closed.
            elif exempt_grp:
                log.info(
                    f"NEW DEVICE {mac} ({hostname or 'unnamed'}) in Firewalla exempt "
                    f"group '{exempt_grp}' — skipping curfew stranger pause"
                )
            elif _is_any_child_curfew_active():
                # Fail-closed: always MAC-pause immediately (never leave a
                # bypass window). For a brand-new unnamed private MAC when
                # Columbo is installed, defer ONLY the parent alert by
                # _COLUMBO_GRACE_SECONDS so a family rotation identified by the
                # nudged Columbo pass auto-unblocks silently with zero spam.
                paused_ok = await _auto_pause_stranger_curfew(
                    session, mac, hostname or mac, h.get("ip", "?"),
                    "unknown-during-curfew auto-pause",
                )
                lead = _columbo_host_lead(mac, h)
                lead_txt = f" [{lead}]" if lead else ""
                if paused_ok:
                    if is_private and not hostname and COLUMBO_SCRIPT.exists():
                        device_info["pending_curfew_alert"] = {
                            "until": time.time() + _COLUMBO_GRACE_SECONDS,
                        }
                        log.info(
                            f"NEW PRIVATE MAC {mac} paused during curfew — "
                            f"holding parent alert {_COLUMBO_GRACE_SECONDS}s "
                            f"for Columbo identity pass"
                        )
                    else:
                        sev, _rep = _stranger_alert_record_and_severity(mac)
                        await _notify_parents(
                            session,
                            "Unknown device PAUSED during curfew",
                            f"'{hostname or mac}' ({h.get('ip', '?')}) joined "
                            f"during curfew — auto-paused.{lead_txt} Will "
                            f"auto-unblock at wake; move out of Firewalla "
                            f"Quarantine or assign via /screen/assign.",
                            severity=sev,
                        )
                else:
                    await _notify_parents(
                        session,
                        "Unknown device joined during curfew (pause FAILED)",
                        f"'{hostname or mac}' ({h.get('ip', '?')}) joined "
                        f"during curfew but pause attempt failed.{lead_txt} "
                        f"Manual action required via /screen/assign.",
                        severity="critical",
                    )
            else:
                await _notify_parents(
                    session,
                    "Unknown device on network",
                    f"New device '{hostname or mac}' (IP: {h.get('ip', '?')}) joined the network. Assign it via /screen/assign.",
                    severity="info",
                )

        # Log discovery
        try:
            db = sqlite3.connect(str(DB_PATH))
            db.execute(
                "INSERT INTO discovery_log (timestamp, mac, name, category, manufacturer, auto_action) VALUES (?,?,?,?,?,?)",
                (now.isoformat(), mac, hostname, category, manufacturer,
                 "auto_shared" if device_info["auto_assigned"] else "alert"),
            )
            db.commit()
            db.close()
        except Exception as e:
            log.error(f"Discovery log: {e}")

    # An error in this rule must never stop the tick that enforces the curfews.
    try:
        await _unowned_device_check(session, hosts)
    except Exception as e:
        log.error(f"Unowned device check: {e}")


def _slugify(name, mac):
    """Generate a config-safe slug from a device name."""
    import re
    slug = re.sub(r'[^a-z0-9]+', '_', (name or "device").lower()).strip('_')
    if not slug:
        slug = f"device_{mac[-5:].replace(':', '')}"
    # Ensure uniqueness
    existing = set(_cfg("shared_devices").keys())
    base = slug
    n = 1
    while slug in existing:
        n += 1
        slug = f"{base}_{n}"
    return slug


# ── Presence Tracking ─────────────────────────────────────────

def _presence_member_macs(member, info):
    """MACs whose Wi-Fi presence means "this child is up": static phone_mac,
    devices.yaml personal_devices, and live phonebook pins (the only source
    that survives Private Wi-Fi MAC rotation). A device with `presence: false`
    is excluded — an always-on laptop left on Wi-Fi would otherwise read
    "awake" all night, even while it is curfew-paused. Presence only; it has
    no effect on enforcement."""
    macs = set()
    phone_mac = (info.get("phone_mac") or "").upper()
    if phone_mac:
        macs.add(phone_mac)
    macs.update(dev["mac"].upper() for dev in info.get("personal_devices") or []
                if isinstance(dev, dict) and dev.get("mac") and dev.get("presence", True) is not False)
    macs.update(_phonebook_member_macs(member))
    return macs


async def _poll_presence(session):
    """Check which family members' phones are on WiFi."""
    global _all_hosts_cache, _host_online_cache

    hosts_data = await _bridge_get(session, "/hosts")
    if not hosts_data:
        return

    hosts = hosts_data.get("hosts", [])
    _all_hosts_cache = hosts
    _host_online_cache = {h["mac"].upper() for h in hosts if h.get("online")}

    # Local ARP fallback: Firewalla's `online` flag can say False for every device
    # when the bridge SDK is in a stale state. A kid physically on the
    # house WiFi must register as present regardless of what Firewalla thinks.
    # We OR the Firewalla-online set with this host's own ARP cache.
    arp_online = _arp_mac_set()
    combined_online = _host_online_cache | arp_online
    if arp_online - _host_online_cache:
        # Log once per tick when ARP rescues MACs Firewalla missed
        rescued = len(arp_online - _host_online_cache)
        log.debug(f"presence: ARP rescued {rescued} MAC(s) Firewalla marked offline")

    now = datetime.now()
    now_ts = time.time()

    for member, info in _cfg("family").items():
        if info.get("role") != "child":
            continue
        # Union of every identity we have for this child: static phone_mac,
        # devices.yaml personal_devices, and live phonebook pins (the only
        # source that survives Private Wi-Fi MAC rotation). An empty
        # phone_mac no longer skips the member — the phonebook covers them.
        member_macs = _presence_member_macs(member, info)
        if not member_macs:
            continue

        was_present = _phone_presence.get(member, False)
        is_present = bool(member_macs & combined_online)

        _phone_presence[member] = is_present
        if is_present:
            _phone_last_seen[member] = now_ts

        if was_present != is_present:
            log.info(f"PRESENCE: {member}'s phone {'ONLINE' if is_present else 'OFFLINE'}")
            try:
                db = sqlite3.connect(str(DB_PATH))
                db.execute("INSERT INTO presence_log (timestamp, member, online) VALUES (?,?,?)",
                           (now.isoformat(), member, is_present))
                db.commit()
                db.close()
            except Exception as e:
                log.error(f"Presence DB: {e}")

    # Auto-discovery check
    await _check_new_devices(session, hosts)
    # Steam Deck / Switch / Quest: OUI + hostname identity (even without flows)
    try:
        await _scan_host_screen_identity(session, hosts)
    except Exception as e:
        log.error(f"Host screen identity: {e}", exc_info=True)
    # Keep enrolled labels true on every system (FW name + device-canon)
    try:
        await _reconcile_enrolled_labels(session, hosts)
    except Exception as e:
        log.error(f"Enrolled label reconcile: {e}", exc_info=True)
    # Enrolled screen MACs that say they are a phone/Mac/speaker: tell a parent
    try:
        await _alert_screen_self_class(session)
    except Exception as e:
        log.error(f"Screen self-class audit: {e}", exc_info=True)


# ── Enforcement Primitives ────────────────────────────────────

def _arp_mac_set() -> set[str]:
    """Parse `arp -an` and return the set of uppercase MACs on en1 (LAN).

    Acts as a corroborating source for phone-presence when Firewalla's `online`
    flag has drifted. ARP entries only appear after real L2 traffic, so a MAC
    in this set is genuinely on the LAN right now (or within the OS arp TTL).

    Called every enforcement tick; ~10-50ms. Safe on macOS + Linux.
    """
    import subprocess
    import re
    try:
        out = subprocess.run(
            ["arp", "-an"], capture_output=True, text=True, timeout=3
        ).stdout
    except Exception:
        return set()
    macs: set[str] = set()
    for line in out.splitlines():
        if "en1" not in line and "eth0" not in line:
            continue
        m = re.search(r"at ([0-9a-f]{1,2}(?::[0-9a-f]{1,2}){5})", line)
        if not m:
            continue
        # Normalize: each octet to 2 hex digits, uppercase, colon-separated
        octs = [o.zfill(2) for o in m.group(1).split(":")]
        macs.add(":".join(octs).upper())
    return macs


def _host_blocked(host):
    """Tri-state block truth for a device: True / False / None(=UNKNOWN).

    Prefers the bridge's derived `blocked` field — it reflects the presence of a
    {type:mac, action:block} policy, the real cross-model block primitive. Falls
    back to the legacy acl==False reading only for an older bridge that predates
    `blocked`. (In Firewalla acl:false actually EXEMPTS a device from enforcement,
    so the legacy reading was inverted; kept only for transitional compatibility.)

    A missing/None host is UNKNOWN, never "not blocked": kids' devices SLEEP
    during curfew, dropping out of the box host inventory, while the box-level
    mac-block policy stays active. Reading missing-as-unblocked would report
    a false DRIFT on every tick. Callers must branch on
    `is True` / `is False` and treat None as inconclusive.
    """
    if not host:
        return None
    b = host.get("blocked")
    if b is not None:
        return bool(b)
    if host.get("present") is False:
        # Host absent from inventory and the bridge couldn't derive a
        # policy-list answer — there is no truthful signal here.
        return None
    pol = host.get("policy") or {}
    if "acl" in pol:
        return pol.get("acl") is False
    return None


async def _verify_acl(session, mac, expected):
    """Closed-loop check: re-read Firewalla state and confirm the block landed.

    `expected is True`  → we want the device ALLOWED  (not blocked).
    `expected is False` → we want the device BLOCKED.
    Returns True on agreement, False on VERIFIED drift, None when the state is
    unknowable (bridge down, device absent from the box inventory). None must
    never be read as drift — escalation is reserved for "we KNOW it didn't
    land," never "we can't check." Brief sleep lets the box propagate.
    """
    await asyncio.sleep(1.0)
    current = await _bridge_get(session, f"/host/{mac}")
    blocked = _host_blocked(current)
    if blocked is None:
        return None
    if expected is True:
        return not blocked           # want allowed
    return blocked                   # want blocked


async def _block_mac(session, mac, reason="curfew", target=None):
    """Ledger-wrapped MAC pause: on any successful pause, the MAC is recorded
    in paused_macs so it can ALWAYS be found and released later — even after
    it vanishes from every live enforce set (rotation, pin aging, eviction).
    See _paused_ledger_sweep for the release side."""
    result = await _block_mac_inner(session, mac, reason)
    if result is not None:
        _paused_ledger_record(mac, target, reason)
    return result


QUARANTINE_PATH = Path(os.environ.get(
    "SANCTUM_QUARANTINE_FILE", str(Path.home() / ".sanctum/state/quarantine.json")))


def _quarantined_macs():
    """MAC -> record for devices under a SECURITY quarantine (security daemon
    fw_pause_device writes this file; fw_unpause_device clears it). Missing
    file = none. Unreadable file = none, logged — it can't say which MACs."""
    try:
        data = json.loads(QUARANTINE_PATH.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.error(f"quarantine file unreadable ({QUARANTINE_PATH}): {e}")
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k).upper(): (v if isinstance(v, dict) else {}) for k, v in data.items()}


async def _unblock_mac(session, mac, reason="wake"):
    """Ledger-wrapped unpause: a verified unpause clears the ledger row (box
    pauses are global per-MAC, so any successful unpause frees the MAC
    regardless of which target originally asked).

    A MAC under security quarantine is NEVER unpaused here. Box pauses are one
    per MAC, so without this check a curfew wake (or the ledger sweep) would
    silently lift a security quarantine. The curfew's own
    lift still counts as landed — the device stays paused for a different
    owner, which the log line and `kept_quarantined` say."""
    q = _quarantined_macs().get((mac or "").upper())
    if q is not None:
        log.warning(f"QUARANTINE HOLD: {mac} stays paused ({reason}) — quarantined by "
                    f"{q.get('by', '?')} since {q.get('since', '?')}; lift with fw_unpause_device")
        _paused_ledger_clear(mac)
        return {"success": True, "verified": True, "kept_quarantined": True}
    async with _service_lock(mac):
        result = await _unblock_mac_inner(session, mac, reason)
        # The bridge's unpause takes the service rules away too.
        _ask_for_service_rules(mac, released=_unblock_landed(result))
    if result is not None:
        _paused_ledger_clear(mac)
    return result


def _paused_ledger_record(mac, target, reason):
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.execute("INSERT OR REPLACE INTO paused_macs (mac, target, reason, paused_at) "
                   "VALUES (?,?,?,?)",
                   (mac.upper(), target or "", reason, datetime.now().isoformat()))
        db.commit()
        db.close()
    except Exception as e:
        log.error(f"paused_ledger record {mac}: {e}")


def _paused_ledger_clear(mac):
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.execute("DELETE FROM paused_macs WHERE mac=?", (mac.upper(),))
        db.commit()
        db.close()
    except Exception as e:
        log.error(f"paused_ledger clear {mac}: {e}")


def _paused_ledger_macs():
    try:
        db = sqlite3.connect(str(DB_PATH))
        rows = db.execute("SELECT mac, target, paused_at FROM paused_macs").fetchall()
        db.close()
        return rows
    except Exception as e:
        log.error(f"paused_ledger read: {e}")
        return []


def _intended_blocked_macs():
    """Every MAC some active enforcement state intends to keep paused right
    now: blocked screens' enforce sets, blocked shared devices, blocked
    members' personal sets, pin-held targets, and curfew-auto-paused guests.
    The ledger sweep releases our paused MACs that appear in none of these."""
    macs = set()
    for sk in list(_blocked_screens):
        scr = _cfg("screens").get(sk)
        if scr:
            macs.update(_screen_enforce_macs(sk, scr))
    if _blocked_shared:
        macs.update(d["mac"].upper() for d in _cfg("shared_devices").values())
    for member in list(_blocked_personal):
        info = _cfg("family").get(member)
        if info:
            macs.update(m.upper() for m in _personal_enforce_macs(info, member=member))
    for target in list(_manual_blocks):
        macs.update(m.upper() for m in _target_hold_macs(target))
    for mac, rec in _discovered_devices.items():
        if rec.get("auto_paused_curfew"):
            macs.add(mac.upper())
    for mac, gi in _guest_devices.items():
        if isinstance(gi, dict) and gi.get("auto_paused_curfew"):
            macs.add(mac.upper())
    return macs


async def _paused_ledger_sweep(session):
    """Release ledger MACs no active state intends to keep paused (runs each
    tick, after enforcement). This is the safety net for rotation aging and
    pin eviction: box pauses have no expiry, and only MACs WE paused are in
    the ledger, so releasing an unclaimed one is always correct."""
    rows = _paused_ledger_macs()
    if not rows:
        return
    intended = _intended_blocked_macs()
    for mac, target, paused_at in rows:
        if mac in intended:
            continue
        res = await _unblock_mac(session, mac,
                                 f"ledger orphan sweep (was {target or 'unattributed'}, "
                                 f"paused {paused_at})")
        if res is not None:
            log.info(f"LEDGER SWEEP: released orphaned pause {mac} "
                     f"(no active state claims it)")


# ── The Parachute: cloud-independent fallback (sanctum-fwblock) ──────────────
# When the vendor bridge cannot apply a rule because Firewalla's cloud is down
# (SDK login unreachable), a curfew must still hold. sanctum-fwblock writes a
# sovereign, self-expiring block straight into the box's kernel over SSH, with
# its own safety rails (protected-MAC wall, typo guard, 12h TTL, 24h dead-man
# amnesty). This layer fires ONLY when the
# bridge is genuinely SDK-down; the block auto-expires, so a vendor re-block on
# cloud recovery merely overlaps it harmlessly.
FWBLOCK_ENABLED = os.environ.get("SANCTUM_FWBLOCK_FALLBACK", "1").lower() in ("1", "true", "yes")
FWBLOCK_BOX_IP = os.environ.get("SANCTUM_FW_BOX", "192.0.2.1")  # ip-allow: LAN gateway anchor
def _default_fwblock_key():
    """The Parachute's SSH key, readable by the service principal.

    The service copy lives beside the bridge token in ~/.sanctum/secrets (0640
    owner:sanctum) so an isolated service principal can authenticate over SSH.
    Falls back to ~/.sanctum/firewalla/keys/ssh_firewalla when un-provisioned."""
    svc = Path.home() / ".sanctum/secrets/firewalla-parachute-ssh-key"
    if svc.exists():
        return str(svc)
    return str(Path.home() / ".sanctum/firewalla/keys/ssh_firewalla")


FWBLOCK_KEY = os.environ.get("FIREWALLA_SSH_KEY") or _default_fwblock_key()
FWBLOCK_BIN = "/home/pi/.firewalla/config/sanctum/sanctum-fwblock"
FWBLOCK_TTL = os.environ.get("SANCTUM_FWBLOCK_TTL", "12h")
# MACs this process parachute-blocked. Used to decide when an unblock must reach
# through to clear the sovereign layer. Lost on restart — the 12h TTL bounds the
# resulting worst case (a device blocked up to 12h past wake, never permanently;
# the direction of that failure is a kid offline, which is the safe one).
_PARACHUTE_MACS = set()
# Result of the startup probe: None (not probed / disabled), True, False.
_PARACHUTE_ARMED = None


async def _parachute_selftest():
    """Probe the Parachute once at startup with the read-only `status` verb.

    The fallback only runs when the cloud is down, so a broken key would stay
    invisible until the day it is needed. Probe,
    never assume: prove at boot that the service principal can reach the box,
    log the verdict ONCE, and publish it in the heartbeat for the pager."""
    global _PARACHUTE_ARMED
    if not FWBLOCK_ENABLED:
        log.info("PARACHUTE: disabled (SANCTUM_FWBLOCK_FALLBACK=0)")
        return
    ok, out = await _fwblock_ssh("status", None)
    _PARACHUTE_ARMED = bool(ok)
    if ok:
        log.info(f"PARACHUTE: armed (key {FWBLOCK_KEY})")
    else:
        log.error(f"PARACHUTE: DISARMED — a cloud-down curfew will NOT land "
                  f"(key {FWBLOCK_KEY}): {out[:200]}")


async def _bridge_sdk_ready(session):
    """True iff the bridge reports the vendor SDK is up — i.e. this bridge
    failure is NOT the cloud-down case the Parachute exists for."""
    try:
        h = await _bridge_get(session, "/health")
        return bool(h and h.get("sdkReady"))
    except Exception:
        return False


async def _fwblock_ssh(verb, mac, *args):
    """Run sanctum-fwblock <verb> [<mac>] [args] on the box over SSH. Returns
    (ok, output). Never raises into the caller (except CancelledError after
    reaping the child). mac may be None for verbs that take none (status, reconcile)."""
    if not isinstance(verb, str) or not re.match(r"^[a-z0-9_-]+$", verb):
        return False, f"ValueError: invalid fwblock verb {verb!r}"
    if mac is not None:
        if not _normalize_mac(mac):
            return False, f"ValueError: invalid MAC {mac!r}"
        mac = mac.strip()
    box_ip = str(FWBLOCK_BOX_IP or "").strip()
    if not box_ip or box_ip.startswith("-") or not re.match(r"^[A-Za-z0-9._:-]+$", box_ip):
        return False, f"ValueError: invalid FWBLOCK_BOX_IP {box_ip!r}"
    cmd = ["ssh", "-i", FWBLOCK_KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
           "-o", "StrictHostKeyChecking=accept-new", "-o", "IdentitiesOnly=yes",
           f"pi@{box_ip}", "sudo", "-n", FWBLOCK_BIN, verb,
           *([mac] if mac else []), *[str(a) for a in args]]
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=35)
        return proc.returncode == 0, (out or b"").decode(errors="replace").strip()
    except asyncio.CancelledError:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await proc.wait()
            except Exception:
                pass
        raise
    except Exception as e:  # noqa: BLE001
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await proc.wait()
            except Exception:
                pass
        return False, f"{type(e).__name__}: {e}"


async def _fwblock_fallback_block(session, mac, reason):
    """Curfew block via the Parachute when the bridge is SDK-down. Returns a
    synthetic success dict on success, else None. Only fires when the bridge
    truly cannot act — a healthy-bridge failure is a different problem."""
    if not FWBLOCK_ENABLED or await _bridge_sdk_ready(session):
        return None
    ok, out = await _fwblock_ssh("block", mac, "--for", FWBLOCK_TTL, "--label", "curfew-parachute")
    if ok and "BLOCKED" in out:
        _PARACHUTE_MACS.add(mac.lower())
        log.warning(f"PARACHUTE BLOCK {mac} — {reason}: bridge SDK down, blocked via "
                    f"sanctum-fwblock ({FWBLOCK_TTL} TTL). {out}")
        return {"success": True, "verified": True, "parachute": True}
    log.error(f"PARACHUTE BLOCK FAILED {mac} — {reason}: {out}")
    return None


async def _fwblock_fallback_unblock(mac, reason, bridge_ok):
    """Clear any Parachute block on unblock. Must run whenever a device we
    parachute-blocked is being lifted OR whenever the bridge itself failed
    (SDK-down at unblock time = a parachute is likely present) — otherwise a
    lingering kernel block would keep the kid offline after wake even though the
    vendor engine reports unblocked. Idempotent and cheap-gated."""
    if not FWBLOCK_ENABLED:
        return
    if mac.lower() not in _PARACHUTE_MACS and bridge_ok:
        return                 # nothing we set, and the bridge is doing the work
    ok, out = await _fwblock_ssh("unblock", mac)
    if ok:
        _PARACHUTE_MACS.discard(mac.lower())
        if "UNBLOCKED" in out:
            log.info(f"PARACHUTE UNBLOCK {mac} — {reason}: {out}")


async def _block_mac_inner(session, mac, reason="curfew"):
    """Block via bridge hard-pause (ACL + MAC-level rule that kills existing connections).

    Closed-loop enforcement: requires bridge success=True AND post-verification that
    policy.acl=False. One retry on drift before escalating. No more silent failures:
    a response with success=False or a stuck-true acl logs BLOCK FAILED / DRIFT /
    ESCALATION and returns None so callers (and Living Force) can act.
    """
    if mac.upper() in _SELF_MACS:
        # Unblockable floor: this is the host RUNNING enforcement. Pausing it
        # severs Sanctum from the box — unrecoverable without physical access.
        log.error(
            f"BLOCK REFUSED {mac} — {reason}: enforcement host's own MAC; "
            f"self-block is never correct")
        return None

    result = await _bridge_post(session, f"/host/{mac}/pause")
    if not result or not result.get("success"):
        # The vendor bridge could not apply the block. If that is because its
        # cloud is down, the curfew still has to hold — open the Parachute.
        parachute = await _fwblock_fallback_block(session, mac, reason)
        if parachute:
            return parachute
        log.error(f"BLOCK FAILED {mac} — {reason}: bridge returned {result}")
        return None

    # The bridge's pause handler already re-reads the box policy list before
    # answering (`verified`). Trust that closed loop — a second GET here reads
    # the host inventory, which drops SLEEPING devices and would report a
    # false drift.
    if result.get("verified") is True:
        log.info(f"BLOCKED {mac} — {reason} (bridge closed-loop verified)")
        return result

    v = await _verify_acl(session, mac, expected=False)
    if v is None:
        log.warning(
            f"BLOCK VERIFY INCONCLUSIVE {mac} — {reason}: state unknowable "
            f"(device asleep / bridge degraded); trusting bridge ACK — the "
            f"reconciler owns ongoing convergence")
        return result
    if v is False:
        log.warning(f"BLOCK DRIFT {mac} — {reason}: bridge ok but box shows not-blocked; retrying once")
        retry = await _bridge_post(session, f"/host/{mac}/pause")
        if not retry or not retry.get("success"):
            log.error(f"BLOCK ESCALATION {mac} — {reason}: retry failed; Firewalla drift")
            return None
        if retry.get("verified") is not True:
            rv = await _verify_acl(session, mac, expected=False)
            if rv is False:
                log.error(f"BLOCK ESCALATION {mac} — {reason}: retry did not stick; Firewalla drift")
                return None
            if rv is None:
                log.warning(f"BLOCK VERIFY INCONCLUSIVE {mac} — {reason}: trusting retry ACK")
        return retry

    log.info(f"BLOCKED {mac} — {reason}")
    return result


def _unblock_result_is_already_clear(result) -> bool:
    """True when the bridge says 'nothing to lift' rather than a real failure.

    Firewalla returns success=False with aclResult.reason like
    'Error: Unknow target <MAC>' when the host is not in the box inventory
    (asleep / never seen this boot). That is not 'still blocked' — there is
    no target to keep blocking. Treat as already-clear so wake ticks stay
    quiet.
    """
    if not isinstance(result, dict):
        return False
    if result.get("success"):
        return False
    # verified=False + blocked=False is the bridge saying "I didn't act, and
    # the device is not blocked" — common for offline hosts.
    if result.get("blocked") is False and result.get("verified") is False:
        return True
    blob = json.dumps(result, default=str).lower()
    return ("unknow target" in blob or "unknown target" in blob
            or "no such host" in blob or "not found" in blob)


async def _unblock_mac_inner(session, mac, reason="wake"):
    """Unblock: restore ACL + clear family policy.

    Same closed-loop contract as _block_mac but verifies acl=True landed.
    """
    result = await _bridge_post(session, f"/host/{mac}/unpause")
    # Clear any sovereign Parachute block so a device we blocked during a cloud
    # outage is not left offline past wake by a lingering kernel rule.
    await _fwblock_fallback_unblock(mac, reason, bridge_ok=bool(result and result.get("success")))
    if not result or not result.get("success"):
        # If the bridge is SDK-down, the Parachute unblock above is the real
        # lift; report success so an outage-era wake is not a false failure.
        #
        # ...but ONLY when this is genuinely an outage. Missing credentials are
        # not an outage: we never asked the box anything, so we know nothing
        # about its state and must not claim to have changed it.
        # _bridge_sdk_ready cannot distinguish "SDK is down" from "I have no
        # token to ask with" (an unauthenticated /health answers 200 with no
        # sdkReady field), so every wake unblock would take the branch below and
        # be logged as a success. Credentials first, always.
        if not _bridge_token:
            log.error(
                f"UNBLOCK FAILED {mac} — {reason}: no bridge token — enforcement "
                f"is DISABLED, which is a configuration fault, not a cloud "
                f"outage. Refusing to report success for an unblock that never "
                f"reached the box.")
            return None
        if mac.lower() not in _PARACHUTE_MACS and not await _bridge_sdk_ready(session):
            # Nothing sovereign was ever placed on this MAC, so there is no
            # kernel rule for the Parachute to have lifted — and with the SDK
            # down we cannot see, let alone remove, the VENDOR policy that is
            # actually holding the device. Report it unverified and let the
            # caller keep the target flagged and retry; a wake that cannot
            # reach the box has not happened yet.
            log.warning(f"UNBLOCK UNVERIFIED {mac} — {reason}: bridge SDK down "
                        f"and no sovereign block on this MAC — vendor policy "
                        f"state unknown; keeping it flagged for retry")
            return {"success": True, "verified": False, "parachute": True,
                    "unverified_reason": "bridge SDK down, vendor state unknown"}
        if _unblock_result_is_already_clear(result):
            log.info(
                f"UNBLOCK noop {mac} — {reason}: bridge reports no block target "
                f"(offline/unknown host) — treating as clear"
            )
            return {"success": True, "verified": True, "noop": True,
                    "bridge": result}
        log.error(f"UNBLOCK FAILED {mac} — {reason}: bridge returned {result}")
        return None

    # Same closed-loop trust as _block_mac: the bridge's unpause handler
    # verified against the box policy list before answering.
    if result.get("verified") is True:
        log.info(f"UNBLOCKED {mac} — {reason} (bridge closed-loop verified)")
        return result

    v = await _verify_acl(session, mac, expected=True)
    if v is None:
        log.warning(
            f"UNBLOCK VERIFY INCONCLUSIVE {mac} — {reason}: state unknowable "
            f"(device asleep / bridge degraded); trusting bridge ACK — the "
            f"reconciler owns ongoing convergence")
        return result
    if v is False:
        log.warning(f"UNBLOCK DRIFT {mac} — {reason}: bridge ok but box still shows blocked; retrying once")
        retry = await _bridge_post(session, f"/host/{mac}/unpause")
        if not retry or not retry.get("success"):
            log.error(f"UNBLOCK ESCALATION {mac} — {reason}: retry failed; Firewalla drift")
            return None
        if retry.get("verified") is not True:
            rv = await _verify_acl(session, mac, expected=True)
            if rv is False:
                log.error(f"UNBLOCK ESCALATION {mac} — {reason}: retry did not stick; Firewalla drift")
                return None
            if rv is None:
                log.warning(f"UNBLOCK VERIFY INCONCLUSIVE {mac} — {reason}: trusting retry ACK")
        return retry

    log.info(f"UNBLOCKED {mac} — {reason}")
    return result


async def _block_services(session, mac, services, reason="curfew", expire_at=None):
    """Block specific services on a device via DNS rules (keeps internet alive).

    `expire_at` is a unix timestamp at which the bridge-side rule auto-deletes.
    Always pass it: a rule without an end stays on the box after the curfew.
    None is allowed only for legacy callers
    and logs a warning.
    """
    if expire_at is None:
        log.warning(f"BLOCK SERVICES on {mac} without expire — {reason}")
    payload = {
        "services": services,
        "action": "block",
    }
    if expire_at is not None:
        payload["expire"] = int(expire_at)
    result = await _bridge_post(session, f"/host/{mac}/rules", payload)
    if result and result.get("success") is False:
        log.warning(
            f"SERVICES BLOCK incomplete on {mac}: {result} — {reason}")
        return result
    if result:
        log.info(f"SERVICES BLOCKED on {mac}: {','.join(services)} expire={expire_at} — {reason}")
    return result


def _services_landed(result):
    """False when the firewall gave no answer, or says that a part of the rules failed."""
    return result is not None and not (isinstance(result, dict) and result.get("success") is False)


def _service_lock(mac):
    """One change of a device's service rules at a time. Else a release that ends late
    takes away what was just put back."""
    return _service_locks.setdefault(mac.upper(), asyncio.Lock())


def _ask_for_service_rules(mac, *, released=False, clear=False):
    """The next round looks at this device's service rules. `released`: they are all
    gone. `clear`: a rule that is over can still be there."""
    due = _service_rules_due.get(mac.upper())
    if due is None or released:
        due = {"next": 0.0, "pause": 0, "clear": False}
    _service_rules_due[mac.upper()] = {**due, "clear": due["clear"] or clear}


def _service_rules_held(mac):
    """{service: unix end} of all that stays closed on this device now, whatever else ends.

    More time opens what the wind-down closes. A spent limit and homework time go on. The
    own block of a screen with `mode: services` is not in here: _reconcile_screens keeps
    that one."""
    mac, now, held = mac.upper(), datetime.now(), {}
    kept_open = any(mac in _target_hold_macs(t) for t in _overrides)
    closures = [closure for (kind, _member, _what), closure in _service_closures.items()
                if not (kind == "winddown" and kept_open)]
    for entry in [*_homework_mode.values(), *closures]:
        if mac in entry["macs"] and now < entry["until"]:
            for service in entry["services"]:
                held[service] = max(held.get(service, 0), int(entry["expire_at"]))
    return held


def _has_a_closure(mac):
    """The wind-down or a spent limit closes services on this device."""
    return any(mac in closure["macs"] for closure in _service_closures.values())


def _limits_that_close(member):
    """The groups that a spent limit or budget closes now on the child's devices."""
    now = datetime.now()
    return sorted({group for (kind, who, group), closure in _service_closures.items()
                   if kind != "winddown" and who == member and closure["macs"] and now < closure["until"]})


def _a_parent_opens(macs, child=None):
    """The wind-down and the spent limits are over on these devices. A parent who opens a
    `child` opens the limits of this child, on every device, and no limit of another child.
    Homework time goes on. Returns the devices that open."""
    opened = set()
    for (kind, member, _what), closure in _service_closures.items():
        if child not in (None, member):
            continue
        everywhere = child is not None and kind != "winddown"
        opens = closure["macs"] if everywhere else closure["macs"].intersection(macs)
        opened |= opens
        closure["lifted"] |= everywhere and bool(opens)
        closure["macs"] = closure["macs"] - opens
        closure["opened"] |= opens
    for mac in opened:
        _ask_for_service_rules(mac, clear=True)  # until the firewall has heard it
    return opened


def _close_services(key, macs, services, until, expire_at):
    """What closes these services on these devices. When it closes already, it follows the
    settings, because they can change in the middle."""
    closure = _service_closures.get(key)
    if closure is None:
        closure = _service_closures[key] = {
            "macs": set(macs), "opened": set(), "lifted": False,
            "services": services, "until": until, "expire_at": expire_at}
        return closure
    if closure["services"] != services:
        closure["services"] = services
        for mac in closure["macs"]:
            _ask_for_service_rules(mac, clear=True)
    closure["until"] = until
    _closes_on(closure, macs)
    return closure


def _closes_on(closure, macs):
    """The settings say on which devices it holds. One that a parent opened stays open."""
    macs = set() if closure["lifted"] else set(macs) - closure["opened"]
    for mac in closure["macs"] ^ macs:
        _ask_for_service_rules(mac, clear=mac not in macs)
    closure["macs"] = macs


def _end_closures(kind, member, what=None):
    """The reason to close these services is gone before its time. The next round opens the
    devices. Returns them. The reason can come back on the same day, for example when more
    minutes are used up: what a parent opened then stays open."""
    macs, marks = set(), {"day": _activity_hard_stopped, "budget": _budget_stopped}.get(kind, {})
    for key, closure in list(_service_closures.items()):
        if key[:2] != (kind, member) or what not in (None, key[2]):
            continue
        macs |= closure["macs"]
        closure["macs"] = set()
        closure.pop("told", None)
        if not closure["opened"]:
            del _service_closures[key]
    for stopped in marks.values():
        stopped -= {mark for mark in stopped if mark[0] == member and what in (None, mark[1])}
    for mac in macs:
        _ask_for_service_rules(mac, clear=True)
    return macs


def _closed_by_its_services(mac):
    """This device belongs to a screen with `mode: services` that is closed now."""
    return any(key in _blocked_screens and screen.get("mode") == "services"
               and mac in _screen_enforce_macs(key, screen)
               for key, screen in _cfg("screens").items())


async def _put_service_rules(session, mac, reason, only=None):
    """Make the firewall close on this device what _service_rules_held says, or the part
    of it in `only`. True when it obeyed. Else the rounds ask again, with longer and longer pauses."""
    mac = mac.upper()
    async with _service_lock(mac):
        due, ok = _service_rules_due.get(mac), True
        clear = bool(due and due["clear"])
        if clear and only is None and not _closed_by_its_services(mac):
            ok = (await _clear_service_rules(session, mac, reason))["ok"]
            clear = not ok
        by_end = {}
        for service, end in (_service_rules_held(mac) if ok else {}).items():
            if only is None or service in only:
                by_end.setdefault(end, []).append(service)
        # The firewall leaves a rule that is there as it is, with its end. So the latest end comes first.
        for end in sorted(by_end, reverse=True):
            landed = _services_landed(
                await _block_services(session, mac, by_end[end], reason, expire_at=end))
            ok = ok and landed
        if _service_rules_due.get(mac) is not due:
            return ok  # something else changed meanwhile: the next round looks again
        if not ok:
            pause = min(max(60, 2 * (due["pause"] if due else 0)), 900)
            _service_rules_due[mac] = {
                "next": datetime.now().timestamp() + pause, "pause": pause, "clear": clear}
        elif only is None:
            _service_rules_due.pop(mac, None)
    return ok


async def _give_back_service_rules(session, macs=None):
    """Put back the service rules that a release took away and that still hold.

    The loop looks at every device that is due. A handler looks at its own devices at
    once, so a parent's tap leaves no gap. One that just refused waits for the loop."""
    if macs is None:
        now, family = datetime.now(), _cfg("family")
        for key, closure in list(_service_closures.items()):
            if now >= closure["until"]:
                del _service_closures[key]
                for mac in closure["macs"]:
                    # Its rule ends on the firewall by itself. When something else closes
                    # the same service for longer, that needs a rule with a later end.
                    if _service_rules_held(mac):
                        _ask_for_service_rules(mac, clear=True)
            elif (family.get(key[1]) or {}).get("role") != "child":
                _end_closures(*key)  # the settings do not know this child any more
        if _bridge_circuit_open():
            return
        macs = [mac for mac, due in _service_rules_due.items() if due["next"] <= now.timestamp()]
    else:
        macs = [mac for mac in macs if not _service_rules_due.get(mac, {"clear": True})["clear"]]
    for mac in macs:
        try:
            await _put_service_rules(session, mac, "still holds after a release")
        except Exception as e:
            log.error(f"service rules of {mac}: {e}", exc_info=True)


async def _reopen_services(session, mac, reason):
    """Something that closed services on this device is over. What still holds is back at
    once. False when the firewall refused: the rounds ask it again."""
    if _closed_by_its_services(mac):
        return True  # its own block is made of such rules too: its wake takes all of them away
    result = await _unblock_services(session, mac, [], reason)
    await _give_back_service_rules(session, [mac])
    return result["ok"]


async def _unblock_services(session, mac, services, reason="wake"):
    """Take screen-time's DNS block rules of a device away, all of them: see
    _clear_service_rules. What still holds goes back with _give_back_service_rules."""
    async with _service_lock(mac):
        result = await _clear_service_rules(session, mac, reason)
        _ask_for_service_rules(mac, released=result["ok"], clear=not result["ok"])
    return result


async def _clear_service_rules(session, mac, reason):
    """Remove screen-time's DNS block rules scoped to a MAC.

    Never a rule made by hand in the Firewalla app or from an alarm: the bridge's
    /unrules keeps those, and the fallback below skips any rule the bridge marks
    bridge_owned=false (_screen_time_owned).

    Uses POST /host/:mac/unrules on the bridge, which handles policy:delete
    with SSH iptables fallback if the Firewalla API fails. On bulk failure,
    falls back to individual policy deletes.

    Returns a dict {ok, cleaned, failures} so callers can tell partial drift
    from real success — reporting the union of bulk + fallback honestly. A
    bare-True return would hide a device that stays blocked;
    _apply_unblock_macs and the reconciler depend on this dict.
    """
    result = await _bridge_post(session, f"/host/{mac}/unrules")
    if result and result.get("success"):
        cleaned = int(result.get("cleaned", 0) or 0)
        # The bridge's MSP policy:delete is not reliable for DNS-mode policies:
        # it returns success but leaves policy_N.conf on the box, so the device
        # stays NXDOMAIN'd after wake. Purge any residue so unblock is
        # real, not nominal. No-op (0) when clean / box unreachable.
        purged = await asyncio.to_thread(_purge_dnsmasq_residual, mac, reason)
        if purged:
            log.warning(f"SERVICES UNBLOCK {mac}: bridge reported success but left "
                        f"{purged} stale conf(s) — purged on the box — {reason}")
        log.info(f"SERVICES UNBLOCKED on {mac}: {cleaned} rules removed"
                 f"{f' (+{purged} stale purged)' if purged else ''} — {reason}")
        return {"ok": True, "cleaned": cleaned + purged, "failures": []}

    # Fallback: try individual policy deletes (bridge still does the SSH
    # iptables fallback inside each /policy delete).
    err = (result or {}).get("error", "no response")
    log.warning(f"unrules failed for {mac} ({err}), trying individual deletes")

    cleaned = 0
    failures = []
    policies = await _bridge_get(session, f"/policies?mac={quote(mac)}")
    if policies is None:
        failures.append({"mac": mac, "stage": "list", "error": "policies query failed"})
        return {"ok": False, "cleaned": 0, "failures": failures}

    pols = policies if isinstance(policies, list) else policies.get("policies", [])
    for p in pols:
        if not isinstance(p, dict):
            continue
        if (p.get("type") == "dns" and p.get("action") == "block"
                and mac.upper() in [s.upper() for s in (p.get("scope") or [])]
                and _screen_time_owned(p)):
            pid = p.get("pid")
            if not pid:
                continue
            del_result = await _bridge_delete(session, f"/policy/{pid}")
            if del_result and del_result.get("success"):
                cleaned += 1
            else:
                failures.append({"mac": mac, "stage": "delete", "pid": pid,
                                 "error": (del_result or {}).get("error", "no response")})

    # Same policy:delete backstop as the success path: even when the bridge
    # path fails, purge any dnsmasq confs that survived on the box so the device
    # is really unblocked. `failures` stays honest (bridge-delete failures are
    # real signal for the reconciler); the purge just removes residue.
    purged = await asyncio.to_thread(_purge_dnsmasq_residual, mac, reason)
    ok = not failures
    log.info(f"SERVICES UNBLOCKED on {mac}: fallback cleanup — cleaned={cleaned}"
             f"{f' (+{purged} stale purged)' if purged else ''} failures={len(failures)} — {reason}")
    return {"ok": ok, "cleaned": cleaned + purged, "failures": failures}


async def _apply_block_macs(session, macs, reason):
    """Run _block_mac on each MAC, return per-MAC outcome list.

    Each entry: {mac, ok: bool, error: str|None}. Caller surfaces failures
    in the HTTP response so silent partial drift is impossible.
    """
    outcomes = []
    for mac in macs:
        result = await _block_mac(session, mac, reason)
        outcomes.append({"mac": mac, "ok": result is not None,
                         "error": None if result is not None else "block_failed"})
    return outcomes


def _unblock_landed(result) -> bool:
    """True only when an unblock actually reached the box AND stuck.

    The single definition of "lifted", so the screens path and the honest
    HTTP handlers cannot drift apart again. `None` is an outright failure;
    `verified is False` is the Parachute reporting that it could not see or
    change the vendor policy (bridge SDK down). Neither is a lift.

    Every wake path must look at this answer before it clears the blocked flag,
    releases the hold and writes a success to enforcement_log.
    """
    if result is None:
        return False
    if isinstance(result, dict) and result.get("verified") is False:
        return False
    return True


async def _apply_unblock_macs(session, macs, reason, drop_services=True):
    """Run _unblock_mac (and optionally _unblock_services) on each MAC.

    Returning the union of outcomes lets handlers tell partial Firewalla
    drift from real success.
    """
    outcomes = []
    for mac in macs:
        result = await _unblock_mac(session, mac, reason)
        ok = _unblock_landed(result)
        if result is None:
            err = "unblock_failed"
        elif not ok:
            err = (f"unverified: {result.get('unverified_reason')}"
                   if isinstance(result, dict) and result.get("unverified_reason")
                   else "unverified")
        else:
            err = None
        if ok and drop_services:
            svc_result = await _unblock_services(session, mac, [], reason)
            if not svc_result.get("ok", True):
                ok = False
                err = f"unrules_drift: {len(svc_result.get('failures', []))} policies stuck"
        outcomes.append({"mac": mac, "ok": ok, "error": err})
    return outcomes


def _did_not_obey(failures):
    """For the parents' message. The rounds ask these devices again."""
    many = len(failures)
    return f" {many} device{'' if many == 1 else 's'} did not obey yet." if many else ""


async def _release_console_locks(targets):
    """The maker's lock goes with the block. A child's release leaves the lock of a console
    that is still closed itself, by its own curfew or by a parent."""
    screens, family = _cfg("screens"), _cfg("family")
    keys = [key for target in targets for key in console_grant.grant_keys(target, screens, family)
            if key not in _blocked_screens]
    return await console_grant.apply_release(keys, screens, family)


def _refused(target, outcomes):
    """The devices that did not obey, for a reply. Each one has its own name, when the
    settings give it one."""
    owners = [*_cfg("family").values(), {"personal_devices": [*_cfg("shared_devices").values()]}]
    devices = [dev for owner in owners if isinstance(owner, dict)
               for dev in owner.get("personal_devices") or [] if isinstance(dev, dict)]
    names = {str(dev.get("mac")).upper(): {"name": dev["name"]} for dev in devices if dev.get("name")}
    return [{"target": target, "mac": o["mac"], **names.get(o["mac"], {}), "error": o["error"]}
            for o in outcomes if not o["ok"]]


def _enforcement_response(action, target, outcomes, extra=None):
    """Build the honest HTTP response: 200 only when every MAC succeeded.

    Any partial failure → 502 with a `failures` array so the caller (UI, iOS
    shortcut, parent) sees drift instead of a false "blocked"/"unblocked".
    The status string becomes f"{action}_partial" when failures exist.
    """
    failures = _refused(target, outcomes)
    body = {
        "status": action if not failures else f"{action}_partial",
        "target": target,
        "macs": [o["mac"] for o in outcomes],
        "failures": failures,
    }
    if extra:
        body.update(extra)
    return web.json_response(body, status=502 if failures else 200)


def _log_enforcement(target, action, reason, macs):
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.execute("INSERT INTO enforcement_log (timestamp, target, action, reason, macs) VALUES (?,?,?,?,?)",
                   (datetime.now().isoformat(), target, action, reason, ",".join(macs)))
        db.commit()
        db.close()
    except Exception as e:
        log.error(f"Enforcement DB: {e}")


# ── Notification Helpers ──────────────────────────────────────

async def _sonos_warning(session, message, rooms=None):
    if rooms is None:
        rooms = _config.get("warning_rooms", ["living_room"])
    # Optional local Sonos TTS bridge (:1969) over loopback. Config/env
    # can still override (e.g. if the bridge ever moves off-box).
    sonos_url = (_config.get("sonos_tts_url")
                 or os.environ.get("SONOS_TTS_URL")
                 or "http://127.0.0.1:1969/tts")
    # Authenticated Sonos bridge: send the 0600 bearer token (harmless if absent).
    try:
        with open(os.path.expanduser("~/.sanctum/secrets/sonos-bridge.token")) as _f:
            _sonos_hdrs = {"Authorization": f"Bearer {_f.read().strip()}"}
    except OSError:
        _sonos_hdrs = {}
    try:
        async with session.post(sonos_url,
                                json={"rooms": rooms, "text": message, "severity": "medium"},
                                headers=_sonos_hdrs, timeout=30) as resp:
            return resp.status == 200
    except Exception as e:
        log.error(f"Sonos: {e}")
        return False


async def _notify_parents(session, title, message, severity="warn",
                          force_channels=None, need_phone=False):
    """POST a parent alert to Force Flow.

    Force Flow delivers ``title`` + ``message`` verbatim (Signal:
    ``[Sanctum SEV] title: message``). Callers own honesty: name the
    actual failure mode. Never say "unreachable" unless transport failed.
    Never say "reachable again" unless the matching DOWN named unreachability.

    ``force_channels`` (optional list) is passed through to Force Flow's
    ``force_channels`` field so callers can pin delivery (e.g. Signal on
    CRITICAL self-heal) without depending on severity→channel routing.

    Returns True when Force Flow took the message, and False when it did not.
    Force Flow also answers 200 when the push failed or when its hourly limit
    stopped it. With ``need_phone`` the answer is True only when a phone got the
    message, and None when Force Flow took it and no phone did.
    """
    try:
        payload = {
            "source": "screen-time",
            "severity": severity,
            "title": title,
            "message": message,
        }
        if force_channels:
            payload["force_channels"] = list(force_channels)
        async with session.post(f"{FORCE_FLOW_URL}/notify",
                                json=payload,
                                timeout=10) as resp:
            if resp.status != 200 or not need_phone:
                return resp.status == 200
            try:
                reply = await resp.json(content_type=None)
            except ValueError:
                reply = None
            return True if isinstance(reply, dict) and reply.get("phone_reached") is True else None
    except Exception as e:
        log.error(f"Notify: {e}")
        return False


# ── Time Helpers ──────────────────────────────────────────────

def _parse_time(t):
    """Hour and minute. Quoted clock, time value, or YAML's unquoted integer."""
    return house_schedule.parse_clock(t)


def _window_blocks(curfew_str, wake_str, now):
    """True when `now` is outside the open window [wake, curfew).

    curfew later than wake is an evening close: blocked from curfew until
    wake. The clock is the calendar day's, so Sunday 15:00 with wake 10:00
    and curfew 21:30 is open.
    """
    return house_schedule.window_blocks(curfew_str, wake_str, now)


def _is_curfew_active(curfew_str, wake_str):
    return _window_blocks(curfew_str, wake_str, datetime.now())


def _is_any_child_curfew_active():
    """True if any child is currently within their curfew window. Used to
    gate the "unknown device joining during curfew → auto-pause" rule
    (a new MAC mid-curfew is assumed to belong to a visitor
    and follows the same curfew). Walks the same schedule
    surface the shared-devices enforcement uses, so its judgement is
    consistent across the system."""
    # Walk the real family roster (there is no top-level "children" key — the
    # old _cfg("children") always returned {} so this gate never fired and the
    # unknown-device-during-curfew auto-pause was dead). Mirror the shared-device
    # enforcement exactly: any member with role==child whose EFFECTIVE schedule
    # (study/holiday/weekend/weekday) is currently active.
    for member, info in _cfg("family").items():
        try:
            if info.get("role") != "child":
                continue
            curfew, wake, _ = _get_effective_schedule(info)
            if curfew and wake and _is_curfew_active(curfew, wake):
                return True
        except (TypeError, ValueError, AttributeError) as e:
            log.error(f"hours of {member}: {e}")  # the other children still count
    return False


def _count_active_curfews():
    """How many children are currently inside their effective curfew window."""
    n = 0
    for member, info in _cfg("family").items():
        if info.get("role") != "child":
            continue
        curfew, wake, _ = _get_effective_schedule(info)
        if curfew and wake and _is_curfew_active(curfew, wake):
            n += 1
    return n


def _emit_heartbeat():
    """Write the liveness sentinel (dead-man's-switch emitter half).

    Called once per enforcement-loop tick. Advances HEARTBEAT_PATH's mtime and
    records the last-tick ISO time + active-curfew count so an OFF-BOX reader
    can page the parent when the mtime goes stale, so a Mac that is off does
    not stop the curfew unseen. Best-effort: a write error
    must never break the enforcement tick, so it is logged and swallowed.
    """
    try:
        HEARTBEAT_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "last_tick": datetime.now().isoformat(),
            "active_curfews": _count_active_curfews(),
            "pid": os.getpid(),
            # A ticking loop that CANNOT ACT is not liveness. When the
            # process cannot read the bridge token (service user vs a 0700
            # secrets dir), the loop still ticks but blocks nothing. The
            # pager can only page on what it can see.
            "enforcement_ready": bool(_bridge_token),
            # Same lesson for the cloud-down fallback: None = not yet probed,
            # False = the Parachute cannot reach the box (see _parachute_selftest).
            "parachute_armed": _PARACHUTE_ARMED,
        }
        # 0600 plus a read-only ACL entry for the gate's account where it
        # exists: the gate opens this file for its mtime (HEARTBEAT_ACL_READERS).
        _atomic_write_text(HEARTBEAT_PATH, json.dumps(payload), mode=0o600,
                           acl_readers=HEARTBEAT_ACL_READERS)
    except Exception as e:
        log.error(f"_emit_heartbeat failed: {e}")


HEARTBEAT_STALE_AFTER_S = 300  # ~10 missed 30s ticks (see _read_heartbeat / pager)


def _read_heartbeat(now_ts=None, stale_after_s=HEARTBEAT_STALE_AFTER_S):
    """PII-free liveness view of the enforcement heartbeat (reader half).

    Consumed by the OFF-BOX dead-man's-switch pager WITHOUT the parent control
    token: only the loop's last-tick time, its age, a stale flag, and the
    active-curfew COUNT (an int — never names, MACs, or schedules). Safe to serve
    unauthenticated so a powered-off / wedged Mac is detectable by a host that
    holds no secret. Fail-soft: a missing/garbled heartbeat reads as stale and
    never raises (the pager treats stale-or-unreachable identically).
    """
    now_ts = time.time() if now_ts is None else now_ts
    view = {
        "now": datetime.fromtimestamp(now_ts).isoformat(),
        "last_tick": None,
        "age_seconds": None,
        "stale": True,
        "active_curfews": None,
        "stale_after_seconds": stale_after_s,
        # False when the loop is ticking but cannot reach the Firewalla (no
        # bridge token) — enforcement is a no-op. Defaults False here so a
        # heartbeat written by an OLDER build, which has no such key, reads as
        # "unknown → not ready" and pages, rather than inheriting a cheerful
        # default. Still PII-free: one boolean, no roster, no MACs.
        "enforcement_ready": False,
    }
    try:
        data = json.loads(HEARTBEAT_PATH.read_text(encoding="utf-8"))
        last_tick = data.get("last_tick")
        view["last_tick"] = last_tick
        ac = data.get("active_curfews")
        if isinstance(ac, int):
            view["active_curfews"] = ac
        view["enforcement_ready"] = bool(data.get("enforcement_ready"))
        if last_tick:
            age = now_ts - datetime.fromisoformat(last_tick).timestamp()
            view["age_seconds"] = round(age, 1)
            view["stale"] = age > stale_after_s
    except (OSError, ValueError, TypeError):
        pass  # missing / unreadable / malformed → stays stale=True
    return view

def _friendly_name(key):
    family = _cfg("family")
    if key in family:
        return key.capitalize() + "'s devices"
    screens = _cfg("screens")
    if key in screens:
        return screens[key].get("name", key)
    if key == "shared":
        return "Shared devices"
    shared = _cfg("shared_devices")
    if key in shared:
        return shared[key].get("name", key)
    return key


# ── Bedtime wind-down (Gold-class boxes) ─────────────────────────────
# A child with `wind_down_minutes: N` gets their network-enforced personal
# devices rate-limited (default 1 Mbit down) for the N minutes before their
# EFFECTIVE curfew: the evening slows down before it stops. Streaming/gaming degrade
# gracefully, messaging keeps working; at curfew the hard block takes over
# and the throttle self-expires on the box. Requires the box QoS engine
# (bridge capabilities.qos + qos_engine) — silently inert elsewhere.

WINDDOWN_DEFAULT_MBIT = 1.0
WINDDOWN_EXPIRE_SLACK_S = 300   # throttle outlives curfew slightly; block supersedes
_slowdown_state = {}            # member -> {"key": "<date>:<curfew>"}
_winddown_caps = {"at": 0.0, "ready": None}
_WINDDOWN_CAPS_TTL_S = 600

# ── The Slow Lane ────────────────────────────────────────────────────
# The winddown dimmer, put in the parent's hand: a manual QoS throttle on a
# target with a MANDATORY expiry. NOT a block — no hold is recorded (the
# audit row comes from the auth guard like every mutating /screen/* call);
# the box TTL is authoritative and lifts the throttle even if this engine
# dies. This dict exists only so /screen/status tells the truth while a
# throttle is live — entries are lazily dropped once their expiry passes.
SLOWLANE_MBIT_MIN = 1
SLOWLANE_MBIT_MAX = 50
SLOWLANE_MAX_MINUTES = 480
_slowlane = {}                  # target -> {"mbit": num, "expires_at": ISO local}


def _slowlane_payload(target, now=None):
    """The /screen/status `slowlane` object for a target, or None when no
    throttle is active (absent = off = no key, matching the budget/mirror
    pattern). Lazy expiry: the box TTL is authoritative — an entry whose
    expiry passed (or that is malformed) is dropped, never surfaced."""
    entry = _slowlane.get(target)
    if not entry:
        return None
    try:
        expired = datetime.fromisoformat(entry["expires_at"]) <= (now or datetime.now())
    except (KeyError, TypeError, ValueError):
        expired = True  # malformed entry may never claim an active throttle
    if expired:
        _slowlane.pop(target, None)
        return None
    return {"mbit": entry["mbit"], "expires_at": entry["expires_at"]}


def _winddown_minutes(info):
    """Parse the per-child wind-down window; 0 = feature off. Capped at 4h."""
    try:
        w = int(info.get("wind_down_minutes") or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(w, 240))


def _winddown_mbit(info):
    try:
        m = float(info.get("wind_down_mbit") or 0)
    except (TypeError, ValueError):
        return WINDDOWN_DEFAULT_MBIT
    return m if m > 0 else WINDDOWN_DEFAULT_MBIT


async def _bridge_qos_ready(session):
    """True iff the box can enforce throttles (model + engine). Cached 10 min;
    inert (False) on any doubt — wind-down must never add bridge load or noise
    when the capability is absent."""
    now = time.time()
    if _winddown_caps["ready"] is not None and now - _winddown_caps["at"] < _WINDDOWN_CAPS_TTL_S:
        return _winddown_caps["ready"]
    info = await _bridge_get(session, "/info")
    caps = (info or {}).get("capabilities") or {}
    ready = bool(caps.get("qos")) and bool(caps.get("qos_engine"))
    if not ready and _winddown_caps["ready"] is None:
        log.info("wind-down: box QoS unavailable (model or Smart Queue off) — feature inert")
    _winddown_caps.update({"at": now, "ready": ready})
    return ready


async def _winddown_tick(session, member, info, macs, curfew_str, curfew_on):
    """Apply/lift the pre-curfew throttle for one child. Called every tick
    from section 1c; applies exactly once per (day, curfew) window."""
    wd = _winddown_minutes(info)
    if not wd or not macs:
        return
    now = datetime.now()
    try:
        c_h, c_m = _parse_time(curfew_str)
    except (TypeError, ValueError, AttributeError):
        return
    curfew_dt = now.replace(hour=c_h, minute=c_m, second=0, microsecond=0)
    # A curfew time already past TODAY belongs to tomorrow: a 00:30 curfew seen
    # at 23:50 is 40 minutes away, not 1,400 minutes behind. Without this the
    # pre-curfew window could never open before midnight (so a 30-minute
    # wind-down on a 00:07 curfew gave 7 minutes), and expire_ts below — derived
    # from this same datetime — landed in the PAST, so the throttle lapsed the
    # moment it was applied. The agent-policy warn band already wrapped this way
    # (see handle_screen_agent_policy); wind-down does the same.
    if curfew_dt <= now:
        curfew_dt += timedelta(days=1)
    # Key on the curfew OCCURRENCE, not on today's date: a window that spans
    # midnight (23:37 -> 00:07) must stay one window, or the throttle is
    # re-applied and the kid gets a second notice at 00:00.
    key = f"{curfew_dt.date()}:{curfew_str}"
    st_entry = _slowdown_state.get(member)
    in_window = (not curfew_on) and timedelta(0) <= (curfew_dt - now) <= timedelta(minutes=wd)

    if in_window:
        if st_entry and st_entry.get("key") == key:
            return  # already applied this window
        if not await _bridge_qos_ready(session):
            return
        mbit = _winddown_mbit(info)
        expire_ts = int(curfew_dt.timestamp()) + WINDDOWN_EXPIRE_SLACK_S
        ok = True
        for mac in macs:
            r = await _bridge_post(session, f"/host/{mac}/throttle",
                                   {"mbit": mbit, "expire": expire_ts})
            if not r or not r.get("success"):
                ok = False
        if ok:
            _slowdown_state[member] = {"key": key}
            log.info(f"WIND-DOWN: {member} -> {mbit}mbit until curfew {curfew_str} "
                     f"({len(macs)} device(s))")
            # Courtesy notice to the KID (opt-in via notify_imessage /
            # notify_signal, iMessage first): the
            # system warns the person it affects, not only the parent.
            # Best-effort — chat failure never blocks enforcement.
            notice = (f"Internet ralentit dans {wd} min. Dodo à "
                      f"{curfew_str}. Les messages passent encore.")
            imsg_to = str(info.get("notify_imessage") or "").strip()
            sig_to = str(info.get("notify_signal") or "").strip()
            try:
                if imsg_to:
                    await _send_imessage_to(imsg_to, notice)
                    log.info(f"WIND-DOWN NOTICE sent to {member} (iMessage)")
                elif sig_to:
                    await _send_signal_to(sig_to, notice)
                    log.info(f"WIND-DOWN NOTICE sent to {member} (Signal)")
            except Exception as e:
                log.warning(f"wind-down notice to {member} failed: {e}")
        else:
            log.warning(f"WIND-DOWN {member}: throttle incomplete — will retry next tick")
        return

    if st_entry:
        if curfew_on:
            # Curfew landed — the hard block owns the device; the throttle
            # self-expires on the box. Just close the window state.
            _slowdown_state.pop(member, None)
        else:
            # Window exited withOUT curfew (override extended the night /
            # schedule edit): lift the throttle.
            for mac in macs:
                await _bridge_post(session, f"/host/{mac}/unthrottle", {})
            _slowdown_state.pop(member, None)
            log.info(f"WIND-DOWN LIFTED: {member} (window exited without curfew)")


def _personal_enforce_macs(info, member=None):
    """MACs of a member's personal Apple devices under network MAC-pause.

    Doctrine: network Wi-Fi curfew is the **floor** for a child's
    iPhone/iPad/Watch; Apple Screen Time is an **extra** layer (cellular +
    offline apps). Default for ``role: child`` is **macpause ON**.

    Opt-out:
      * child-level  ``enforce_personal: off|presence|apple|screentime``
      * per-device    ``enforce: off``

    Explicit on (any role): ``enforce_personal: macpause`` or per-device
    ``enforce: macpause``.

    Includes ``phone_mac``, ``personal_devices``, and live columbo phonebook
    pins (``member_iphone`` / ``member_ipad``) so Private Wi-Fi rotation still
    gets paused. **Never** returns a MAC that is also a screen (guards against
    a mis-set phone_mac that is actually an Apple TV).
    """
    ep = str(info.get("enforce_personal", "") or "").strip().lower()
    if ep in ("off", "none", "false", "0", "presence", "apple", "screentime"):
        child_on = False
    elif ep == "macpause":
        child_on = True
    else:
        # Default ON for children (network floor). Parents stay off.
        child_on = str(info.get("role", "")).lower() == "child"

    # Screen MACs must never ride personal curfew (wrong phone_mac class of bug)
    screen_macs = set()
    for scr in (_cfg("screens") or {}).values():
        if not isinstance(scr, dict):
            continue
        for m in (scr.get("macs") or []):
            if m:
                screen_macs.add(str(m).upper())

    macs = []
    seen = set()

    def _add(mac):
        m = (mac or "").upper()
        if not m or m in seen or m in screen_macs:
            return
        seen.add(m)
        macs.append(m)

    # Per-device list
    for dev in info.get("personal_devices") or []:
        if not isinstance(dev, dict):
            continue
        mac = dev.get("mac")
        if not mac:
            continue
        dev_enforce = str(dev.get("enforce", "") or "").strip().lower()
        if dev_enforce in ("off", "none", "false", "0"):
            continue
        if child_on or dev_enforce == "macpause":
            _add(mac)

    # phone_mac (presence identity) — same opt-in as devices when child_on
    if child_on:
        _add(info.get("phone_mac"))

    # Live columbo pins for this member (rotation-safe)
    if child_on and member:
        for m in _phonebook_member_macs(member):
            _add(m)

    return macs


# ── Main Enforcement Engine ───────────────────────────────────

_curfew_edge = {"was_active": False}

# Categories that count as "strangers" for curfew guest auto-pause.
# unknown = no OUI/hostname signal (Meta Quest private MACs land here).
# vr = classified headset that is NOT yet enrolled as a screen/personal
# device — treat like an unknown until a parent assigns it.
_CURFEW_STRANGER_CATEGORIES = frozenset({"unknown", "vr"})

# Phones, tablets and computers. Their name alone ("iPhone", "DESKTOP-1A2B")
# takes them out of "unknown", so the stranger pause never looked at them.
# When one is on nobody's list during curfew, a parent gets one silent message.
# It is not paused by default: a new iPhone says only "iPhone", so for its first
# minutes a parent's own phone looks the same as a child's spare one.
# guest_rules.pause_phones_and_computers: true in devices.yaml adds the pause.
_PERSONAL_DEVICE_CATEGORIES = frozenset({"apple_device", "android_device", "computer"})
# Columbo needed up to 9 minutes to recognise a family phone on a new address.
_UNOWNED_DEVICE_WAIT_S = 900
# A message that no phone got is sent again after this time. Not on the next tick:
# each try can add a card to the dashboard.
_UNOWNED_DEVICE_AGAIN_S = 3600
_unowned_seen = {}  # MAC -> {"since": ts, "paused": bool, "again": ts}, emptied when the curfew ends


def _guest_auto_curfew_enabled():
    """guest_rules.auto_apply_curfew (default True) and guest_rules.enabled."""
    gr = _cfg("guest_rules") or {}
    if gr.get("enabled") is False:
        return False
    return bool(gr.get("auto_apply_curfew", True))


def _is_yaml_or_pin_enrolled(mac):
    """True if MAC is in devices.yaml or a live phonebook screen/member pin.

    Discovery-registry membership alone does NOT count — previously-seen
    unknowns (Quest private MAC restored from discovery_log) must still be
    subject to curfew stranger pause."""
    mac_u = (mac or "").upper()
    if not mac_u:
        return False
    if mac_u in _all_known_macs(_config or {}):
        return True
    book = _phonebook_load()
    for key in (book.get("_screens") or {}):
        if mac_u in _phonebook_screen_macs(key):
            return True
    member_horizon = time.time() - 30 * 86400
    prev_horizon = time.time() - _MEMBER_PIN_PREV_DAYS * 86400
    for key, rec in book.items():
        if key.startswith("_") or not isinstance(rec, dict):
            continue
        if (rec.get("mac") or "").upper() == mac_u \
                and rec.get("last_confirmed", 0) >= member_horizon:
            return True
        for prev in rec.get("prev") or []:
            if isinstance(prev, dict) and (prev.get("mac") or "").upper() == mac_u \
                    and prev.get("last_seen", 0) >= prev_horizon:
                return True
    return False


def _stranger_rec_eligible(mac, rec, host=None):
    """Whether a discovery-registry record is a curfew-pause candidate."""
    if not rec:
        return False
    if (rec.get("category") or "unknown") not in _CURFEW_STRANGER_CATEGORIES:
        return False
    mac_u = (mac or "").upper()
    # Re-classify against the CURRENT config before quarantining. rec["category"] is a
    # snapshot taken at first discovery and then persisted, so a later
    # infrastructure_prefixes / oui_categories fix never reached devices already in the
    # registry — the config knob silently only worked for hardware bought after it.
    # Without this, routers and smart home hubs that were stamped "unknown" long ago
    # would be paused at every curfew.
    # Deliberately narrow, on two axes:
    #   1. MAC ONLY — no hostname, no vendor string. _classify_mac would otherwise apply
    #      hostname hints to rec["name"], and the name is attacker-controlled: renaming a
    #      console "Living Room TV" would classify it "tv", out of the stranger set, and
    #      walk it straight out of the sweep. OUI is
    #      hardware-rooted; a rename cannot move it.
    #   2. "infrastructure" ONLY — not "any non-stranger category". This rescues exactly
    #      the devices this fix is about and cannot quietly widen the exemption to
    #      gaming/tv/streaming, which have their own enforcement paths.
    live_cat, _ = _classify_mac(mac_u, "", "")
    if live_cat == "infrastructure":
        return False
    if _is_yaml_or_pin_enrolled(mac_u):
        return False
    exempt_grp = _fw_host_exempt_group(host) if host is not None else rec.get("fw_exempt_group")
    if exempt_grp:
        return False
    g = _guest_devices.get(mac_u) or _guest_devices.get(mac) or {}
    if g.get("auto_paused_curfew") or g.get("parent_approved"):
        return False
    return True


async def _auto_pause_stranger_curfew(session, mac, name, ip, reason):
    """MAC-pause an unreviewed stranger during child curfew.

    Returns True if the pause attempt was issued and the guest ledger
    records auto_paused_curfew (bridge closed-loop verified when possible).
    """
    if not _guest_auto_curfew_enabled():
        return False
    if not _is_any_child_curfew_active():
        return False
    mac_u = (mac or "").upper()
    if not mac_u or _is_yaml_or_pin_enrolled(mac_u):
        return False
    g = _guest_devices.get(mac_u) or {}
    if g.get("auto_paused_curfew") or g.get("parent_approved"):
        return False

    result = await _block_mac(session, mac_u, reason)
    paused_ok = result is not None
    now_iso = datetime.now().isoformat()
    _guest_devices[mac_u] = {
        "name": name or mac_u,
        "ip": ip or "?",
        "first_seen": (g.get("first_seen") if g else None) or now_iso,
        "last_seen": now_iso,
        "auto_paused_curfew": paused_ok,
        "parent_approved": g.get("parent_approved") if g else None,
        "unpaused_at": None,
    }
    _persist_guest(mac_u, _guest_devices[mac_u])
    if paused_ok:
        log.warning(
            f"UNKNOWN AUTO-PAUSED (curfew): {mac_u} {name or '?'} "
            f"IP={ip or '?'} reason={reason}"
        )
    else:
        log.error(
            f"UNKNOWN AUTO-PAUSE FAILED (curfew): {mac_u} {name or '?'} "
            f"reason={reason} — manual review required"
        )
    return paused_ok


async def _maybe_pause_stranger_online_edge(session, mac, rec, host, prev_online):
    """On offline→online during child curfew, pause unreviewed strangers.

    First-discovery already pauses brand-new MACs mid-curfew. This closes
    the rejoin gap: a previously-seen unknown offline at curfew start
    (misses the rising-edge sweep) that returns later the same night must
    still be paused.

    Parent unpause while the device stays online is respected — no rising
    edge, no re-pause. Parent-approved guests are skipped entirely.
    """
    if not _guest_auto_curfew_enabled():
        return False
    if not _is_any_child_curfew_active():
        return False
    now_online = bool(host.get("online"))
    if prev_online or not now_online:
        return False
    if not _stranger_rec_eligible(mac, rec, host=host):
        return False
    name = (host.get("name") or "").strip() or (rec.get("name") if rec else None) or mac
    ip = host.get("ip") or (rec.get("ip") if rec else None) or "?"
    ok = await _auto_pause_stranger_curfew(
        session, mac, name, ip, "unknown-rejoin-during-curfew auto-pause"
    )
    lead = _columbo_host_lead(mac, host)
    lead_txt = f" [{lead}]" if lead else ""
    if ok:
        sev, is_repeat = _stranger_alert_record_and_severity(mac)
        if is_repeat:
            log.info(
                f"UNKNOWN REJOIN PAUSED (repeat alert muted to info): {mac} "
                f"'{name}' ({ip}){lead_txt}"
            )
        await _notify_parents(
            session,
            "Unknown device PAUSED during curfew",
            f"'{name}' ({ip}) came online during curfew — auto-paused.{lead_txt} "
            f"Will auto-unblock at wake; move out of Firewalla Quarantine or "
            f"assign via /screen/assign.",
            severity=sev,
        )
    elif ok is False and _is_any_child_curfew_active() and _stranger_rec_eligible(mac, rec, host=host):
        # pause attempted but bridge failed — still notify
        g = _guest_devices.get(mac.upper()) or {}
        if g and g.get("auto_paused_curfew") is False and not g.get("parent_approved"):
            await _notify_parents(
                session,
                "Unknown device joined during curfew (pause FAILED)",
                f"'{name}' ({ip}) came online during curfew but pause "
                f"attempt failed.{lead_txt} Manual action required via /screen/assign.",
                severity="critical",
            )
    return ok


async def _curfew_start_guest_sweep(session):
    """Rising-edge sweep at curfew activation: extend the unknown-during-
    curfew auto-pause to unknowns that joined BEFORE curfew, which the
    join-time rule alone would leave online all night. Same guest flow, same
    wake-time release: a legit visitor's phone gets the same curfew-window
    blip as one that joins during the curfew.

    Edge-triggered only for the *start* sweep: a parent manually unpausing a
    guest mid-curfew is respected until the NEXT curfew start (no per-tick
    re-pause fights). Online rising-edge of already-seen strangers is handled
    separately by _maybe_pause_stranger_online_edge."""
    active = _is_any_child_curfew_active()
    rising = active and not _curfew_edge["was_active"]
    _curfew_edge["was_active"] = active
    if not rising:
        return
    if not _guest_auto_curfew_enabled():
        return
    swept = []
    for mac, rec in list(_discovered_devices.items()):
        if not rec.get("online"):
            continue
        if not _stranger_rec_eligible(mac, rec):
            continue
        mac_u = mac.upper()
        ok = await _auto_pause_stranger_curfew(
            session, mac_u, rec.get("name") or mac_u, rec.get("ip", "?"),
            "unknown-at-curfew-start auto-pause",
        )
        if ok:
            swept.append(f"{rec.get('name') or mac_u} ({mac_u[-8:]})")
    if swept:
        log.warning(f"CURFEW-START SWEEP: paused {len(swept)} unreviewed "
                    f"device(s): {', '.join(swept)}")
        await _notify_parents(
            session,
            f"Curfew start: {len(swept)} unreviewed device(s) paused",
            f"Present-but-never-reviewed devices paused for the night "
            f"(auto-release at wake): {', '.join(swept)}. Approve them in "
            f"Holocron to exempt.",
            "warn",
        )


def _is_unowned_personal_device(mac, rec, host):
    """True for a phone, tablet or computer that is on nobody's list.

    Watches are left out: they return with a new address almost every week."""
    if (rec.get("category") or "") not in _PERSONAL_DEVICE_CATEGORIES:
        return False
    if "watch" in (host.get("name") or rec.get("name") or "").lower():
        return False
    if _classify_mac(mac, "", "")[0] == "infrastructure":
        return False
    if _is_yaml_or_pin_enrolled(mac) or _fw_host_exempt_group(host):
        return False
    return not (_guest_devices.get(mac) or {}).get("parent_approved")


async def _unowned_device_check(session, hosts, now_ts=None):
    """Tell a parent once about phones, tablets and computers that are on
    nobody's list and on the Wi-Fi during curfew.

    It pauses them only if guest_rules.pause_phones_and_computers is true. Even
    then a device that carries a family name is reported and not paused. The
    pause is the stranger pause above, so it ends the same ways: with the
    curfew, by /screen/assign, or by a trusted Firewalla group."""
    rules = _cfg("guest_rules") or {}
    if rules.get("enabled") is False or not _is_any_child_curfew_active():
        _unowned_seen.clear()
        return
    now = time.time() if now_ts is None else now_ts
    pausing = _guest_auto_curfew_enabled() and rules.get("pause_phones_and_computers") is True
    found = []
    for h in hosts:
        mac = (h.get("mac") or "").upper()
        rec = _discovered_devices.get(mac)
        if not rec or not h.get("online") or not _is_unowned_personal_device(mac, rec, h):
            continue
        seen = _unowned_seen.setdefault(mac, {"since": now, "paused": False, "again": 0.0})
        if (_guest_devices.get(mac) or {}).get("auto_paused_curfew") and not seen["paused"]:
            continue  # another rule paused it and told a parent
        name = (h.get("name") or "").strip() or rec.get("name") or mac
        ip = h.get("ip") or rec.get("ip") or "?"
        state = "not paused by Sanctum"
        # One pause per curfew: a parent who lifts it is not overruled.
        if pausing and not seen["paused"] and not _find_owner_by_hostname(name)[0]:
            seen["paused"] = await _auto_pause_stranger_curfew(
                session, mac, name, ip, "unowned-device-during-curfew auto-pause")
            state = "the pause failed, Sanctum keeps trying"
        if (_guest_devices.get(mac) or {}).get("auto_paused_curfew"):
            state = "paused"
        if now >= seen["again"] and not _stranger_alert_is_repeat(mac, now):
            found.append({"mac": mac, "since": seen["since"], "state": state,
                          "label": f"'{name}' ({ip}, address ends in {mac[-5:]})",
                          "clue": _columbo_host_lead(mac, h)})

    wait = 0 if pausing else _UNOWNED_DEVICE_WAIT_S
    if not any(now - f["since"] >= wait for f in found):
        return
    # Devices that arrived together share one message.
    found = [f for f in found if now - f["since"] >= wait / 2]
    text = ". ".join(f"{f['label']}: {f['state']}" for f in found) + "."
    if any(f["state"] != "not paused by Sanctum" for f in found):
        text += (" The pause ends with the curfew. To let it in now, move it to the group Parents in"
                 " the Firewalla app. In Quarantine or Guests it stays paused.")
    else:
        text += (" Yours or a guest's: nothing to do. A child's: block it in the Firewalla app,"
                 " then assign it to the child (/screen/assign).")
    clues = " | ".join(f["clue"] for f in found if f["clue"])
    if clues:
        text += f" Clues: {clues}."
    count = "A device" if len(found) == 1 else f"{len(found)} devices"
    log.warning(f"UNOWNED DEVICE during curfew {', '.join(f['mac'] for f in found)}: {text}")
    # The push makes no sound, so it may leave during quiet hours too.
    sent = await _notify_parents(
        session, f"{count} on nobody's list, on the Wi-Fi during curfew", text,
        severity="warn", force_channels=["iphone_silent", "dashboard"], need_phone=True)
    # False: the message did not leave, so the next tick tries again.
    for f in found:
        if sent:
            _stranger_alert_record(f["mac"], now)
        elif sent is None:
            _unowned_seen[f["mac"]]["again"] = now + _UNOWNED_DEVICE_AGAIN_S


async def _enforce_curfews(session):
    """Core enforcement tick — runs every 30 seconds."""
    now = datetime.now()
    today = now.date()
    now_ts = time.time()
    warn_minutes = _cfg("notifications").get("warn_minutes", [10, 5])
    phone_idle_min = _cfg("notifications").get("phone_idle_minutes", 10)

    # ─── 0. More time that is over ───
    # For every target, also for one that a section below skips: a child whose
    # own devices are not enforced, or a screen without a curfew.
    for target, until in list(_overrides.items()):
        if now >= until:
            log.info(f"Override expired: {target}")
            del _overrides[target]
            _persist_remove_override(target)
            for mac in filter(_has_a_closure, _target_hold_macs(target)):
                _ask_for_service_rules(mac)  # it also opened what the wind-down closes

    # ─── 1. Personal Apple devices: network MAC-pause by default (children) ───
    # Apple Screen Time is an EXTRA layer (cellular + offline). Wi-Fi curfew
    # is section 1c below via _personal_enforce_macs. Presence still uses
    # phone_mac ∪ personal_devices ∪ phonebook pins.

    # ─── 1b. Gradual wind-down (pre-curfew progressive blocking) ───
    for member, info in _cfg("family").items():
        try:
            if info.get("role") != "child":
                continue
            winddown = info.get("winddown")
            if not winddown or not winddown.get("enabled", True):
                _end_closures("winddown", member)  # switched off in the middle of an evening
                _winddown_state.pop(member, None)
                continue
            curfew, wake, _ = _get_effective_schedule(info)
            if curfew and wake and _is_curfew_active(curfew, wake):
                continue  # Past curfew already — full block handles it
            closes = _closes_at(info, now)
            mins = (closes - now).total_seconds() / 60 if closes else None

            phases = winddown.get("phases", [])
            categories_cfg = _cfg("service_categories")
            member_state = _winddown_state.setdefault(member, {})
            for idx in [idx for idx in member_state if idx >= len(phases)]:
                del member_state[idx]  # a phase that the settings do not have any more
                _end_closures("winddown", member, idx)

            # Get all shared device MACs + screen MACs that follow this child's schedule
            target_macs = [d["mac"].upper() for d in _cfg("shared_devices").values()]
            for sk, sv in _cfg("screens").items():
                sc, _, _ = _get_effective_schedule(sv)
                if sc and sc == curfew:  # Screen follows same curfew as this child
                    target_macs.extend(_screen_enforce_macs(sk, sv))

            for idx, phase in enumerate(phases):
                offset = phase.get("offset_minutes", 0)
                phase_trigger = -offset  # offset is negative (before curfew), trigger when mins <= that

                if closes is None or mins > phase_trigger:
                    # Still to come. When it began already, a parent has moved the curfew.
                    if member_state.pop(idx, None):
                        _end_closures("winddown", member, idx)
                    continue
                key = ("winddown", member, idx)
                cats = phase.get("block_categories", [])
                # "all" is the curfew itself, so it closes no single service here.
                services = [] if "all" in cats else [s for cat in cats for s in categories_cfg.get(cat, [])]
                # A phase begins 1 time per curfew. When a parent moves that curfew meanwhile,
                # it goes on. When the curfew was there already and moves, it begins again.
                begins = idx not in member_state or member_state[idx] <= now
                if begins:
                    _service_closures.pop(key, None)
                if not services or not target_macs:
                    _end_closures(*key)
                else:
                    closes_already = key in _service_closures
                    # Bound winddown service blocks to next wake (per the
                    # child's schedule) so they auto-release if we crash.
                    _close_services(key, target_macs, services, closes, _next_wake_unix(info, dt=now))
                    if not closes_already:
                        for mac in target_macs:
                            await _put_service_rules(session, mac, f"winddown phase {idx}", only=services)
                        # Track MACs for cleanup at wake time
                        _winddown_blocked_macs.setdefault(member, set()).update(target_macs)
                        _log_enforcement(f"{member}_winddown_{idx}", "block", f"winddown: {','.join(cats)}", target_macs)
                if begins:
                    if phase.get("sonos_message"):
                        await _sonos_warning(session, phase["sonos_message"])
                    log.info(f"WINDDOWN: {member} phase {idx} ({','.join(cats)}) triggered at {mins:.0f}min before curfew")
                member_state[idx] = closes

            # Reset wind-down state at wake time (daytime) and clean up service blocks:
            # when no curfew comes, or when even the first phase is still to come.
            if closes is None or mins > max([60, *(-p.get("offset_minutes", 0) for p in phases)]):
                if member_state:
                    _winddown_state[member] = {}
                # Clean up any service blocks created during wind-down
                blocked_macs = _winddown_blocked_macs.pop(member, set())
                if blocked_macs:
                    for mac in blocked_macs:
                        await _unblock_services(session, mac, [], f"winddown cleanup: {member}")
                    _log_enforcement(f"{member}_winddown", "unblock", "winddown wake cleanup", list(blocked_macs))
                    log.info(f"WINDDOWN CLEANUP: {member} — unblocked services on {len(blocked_macs)} MACs")
        except Exception as e:
            log.error(f"Error enforcing wind-down for family member {member}: {e}", exc_info=True)

    # ─── 1c. Personal devices: network MAC-pause (default ON for children) ───
    # Same hard pause as consoles on Wi-Fi. Opt out with enforce_personal: off.
    # Cellular still escapes the box — Apple Screen Time covers that as extra.
    # Fail-closed both ways: only flip the per-member blocked flag when EVERY
    # MAC confirms, so a partial Firewalla failure retries next tick instead of
    # reporting a block (or an unblock) the parent can't trust.
    for member, info in _cfg("family").items():
        try:
            if info.get("role") != "child":
                continue
            macs = _personal_enforce_macs(info, member=member)
            if not macs:
                continue
            curfew, wake, _ = _get_effective_schedule(info)
            is_blocked = member in _blocked_personal
            has_hours = bool(curfew and wake)
            # A day without a curfew must still open what last night closed.
            if not has_hours and not is_blocked:
                continue

            curfew_on = (has_hours and _is_curfew_active(curfew, wake)
                         and member not in _overrides)

            # Wind-down dimmer: throttle inside the pre-curfew window, lift if the
            # window exits without curfew (override). No-op unless configured AND
            # the box QoS engine is live.
            if has_hours:
                await _winddown_tick(session, member, info, macs, curfew, curfew_on)

            if curfew_on and not is_blocked:
                outcomes = await _apply_block_macs(session, macs, f"{member} personal curfew")
                failed = [o for o in outcomes if not o["ok"]]
                if not failed:
                    _blocked_personal[member] = True
                    _hold_set(member, "curfew", f"curfew {curfew}", "system")
                    log.info(f"PERSONAL BLOCK: {member} — {len(macs)} device(s) paused (curfew {curfew})")
                else:
                    log.warning(f"PERSONAL BLOCK {member}: {len(failed)}/{len(macs)} MAC(s) failed "
                                f"— not marking blocked, will retry next tick")
                _log_enforcement(f"personal:{member}", "block", f"curfew {curfew}", macs)

            elif (not curfew_on and is_blocked
                  and member not in _manual_blocks):  # a manual Block Now holds
                outcomes = await _apply_unblock_macs(session, macs, f"{member} personal wake")
                if all(o["ok"] for o in outcomes):
                    _blocked_personal.pop(member, None)
                    _hold_release(member, "curfew")
                    _log_enforcement(f"personal:{member}", "unblock", f"wake {wake}", macs)
                else:
                    stuck = [o["mac"] for o in outcomes if not o["ok"]]
                    log.warning(f"PERSONAL UNBLOCK {member}: {len(stuck)} MAC(s) still paused "
                                f"{stuck} — keeping blocked flag, will retry next tick")
        except Exception as e:
            log.error(f"Error enforcing personal curfew for family member {member}: {e}", exc_info=True)

    # ─── 2. Shared devices: hard curfew (follows earliest child schedule) ───
    shared_devs = _cfg("shared_devices")
    if shared_devs:
        shared_macs = [d["mac"].upper() for d in shared_devs.values()]

        # Use earliest child curfew as the shared device curfew
        any_child_curfew_active = False
        for member, info in _cfg("family").items():
            try:
                if info.get("role") != "child":
                    continue
                curfew, wake, _ = _get_effective_schedule(info)
                if curfew and wake and _is_curfew_active(curfew, wake):
                    any_child_curfew_active = True
                    break
            except Exception as e:
                log.error(f"Error checking curfew for family member {member} for shared devices: {e}", exc_info=True)


        shared_overridden = "shared" in _overrides
        is_blocked = "shared" in _blocked_shared

        if any_child_curfew_active and not is_blocked and not shared_overridden:
            log.info("SHARED BLOCK: child curfew active")
            # Fail-CLOSED: only mark blocked when EVERY MAC confirmed (_block_mac
            # returns None on bridge failure). Marking unconditionally left the
            # device unblocked-but-flagged-blocked on a flaky bridge at onset,
            # so the next tick (is_blocked True) never retried.
            results = [await _block_mac(session, mac, "curfew") for mac in shared_macs]
            if all(r is not None for r in results):
                _blocked_shared["shared"] = True
                _hold_set("shared", "curfew", "curfew (child schedule)", "system")
                _log_enforcement("shared", "block", "curfew", shared_macs)
            else:
                n_fail = sum(1 for r in results if r is None)
                log.warning(f"SHARED BLOCK incomplete: {n_fail}/{len(shared_macs)} MAC(s) "
                            f"failed — not marking blocked, will retry next tick")

        elif (is_blocked and (shared_overridden or not any_child_curfew_active)
              and "shared" not in _manual_blocks):  # a manual Block Now holds
            # Overridden and still blocked: the firewall refused to open it before.
            log.info(f"SHARED UNBLOCK: {'more time' if shared_overridden else 'curfew over'}")
            still_paused = []
            for mac in shared_macs:
                holder = _mac_held_elsewhere(mac, "shared")
                if holder:
                    log.info(f"WAKE SKIP {mac}: still held by {holder} — "
                             f"its own wake releases it")
                    continue
                if not _unblock_landed(await _unblock_mac(session, mac, "wake")):
                    still_paused.append(mac)
            if still_paused:
                log.warning(f"SHARED UNBLOCK: {len(still_paused)}/{len(shared_macs)} MAC(s) still "
                            f"paused {still_paused} — keeping blocked flag, will retry next tick")
            else:
                _blocked_shared.pop("shared", None)
                _hold_release("shared", "curfew")
                _log_enforcement("shared", "unblock", "wake", shared_macs)

        elif not any_child_curfew_active and not is_blocked:
            # Per-MAC safety net: ensure Firewalla block is cleared for every
            # MAC we haven't yet successfully unblocked today. Only MACs that
            # confirmed success
            # are marked verified-today; failed MACs retry on the next tick
            # until the day rolls over.
            day_map = _wake_verified.setdefault("shared", {})
            pending = [m for m in shared_macs if day_map.get(m.upper()) != today]
            if pending:
                for mac in pending:
                    holder = _mac_held_elsewhere(mac, "shared")
                    if holder:
                        if holder != "?":
                            # Held by another target — that's the correct state
                            # today; ITS wake path owns the eventual unpause.
                            day_map[mac.upper()] = today
                        continue
                    result = await _unblock_mac(session, mac, "wake (verify)")
                    if result is not None:
                        day_map[mac.upper()] = today
                _hold_release("shared", "curfew")

    # ─── 3. Screens (TVs): hard curfew ───
    for screen_key, screen in _cfg("screens").items():
        is_blocked = screen_key in _blocked_screens
        try:
            curfew, wake, _ = _get_effective_schedule(screen)
            has_hours = bool(curfew and wake)
            curfew_on = has_hours and _is_curfew_active(curfew, wake)
            closes = None if curfew_on else _closes_at(screen, now)
        except (TypeError, ValueError, AttributeError) as e:
            # This screen stays as it is. The next ones still count.
            log.error(f"Hours of screen {screen_key}: {e}")
            continue
        # A day without a curfew must still open what last night closed, and
        # tell of the curfew that begins at midnight.
        if not has_hours and not is_blocked and not closes:
            continue

        macs = _screen_enforce_macs(screen_key, screen)
        is_console = bool(console_grant.grant_keys(screen_key, _cfg("screens"), _cfg("family")))
        if not macs and not is_console:
            continue
        if screen_key in _overrides:
            if not is_blocked:
                continue
            curfew_on = False  # the firewall refused to open it: ask again

        if not macs:
            # Console-only screen (e.g. Switch paired in family app before a MAC is enrolled).
            if curfew_on and not is_blocked:
                if now_ts < _console_curfew_backoff.get(screen_key, 0.0):
                    continue
                wake_dt = datetime.fromtimestamp(_next_wake_unix(screen, dt=now))
                consoles = await console_grant.apply_stop(
                    [screen_key], wake_dt, _cfg("screens"), _cfg("family"),
                )
                if any(r.get("status") == "locked" for r in consoles):
                    _console_curfew_backoff.pop(screen_key, None)
                    _blocked_screens[screen_key] = True
                    _hold_set(screen_key, "curfew", f"console curfew {curfew}", "system")
                    _log_enforcement(screen_key, "block", f"console curfew {curfew}", [])
                    note = console_grant.stop_note(consoles)
                    msg = f"{_friendly_name(screen_key)} blocked (curfew {curfew})."
                    if note:
                        msg = f"{msg} {note}"
                    await _notify_parents(session, f"Screen off: {_friendly_name(screen_key)}",
                                          msg, "info")
                elif any(r.get("status") == "failed" for r in consoles):
                    _console_curfew_backoff[screen_key] = now_ts + 300.0
            elif not curfew_on and is_blocked and screen_key not in _manual_blocks:
                _console_curfew_backoff.pop(screen_key, None)
                await console_grant.apply_release([screen_key], _cfg("screens"), _cfg("family"))
                _blocked_screens.pop(screen_key, None)
                _hold_release(screen_key, "curfew")
                _log_enforcement(screen_key, "unblock", f"wake {wake}", [])
            continue

        mode = screen.get("mode", "pause")  # "pause" = full block, "services" = DNS-only
        services = screen.get("blocked_services", [])

        if curfew_on and not is_blocked:
            if mode == "services" and services:
                # Service-level blocking (keeps internet/HomeKit alive).
                # Bound the rule to next wake so a crashed enforcer self-heals.
                expire_at = _next_wake_unix(screen, dt=now)
                results = [await _block_services(session, mac, services, f"{screen_key} service curfew", expire_at=expire_at)
                           for mac in macs]
            else:
                # Full internet pause
                results = [await _block_mac(session, mac, f"{screen_key} screen curfew")
                           for mac in macs]
            # Fail-CLOSED: mark blocked only when every MAC confirmed (both
            # _block_mac and _block_services return None on bridge failure).
            if all(r is not None for r in results):
                _blocked_screens[screen_key] = True
                _hold_set(screen_key, "curfew", f"{mode} curfew {curfew}", "system")
                _log_enforcement(screen_key, "block", f"{mode} curfew {curfew}", macs)
                wake_dt = datetime.fromtimestamp(_next_wake_unix(screen, dt=now))
                consoles = await console_grant.apply_stop(
                    [screen_key], wake_dt, _cfg("screens"), _cfg("family"),
                )
                note = console_grant.stop_note(consoles)
                msg = f"{_friendly_name(screen_key)} blocked (curfew {curfew})."
                if note:
                    msg = f"{msg} {note}"
                await _notify_parents(session, f"Screen off: {_friendly_name(screen_key)}",
                                      msg, "info")
            else:
                n_fail = sum(1 for r in results if r is None)
                log.warning(f"SCREEN BLOCK {screen_key} incomplete: {n_fail}/{len(macs)} "
                            f"failed — not marking blocked, will retry next tick")

        elif not curfew_on and is_blocked and screen_key not in _manual_blocks:
            # Unblock BOTH ways: a screen may have been blocked under a
            # different `mode` than the config now specifies (e.g. `mode` was
            # changed while the screen was mid-curfew). Both bridge calls are
            # idempotent, so clearing the MAC pause AND any DNS rules
            # unconditionally guarantees a clean wake regardless of how it
            # was blocked.
            still_paused = []
            for mac in macs:
                holder = _mac_held_elsewhere(mac, screen_key)
                if holder:
                    log.info(f"WAKE SKIP {mac} ({screen_key}): still held by "
                             f"{holder} — its own wake releases it")
                    continue
                await _unblock_services(session, mac, services, f"{screen_key} wake")
                if not _unblock_landed(
                        await _unblock_mac(session, mac, f"{screen_key} wake")):
                    still_paused.append(mac)
            if still_paused:
                # Parity with the personal-devices wake. Clearing the flag on a
                # wake that did not land is how a screen forgets it is blocked:
                # the next tick sees "not blocked, curfew off" and does nothing,
                # so the device stays paused until a human notices. Keep the
                # flag, keep the hold, and let the next tick retry.
                log.warning(
                    f"SCREEN WAKE {screen_key}: {len(still_paused)} MAC(s) still "
                    f"paused {still_paused} — keeping blocked flag, will retry "
                    f"next tick")
            else:
                _blocked_screens.pop(screen_key, None)
                _hold_release(screen_key, "curfew")
                await console_grant.apply_release([screen_key], _cfg("screens"), _cfg("family"))
                _log_enforcement(screen_key, "unblock", f"wake {wake}", macs)

        elif not curfew_on and not is_blocked:
            # Per-MAC safety net (see "shared" branch above for the rationale).
            # Only MACs that confirm a successful unblock today are marked
            # done; failed MACs retry on the next tick rather than being
            # locked out for 24 h.
            day_map = _wake_verified.setdefault(screen_key, {})
            pending = [m for m in macs if day_map.get(m.upper()) != today]
            if pending:
                for mac in pending:
                    holder = _mac_held_elsewhere(mac, screen_key)
                    if holder:
                        if holder != "?":
                            # Another target's hold owns this MAC today; its
                            # wake path performs the eventual unpause.
                            day_map[mac.upper()] = today
                        continue
                    # Services-unblock is intentionally not gating: it returns
                    # a dict with "ok" even on partial failure of underlying
                    # rules, and the MAC-level unblock is the canonical
                    # success signal we promote into _wake_verified.
                    await _unblock_services(session, mac, services, f"{screen_key} wake (verify)")
                    result = await _unblock_mac(session, mac, f"{screen_key} wake (verify)")
                    if result is not None:
                        day_map[mac.upper()] = today
                _hold_release(screen_key, "curfew")

        # Pre-curfew warnings for screens
        if closes and not is_blocked:
            mins = (closes - now).total_seconds() / 60
            sent = _warnings_sent.setdefault(closes.date(), set())
            for wm in warn_minutes:
                if mins <= wm and (screen_key, wm) not in sent:
                    msg = f"Attention: {_friendly_name(screen_key)} will shut off in {int(mins)} minutes."
                    await _sonos_warning(session, msg)
                    sent.add((screen_key, wm))
                    break


# ── Activity Tracking (byte-delta baseline) ───────────────────

def _all_tracked_macs() -> set[str]:
    """Assemble the MAC allowlist the activity connector should observe.

    Includes every child's phone + personal_devices + shared_devices + screens.
    Excludes parent-only devices: if you're not on a curfew you don't get
    measured. Principle of least-surveillance.
    """
    macs: set[str] = set()
    for member, info in (_cfg("family") or {}).items():
        if info.get("role") != "child":
            continue
        if info.get("phone_mac"):
            macs.add(info["phone_mac"].upper())
        for dev in info.get("personal_devices", []):
            if dev.get("mac"):
                macs.add(dev["mac"].upper())
    for dev in (_cfg("shared_devices") or {}).values():
        if dev.get("mac"):
            macs.add(dev["mac"].upper())
    for scr_key, scr in (_cfg("screens") or {}).items():
        for m in _screen_enforce_macs(scr_key, scr):
            macs.add(m)
    return macs


def _activity_caps_enforce() -> bool:
    """Master gate for content-aware activity caps. DEFAULT FALSE = SHADOW.

    In shadow the content feed still RECORDS category_activity and the evaluator
    still LOGS what it would do, but the hard-stop NEVER actuates _block_services.
    Flip to true in devices.yaml (top-level `activity_caps_enforce: true`) only
    after the shadow logs prove the /flows classification is trustworthy. This is
    the single safety seam for the whole content-aware path — raw curfew /
    daily-cap enforcement is unaffected by it (those run on the independent
    enforcement path every tick)."""
    return bool(_config.get("activity_caps_enforce", False))


def _educational_earn_enforce() -> bool:
    """Gate for educational->credit auto-earn. DEFAULT FALSE = SHADOW/UNARMED:
    LOG the reward-minutes we would grant, never write the credits ledger.
    Independent of activity_caps_enforce so the (additive) earn side can be
    armed without arming the (subtractive) cap-enforcement side, and vice-versa."""
    return bool(_config.get("educational_earn_enforce", False))


def _activity_earn_enforce() -> bool:
    """Gate for physical-activity (steps)->credit auto-earn. DEFAULT FALSE =
    SHADOW/UNARMED, same contract as _educational_earn_enforce."""
    return bool(_config.get("activity_earn_enforce", False))


def _budget_enforce() -> bool:
    """Gate for per-child cross-device budgets (v4). DEFAULT FALSE = SHADOW:
    an exhausted budget LOGS a once-per-logical-day marker and never actuates.
    Flip to true in devices.yaml (top-level `budget_enforce: true`) when you
    are ready. Armed, exhaustion routes through the EXISTING
    activity hard-stop dispatcher path, which carries its own deeper
    activity_caps_enforce actuation gate (two independent switches; the
    deepest gate wins — see _activity_on_hard_stop)."""
    return bool(_config.get("budget_enforce", False))


def _member_budget_payload(member: str, info: dict, now=None):
    """Budget object for /screen/status + /screen/limits, or None when the
    child has no `budget` config (absent key = feature off = no payload key).
    Contains NO device MACs — safe for the kid-scoped limits view."""
    budget_cfg = (info or {}).get("budget")
    if not budget_cfg:
        return None
    if now is None:
        now = datetime.now()
    try:
        # A spent budget stops something only when both switches are on.
        return _budget_of(member, budget_cfg, now, armed=_budget_enforce() and _activity_caps_enforce())
    except Exception as e:
        log.error(f"budget compute for {member}: {e}")
        return None


def _budget_day_end(now):
    """A budget's day goes from noon to noon."""
    return budgets.logical_day_start(now) + timedelta(days=1)


def _budget_of(member, budget_cfg, now, armed):
    """The child's budget now, with the credits that were redeemed for it. None = no budget."""
    bonus = _budget_bonus_minutes.get(_budget_day_end(now), {}).get(member, 0)
    db = sqlite3.connect(str(DB_PATH))
    try:
        return budgets.compute_budget(
            db, member, budget_cfg, now,
            macs=_activity_member_macs(member), armed=armed, bonus=bonus)
    finally:
        db.close()


def _ensure_activity_connectors() -> list:
    """Construct the connector LIST once; refresh every connector's MAC filter on
    each call so yaml reloads propagate without a service restart.

    Order matters only for readability, not correctness — observations from all
    connectors are unioned and upserted by (minute_bucket, mac, category):
      1. FirewallaBridgeConnector  — byte-delta catch-all ("network_active");
         works on ANY Firewalla model. Never goes away.
      2. FirewallaFlowConnector    — content-aware categories from /flows;
         graduates real traffic (youtube, tiktok, …) out of the catch-all.
    """
    global _activity_connectors
    macs = _all_tracked_macs()
    if _activity_connectors is None:
        _activity_connectors = [
            FirewallaBridgeConnector(
                fetch_hosts=_activity_fetch_hosts,
                mac_filter=macs,
                min_bytes_per_poll=100_000,
                poll_seconds=60,
            ),
            FirewallaFlowConnector(
                fetch_flows=_activity_fetch_flows,
                mac_filter=macs,
                poll_seconds=60,
            ),
        ]
    else:
        for conn in _activity_connectors:
            conn.set_mac_filter(macs)
    return _activity_connectors


async def _activity_fetch_hosts() -> dict:
    """Short-lived session for the content-activity feed. Uses the ISOLATED feed
    bridge path (_feed_bridge_get / _feed_cb) — NOT the enforcement _bridge_get —
    so a feed outage can never trip the enforcement breaker and silently disable
    curfew enforcement. Fail-closed: an unreachable feed returns {} (no
    observations), never a phantom that could grant time."""
    async with _shared_session() as session:
        return await _feed_bridge_get(session, "/hosts") or {}


async def _activity_fetch_flows(mac: str | None = None) -> dict:
    """Fetch the recent flow log for the content-aware connector over the SAME
    ISOLATED feed bridge path as _activity_fetch_hosts. `mac` is accepted for
    protocol symmetry but left None: we pull the whole recent window in one
    round-trip and let the connector filter by its MAC allowlist locally (cheaper
    than one call per tracked MAC). Fail-closed: an unreachable feed returns {}."""
    path = "/flows?limit=200"
    if mac:
        path += f"&mac={mac}"
    async with _shared_session() as session:
        return await _feed_bridge_get(session, path) or {}


async def _poll_activity_once():
    """One activity tick: observe from EVERY connector, union, persist.

    Each connector's failure is isolated (it returns [] on its own errors) and an
    unexpected exception from one connector must not starve the others, so we
    guard per-connector and merge whatever came back."""
    observations: list = []
    for conn in _ensure_activity_connectors():
        try:
            obs = await conn.observe()
        except Exception as e:
            log.error(f"Activity poll ({getattr(conn, 'connector_id', '?')}): {e}",
                      exc_info=True)
            continue
        if obs:
            observations.extend(obs)
    if not observations:
        return
    db = sqlite3.connect(str(DB_PATH))
    try:
        accepted = _activity_record_batch(db, observations)
        if accepted:
            log.debug(f"activity: recorded {accepted} observations "
                      f"from {len(_activity_connectors)} connectors")
    finally:
        db.close()


# ── Activity Threshold Dispatch ───────────────────────────────

def _activity_reset_state_for(today_str: str) -> None:
    """Evict stale per-day state so 60-min nudge marks don't carry into tomorrow."""
    for d in (_activity_nudge_marks, _activity_divided_events,
              _activity_hard_stopped, _activity_shadow_stopped,
              _activity_bonus_minutes, _activity_earn_shadow,
              _activity_binge_shadow):
        for k in [k for k in d.keys() if k != today_str]:
            d.pop(k, None)
    _activity_nudge_marks.setdefault(today_str, {})
    _activity_divided_events.setdefault(today_str, {})
    _activity_hard_stopped.setdefault(today_str, set())
    _activity_shadow_stopped.setdefault(today_str, set())
    _activity_bonus_minutes.setdefault(today_str, {})
    _activity_earn_shadow.setdefault(today_str, {})
    _activity_binge_shadow.setdefault(today_str, {})


def _activity_member_macs(member: str) -> list[str]:
    info = (_cfg("family") or {}).get(member, {}) or {}
    macs: set[str] = set()
    if info.get("phone_mac"):
        macs.add(info["phone_mac"].upper())
    for dev in info.get("personal_devices", []):
        if dev.get("mac"):
            macs.add(dev["mac"].upper())
    return sorted(macs)


def _activity_services_in_group(group: str) -> list[str]:
    """List of service keys that roll up into this group (e.g. 'video_streaming' → ['youtube', 'netflix', ...])."""
    return [cat for cat, g in _ACTIVITY_CATEGORY_GROUPS.items() if g == group]


def _activity_effective_limits(member: str, limits: dict, today: str) -> dict:
    """Apply redeemed-credit bonuses as a per-category cap EXTENSION.

    When a kid redeems N minutes of credit against a content-aware category,
    handle_credit_redeem records a per-day (member, group) bonus. Here we raise
    that group's hard_stop_at / daily_minutes by the bonus so the evaluator does
    NOT immediately re-fire a hard-stop on the still-over-cap kid right after
    redeem unblocked their devices. Bonuses are per-day and evicted at the
    rollover by _activity_reset_state_for. Returns `limits` unchanged when no
    bonus applies (the common case) so the hot path stays allocation-free."""
    if not isinstance(limits, dict):
        return {}
    bonus_today = _activity_bonus_minutes.get(today, {})
    if not bonus_today:
        return limits
    eff: dict = {}
    for group, gcfg in limits.items():
        b = bonus_today.get((member, group), 0)
        if b and isinstance(gcfg, dict):
            gcfg = dict(gcfg)
            for cap_key in ("hard_stop_at", "daily_minutes"):
                cap = _activity_cap_minutes({cap_key: gcfg.get(cap_key)})
                if cap is not None:
                    gcfg[cap_key] = cap + int(b)
        eff[group] = gcfg
    return eff


async def _activity_on_nudge(session, d):
    """Soft activity nudge.

    UX (Pillar e): the kid is nudged PRIVATELY first — an iMessage to their own
    phone (notify_imessage) — BEFORE any house-wide Sonos mention. We do not
    broadcast a kid screen habits to the whole house when a private word will do;
    Sonos is the escalation / fallback for when there is no kid handle.

    SHADOW-gated: while content-aware caps run in shadow (the default) we LOG the
    would-nudge and send NOTHING, so the live daemon never actuates until armed.
    """
    friendly_group = d.group.replace("_", " ")
    msg = (f"{d.member.capitalize()}, tu as fait {d.current_minutes} minutes de "
           f"{friendly_group} aujourd'hui. Prends une pause?")
    if not _activity_caps_enforce():
        log.info(
            "ACTIVITY NUDGE [SHADOW - not enforced]: %s %s @ %smin (%s/%smin) "
            "would iMessage kid then Sonos",
            d.member, d.group, d.nudge_mark_crossed, d.current_minutes,
            d.limit_minutes or "?")
        return
    info = (_cfg("family") or {}).get(d.member, {}) or {}
    imsg_to = str(info.get("notify_imessage") or "").strip()
    kid_notified = False
    if imsg_to:
        try:
            await _send_imessage_to(imsg_to, msg)
            kid_notified = True
            log.info("ACTIVITY NUDGE: private iMessage to %s", d.member)
        except Exception as e:
            log.warning("ACTIVITY NUDGE iMessage to %s failed: %s", d.member, e)
    # House-wide Sonos AFTER the private nudge (escalation / fallback).
    await _sonos_warning(session, msg)
    log.info("ACTIVITY NUDGE: %s %s @ %smin (%s/%smin) kid_imsg=%s",
             d.member, d.group, d.nudge_mark_crossed, d.current_minutes,
             d.limit_minutes or "?", kid_notified)


def _limit_day_end(now):
    """A daily limit starts again at midnight."""
    return datetime.combine(now.date() + timedelta(days=1), dt_time.min)


def _closure_of_a_limit(kind, member, group, until):
    """What closes a group whose limit ("day") or budget is spent. None = nothing to close."""
    services, macs = _activity_services_in_group(group), _activity_member_macs(member)
    if not services or not macs:
        return None
    # The rules end with the day of the limit, not with the wake.
    return _close_services((kind, member, group), macs, services, until, until.timestamp())


def _follow_limits(kind, member, spent, until):
    """Close the groups that are `spent` now, and open the ones that a parent gave more
    minutes, or no limit any more. Returns {group: closure}.

    All of them change here at once, before the first rule goes out: a parent or a credit
    that comes while the firewall is still busy opens them all. What a parent opened stays
    open until the end of its day."""
    if not _activity_caps_enforce() or not _activity_member_macs(member):
        spent = ()
    for key, closure in list(_service_closures.items()):
        if key[:2] != (kind, member):
            continue
        if closure["until"] != until:  # the day of that limit is over
            _end_closures(*key)
            _service_closures.pop(key, None)
        elif key[2] not in spent:
            _end_closures(*key)
    return {group: _closure_of_a_limit(kind, member, group, until) for group in spent}


def _limits_left(member, info, today):
    """{group: minutes left of its limit today}. Below 0: so many minutes over the limit."""
    limits = _activity_effective_limits(member, info.get("activity_limits") or {}, today)
    db = sqlite3.connect(str(DB_PATH))
    try:
        used = _activity_aggregate_minutes(db, _activity_member_macs(member), 86400, by="group")
    finally:
        db.close()
    caps = {group: _activity_cap_minutes(row) for group, row in limits.items()}
    return {group: cap - used.get(group, 0) for group, cap in caps.items() if cap is not None}


async def _activity_on_hard_stop(session, d, until=None, closure=None):
    """Auto-override: block every service in this group across every MAC the kid owns,
    then ping the parent. Reuses the existing per-MAC service-block path so a later
    /screen/unblock cleans it up cleanly.

    `until` is the end of a budget's day. Without it a limit is spent, and that lasts until
    midnight. `closure` is what this round made for it, see _follow_limits."""
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    key = (d.member, d.group)

    services = _activity_services_in_group(d.group)
    macs = _activity_member_macs(d.member)

    # SHADOW GATE (default). When content-aware caps are NOT enforced we LOG what
    # we would have blocked and return BEFORE touching _block_services — nothing
    # actuates. Once per day per (member, group) so the log doesn't spam every
    # tick. Tracked in a SEPARATE set from _activity_hard_stopped so flipping
    # enforcement on later the same day still lets the real block fire.
    if not _activity_caps_enforce():
        shadow_today = _activity_shadow_stopped.setdefault(today, set())
        if key not in shadow_today:
            shadow_today.add(key)
            log.info(
                "ACTIVITY HARD_STOP [SHADOW — not enforced]: %s %s "
                "(%s/%smin) would block services=%s on macs=%s",
                d.member, d.group, d.current_minutes, d.limit_minutes,
                services, macs,
            )
        return

    if until is None:
        kind, until, stopped = "day", _limit_day_end(now), _activity_hard_stopped[today]
    else:
        kind, stopped = "budget", _budget_stopped.setdefault(until, set())
    if key in stopped:
        return  # already enforced for this day
    # Do NOT mark enforced yet — only after a block actually lands, so a bridge
    # failure retries on the next tick instead of silently skipping the day.

    closure = closure or _closure_of_a_limit(kind, *key, until)
    if closure is None:
        log.warning(f"ACTIVITY HARD_STOP {d.member} {d.group}: no services or macs (services={services}, macs={macs})")
        return

    reason = f"activity cap: {d.group} {d.current_minutes}/{d.limit_minutes}min"
    obeyed = set()
    for mac in sorted(closure["macs"]):
        try:
            if await _put_service_rules(session, mac, reason, only=services):
                obeyed.add(mac)
            else:
                log.error(f"ACTIVITY HARD_STOP {d.member} {d.group} {mac}: the bridge refused — block NOT applied")
        except Exception as e:
            log.error(f"ACTIVITY HARD_STOP {d.member} {d.group} {mac}: {e}")

    macs = closure["macs"]
    if not macs:
        return  # a credit or a parent opened them all, maybe just now
    blocked_ok = len(obeyed & macs)
    if blocked_ok == 0:
        # Nothing landed — do NOT mark enforced; let the next tick retry. The parents
        # hear it 1 time, not every minute.
        log.error(f"ACTIVITY HARD_STOP {d.member} {d.group}: 0/{len(macs)} devices blocked — will retry next tick")
        if closure.get("told"):
            return
        closure["told"] = True
        await _notify_parents(
            session,
            f"Activity cap enforcement FAILED: {d.member.capitalize()}",
            f"Could not block {d.group.replace('_', ' ')} on any of {d.member}'s devices "
            f"(bridge issue). Enforcement will retry automatically.",
            severity="critical",
        )
        return

    stopped.add(key)  # ≥1 device blocked → enforced for this day; _give_back_service_rules asks the others again

    await _notify_parents(
        session,
        f"Activity cap hit: {d.member.capitalize()}",
        f"{d.group.replace('_', ' ')} = {d.current_minutes}/{d.limit_minutes}min. "
        f"Category blocked on {blocked_ok}/{len(macs)} of {d.member}'s devices "
        f"{'until noon' if kind == 'budget' else 'for the rest of the day'}.",
        severity="warn",
    )
    log.info(f"ACTIVITY HARD_STOP: {d.member} {d.group} ({d.current_minutes}/{d.limit_minutes}min) — blocked {blocked_ok}/{len(macs)} devices")


async def _activity_on_divided_attention(session, d):
    """Parent notice for a divided-attention episode: the opening one, or an
    hourly reminder. divided_attention_step decides WHEN (once per episode, not
    once per tick). Returns whether Force Flow took the notice; the caller
    remembers the episode, and counts the event, only when it did."""
    sent = await _notify_parents(
        session,
        f"Divided attention: {d.member.capitalize()}",
        d.message,
        severity="warn",
    )
    log.info(f"ACTIVITY DIVIDED_ATTENTION: {d.member} ({d.current_minutes}min overlap today)"
             f"{'' if sent else ' — Force Flow did not take the notice, retrying next tick'}")
    return bool(sent)


async def _evaluate_and_dispatch_activity(session) -> dict:
    """Evaluate activity thresholds for every configured child and dispatch.
    Returns a summary dict (member -> list of dispatched decision dicts) for
    caller-side logging / endpoint responses."""
    now = datetime.now()
    today, day_end = now.strftime("%Y-%m-%d"), _limit_day_end(now)
    _activity_reset_state_for(today)

    summary: dict[str, list[dict]] = {}

    for member, info in (_cfg("family") or {}).items():
        if info.get("role") != "child":
            continue
        limits = info.get("activity_limits") or {}
        macs = _activity_member_macs(member)
        if not limits or not macs:
            _follow_limits("day", member, (), day_end)
            continue
        # Raise any group cap a redeemed credit bonused today so we don't
        # re-block a kid the moment they redeemed (cap EXTENSION; no-op without
        # a bonus). Must run BEFORE evaluation, on the same `today` key.
        limits = _activity_effective_limits(member, limits, today)

        db = sqlite3.connect(str(DB_PATH))
        try:
            by_group = _activity_aggregate_minutes(db, macs, 86400, by="group")
            divided = _activity_divided_attention_now(db, macs, lookback_seconds=300)
        finally:
            db.close()

        last_marks = dict(_activity_nudge_marks[today].get(member, {}))
        decisions = list(_activity_evaluate_thresholds(member, limits, by_group, last_marks))
        closures = _follow_limits(
            "day", member, [d.group for d in decisions if d.action == _ActivityAction.HARD_STOP], day_end)

        # Divided-attention check: union of categories seen recently across all member MACs
        active_ent_groups = set()
        for cats in divided.values():
            for cat in cats:
                g = _activity_group_for(cat)
                if g in {"video_streaming", "gaming", "social"}:
                    active_ent_groups.add(g)
        # Approximate "minutes divided today" as the minimum group total — the
        # time both/all active groups have genuinely overlapped today is bounded
        # above by the smaller of the two. A sharper estimate requires windowed
        # SQL and isn't worth the complexity for a notification trigger.
        overlap_min = (min(by_group.get(g, 0) for g in active_ent_groups)
                       if len(active_ent_groups) >= 2 else 0)
        # Asked on EVERY tick, overlap or not, so an episode can end. The step
        # returns a notice only when one opens or a reminder is due.
        da_step = _activity_divided_step(
            member, limits, active_ent_groups, overlap_min,
            _activity_divided_events[today].get(member, 0),
            _activity_divided_episode.get(member),
            time.time(),
        )
        if da_step.decision:
            decisions.append(da_step.decision)
        da_taken = []   # what Force Flow answered for this tick's notice, if it had one

        async def _on_divided(d):
            da_taken.append(await _activity_on_divided_attention(session, d))

        dispatched = await _activity_dispatch_decisions(
            decisions,
            on_nudge=lambda d: _activity_on_nudge(session, d),
            on_hard_stop=lambda d: _activity_on_hard_stop(session, d, closure=closures.get(d.group)),
            on_divided_attention=_on_divided,
        )

        # Update per-day state based on what fired
        for d in dispatched:
            if d.action == _ActivityAction.NUDGE and d.nudge_mark_crossed:
                m = _activity_nudge_marks[today].setdefault(member, {})
                m[d.group] = max(m.get(d.group, 0), d.nudge_mark_crossed)

        # Remember what this tick settled. A notice Force Flow never received
        # (it was restarting, say) is not remembered as sent: the step says
        # what to keep in that case, and the next tick asks again. What Force
        # Flow does with a notice it took (phone, dashboard, budget) is its own
        # business and is never a reason to send it twice.
        da_sent = da_step.decision is None or da_taken == [True]
        da_episode = da_step.episode if da_sent else da_step.episode_if_unsent
        if da_episode is None:
            _activity_divided_episode.pop(member, None)
        else:
            _activity_divided_episode[member] = da_episode
        if da_sent and da_step.new_episode:
            events = _activity_divided_events[today]
            events[member] = events.get(member, 0) + 1

        summary[member] = [
            {
                "action": d.action.value,
                "group": d.group,
                "minutes": d.current_minutes,
                "limit": d.limit_minutes,
                "mark": d.nudge_mark_crossed,
                "message": d.message,
            }
            for d in dispatched
        ]

    return summary


async def _evaluate_budgets(session, now=None):
    """v4 per-child cross-device budget check — runs on the 60s activity cadence.

    SHADOW by default (budget_enforce falsy): when a configured child's budget
    is exhausted we LOG a once-per-logical-day marker and touch nothing —
    matching the existing content-aware shadow gates. ARMED (budget_enforce:
    true): route one HARD_STOP decision per budget group through the EXISTING
    activity hard-stop dispatcher path, so actuation, retries, the once-per-day
    guard, parent notification, AND the deeper activity_caps_enforce shadow
    gate are the exact same code the content-aware caps use.

    `now` is injectable for tests; the logical day follows the engine's noon
    boundary (budgets.logical_day_start), so the allowance does not refill at
    midnight while the kid is still up.
    """
    if now is None:
        now = datetime.now()
    armed = _budget_enforce()
    day_key, day_end = budgets.logical_day_start(now).strftime("%Y-%m-%d"), _budget_day_end(now)
    # Evict stale logical-day keys so the shadow marker can't grow unbounded.
    for per_day, this_day in ((_budget_shadow_logged, day_key), (_budget_stopped, day_end),
                              (_budget_bonus_minutes, day_end)):
        for k in [k for k in per_day if k != this_day]:
            per_day.pop(k, None)

    for member, info in (_cfg("family") or {}).items():
        if info.get("role") != "child":
            continue
        budget_cfg = info.get("budget")
        b = _budget_of(member, budget_cfg, now, armed) if budget_cfg else None
        spent = b is not None and b["remaining_minutes"] <= 0
        closures = _follow_limits("budget", member, budgets.BUDGET_GROUPS if spent and armed else (), day_end)
        if not spent:
            continue

        if not armed:
            logged = _budget_shadow_logged.setdefault(day_key, set())
            if member not in logged:
                logged.add(member)
                log.info(
                    "BUDGET EXHAUSTED [SHADOW — not enforced]: %s used %s/%s "
                    "min (groups=%s) — would hard-stop via activity dispatcher",
                    member, b["used_minutes"], b["daily_minutes"],
                    ",".join(budgets.BUDGET_GROUPS))
            continue

        # ARMED: one HARD_STOP per budget group through the existing path.
        # _activity_on_hard_stop owns dedup (_budget_stopped), retries
        # on bridge failure, and the activity_caps_enforce actuation gate.
        decisions = [
            _ActivityDecision(
                action=_ActivityAction.HARD_STOP, member=member, group=group,
                current_minutes=b["used_minutes"],
                limit_minutes=b["daily_minutes"],
                message=(f"{member}: daily budget exhausted "
                         f"({b['used_minutes']}/{b['daily_minutes']} min) — {group}"),
            )
            for group in budgets.BUDGET_GROUPS
        ]
        await _activity_dispatch_decisions(
            decisions,
            on_hard_stop=lambda d: _activity_on_hard_stop(
                session, d, until=day_end, closure=closures.get(d.group)))


# -- Auto-earn: educational minutes -> entertainment credit (SHADOW) --

class _SynthRequest:
    """Minimal request shim so internal callers can reuse the HTTP credit
    handlers (handle_credit_grant) without an aiohttp request. remote is
    loopback and there are no headers because these never traverse the network
    or the auth middleware (which guards the real router only)."""

    def __init__(self, payload):
        self._payload = payload
        self.remote = "127.0.0.1"
        self.headers = {}
        self.query = {}

    async def json(self):
        return self._payload


def _earn_block(key, info):
    """Merge a top-level earn config block with a per-member override."""
    base = dict(_cfg(key) or {})
    override = info.get(key)
    if isinstance(override, dict):
        base.update(override)
    return base


def _credits_granted_today(db, member, granted_by):
    """Minutes already auto-granted to `member` today under `granted_by`.
    The idempotency anchor for SET-semantics earn: a re-run of the earn loop
    grants only the positive delta vs this, never += the same minutes twice."""
    today = datetime.now().strftime("%Y-%m-%d")
    row = db.execute(
        "SELECT COALESCE(SUM(minutes),0) FROM credits WHERE member=? AND "
        "granted_by=? AND timestamp LIKE ?",
        (member, granted_by, f"{today}%")).fetchone()
    return int(row[0] or 0) if row else 0


async def _activity_educational_earn(session, today):
    """Convert the EDUCATIONAL minutes seen today into entertainment-credit
    minutes.

    SHADOW by default (educational_earn_enforce falsy): LOG the would-grant and
    never write the ledger. Idempotent SET crediting: desired = capped
    f(edu-minutes today); when armed we grant only the positive delta vs what
    auto:educational already granted today (Contracts: set, not +=), so a re-run
    of the loop never double-credits. Reuses handle_credit_grant (which enforces
    the global daily credit cap) for the actual write."""
    armed = _educational_earn_enforce()
    summary = {}
    for member, info in (_cfg("family") or {}).items():
        if info.get("role") != "child":
            continue
        cfg = _earn_block("educational_earn", info)
        ratio = float(cfg.get("ratio", 0.5))
        cap = int(cfg.get("daily_cap_minutes", 30))
        if ratio <= 0 or cap <= 0:
            continue
        macs = _activity_member_macs(member)
        if not macs:
            continue
        db = sqlite3.connect(str(DB_PATH))
        try:
            by_group = _activity_aggregate_minutes(db, macs, 86400, by="group")
            already = _credits_granted_today(db, member, "auto:educational")
        finally:
            db.close()
        edu_min = int(by_group.get("educational", 0))
        desired = min(cap, int(edu_min * ratio))
        delta = max(0, desired - already)
        summary[member] = {"educational_minutes": edu_min,
                           "desired_reward": desired, "already_granted": already,
                           "delta": delta, "enforced": armed}
        if desired <= 0:
            continue
        if not armed:
            shadow = _activity_earn_shadow.setdefault(today, {})
            key = (member, "educational")
            if shadow.get(key) != desired:
                shadow[key] = desired
                log.info(
                    "EDUCATIONAL EARN [SHADOW - not enforced]: %s %d edu-min -> "
                    "would grant %d reward-min today (already %d, +%d, cap %d)",
                    member, edu_min, desired, already, delta, cap)
            continue
        if delta <= 0:
            continue
        try:
            res = await handle_credit_grant(_SynthRequest(
                {"target": member, "minutes": delta,
                 "reason": f"educational {edu_min}min",
                 "granted_by": "auto:educational"}))
            if getattr(res, "status", 200) == 200:
                log.info("EDUCATIONAL EARN: %s +%d reward-min (edu=%dmin, "
                         "day total %d/%d)", member, delta, edu_min, desired, cap)
            else:
                log.warning("EDUCATIONAL EARN: grant for %s returned %s",
                            member, getattr(res, "status", "?"))
        except Exception as e:
            log.error("EDUCATIONAL EARN grant failed for %s: %s", member, e)
    return summary


# -- Anti-binge: continuous-session tracker (SHADOW) ------------------------


async def _activity_binge_evaluate(session) -> dict:
    """SHADOW anti-binge. A per-member/per-group CONTINUOUS-session tracker,
    distinct from the daily totals the content caps use: it nudges at
    session_nudge_at (~45 min unbroken) and would-hard-stop at
    session_hard_stop_at (~60). Short feed gaps are bridged
    (current_session_minutes), so airplane-mode toggling or a momentarily quiet
    feed cannot silently reset the session.

    SHADOW-LOGGED ONLY in this slice: it never actuates a block (binge
    enforcement is a deliberate follow-up). It gives calibration logs before
    anything is armed. Once-per-level-per-day logging avoids tick spam."""
    today = datetime.now().strftime("%Y-%m-%d")
    _activity_reset_state_for(today)
    binge_cfg = _cfg("binge") or {}
    grace = int(binge_cfg.get("gap_grace_minutes", 5))
    default_nudge = int(binge_cfg.get("session_nudge_at", 45))
    default_stop = int(binge_cfg.get("session_hard_stop_at", 60))
    watch_groups = set(binge_cfg.get(
        "groups", ["video_streaming", "gaming", "social"]))
    summary = {}
    for member, info in (_cfg("family") or {}).items():
        if info.get("role") != "child":
            continue
        macs = _activity_member_macs(member)
        if not macs:
            continue
        limits = info.get("activity_limits") or {}
        db = sqlite3.connect(str(DB_PATH))
        try:
            sessions = _activity_session_minutes(
                db, macs, gap_grace_minutes=grace, by="group")
        finally:
            db.close()
        member_out = {}
        for group, mins in sessions.items():
            if watch_groups and group not in watch_groups:
                continue
            gcfg = limits.get(group) if isinstance(limits.get(group), dict) else {}
            nudge_at = int(gcfg.get("session_nudge_at", default_nudge))
            stop_at = int(gcfg.get("session_hard_stop_at", default_stop))
            level = "stop" if mins >= stop_at else ("nudge" if mins >= nudge_at else None)
            member_out[group] = {"session_minutes": mins, "level": level,
                                 "nudge_at": nudge_at, "stop_at": stop_at}
            if level is None:
                continue
            shadow = _activity_binge_shadow.setdefault(today, {})
            key = (member, group)
            if shadow.get(key) != level:
                shadow[key] = level
                if level == "stop":
                    log.info(
                        "ANTI-BINGE HARD_STOP [SHADOW - not enforced]: %s %s "
                        "continuous session %dmin >= %dmin would block",
                        member, group, mins, stop_at)
                else:
                    log.info(
                        "ANTI-BINGE NUDGE [SHADOW - not enforced]: %s %s "
                        "continuous session %dmin >= %dmin", member, group,
                        mins, nudge_at)
        if member_out:
            summary[member] = member_out
    return summary


# ── Layer 2: Reconciler & Reaper ──────────────────────────────

def _resolve_service_domains(services_or_domains):
    """Expand service names (e.g. 'netflix') to their DNS domains via the shared
    activity CATEGORY_MAP, passing through anything that's already a domain.

    Authored from a DIFFERENT source than firewalla-bridge.js's SERVICE_DOMAINS
    (the canonical Python copy in activity/category_map.py) so a typo in one
    map can't silently agree with the other — the conf check stays honest.
    """
    domains = []
    for item in services_or_domains:
        mapped = _ACTIVITY_CATEGORY_MAP.get(str(item).lower())
        if mapped:
            domains.extend(mapped)
        else:
            domains.append(str(item))  # already a raw domain
    return domains


def _bridge_get_sync(path, timeout=12):
    """Synchronous bridge GET for the to_thread'd verification helpers below.
    Returns parsed JSON on 200, else None (bridge unreachable / non-200).
    Mirrors _bridge_request's token source so both agree on auth."""
    import urllib.request
    token = _get_bridge_token()
    if not token:
        return None
    req = urllib.request.Request(
        f"{BRIDGE_URL}{path}", headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", resp.getcode()) == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def _bridge_post_sync(path, data=None, timeout=15):
    """Synchronous bridge POST counterpart of _bridge_get_sync."""
    import urllib.request
    token = _get_bridge_token()
    if not token:
        return None
    body = json.dumps(data or {}).encode("utf-8")
    req = urllib.request.Request(
        f"{BRIDGE_URL}{path}", data=body, method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", resp.getcode()) == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def _screen_time_owned(p):
    """Is this rule screen-time's own, by the bridge's release test?

    The bridge releases only rules screen-time
    made, and GET /policies?mac= marks each pause or DNS-block candidate with
    `bridge_owned`: true for screen-time's own rule (stamped sanctum_owner=screen-time,
    or the pre-stamp shape made before the cutoff), false for a rule made by hand in
    the Firewalla app or from an alarm. The engine applies the same test everywhere it
    reads or clears rules, so it never counts, purges or deletes someone else's rule.

    A bridge that predates the field sends nothing: treated as screen-time's, the
    behaviour before the stamp (legacy Node bridge compatibility).
    """
    return isinstance(p, dict) and p.get("bridge_owned") is not False


def _firewalla_conf_present(mac, services_or_domains):
    """Ground truth for a services-mode block: does the box carry a DNS-block
    policy for `mac` covering one of this screen's service domains?

    Verified via the bridge's encipher-backed policy API
    (GET /policies?mac=&type=dns&action=block) — NOT an SSH grep of the box's
    dnsmasq confs. The box assigns a pid + activatedTime when it accepts a policy,
    so presence in the policy list is the model-agnostic truth: it works on any
    Firewalla and needs no box SSH key. (The bridge's policy:delete is now fixed,
    so the old "conf-gen lied / leaked confs" failure that forced the SSH grep is
    root-caused.)

    Only screen-time's own rules count (_screen_time_owned): a rule made by hand in
    the Firewalla app stays after a release, so counting it would read a released
    screen as still blocked and drive the reconciler into drift alarms forever.

    Tri-state:
      True  — a dns-block policy screen-time owns scopes this MAC and targets a
              service domain.
      False — bridge reachable, NO matching policy (positively not blocked → drift).
      None  — bridge unreachable (unknown). The caller maps None to "unreachable"
              and SKIPS the screen — never reads as drift. A bridge blackout must
              NEVER trip the fail-closed path. Escalation is reserved for "we KNOW
              it's not blocked," never "we can't check."

    Module-level + synchronous so unit tests can monkeypatch it (or the bridge
    via _bridge_get_sync) — never hits the network from a unit test.
    """
    from urllib.parse import quote
    mac = mac.upper()
    domains = _resolve_service_domains(services_or_domains)
    if not domains:
        return False
    res = _bridge_get_sync(f"/policies?mac={quote(mac)}&type=dns&action=block")
    if res is None:
        log.warning(f"conf-present: bridge unreachable for {mac}")
        return None
    policies = res if isinstance(res, list) else res.get("policies", [])
    dom_lower = {d.lower() for d in domains}
    for p in policies:
        if str(p.get("disabled", "0")) == "1":
            continue  # a disabled policy is not enforcing — match the sentinel
        if not _screen_time_owned(p):
            continue  # made by hand or from an alarm: not screen-time's block
        target = str(p.get("target") or "").lower()  # coalesce JSON null before stringify
        if not target:
            continue
        # exact, or one is a subdomain of the other (a block on youtube.com
        # covers m.youtube.com, and vice-versa for how the service map is built).
        if any(target == d or target.endswith("." + d) or d.endswith("." + target)
               for d in dom_lower):
            return True
    return False


def _purge_dnsmasq_residual(mac, reason="wake"):
    """After an unblock, confirm the box carries NO residual DNS-block policy for
    `mac`; if any survive, clear them via the bridge and report.

    This is a model-agnostic API read-back + clean: GET /policies?mac= to detect residue,
    POST /host/<mac>/unrules to clear it (the bridge deletes via the encipher
    policy API, with retry). No box SSH, no hardcoded box IP.

    Residue means screen-time's own rules only (_screen_time_owned): a rule made by
    hand in the app or from an alarm is not residue, the bridge's /unrules keeps it
    on purpose, and it must not read as "survived the bridge unrules".

    Returns the count cleared (0 if none / bridge unreachable / over the safety
    bound). Best-effort, never raises; sync + module-level for asyncio.to_thread
    and unit-test monkeypatching (or _bridge_get_sync/_bridge_post_sync).
    """
    from urllib.parse import quote
    mac = mac.upper()
    res = _bridge_get_sync(f"/policies?mac={quote(mac)}&type=dns&action=block")
    if res is None:
        log.warning(f"dnsmasq-purge: bridge unreachable for {mac} ({reason})")
        return 0
    policies = res if isinstance(res, list) else res.get("policies", [])
    policies = [p for p in policies if _screen_time_owned(p)]
    if not policies:
        return 0
    if len(policies) > 200:
        log.error(f"dnsmasq-purge: {len(policies)} residual dns blocks for {mac} — "
                  f"refusing mass-delete, escalating instead ({reason})")
        return 0
    cleared = _bridge_post_sync(f"/host/{quote(mac)}/unrules", {})
    n = (cleared or {}).get("cleaned", 0) if isinstance(cleared, dict) else 0
    if n:
        log.warning(f"dnsmasq-purge: cleared {n} residual dns-block policy(ies) for "
                    f"{mac} via the bridge policy API ({reason})")
    elif policies:
        # residue we couldn't clear via the API → escalate, don't SSH-retry.
        log.error(f"dnsmasq-purge: {len(policies)} residual dns block(s) for {mac} "
                  f"survived the bridge unrules ({reason}) — possible bridge issue")
    return n


async def _observed_screen_state(session, screen_key):
    """Fetch observed per-MAC block state for a screen — mode-aware.

    Returns {mac: bool|None} where True=allowed, False=blocked, None=unreachable.

    pause-mode screens (no `mode`, or mode != "services"): ground truth is the
    Firewalla ACL via the bridge — allowed when acl is None/True, blocked when
    acl is False.

    services-mode screens (mode == "services", e.g. an AppleTV under a DNS
    streaming-block, NOT a MAC pause): the ACL is never False even when the
    screen is correctly DNS-blocked, so consulting it would manufacture false
    drift and over-pause the screen — killing the HomeKit hub. Ground truth is
    instead whether the screen's blocked_services DNS confs are present on the
    box, via the injectable `_firewalla_conf_present` helper.
    """
    screen = _cfg("screens").get(screen_key, {})
    macs = _screen_enforce_macs(screen_key, screen)
    state = {}

    if screen.get("mode") == "services":
        services = screen.get("blocked_services", [])
        for mac in macs:
            present = _firewalla_conf_present(mac, services)
            # Also consult ACL. ACL=True (allowed) does NOT contribute
            # "allowed" or "blocked" in services-mode; only the conf does,
            # or a correctly-DNS-blocked HomeKit hub would be over-paused.
            # ACL=False (the MAC is paused, e.g. after a legitimate
            # fail-closed escalation) is treated as "blocked" so the
            # reconciler stops reporting drift on a device that IS in
            # fact blocked via iptables. Any blocking path counts.
            host = await _bridge_get(session, f"/host/{mac}")
            paused = _host_blocked(host) is True   # tri-state: None is NOT paused-evidence
            if paused:
                state[mac] = False          # mac-block present → definitely blocked
            elif present is True:
                state[mac] = False          # services dns-block present → blocked
            elif present is None:
                # Can't confirm the services block (bridge/conf-present unreachable)
                # and not paused → UNKNOWN, never "allowed". Reporting allowed here
                # would let _reconcile_screens drive a fail-closed pause that
                # OVER-BLOCKS the kid on a partial bridge outage. Skip instead.
                state[mac] = None
            else:
                state[mac] = True           # present is False, not paused → allowed
        return state

    for mac in macs:
        host = await _bridge_get(session, f"/host/{mac}")
        b = _host_blocked(host)
        # Tri-state: unknown (bridge down / device absent from box inventory)
        # observes as None so the reconciler SKIPS — never as "allowed", which
        # would re-pause a sleeping device forever.
        state[mac] = None if b is None else (not b)
    return state


async def _reconcile_screens(session):
    """Layer 2/3 — converge intended (force-flow's belief) vs observed (Firewalla truth).

    For each screen:
      - intended_blocked = key in _blocked_screens
      - observed_blocked = mode-aware ground truth (ACL for pause, conf-present
        for services), direction-aware across MACs
      - drift = intended_blocked ≠ observed_blocked
    On drift: log, attempt re-enforcement, alarm parents after DRIFT_ALARM_SECONDS.

    Layer 3 fail-closed: if an intended-blocked screen stays observed-NOT-blocked
    past FAIL_CLOSED_GRACE_SECONDS, escalate to a full-MAC pause (last resort)
    plus a *critical* alert — once per drift episode. The grace leaves time for a
    passing fault on the box to end before we pause.

    On convergence: clear drift state (incl. the escalation flag). The warn alarm
    and the fail-closed escalation each fire once per drift episode.

    Skipped silently when a pause-mode screen's bridge is unreachable (None
    state): a Firewalla outage must not bury the parent in alarms.
    """
    # Bridge circuit breaker open → auth/token/transport/global-5xx; we can
    # neither observe nor enforce. The breaker already fired the one parent
    # page. No-op quietly until it recovers, instead of hammering every 30 s.
    if _bridge_circuit_open():
        return
    now = datetime.now()
    for screen_key, screen in _cfg("screens").items():
        # A flag during more time, and no parent's block: the firewall refused to open it.
        intended_blocked = screen_key in _blocked_screens and (
            screen_key not in _overrides or screen_key in _manual_blocks)
        if (not intended_blocked and screen.get("mode") == "services"
                and any(map(_service_rules_held, _screen_enforce_macs(screen_key, screen)))):
            _drift_state.pop(screen_key, None)
            continue  # the wind-down closes services here: no block that was left behind
        observed = await _observed_screen_state(session, screen_key)
        if not observed or any(v is None for v in observed.values()):
            continue

        # Direction-aware convergence on multi-MAC screens. A plain
        # `any(blocked)` masked partial drift: one blocked MAC made the whole
        # screen look blocked, so a sibling MAC that failed to block (or stayed
        # paused after wake) was never re-enforced.
        # When we intend to block, ALL MACs must be blocked to count as
        # converged; when we intend to allow, ANY residual block is drift.
        if intended_blocked:
            observed_blocked = all(allowed is False for allowed in observed.values())
        else:
            observed_blocked = any(allowed is False for allowed in observed.values())
        if intended_blocked == observed_blocked:
            _drift_state.pop(screen_key, None)
            continue

        st = _drift_state.setdefault(
            screen_key, {"since": now, "alarm_sent": False, "escalated": False}
        )
        # Episodes seeded before Layer 3 may lack the flag.
        st.setdefault("escalated", False)
        drift_seconds = (now - st["since"]).total_seconds()
        is_services = screen.get("mode") == "services"
        macs = _screen_enforce_macs(screen_key, screen)
        log.warning(
            f"DRIFT {screen_key}: intended={intended_blocked} observed={observed_blocked} "
            f"({drift_seconds:.0f}s, mode={'services' if is_services else 'pause'})"
        )

        if drift_seconds >= DRIFT_ALARM_SECONDS and not st["alarm_sent"]:
            await _notify_parents(
                session,
                f"Screen-time drift: {_friendly_name(screen_key)}",
                f"Force-flow says {'blocked' if intended_blocked else 'allowed'} "
                f"but Firewalla shows {'blocked' if observed_blocked else 'allowed'}.",
                "warn",
            )
            st["alarm_sent"] = True

        if observed_blocked and not intended_blocked:
            # Over-blocked: relax. (Same for both modes — drop MAC + DNS rules.)
            await _apply_unblock_macs(session, macs, f"reconciler unblock: {screen_key}")
            continue

        # intended_blocked and not observed_blocked → under-enforced.
        # Layer 3 fail-closed escalation: once drift outlives the grace (and any
        # conf-gen self-heal has had its chance), pause the whole MAC as the last
        # resort and page critical — once per episode. This is the ONLY place a
        # services-mode screen is allowed to escalate to a HomeKit-killing pause.
        if drift_seconds >= FAIL_CLOSED_GRACE_SECONDS and not st["escalated"]:
            log.error(
                f"FAIL-CLOSED {screen_key}: drift {drift_seconds:.0f}s > "
                f"grace {FAIL_CLOSED_GRACE_SECONDS}s — escalating to full-MAC pause"
            )
            outcomes = await _apply_block_macs(
                session, macs, f"reconciler FAIL-CLOSED pause: {screen_key}"
            )
            failed = [o["mac"] for o in outcomes if not o["ok"]]
            all_ok = len(failed) == 0
            if all_ok:
                await _notify_parents(
                    session,
                    f"Screen-time FAIL-CLOSED: {_friendly_name(screen_key)}",
                    f"DNS re-enforcement never converged after "
                    f"{int(drift_seconds // 60)} min — paused the device as a "
                    f"last resort. HomeKit on this device is now offline; "
                    f"check the Firewalla conf-gen pipeline.",
                    "critical",
                )
                st["escalated"] = True
            else:
                # A partial pause (some MACs of the screen paused, 1 not) leaves
                # the device reachable through the MAC that is left. So escalated stays
                # False, and the NEXT reconciler tick re-attempts pause on the
                # failed MACs. Alert is louder to surface the partial state.
                log.error(
                    f"FAIL-CLOSED PARTIAL {screen_key}: pause failed on "
                    f"{len(failed)}/{len(outcomes)} MACs ({', '.join(failed)}) — "
                    "keeping escalated=False so next reconciler tick retries"
                )
                await _notify_parents(
                    session,
                    f"Screen-time FAIL-CLOSED PARTIAL: {_friendly_name(screen_key)}",
                    f"Pause failed on {len(failed)}/{len(outcomes)} MACs "
                    f"({', '.join(failed)}) — reconciler will retry. If this "
                    f"repeats next cycle, check firewalla-bridge health.",
                    "critical",
                )
            continue

        # Within grace (or already escalated): re-enforce in the screen's own
        # mode. Services screens re-apply the DNS block (keeps the internet +
        # HomeKit alive); pause screens re-apply the MAC block.
        #
        # Exponential backoff (60s → 900s cap, reset on convergence): a screen
        # that refuses to converge — e.g. the box's policy API degraded
        # post-reboot (truncated policy lists, create failures) —
        # must not be hammered with ~50 policy:create calls per MAC every
        # pass. That feedback spiral loads the box API further and keeps the
        # observation flapping. Epoch floats (not datetimes) so
        # _drift_state_save stays JSON-safe.
        if now.timestamp() < float(st.get("next_reenforce", 0) or 0):
            continue
        interval = min((float(st.get("reenforce_interval", 0) or 0) * 2) or 60.0, 900.0)
        st["reenforce_interval"] = interval
        st["next_reenforce"] = now.timestamp() + interval
        if is_services:
            services = screen.get("blocked_services", [])
            expire_at = _next_wake_unix(screen, buffer_seconds=600)
            for mac in macs:
                await _block_services(
                    session, mac, services,
                    f"reconciler re-enforce (services): {screen_key}",
                    expire_at=expire_at,
                )
        else:
            await _apply_block_macs(
                session, macs, f"reconciler re-enforce: {screen_key}"
            )

    # Persist drift state after every reconciler pass so a force-flow restart
    # mid-curfew doesn't reset every active episode's grace timer to zero.
    _drift_state_save()


async def _reconcile_non_screens(session, tick_count=0):
    """Layer 2 extension (v4) — reconcile shared devices + child enforce-MACs,
    Rate-capped. Screens keep their own reconciler; this one covers the
    surfaces v3 never watched: the shared-device pool and each child's
    macpause-opted personal devices.

    Load caps (the whole point of the design):
      * every 4th tick only (~2 min at the 30s loop cadence);
      * ONE GET /hosts snapshot per pass — never a per-MAC GET storm;
      * nothing intended-blocked → no snapshot at all;
      * exponential re-enforce backoff per target (60s → 900s cap, reset on
        convergence), the same as the screens reconciler;
        only the DRIFTED MACs are re-blocked, converged siblings are
        left alone.

    Semantics:
      * intent = in-memory blocked flag AND an unexpired hold. A target whose
        only hold expired is NEVER re-blocked (the reaper owns the release;
        re-blocking here would resurrect the invisible-state class v4 kills).
      * tri-state observation via _host_blocked: a MAC absent from the
        snapshot (kids' devices SLEEP during curfew) observes None → skip,
        never "allowed".
      * under-enforcement only: an over-blocked target is the hold reaper's /
        wake path's job — the reconciler never opens a box on its own here.
      * drift alarm at DRIFT_ALARM_SECONDS, once per episode.
      * 'shared' keeps the screens' fail-closed ladder past
        FAIL_CLOSED_GRACE_SECONDS (critical page, once per episode; a partial
        pause keeps escalated=False so the next pass retries). 'personal' =
        re-enforce + alarm ONLY — a false positive must not brick a kid's
        phone all day.
      * no-ops while the bridge circuit breaker is open (already paged).

    Drift episodes live in _drift_state under "ns:<target>" keys (namespaced
    so a member name can never collide with a screen key) — persisted by the
    existing _drift_state_save/_load, so the grace timer survives a restart.
    """
    if tick_count % 4 != 0:
        return
    if _bridge_circuit_open():
        return
    now = datetime.now()

    # Enumerate targets: the shared pool + each child with enforce-MACs.
    targets = []
    shared_macs = [d["mac"].upper()
                   for d in (_cfg("shared_devices") or {}).values()
                   if d.get("mac")]
    if shared_macs:
        targets.append(("shared", "shared", shared_macs))
    for member, info in (_cfg("family") or {}).items():
        if info.get("role") != "child":
            continue
        macs = _personal_enforce_macs(info, member=member)
        if macs:
            targets.append((member, "personal", macs))
    if not targets:
        return

    def _flag(target):
        if target in _overrides and target not in _manual_blocks:
            return False  # the firewall refused to open it for the more time
        return ("shared" in _blocked_shared if target == "shared"
                else target in _blocked_personal)

    # Intent per target: flag AND an unexpired hold (hold expiry honored).
    # On a DB failure fall back to the flags alone — v3 behavior, logged.
    intent = {}
    try:
        db = sqlite3.connect(str(DB_PATH))
        for target, _kind, _macs in targets:
            intent[target] = (_flag(target)
                              and bool(holds.active_holds(db, now, target=target)))
        db.close()
    except Exception as e:
        log.error(f"reconcile-ns holds read: {e} — falling back to in-memory flags")
        intent = {target: _flag(target) for target, _k, _m in targets}

    dirty = False
    if not any(intent.values()):
        # Nothing intended-blocked → drop any stale episodes, skip the GET.
        for target, _k, _m in targets:
            if _drift_state.pop(f"ns:{target}", None) is not None:
                dirty = True
        if dirty:
            _drift_state_save()
        return

    # ONE snapshot per pass (rate cap).
    hosts_data = await _bridge_get(session, "/hosts")
    if not hosts_data:
        return  # can't observe — never manufacture drift from a blackout
    by_mac = {}
    for h in hosts_data.get("hosts", []):
        mac = str(h.get("mac") or "").upper()
        if mac:
            by_mac[mac] = h

    for target, kind, macs in targets:
        ns_key = f"ns:{target}"
        if not intent[target]:
            if _drift_state.pop(ns_key, None) is not None:
                dirty = True
            continue
        observed = {m: _host_blocked(by_mac.get(m)) for m in macs}
        if all(b is None for b in observed.values()):
            continue  # fully unobservable — skip, keep any episode as-is
        drifted = [m for m, b in observed.items() if b is False]
        if not drifted:
            if _drift_state.pop(ns_key, None) is not None:
                dirty = True
            continue

        st = _drift_state.setdefault(
            ns_key, {"since": now, "alarm_sent": False, "escalated": False}
        )
        st.setdefault("escalated", False)
        dirty = True
        drift_seconds = (now - st["since"]).total_seconds()
        log.warning(
            f"DRIFT {target}: intended=blocked, observed=allowed on "
            f"{len(drifted)}/{len(macs)} MAC(s) ({drift_seconds:.0f}s, kind={kind})"
        )

        if drift_seconds >= DRIFT_ALARM_SECONDS and not st["alarm_sent"]:
            await _notify_parents(
                session,
                f"Screen-time drift: {_friendly_name(target)}",
                f"Force-flow says blocked but Firewalla shows "
                f"{len(drifted)} device(s) allowed.",
                "warn",
            )
            st["alarm_sent"] = True

        # Fail-closed ladder — SHARED ONLY. Personal devices never escalate:
        # a reconciler false positive must not brick a kid's phone all day.
        if (kind == "shared" and drift_seconds >= FAIL_CLOSED_GRACE_SECONDS
                and not st["escalated"]):
            log.error(
                f"FAIL-CLOSED {target}: drift {drift_seconds:.0f}s > "
                f"grace {FAIL_CLOSED_GRACE_SECONDS}s — escalating to MAC pause"
            )
            outcomes = await _apply_block_macs(
                session, drifted, f"reconciler FAIL-CLOSED pause: {target}"
            )
            failed = [o["mac"] for o in outcomes if not o["ok"]]
            if not failed:
                await _notify_parents(
                    session,
                    f"Screen-time FAIL-CLOSED: {_friendly_name(target)}",
                    f"Re-enforcement never converged after "
                    f"{int(drift_seconds // 60)} min — paused the drifted "
                    f"device(s) as a last resort.",
                    "critical",
                )
                st["escalated"] = True
            else:
                # Partial pause: keep escalated=False so the next pass retries
                # the failed MAC(s), same as screens.
                log.error(
                    f"FAIL-CLOSED PARTIAL {target}: pause failed on "
                    f"{len(failed)}/{len(outcomes)} MACs ({', '.join(failed)}) — "
                    "keeping escalated=False so the next pass retries"
                )
                await _notify_parents(
                    session,
                    f"Screen-time FAIL-CLOSED PARTIAL: {_friendly_name(target)}",
                    f"Pause failed on {len(failed)}/{len(outcomes)} MACs "
                    f"({', '.join(failed)}) — reconciler will retry. If this "
                    f"repeats, check firewalla-bridge health.",
                    "critical",
                )
            continue

        # Backoff-gated re-enforce of the drifted MACs only (see
        # _reconcile_screens for the reason; epoch floats so
        # _drift_state_save stays JSON-safe).
        if now.timestamp() < float(st.get("next_reenforce", 0) or 0):
            continue
        interval = min((float(st.get("reenforce_interval", 0) or 0) * 2) or 60.0, 900.0)
        st["reenforce_interval"] = interval
        st["next_reenforce"] = now.timestamp() + interval
        await _apply_block_macs(
            session, drifted, f"reconciler re-enforce ({kind}): {target}"
        )

    if dirty:
        _drift_state_save()


async def _reap_stale_rules(session):
    """Nightly sweep — delete screen-time's DNS-block rules on managed MACs that no
    schedule currently calls for. Catches rules from crashed enforcers and killed
    override branches. It never removes rules made by hand in
    the Firewalla app: a release deletes only screen-time's own rules
    (_screen_time_owned).

    Runs once per day at REAPER_HOUR. Idempotent — re-call is no-op.
    Skips screens currently in _blocked_screens (those rules are intentional).
    """
    global _reaper_last_run
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    if _reaper_last_run == today or now.hour != REAPER_HOUR:
        return

    log.info("REAPER: starting daily sweep")
    swept = 0
    failed = 0
    for screen_key, screen in _cfg("screens").items():
        if screen_key in _blocked_screens:
            continue
        for mac_upper in _screen_enforce_macs(screen_key, screen):
            if _service_rules_held(mac_upper):
                continue  # homework time at this hour
            policies = await _bridge_get(session, f"/policies?mac={quote(mac_upper)}")
            if policies is None:
                continue
            pols = policies if isinstance(policies, list) else policies.get("policies", [])
            dns_blocks = [
                p for p in pols
                if isinstance(p, dict) and p.get("type") == "dns" and p.get("action") == "block"
                and _screen_time_owned(p)
            ]
            if not dns_blocks:
                continue
            result = await _unblock_services(session, mac_upper, [], "reaper sweep")
            if result.get("ok"):
                swept += result.get("cleaned", 0)
            else:
                failed += len(result.get("failures", []))

    _reaper_last_run = today
    log.info(f"REAPER: complete. cleaned={swept} failed={failed}")
    if swept > 0:
        await _notify_parents(
            session,
            "Screen-time reaper",
            f"Cleaned {swept} stale rules from managed MACs.",
            "info",
        )


# ── Background Loop ───────────────────────────────────────────

async def _screen_time_loop(app):
    """Background: poll presence + enforce curfews every 30s."""
    log.info("Screen Time v3 loop starting — schedule-aware enforcement")
    _load_config()
    _load_holidays()
    _init_db()
    _load_discovered_devices()   # restart amnesia closed
    _restore_blocked_state()
    _restore_credit_balances()   # rehydrate banked credits — restart amnesia closed
    _restore_overrides()
    _restore_guest_devices()
    _drift_state_load()
    await asyncio.sleep(2)

    # Wait for a *useful* bridge before the first enforcement tick.
    # /health alone is not enough: after a firewalla-bridge restart it returns
    # 200 with sdkReady=true while HostService.getAll / get:policies still 500
    # for several seconds. Require authenticated
    # GET /hosts 200 so the first reconciler burst does not open the circuit.
    # Cap at 120s; boot grace still suppresses parent pages after that.
    if BOOT_GRACE_SECONDS > 0:
        wait_cap = min(float(BOOT_GRACE_SECONDS), 120.0)
        deadline = time.monotonic() + wait_cap
        while time.monotonic() < deadline:
            try:
                token = _get_bridge_token()
                headers = {"Authorization": f"Bearer {token}"} if token else {}
                async with _shared_session() as session:
                    async with session.get(
                        f"{BRIDGE_URL}/hosts",
                        headers=headers,
                        timeout=ClientTimeout(total=8),
                    ) as resp:
                        if resp.status == 200:
                            log.info(
                                "Bridge ready after boot wait (%.1fs, /hosts 200)",
                                time.monotonic() - _PROCESS_START_MONO,
                            )
                            break
            except Exception:
                pass
            await asyncio.sleep(2)
        else:
            log.warning(
                "Bridge not ready after %.0fs boot wait — starting loop anyway "
                "(boot grace still suppresses parent pages for %ds)",
                wait_cap, BOOT_GRACE_SECONDS,
            )

    tick_count = 0
    while True:
        try:
            async with _shared_session() as session:
                if tick_count == 0:
                    await _sweep_guest_devices(session)
                await _poll_presence(session)

                # ─── v4 hold reaper: runs FIRST — expired manual/pause holds
                # are released BEFORE the wake-unblock guards below consult
                # the _manual_blocks mirror on this same tick ───
                await _reap_expired_holds(session)
                await _enforce_curfews(session)
                await _give_back_service_rules(session)
                # Rising-edge: pause unreviewed unknowns present at curfew
                # start (join-time rule alone missed pre-parked devices).
                await _curfew_start_guest_sweep(session)

                # ─── Layer 2: reconciler (every tick) + reaper (04:00 daily) ───
                await _reconcile_screens(session)
                # v4 extension: shared + child enforce-MACs, every 4th tick
                # (the % 4 guard lives inside — reconciler load cap).
                await _reconcile_non_screens(session, tick_count)
                await _reap_stale_rules(session)
                # Ledger orphan sweep: release any MAC we paused that no
                # active state still claims (rotation aging / pin eviction).
                await _paused_ledger_sweep(session)

                # ─── Activity tracking: every other tick (~60s cadence) ───
                if tick_count % 2 == 0:
                    await _poll_activity_once()
                    # Quest / other private-MAC screens: re-pin via distinctive flows
                    try:
                        await _scan_flow_screen_identity(session)
                    except Exception as e:
                        log.error(f"Flow screen identity: {e}", exc_info=True)
                    try:
                        await _evaluate_and_dispatch_activity(session)
                    except Exception as e:
                        log.error(f"Activity dispatch: {e}", exc_info=True)
                    try:
                        _today_str = datetime.now().strftime("%Y-%m-%d")
                        _activity_reset_state_for(_today_str)
                        await _activity_educational_earn(session, _today_str)
                        await _activity_binge_evaluate(session)
                    except Exception as e:
                        log.error(f"Earn/anti-binge (shadow): {e}", exc_info=True)
                    try:
                        # v4 per-child cross-device budgets (SHADOW by default)
                        await _evaluate_budgets(session)
                    except Exception as e:
                        log.error(f"Budget check (shadow): {e}", exc_info=True)

                # ─── Homework mode expiry check ───
                await _end_homework_time(session)
                await _give_back_service_rules(session)

                # ─── Weekly digest (Sunday 6 PM) ───
                now = datetime.now()
                if (now.weekday() == 6 and now.hour >= 18
                        and _digest_sent_date != now.strftime("%Y-%m-%d")):
                    await _send_weekly_digest(session)

                # ─── Guest auto-unpause when curfew ends (every tick) ───
                # If a guest was auto-paused during curfew and the curfew is
                # now over, unblock the MAC. The operator does not have to
                # review each visitor: the device of a guest is back online
                # when the curfew ends.
                if not _is_any_child_curfew_active():
                    for mac in list(_guest_devices):
                        gi = _guest_devices.get(mac, {})
                        if gi.get("auto_paused_curfew"):
                            res = await _unblock_mac(session, mac, "guest auto-unpause: curfew ended")
                            if res is not None:
                                gi["auto_paused_curfew"] = False
                                gi["unpaused_at"] = now.isoformat()
                                _persist_guest(mac, gi)
                                log.info(f"GUEST AUTO-UNPAUSED: {mac} ({gi.get('name','?')}) — curfew ended")

                # ─── Guest device cleanup (every 10 min) ───
                if tick_count % 20 == 0:
                    expire_hours = (_cfg("guest_rules") or {}).get("expire_hours", 24)
                    for mac in list(_guest_devices):
                        last = _guest_devices[mac].get("last_seen", "")
                        if last:
                            try:
                                dt = datetime.fromisoformat(last)
                                if (now - dt).total_seconds() > expire_hours * 3600:
                                    log.info(f"GUEST EXPIRED: {mac} ({_guest_devices[mac].get('name', '?')})")
                                    if _guest_devices[mac].get("auto_paused_curfew"):
                                        await _unblock_mac(session, mac, "guest auto-unpause: expired")
                                    _persist_remove_guest(mac)
                                    del _guest_devices[mac]
                            except Exception:
                                pass

        except Exception as e:
            log.error(f"Loop error: {e}", exc_info=True)
        # Liveness heartbeat: emitted every tick the loop completes a cycle,
        # even one where a sub-step raised and was caught above. Proves the
        # enforcement loop is alive; an off-box reader pages on a stale mtime.
        _emit_heartbeat()
        tick_count += 1
        await asyncio.sleep(30)


# ── HTTP Handlers ─────────────────────────────────────────────

async def handle_screen_liveness(request):
    """GET /screen/liveness — UNAUTHENTICATED dead-man's-switch probe.

    The one /screen/* route exempt from the control-token gate (see
    screen_auth_guard): it discloses no roster, MACs, or schedules — only whether
    the enforcement loop is still ticking — so an OFF-BOX pager holding no secret
    can detect a powered-off / wedged Mac and page the parent. Always 200; the
    pager distinguishes a stale body from no response at all.
    """
    try:
        stale_after = float(request.query.get("stale_after", HEARTBEAT_STALE_AFTER_S))
    except (TypeError, ValueError):
        stale_after = HEARTBEAT_STALE_AFTER_S
    return web.json_response(_read_heartbeat(stale_after_s=stale_after))


async def handle_screen_status(request):
    """GET /screen/status"""
    now = datetime.now()
    now_ts = time.time()
    phone_idle_min = _cfg("notifications").get("phone_idle_minutes", 10)

    # v4: active holds, surfaced per target — no invisible state, ever.
    holds_by_target = {}
    try:
        db = sqlite3.connect(str(DB_PATH))
        for h in holds.active_holds(db, now):
            holds_by_target.setdefault(h.target, []).append(h)
        db.close()
    except Exception as e:
        log.error(f"status holds read: {e}")

    children_status = []
    for member, info in _cfg("family").items():
        if info.get("role") != "child":
            continue
        phone_on = _phone_presence.get(member, False)
        last_seen = _phone_last_seen.get(member, 0)
        idle_sec = now_ts - last_seen if last_seen else None
        entry = {
            "name": member,
            **_curfew_fields(member, info, now),
            "phone_on_wifi": phone_on,
            "phone_idle_seconds": round(idle_sec) if idle_sec is not None else None,
            "considered_awake": phone_on or (idle_sec is not None and idle_sec < phone_idle_min * 60),
            # HONEST status: True iff this child's personal device(s) are
            # currently network MAC-paused via the opt-in `enforce_personal:
            # macpause` / per-device `enforce: macpause` path (see §1c of
            # _enforce_curfews; live state in _blocked_personal). Was hardcoded
            # False with an "Apple Screen Time handles Apple devices" comment —
            # which lied for any household that opted a phone into hard-pause:
            # the status surface reported "not blocked" while the device was in
            # fact curfewed. Default (no opt-in) is still False, byte-identical
            # to the old behaviour for existing installs.
            "personal_blocked": member in _blocked_personal,
            "limits_closed": _limits_that_close(member),
            "override_until": _overrides.get(member, "").isoformat() if member in _overrides else None,
            "wind_down_minutes": _winddown_minutes(info),
            "wind_down_mbit": _winddown_mbit(info),
            **_hold_status_fields(holds_by_target, member, [info]),
        }
        # v4 budgets: only children with a configured `budget` carry the key
        # (absent config = feature off = no key, per the no-live-config rule).
        budget = _member_budget_payload(member, info, now=now)
        if budget is not None:
            entry["budget"] = budget
        # v4 mirror registry: only targets with a configured `mirror` block
        # carry the key (same absent-config-off rule).
        mirror = _mirror_payload(info, member)
        if mirror is not None:
            entry["mirror"] = mirror
        # v4 slow lane: only targets with a live throttle carry the key.
        slowlane = _slowlane_payload(member, now=now)
        if slowlane is not None:
            entry["slowlane"] = slowlane
        children_status.append(entry)

    shared_status = []
    shared_slowlane = _slowlane_payload("shared", now=now)
    shared_next_wake = _shared_opens_at(now).isoformat()
    for key, dev in _cfg("shared_devices").items():
        mac = dev.get("mac", "").upper()
        s_dev = {
            "key": key,
            "name": dev.get("name", key),
            "mac": mac,
            "online": mac in _host_online_cache,
            "blocked": "shared" in _blocked_shared,
            "next_wake": shared_next_wake,
            **_hold_status_fields(holds_by_target, "shared", _children()),
        }
        if shared_slowlane is not None:
            s_dev["slowlane"] = shared_slowlane
        shared_status.append(s_dev)

    screen_status = []
    for key, screen in _cfg("screens").items():
        s_entry = {
            "key": key,
            "name": screen.get("name", key),
            **_curfew_fields(key, screen, now),
            "blocked": key in _blocked_screens,
            "override_until": _overrides.get(key, "").isoformat() if key in _overrides else None,
            "device_count": len(_screen_enforce_macs(key, screen)),
            **_hold_status_fields(holds_by_target, key, [screen]),
        }
        # v4 mirror registry (same absent-config-off rule as children above).
        mirror = _mirror_payload(screen, key)
        if mirror is not None:
            s_entry["mirror"] = mirror
        # v4 slow lane: only targets with a live throttle carry the key.
        slowlane = _slowlane_payload(key, now=now)
        if slowlane is not None:
            s_entry["slowlane"] = slowlane
        if psn_family.screen_tracks_psn(key, screen):
            s_entry["psn"] = psn_family.cached_status()
        if nintendo_parental.screen_tracks_nintendo(key, screen):
            s_entry["nintendo"] = nintendo_parental.cached_status()
        if xbox_family.screen_tracks_xbox(key, screen):
            s_entry["xbox"] = xbox_family.cached_status()
        screen_status.append(s_entry)

    discovered = [d for d in _discovered_devices.values() if d.get("category") not in ("infrastructure",)]

    return web.json_response({
        "timestamp": now.isoformat(),
        "children": children_status,
        "shared_devices": shared_status,
        "shared_blocked": "shared" in _blocked_shared,
        "shared_override_until": _overrides.get("shared", "").isoformat() if "shared" in _overrides else None,
        "screens": screen_status,
        "recently_discovered": discovered[-10:],
        # Provenance for the deploy writer and sentinel. On
        # this token-gated route, not /screen/liveness: that allowlist is an
        # unauthenticated disclosure boundary and `tree` names a home directory.
        "build": BUILD,
    })


_UNTIL_HHMM = re.compile(r"^(\d{1,2}):(\d{2})$")
_UNTIL_AMPM = re.compile(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)$", re.IGNORECASE)


def _parse_parent_until(raw: str, now: datetime) -> datetime:
    """Clock time a parent means by "until 1am".

    Accepts "01:00", "1:00", "1am", "1:00 am", or "YYYY-MM-DDTHH:MM".
    A clock time that is not still ahead of now is this coming night,
    so 01:00 asked at 21:50 is 01:00 tomorrow, not 01:00 this morning.
    """
    text = (raw or "").strip()
    if not text:
        raise ValueError("until is empty")
    if "T" in text or (len(text) >= 10 and text[4:5] == "-"):
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError("until must be HH:MM, 1am, or YYYY-MM-DDTHH:MM") from exc
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone().replace(tzinfo=None)
        parsed = parsed.replace(second=0, microsecond=0)
        if parsed <= now:
            raise ValueError("until is not in the future")
        return parsed
    ampm = _UNTIL_AMPM.match(text)
    if ampm:
        hour = int(ampm.group(1))
        minute = int(ampm.group(2) or 0)
        if hour < 1 or hour > 12 or minute > 59:
            raise ValueError("until clock time is not valid")
        if ampm.group(3).lower() == "am":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
    else:
        match = _UNTIL_HHMM.match(text)
        if not match:
            raise ValueError("until must be HH:MM, 1am, or YYYY-MM-DDTHH:MM")
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour > 23 or minute > 59:
            raise ValueError("until clock time is not valid")
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def _consoles_in_a_grant(child, keys, now, until, minutes=None):
    """More time for a child: which consoles open too, and how many minutes
    this grant adds to the timers of their makers.

    `minutes` is None when the parent named an end. In a curfew every console
    opens, except one that a parent blocked. Before the curfew the extra time
    begins at the curfew, so a console that is closed now, or closes by its own
    hours before then, stays as it is. A second grant adds only what the first
    one did not give.
    """
    family, screens = _cfg("family"), _cfg("screens")
    # A console with more time than this child got before keeps it: that is a grant of its own.
    longest = max(until, _overrides.get(child, until))
    keys = [key for key in keys if _overrides.get(key, until) <= longest and not _blocked_by_a_parent(key, now)]
    try:
        closed, begins = _hours_close([family[child]], now), now
        if minutes is None and not closed:
            begins = _next_change([family[child]], now, before=until) or now

        def open_until_then(key):
            if begins <= now or _overrides.get(key, now) >= begins:
                return True
            return not (_hours_close([screens[key]], now)
                        or _next_change([screens[key]], now, before=begins))

        if not closed:
            keys = [key for key in keys if key not in _blocked_screens and open_until_then(key)]
        if minutes is None:
            # The console that got the least until now gets all its minutes.
            first = min((max(begins, _overrides.get(key, now)) for key in keys), default=until)
            minutes = max(0, int((until - first).total_seconds() // 60))
    except (TypeError, ValueError, AttributeError) as e:
        log.error(f"more time for {child}: the consoles stay as they are ({e})")
        return [], 0
    return keys, minutes


async def _open_for_more_time(session, target, reason):
    """Open the shared devices or a screen. More time also ends a parent's block and a
    pause. Returns the devices that refused: the flag stays then, and the rounds ask again."""
    macs = _target_hold_macs(target)
    if target not in (_blocked_shared if target == "shared" else _blocked_screens):
        # The wind-down waits until the more time is over.
        return _refused(target, [
            {"mac": mac, "ok": await _reopen_services(session, mac, reason), "error": "unblock_failed"}
            for mac in macs if _has_a_closure(mac)])
    by_services = (_cfg("screens").get(target) or {}).get("mode") == "services"
    outcomes = await _apply_unblock_macs(session, macs, reason, drop_services=by_services)
    await _give_back_service_rules(session, macs)
    refused = _refused(target, outcomes)
    _hold_release(target, "manual")
    _hold_release(target, "pause")
    if not refused:
        _clear_blocked_flag(target)
        # Its row would show the open device as blocked after a restart.
        _hold_release(target, "curfew")
    _log_enforcement(target, "unblock", reason, macs)
    return refused


async def handle_screen_override(request):
    """POST /screen/override — minutes, or until a clock time.

    {"target":"ps5","minutes":30} stays capped at override_max_minutes.
    {"target":"ps5","until":"01:00"} keeps that screen open until 01:00,
    capped at override_until_max_hours (default 10). Pass one, not both.

    A console target, and a child target, also moves that console's own
    one-day timer. The response ``consoles`` list says what moved. A failed
    console grant does not undo the network override. The more time counts at
    once: a device that the firewall did not open yet is in ``failures``, and
    the engine asks for it again in each round.
    """
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)

    target = data.get("target", "")
    until_raw = data.get("until", None)
    has_until = until_raw is not None and str(until_raw).strip() != ""
    if has_until and "minutes" in data:
        return web.json_response(
            {"error": "pass minutes or until, not both"}, status=400)
    now_dt = datetime.now()
    if has_until:
        try:
            override_until = _parse_parent_until(str(until_raw), now_dt)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        notes = _cfg("notifications") or {}
        max_hours = int(notes.get("override_until_max_hours", 10) or 10)
        if override_until > now_dt + timedelta(hours=max_hours):
            return web.json_response(
                {"error": f"until must be within {max_hours} hours"}, status=400)
        minutes = max(1, int((override_until - now_dt).total_seconds() // 60))
    else:
        max_min = _cfg("notifications").get("override_max_minutes", 120)
        # Validate minutes: a non-int crashed the handler (int("abc") → 500) and a
        # negative slipped past the max check into a past-dated override.
        try:
            minutes = int(data.get("minutes", 30))
        except (TypeError, ValueError):
            return web.json_response({"error": "minutes must be an integer"}, status=400)
        if minutes > max_min:
            return web.json_response({"error": f"Max override: {max_min} min"}, status=400)
        if minutes < 1:
            return web.json_response({"error": "minutes must be a positive integer"}, status=400)
        override_until = now_dt + timedelta(minutes=minutes)

    # Validate target
    valid = set()
    for m, i in _cfg("family").items():
        # v4 fix: members configured with the schedule dict have no flat
        # legacy `curfew` key — the v3 check rejected them ("Unknown
        # target"). A member is overridable when it has EITHER format. A child
        # without hours still closes at the default hour, so it counts too.
        if i.get("role") == "child" or i.get("curfew") or i.get("schedule"):
            valid.add(m)
    valid.add("shared")
    for k in _cfg("screens"):
        valid.add(k)
    if target not in valid:
        return web.json_response({"error": f"Unknown target", "valid": sorted(valid)}, status=400)

    kind = "until" if has_until else "minutes"
    # A child's grant is for the consoles too. It is counted from the grants
    # that run now, so before the new one takes their place.
    mirrored = console_grant.extra_network_keys(target, _cfg("screens"), _cfg("family"))
    consoles_of_a_child, console_minutes = bool(mirrored), minutes
    if consoles_of_a_child:
        mirrored, console_minutes = _consoles_in_a_grant(
            target, mirrored, now_dt, override_until, None if has_until else minutes)
    _overrides[target] = override_until
    _persist_override(target, override_until, kind)
    log.info(f"OVERRIDE: {target} +{minutes}min until {override_until.strftime('%H:%M')}")
    for key in mirrored:
        _overrides[key] = override_until
        _persist_override(key, override_until, kind)
        log.info(
            f"OVERRIDE: {key} +{minutes}min until {override_until.strftime('%H:%M')} (console)"
        )

    # Unblock if currently blocked. A child grant also opens that child's consoles.
    # The child's own devices open in the next round.
    failures, reason = [], f"override +{minutes}min"
    async with _shared_session() as session:
        for open_target in [target, *mirrored]:
            if open_target not in _cfg("family"):
                failures += await _open_for_more_time(session, open_target, reason)

        await console_grant.apply_release(
            mirrored if consoles_of_a_child else [target], _cfg("screens"), _cfg("family"),
        )
        consoles = await console_grant.apply(
            target, console_minutes, _cfg("screens"), _cfg("family"), until=override_until,
            keys=mirrored if consoles_of_a_child else None,
        )
        apple_pushes = await _apple_notify_targets(
            [target, *mirrored], "allow",
            expires_at=override_until.isoformat(), reason="override",
        )
        note = console_grant.parent_note(consoles)
        detail = f"Extended {minutes}min until {override_until.strftime('%H:%M')}."
        if note:
            detail = f"{detail} {note}"
        detail += _did_not_obey(failures)
        await _notify_parents(session, f"Override: {_friendly_name(target)}", detail, "info")

    payload = {
        "status": "ok",
        "target": target,
        "override_until": override_until.isoformat(),
        "minutes": minutes,
    }
    if failures:
        payload["failures"] = failures
    if consoles:
        payload["consoles"] = consoles
    if apple_pushes:
        payload["apple_pushes"] = apple_pushes
    return web.json_response(payload)


async def handle_screen_block(request):
    """POST /screen/block — {"target":"jordan"|"shared"|"living_room_tv",
                             "minutes": 45, "reason": "..."}

    v4: every manual block is a HOLD with a MANDATORY expiry — optional
    `minutes` sets an explicit duration; absent, it defaults to the target's
    next wake (nothing indefinite exists in v4). The response carries
    `expires_at`. Returns 200 only when EVERY MAC successfully transitioned —
    the v3 any() partial-success bug is dead: any partial failure → NO hold,
    502 with a `failures` array so the caller (UI, iOS shortcut, parent) sees
    drift instead of a false "blocked". Member targets resolve to the child's
    macpause-opted personal devices (the same set §1c curfews).
    """
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)

    target = data.get("target", "")
    reason = str(data.get("reason") or "").strip() or None
    minutes = data.get("minutes")
    if minutes is not None:
        try:
            minutes = int(minutes)
        except (TypeError, ValueError):
            return web.json_response({"error": "minutes must be an integer"}, status=400)
        if minutes < 1:
            return web.json_response({"error": "minutes must be a positive integer"}, status=400)

    family = _cfg("family")
    if target == "shared":
        macs = [d["mac"].upper() for d in _cfg("shared_devices").values()]
    elif target in _cfg("screens"):
        macs = _screen_enforce_macs(target, _cfg("screens")[target])
    elif target in family and family[target].get("role") == "child":
        macs = _personal_enforce_macs(family[target], member=target)
        if not macs:
            return web.json_response(
                {"error": f"{target} has no enforceable personal devices "
                          f"(opt in with enforce_personal: macpause)"}, status=400)
    else:
        return web.json_response({"error": f"Unknown target: {target}"}, status=400)
    if not macs:
        if (target in _cfg("screens")
                and console_grant.grant_keys(target, _cfg("screens"), _cfg("family"))):
            screen_cfg = _cfg("screens")[target]
            until_dt = (
                datetime.now() + timedelta(minutes=minutes)
                if minutes is not None
                else datetime.fromtimestamp(_next_wake_unix(screen_cfg))
            )
            consoles = await console_grant.apply_stop(
                [target], until_dt, _cfg("screens"), _cfg("family"),
            )
            if any(r.get("status") == "locked" for r in consoles):
                _set_blocked_flag(target)
                expires_at = _hold_set(target, "manual", reason, "parent", minutes=minutes)
                _overrides.pop(target, None)
                _persist_remove_override(target)
                _log_enforcement(target, "block", "manual:console", [])
                return web.json_response({
                    "status": "blocked",
                    "target": target,
                    "macs": [],
                    "verified": True,
                    "expires_at": expires_at,
                    "consoles": consoles,
                })
            return web.json_response(
                {"error": f"No MACs configured for target: {target}", "consoles": consoles},
                status=400,
            )
        return web.json_response(
            {"error": f"No MACs configured for target: {target}"}, status=400)

    # Hub-safety: a manual Block-Now on a services-mode screen must stay
    # DNS-only, exactly like its curfew. A full-MAC block on
    # a screen that is also a HomeKit hub (mode=services) would take the smart
    # home offline until wake. Full pause remains the behavior for
    # pause-mode screens, member targets, and "shared". (The reconciler's
    # deliberate fail-closed escalation after FAIL_CLOSED_GRACE_SECONDS of
    # non-convergence is untouched — that trade-off is policy, not a path bug.)
    screen = _cfg("screens").get(target) if target in _cfg("screens") else None
    services_mode = bool(screen and screen.get("mode") == "services"
                         and screen.get("blocked_services"))
    async with _shared_session() as session:
        if services_mode:
            if minutes is not None:
                rule_expire = time.time() + minutes * 60
            else:
                # Same bound the hold will get: the screen's next wake.
                # A DNS rule without an end would stay on the box.
                rule_expire = _next_wake_unix(screen)
            services = screen.get("blocked_services", [])
            outcomes = []
            for mac in macs:
                landed = _services_landed(await _block_services(
                    session, mac, services, "manual", expire_at=rule_expire))
                outcomes.append({"mac": mac, "ok": landed,
                                 "error": None if landed else "block_failed"})
        else:
            outcomes = await _apply_block_macs(session, macs, "manual")

    if all(o["ok"] for o in outcomes):
        _set_blocked_flag(target)
        expires_at = _hold_set(target, "manual", reason, "parent", minutes=minutes)
        _overrides.pop(target, None)
        _persist_remove_override(target)
        _log_enforcement(target, "block", "manual", [o["mac"] for o in outcomes])
        consoles = await console_grant.apply_stop(
            [target], datetime.fromisoformat(expires_at), _cfg("screens"), _cfg("family"),
        )
        apple_pushes = await _apple_notify_targets(
            [target], "lock", expires_at=expires_at, reason=reason or "manual",
        )
        extra = {"expires_at": expires_at}
        if consoles:
            extra["consoles"] = consoles
        if apple_pushes:
            extra["apple_pushes"] = apple_pushes
        return _enforcement_response("blocked", target, outcomes, extra=extra)
    # Partial failure: a hold may never claim more than the box delivered —
    # no hold, no flags (v3 marked blocked on any() success), honest 502.
    _hold_release(target, "manual")
    return _enforcement_response("blocked", target, outcomes)


# Brief grace so a mid-curfew Unblock is not re-blocked by the next 30s tick.
# MUST stay well under a typical pre-curfew window: a long post-unblock
# override (historically 12h) would skip tonight's curfew.
# Parents who want more time past curfew use POST /screen/override with an
# explicit minute budget (capped by notifications.override_max_minutes).
UNBLOCK_CURFEW_GRACE_MINUTES = 3


def _apply_unblock_override(target):
    """After a successful Unblock, decide whether (and how long) to suppress
    force-flow re-enforcement.

    - Curfew **active**: plant a short anti-flap grace only. More time that runs
      longer than that stays.
    - Curfew **inactive**: plant nothing — the next curfew must still fire.
      (Does not clear a parent-granted override already on the target.)

    Returns the override expiry datetime, or None when none was planted.
    """
    if not _target_curfew_active(target):
        log.info(
            f"UNBLOCK {target}: no re-enforce override "
            f"(curfew inactive — next curfew will fire)")
        return None
    max_min = int(_cfg("notifications", {}).get("override_max_minutes", 120) or 120)
    grace = min(UNBLOCK_CURFEW_GRACE_MINUTES, max_min)
    if grace < 1:
        grace = 1
    override_until = datetime.now() + timedelta(minutes=grace)
    override_until = max(override_until, _overrides.get(target, override_until))
    _overrides[target] = override_until
    _persist_override(target, override_until)
    log.info(
        f"UNBLOCK grace: {target} +{grace}min (curfew active) "
        f"until {override_until.strftime('%H:%M')}")
    return override_until


async def handle_screen_unblock(request):
    """POST /screen/unblock — {"target":"jordan"|"shared"|"living_room_tv"}

    Honest contract: returns 200 only when every MAC's ACL flipped to allow
    AND its DNS service rules were cleared. Any drift → 502 with details.
    v4: on full success every hold on the target is released (manual AND
    curfew) — the holds table never claims a block the box no longer has.
    Outside a curfew also when a device is late: the rounds ask it until it
    opens, and it does not hold back the others. In a curfew an unblock opens
    for some minutes only, so with a late device everything stays as it was.
    Member targets resolve to the child's macpause-opted personal devices.

    Re-enforcement suppress: only a short grace while curfew is already
    active (see `_apply_unblock_override`). Unblock never plants a multi-hour
    override that can skip a later curfew — use /screen/override for that.
    """
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)

    target = data.get("target", "")
    family = _cfg("family")

    async with _shared_session() as session:
        services_only = set()
        if target == "shared":
            macs = [d["mac"].upper() for d in _cfg("shared_devices").values()]
            _a_parent_opens(macs)
        elif target in _cfg("screens"):
            macs = _screen_enforce_macs(target, _cfg("screens")[target])
            _a_parent_opens(macs)
        elif target in family and family[target].get("role") == "child":
            macs = _personal_enforce_macs(family[target], member=target)
            # A spent limit closes services on all of the child's devices. More does not open
            # on a TV of this list, or on a phone without a curfew: a parent can have closed
            # the TV itself. The ones that refused the last time are asked again.
            services_only = _a_parent_opens(macs, child=target)
            services_only |= {mac for mac in _activity_member_macs(target)
                              if _service_rules_due.get(mac, {}).get("clear")}
            services_only -= set(macs)
            if not macs and not services_only:
                return web.json_response(
                    {"error": f"{target} has no enforceable personal devices "
                              f"(opt in with enforce_personal: macpause)"}, status=400)
        else:
            return web.json_response({"error": f"Unknown target: {target}"}, status=400)

        outcomes = await _apply_unblock_macs(session, macs, "manual")
        opened = [o["ok"] for o in outcomes]
        await _give_back_service_rules(session, macs)
        for mac in sorted(services_only):
            # A late one does not hold back the devices that the block was on: it is in the
            # reply, and the rounds ask it again.
            ok = await _reopen_services(session, mac, "manual")
            outcomes.append({"mac": mac, "ok": ok, "error": None if ok else "unblock_failed"})

        # Override only blocks force-flow's own re-enforcement; it can't unstick
        # Firewalla drift. Set it only on full success so the next reconciler
        # tick keeps trying when bridge is sick. Duration is intentionally
        # short / conditional: see _apply_unblock_override.
        extra = None
        if all(opened) or not _target_curfew_active(target):
            _apply_unblock_override(target)
            _hold_release(target, "manual")  # explicit unblock cancels a manual hold
            _hold_release(target, "pause")   # ...and a group pause
            _hold_release(target, "curfew")  # box is open — no hold may remain
            if all(opened):
                _clear_blocked_flag(target)  # else the next rounds open the late one
            consoles = await _release_console_locks([target])
            apple_pushes = await _apple_notify_targets(
                [target], "allow", expires_at=None, reason="unblock",
            )
            if consoles or apple_pushes:
                extra = {}
                if consoles:
                    extra["consoles"] = consoles
                if apple_pushes:
                    extra["apple_pushes"] = apple_pushes
        return _enforcement_response("unblocked", target, outcomes, extra=extra)


# ── v4 Group actions: the Pause Button ────────────────────────


def _resolve_group_members(who):
    """Resolve a group-action `who` selector to child member names.

    Returns (members, error): 'kids' selects every role:'child' member; a
    non-empty list must name ONLY children — a parent or unknown name is a
    400, never silently skipped, so parents stay structurally unreachable.
    """
    family = _cfg("family") or {}
    children = [m for m, i in family.items() if (i or {}).get("role") == "child"]
    if who == "kids":
        return children, None
    if isinstance(who, list) and who and all(isinstance(w, str) for w in who):
        bad = sorted({w for w in who if w not in children})
        if bad:
            return None, (f"not child members: {', '.join(bad)} "
                          f"(only role: child members can be paused)")
        return list(dict.fromkeys(who)), None
    return None, "who must be \"kids\" or a non-empty list of child member names"


def _group_action_targets(members):
    """[(target, macs)] a group pause/resume touches — config-enumerated kid
    surfaces ONLY: every screen of the home, 'shared', and each selected child's
    enforce-MACs. Parents are structurally unreachable here: members are
    validated role=='child' upstream and a parent's personal devices are
    never screens or shared_devices. Targets with no MACs are skipped."""
    out = []
    for screen_key, screen_cfg in (_cfg("screens") or {}).items():
        if (screen_cfg or {}).get("exclude_from_pause"):
            continue
        macs = _target_hold_macs(screen_key)
        if macs:
            out.append((screen_key, macs))
    shared_macs = _target_hold_macs("shared")
    if shared_macs:
        out.append(("shared", shared_macs))
    for member in members:
        macs = _target_hold_macs(member)
        if macs:
            out.append((member, macs))
    return out


async def handle_screen_pause(request):
    """POST /screen/pause — {"who": "kids"|[names],
                             "duration_minutes": 1-1440 | "until": "wake",
                             "reason": "..."}

    The Pause Button (v4 group action): fans out over every screen of the home +
    'shared' + each selected child's enforce-MACs, blocking through the
    existing paths and recording a kind='pause' hold per target. Exactly ONE
    of duration_minutes / until:'wake' is REQUIRED — nothing indefinite
    exists in v4. Per-target honesty: a hold is recorded ONLY for targets
    whose every MAC confirmed, so a partial bridge failure returns 207 with
    `failures[]` and holds exist only for the succeeded targets (all-fail →
    502). Response `expires_at` is the LAST expiry across paused targets.
    """
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)

    members, err = _resolve_group_members(data.get("who"))
    if err:
        return web.json_response({"error": err}, status=400)

    duration = data.get("duration_minutes")
    until = data.get("until")
    if (duration is None) == (until is None):
        return web.json_response(
            {"error": "exactly one of duration_minutes or until:\"wake\" is required"},
            status=400)
    if until is not None and until != "wake":
        return web.json_response({"error": "until must be \"wake\""}, status=400)
    if duration is not None:
        try:
            duration = int(duration)
        except (TypeError, ValueError):
            return web.json_response(
                {"error": "duration_minutes must be an integer"}, status=400)
        if not 1 <= duration <= 1440:
            return web.json_response(
                {"error": "duration_minutes must be 1-1440"}, status=400)
    reason = str(data.get("reason") or "").strip() or None

    targets = _group_action_targets(members)
    if not targets:
        return web.json_response(
            {"error": "nothing to pause (no screens, shared devices, or "
                      "enforceable member devices configured)"}, status=400)

    paused, failures, expiries = [], [], []
    screens_cfg = _cfg("screens") or {}
    async with _shared_session() as session:
        for target, macs in targets:
            screen = screens_cfg.get(target)
            services_mode = bool(screen and screen.get("mode") == "services"
                                 and screen.get("blocked_services"))
            if services_mode:
                rule_expire = (
                    time.time() + duration * 60
                    if duration is not None
                    else _next_wake_unix(screen)
                )
                services = screen.get("blocked_services", [])
                outcomes = []
                for mac in macs:
                    landed = _services_landed(await _block_services(
                        session, mac, services, "pause", expire_at=rule_expire))
                    outcomes.append({"mac": mac, "ok": landed,
                                     "error": None if landed else "block_failed"})
            else:
                outcomes = await _apply_block_macs(session, macs, "pause")
            bad = [o for o in outcomes if not o["ok"]]
            if bad:
                # A hold may never claim more than the box delivered — no
                # hold, no flags for this target; the caller sees the drift.
                failures.extend(_refused(target, bad))
                log.warning(f"PAUSE {target}: {len(bad)}/{len(macs)} MAC(s) "
                            f"failed — no hold recorded")
                continue
            _set_blocked_flag(target)
            expires_at = _hold_set(target, "pause", reason, "parent",
                                   minutes=duration)
            _overrides.pop(target, None)
            _persist_remove_override(target)
            expiries.append(expires_at)
            paused.append(target)
            _log_enforcement(target, "block", "pause", macs)
    expires_at = max(expiries, key=datetime.fromisoformat) if expiries else None
    consoles = []
    apple_pushes = []
    if paused and expires_at:
        consoles = await console_grant.apply_stop(
            paused, datetime.fromisoformat(expires_at), _cfg("screens"), _cfg("family"),
        )
        apple_pushes = await _apple_notify_targets(
            paused, "lock", expires_at=expires_at, reason=reason or "pause",
        )
        log.info(f"PAUSE: {', '.join(paused)} until {expires_at} "
                 f"(who={data.get('who')!r})")
    status = 200 if not failures else (207 if paused else 502)
    resp_body = {
        "status": ("paused" if not failures
                   else ("paused_partial" if paused else "pause_failed")),
        "paused": paused,
        "failures": failures,
        "expires_at": expires_at,
    }
    if consoles:
        resp_body["consoles"] = consoles
    if apple_pushes:
        resp_body["apple_pushes"] = apple_pushes
    return web.json_response(resp_body, status=status)


async def handle_screen_resume(request):
    """POST /screen/resume — {"who": "kids"|[names]}

    Releases the kind='pause' holds the Pause Button created and unblocks
    each target UNLESS something else honestly holds it: an active curfew
    converts the block to a schedule-owned curfew hold (status keeps telling
    the truth — same conversion the per-tick reaper does at expiry), and a
    manual Block Now keeps pinning. Targets that were never paused are
    untouched. Unblock failures keep the blocked flag so the wake path
    retries next tick.
    """
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)

    members, err = _resolve_group_members(data.get("who"))
    if err:
        return web.json_response({"error": err}, status=400)

    resumed, still_blocked, failures = [], [], []
    async with _shared_session() as session:
        for target, macs in _group_action_targets(members):
            if not _hold_release(target, "pause"):
                continue  # was not paused — never touch other holds' targets
            if _target_curfew_active(target):
                has_curfew_hold = False
                try:
                    db = sqlite3.connect(str(DB_PATH))
                    has_curfew_hold = holds.has_active_hold(
                        db, datetime.now(), target, kinds=("curfew",))
                    db.close()
                except Exception as e:
                    log.error(f"resume curfew-hold check ({target}): {e}")
                if not has_curfew_hold:
                    _hold_set(target, "curfew", "curfew active at resume",
                              "system")
                still_blocked.append({"target": target, "reason": "curfew"})
                log.info(f"RESUME {target}: pause released; curfew keeps blocked")
                continue
            if target in _manual_blocks:
                still_blocked.append({"target": target, "reason": "manual hold"})
                log.info(f"RESUME {target}: pause released; manual hold keeps blocked")
                continue
            outcomes = await _apply_unblock_macs(session, macs, "resume")
            await _give_back_service_rules(session, macs)
            if all(o["ok"] for o in outcomes):
                _clear_blocked_flag(target)
                resumed.append(target)
                _log_enforcement(target, "unblock", "resume", macs)
                log.info(f"RESUME: {target} — {len(macs)} MAC(s) released")
            else:
                stuck = [o["mac"] for o in outcomes if not o["ok"]]
                failures.extend(_refused(target, outcomes))
                log.warning(f"RESUME {target}: {len(stuck)}/{len(macs)} MAC(s) "
                            f"still paused {stuck} — flag kept; the wake path "
                            f"retries next tick")
    consoles = []
    apple_pushes = []
    if resumed:
        consoles = await _release_console_locks(resumed)
        apple_pushes = await _apple_notify_targets(
            resumed, "allow", expires_at=None, reason="resume",
        )
    status = 200 if not failures else (207 if resumed else 502)
    resp_body = {
        "status": ("resumed" if not failures
                   else ("resumed_partial" if resumed else "resume_failed")),
        "resumed": resumed,
        "still_blocked": still_blocked,
        "failures": failures,
    }
    if consoles:
        resp_body["consoles"] = consoles
    if apple_pushes:
        resp_body["apple_pushes"] = apple_pushes
    return web.json_response(resp_body, status=status)


async def handle_screen_report(request):
    """GET /screen/report?days=7"""
    days = int(request.query.get("days", "7"))
    since = (datetime.now() - timedelta(days=days)).isoformat()
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.row_factory = sqlite3.Row
        enforcements = [dict(r) for r in db.execute(
            "SELECT * FROM enforcement_log WHERE timestamp > ? ORDER BY timestamp DESC LIMIT 200", (since,)).fetchall()]
        discoveries = [dict(r) for r in db.execute(
            "SELECT * FROM discovery_log WHERE timestamp > ? ORDER BY timestamp DESC LIMIT 50", (since,)).fetchall()]
        presence = {}
        for member in [m for m, i in _cfg("family").items() if i.get("role") == "child"]:
            row = db.execute(
                "SELECT COUNT(*) as changes FROM presence_log WHERE member=? AND timestamp>?",
                (member, since)).fetchone()
            presence[member] = {"state_changes": row["changes"], "currently_awake": _phone_presence.get(member, False)}
        db.close()
        return web.json_response({
            "period_days": days, "since": since, "presence": presence,
            "enforcements": enforcements, "discoveries": discoveries,
            "current_blocks": {
                "personal": dict(_blocked_personal),
                "shared": dict(_blocked_shared),
                "screens": dict(_blocked_screens),
            },
        })
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)


async def handle_screen_devices(request):
    """GET /screen/devices — full device inventory with classification."""
    devices = []
    for h in _all_hosts_cache:
        mac = h.get("mac", "").upper()
        name = h.get("name", "")
        # Prefer enrolled screen display name (Quest private MAC often has
        # stale/empty DHCP name until Columbo override lands on the box).
        screen_name = None
        screen_key = None
        for sk, s in (_cfg("screens") or {}).items():
            if mac in _screen_enforce_macs(sk, s):
                screen_name = s.get("name") or sk
                screen_key = sk
                break
        if screen_name:
            name = screen_name
        category, manufacturer = _classify_mac(
            mac, name, h.get("macVendor") or h.get("vendor") or "")
        # Determine owner
        owner = None
        for member, info in _cfg("family").items():
            for d in info.get("personal_devices", []):
                if d["mac"].upper() == mac:
                    owner = member
                    break
        is_shared = any(
            (d.get("mac") or "").upper() == mac
            for d in (_cfg("shared_devices") or {}).values()
        )
        is_screen = screen_name is not None

        devices.append({
            "mac": mac, "name": name, "ip": h.get("ip", ""),
            "online": h.get("online", False),
            "category": category, "manufacturer": manufacturer,
            "owner": owner, "is_shared": is_shared, "is_screen": is_screen,
            "screen_key": screen_key,
        })
    devices.sort(key=lambda d: (not d["online"], d["name"]))
    return web.json_response({"devices": devices, "count": len(devices)})


async def handle_screen_assign(request):
    """POST /screen/assign — {"mac":"XX:...", "category":"shared"|"personal", "owner":"jordan", "name":"PS5"}"""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"error": "body must be a JSON object"}, status=400)

    raw_mac = data.get("mac", "")
    if not raw_mac:
        return web.json_response({"error": "mac required"}, status=400)
    mac = _normalize_mac(raw_mac)
    if not mac:
        return web.json_response({"error": "invalid MAC address"}, status=400)

    category = data.get("category", "")
    owner = data.get("owner", "")
    raw_name = data.get("name", "")
    if raw_name is not None and not isinstance(raw_name, str):
        return web.json_response({"error": "name must be a string"}, status=400)
    name = re.sub(r"[\x00-\x1f\x7f]", "", (raw_name or "")).strip()[:64]

    async def _release_assigned_guest(should_unblock):
        _discovered_devices.pop(mac, None)
        g = _guest_devices.pop(mac, None)
        if g:
            _persist_remove_guest(mac)
            if should_unblock and g.get("auto_paused_curfew"):
                try:
                    async with _shared_session() as sess:
                        await _unblock_mac(sess, mac, f"assigned via /screen/assign ({category})")
                except Exception as e:
                    log.warning(f"assign unblock {mac}: {e}")

    if category == "shared":
        slug = _slugify(name or "device", mac)
        _config.setdefault("shared_devices", {})[slug] = {"name": name or f"Device {mac[-8:]}", "mac": mac}
        _save_config()
        _known_macs.add(mac)
        await _release_assigned_guest(should_unblock=not _blocked_shared)
        return web.json_response({"status": "assigned", "category": "shared", "key": slug, "mac": mac})

    elif category == "personal" and owner:
        if not isinstance(owner, str) or owner not in _cfg("family"):
            return web.json_response({"error": f"Unknown family member: {owner}"}, status=400)
        _cfg("family")[owner].setdefault("personal_devices", []).append({"name": name or f"Device {mac[-8:]}", "mac": mac})
        _save_config()
        _known_macs.add(mac)
        role = str(_cfg("family")[owner].get("role", "")).lower()
        await _release_assigned_guest(should_unblock=(role != "child" or not _target_curfew_active(owner)))
        return web.json_response({"status": "assigned", "category": "personal", "owner": owner, "mac": mac})

    elif category == "infrastructure":
        # Add prefix to infra list (deduped)
        prefix = mac[:8]
        infra = _config.setdefault("infrastructure_prefixes", [])
        if prefix not in infra:
            infra.append(prefix)
        _save_config()
        _known_macs.add(mac)
        await _release_assigned_guest(should_unblock=True)
        return web.json_response({"status": "assigned", "category": "infrastructure", "mac": mac})

    return web.json_response({"error": "category must be shared, personal, or infrastructure"}, status=400)


async def handle_screen_reload(request):
    """POST /screen/reload — reload config from disk."""
    _load_config()
    _load_holidays()
    return web.json_response({"status": "reloaded", "family": len(_cfg("family")),
                              "shared": len(_cfg("shared_devices")),
                              "screens": len(_cfg("screens"))})


# Parent-screen order. Named days sit between the school week and the
# weekend fallback, matching house_schedule: friday/saturday/sunday beat
# weekend, and weekend applies only when that named day is absent.
_PUBLIC_SCHEDULE_LAYERS = (
    "weekday",
    "friday",
    "saturday",
    "sunday",
    "weekend",
    "holiday",
    "study_mode",
)


def _public_clock(value):
    """HH:MM for the parent screen.

    devices.yaml may store a quoted clock, a datetime.time, or YAML 1.1's
    unquoted minutes-from-midnight. Empty stays empty. A value this cannot
    read is returned as text so the screen does not pretend it was never set.
    """
    if value is None or value == "":
        return None
    try:
        hour, minute = house_schedule.parse_clock(value)
    except (TypeError, ValueError):
        return value if isinstance(value, str) else None
    if hour > 23 or minute > 59:
        return None
    return f"{hour:02d}:{minute:02d}"


def _public_until(until):
    """study_mode.until as YYYY-MM-DD. Dates from YAML are not JSON-safe."""
    if until is None or until == "":
        return None
    text = until.isoformat() if hasattr(until, "isoformat") else str(until)
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text


def _public_schedule_layer(raw, *, study=False):
    """One layer as the parent screen edits it: curfew, wake, and study flags."""
    if not isinstance(raw, dict):
        raw = {}
    out = {}
    for key in ("curfew", "wake"):
        shown = _public_clock(raw.get(key))
        if shown:
            out[key] = shown
    if study:
        if "enabled" in raw:
            out["enabled"] = bool(raw.get("enabled"))
        until = _public_until(raw.get("until"))
        if until:
            out["until"] = until
    return out


async def handle_screen_schedule(request):
    """GET /screen/schedule?child=jordan — the standing week for a child.

    Every layer the write API accepts is present, including an empty one.
    The screen marks schedule_type; it does not guess which row is tonight.
    """
    child = request.query.get("child", "")
    now = datetime.now()
    is_hol, hol_name = _is_holiday()
    is_wknd = _is_weekend_night()

    result = {
        "today": now.strftime("%A"),
        "date": now.strftime("%Y-%m-%d"),
        "is_weekend_night": is_wknd,
        "is_holiday": is_hol,
        "holiday_name": hol_name,
        "schedules": {},
    }

    for member, info in _cfg("family").items():
        if child and member != child:
            continue
        if not isinstance(info, dict) or info.get("role") != "child":
            continue
        try:
            curfew, wake, stype = _get_effective_schedule(info)
        except (TypeError, ValueError, AttributeError) as e:
            log.error(f"hours of {member}: {e}")  # the other children still have theirs
            curfew = wake = stype = None
        schedule = info.get("schedule")
        if not isinstance(schedule, dict):
            schedule = {}
        weekday_raw = schedule.get("weekday")
        if not isinstance(weekday_raw, dict):
            # The entry's own hours count only while it has no layer at all.
            flat = schedule or info
            weekday_raw = {"curfew": flat.get("curfew", ""), "wake": flat.get("wake", "")}
        layers = {}
        for key in _PUBLIC_SCHEDULE_LAYERS:
            raw = weekday_raw if key == "weekday" else schedule.get(key, {})
            layers[key] = _public_schedule_layer(raw, study=(key == "study_mode"))
        result["schedules"][member] = {
            "effective_curfew": _public_clock(curfew),
            "effective_wake": _public_clock(wake),
            "schedule_type": stype,
            **layers,
        }

    return web.json_response(result)


# ── Feature 4: Homework Mode ─────────────────────────────────

async def _end_homework_time(session):
    """End the homework time that is over. The time of another child goes on."""
    for member, hw in list(_homework_mode.items()):
        if datetime.now() < hw["until"] or _homework_mode.get(member) is not hw:
            continue
        del _homework_mode[member]  # first: nothing may put its rules back
        for mac in hw["macs"]:
            await _reopen_services(session, mac, f"homework expired: {member}")
        _log_enforcement(member, "homework_stop", "homework timer expired", [])
        await _sonos_warning(session, f"Mode devoirs terminé pour {member.capitalize()}.")
        log.info(f"HOMEWORK EXPIRED: {member}")


async def handle_homework(request):
    """POST /screen/homework — {"target":"jordan","action":"start"|"stop","minutes":120}

    It counts at once: a device that did not obey yet is in `failures`, and the engine
    asks it again."""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)

    target = data.get("target", "")
    action = data.get("action", "start")
    # Validate minutes: a non-int crashed the handler (int("abc") → 500) and a
    # negative/zero value would set a homework window ending at-or-before now,
    # silently no-op'ing the block while reporting "started". Mirror the
    # handle_credit_redeem hardening: reject malformed input with a clean 400.
    # Input-validation only — no enforcement-behaviour change.
    try:
        minutes = int(data.get("minutes", 120))
    except (TypeError, ValueError):
        return web.json_response({"error": "minutes must be an integer"}, status=400)
    if minutes < 1:
        return web.json_response({"error": "minutes must be a positive integer"}, status=400)

    if target not in _cfg("family"):
        return web.json_response({"error": f"Unknown family member: {target}"}, status=400)

    categories_cfg = _cfg("service_categories")
    hw_cfg = _cfg("homework_mode") if _cfg("homework_mode") else {}
    blocked_cats = hw_cfg.get("blocked_categories", ["gaming", "social", "streaming"])

    # Resolve services to block
    services = []
    for cat in blocked_cats:
        services.extend(categories_cfg.get(cat, []))

    # The shared devices, and every screen that a pause closes completely.
    owner = {d["mac"].upper(): "shared" for d in _cfg("shared_devices").values()}
    for sk, sv in _cfg("screens").items():
        if sv.get("mode") != "services":
            for mac in _screen_enforce_macs(sk, sv):
                owner.setdefault(mac, sk)
    target_macs = list(owner)

    def reply(status, outcomes, **more):
        body = {"status": status, "target": target, **more}
        refused = [row for o in outcomes for row in _refused(owner.get(o["mac"], o["mac"]), [o])]
        if refused:
            body["failures"] = refused
        return web.json_response(body)

    async with _shared_session() as session:
        if action == "start":
            now = datetime.now()
            until = now + timedelta(minutes=minutes)
            # The rules end on the firewall with the child's next wake, also when the engine stops.
            hw = _homework_mode[target] = {
                "until": until, "services": services, "macs": target_macs,
                "expire_at": max(until.timestamp(), _next_wake_unix(_cfg("family")[target], dt=now))}
            outcomes = [{"mac": mac, "error": "block_failed", "ok": await _put_service_rules(
                session, mac, f"homework mode: {target}", only=services)} for mac in target_macs]
            _log_enforcement(target, "homework_start", f"blocked {','.join(blocked_cats)} for {minutes}min", target_macs)
            if _homework_mode.get(target) is hw:  # else a parent ended it meanwhile
                late = _did_not_obey([o for o in outcomes if not o["ok"]])
                await _sonos_warning(session, f"Mode devoirs activé pour {target.capitalize()}."
                                     f"{'' if late else ' Jeux et réseaux sociaux bloqués.'}")
                await _notify_parents(session, f"Homework mode: {target.capitalize()}",
                                      f"Gaming/social blocked for {minutes} min.{late}", "info")

            return reply("started", outcomes, until=until.isoformat(), blocked_categories=blocked_cats)

        elif action == "stop":
            hw = _homework_mode.pop(target, None)
            outcomes = [{"mac": mac, "error": "unblock_failed", "ok": await _reopen_services(
                session, mac, f"homework done: {target}")} for mac in (hw["macs"] if hw else [])]
            _log_enforcement(target, "homework_stop", "homework mode ended", target_macs)
            await _sonos_warning(session, f"Mode devoirs terminé pour {target.capitalize()}.")

            return reply("stopped", outcomes)

    return web.json_response({"error": "action must be start or stop"}, status=400)


async def handle_homework_status(request):
    """GET /screen/homework/status"""
    result = {}
    for member, hw in _homework_mode.items():
        until = hw.get("until", datetime.now())
        result[member] = {
            "active": datetime.now() < until,
            "until": until.isoformat(),
            "remaining_minutes": max(0, round((until - datetime.now()).total_seconds() / 60)),
        }
    return web.json_response(result)


# ── Feature 5: Earned Screen Time Credits ─────────────────────

async def handle_credit_grant(request):
    """POST /screen/credit — {"target":"jordan","reason":"Chores","minutes":15,"granted_by":"morgan"}"""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)

    target = data.get("target", "")
    reason = data.get("reason", "")
    # Validate minutes: a non-int crashed the handler (int("abc") → 500) before
    # the `minutes <= 0` guard below could run. Mirror handle_credit_redeem:
    # reject malformed input with a clean 400 instead of an unhandled 500.
    try:
        minutes = int(data.get("minutes", 0))
    except (TypeError, ValueError):
        return web.json_response({"error": "minutes must be an integer"}, status=400)
    granted_by = data.get("granted_by", "parent")

    if target not in _cfg("family"):
        return web.json_response({"error": f"Unknown member: {target}"}, status=400)
    if minutes <= 0:
        return web.json_response({"error": "minutes must be positive"}, status=400)

    # Check daily cap
    credits_cfg = _cfg("credits") if _cfg("credits") else {}
    max_daily = credits_cfg.get("max_daily_minutes", 90)
    today_str = datetime.now().strftime("%Y-%m-%d")

    try:
        db = sqlite3.connect(str(DB_PATH))
        row = db.execute(
            "SELECT COALESCE(SUM(minutes), 0) FROM credits WHERE member=? AND timestamp LIKE ?",
            (target, f"{today_str}%"),
        ).fetchone()
        earned_today = row[0] if row else 0
        if earned_today + minutes > max_daily:
            db.close()
            return web.json_response({"error": f"Daily cap: {max_daily} min. Already earned {earned_today} today."}, status=400)

        db.execute(
            "INSERT INTO credits (timestamp, member, reason, minutes, granted_by) VALUES (?,?,?,?,?)",
            (datetime.now().isoformat(), target, reason, minutes, granted_by),
        )
        db.commit()

        # Update balance cache
        bal = db.execute(
            "SELECT COALESCE(SUM(minutes), 0) FROM credits WHERE member=? AND redeemed=0",
            (target,),
        ).fetchone()
        _credit_balances[target] = bal[0] if bal else 0
        db.close()
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

    async with _shared_session() as session:
        await _sonos_warning(session, f"Bravo {target.capitalize()}! {minutes} minutes de crédit gagné pour {reason}.")
        await _notify_parents(session, f"Credit: {target.capitalize()}", f"+{minutes} min for {reason} (by {granted_by}). Balance: {_credit_balances.get(target, 0)} min.", "info")

    return web.json_response({"status": "granted", "target": target, "minutes": minutes, "reason": reason, "balance": _credit_balances.get(target, 0)})


async def handle_credit_list(request):
    """GET /screen/credits?target=jordan"""
    target = request.query.get("target", "")
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.row_factory = sqlite3.Row
        if target:
            rows = db.execute("SELECT * FROM credits WHERE member=? ORDER BY id DESC LIMIT 50", (target,)).fetchall()
            bal_row = db.execute("SELECT COALESCE(SUM(minutes), 0) FROM credits WHERE member=? AND redeemed=0", (target,)).fetchone()
        else:
            rows = db.execute("SELECT * FROM credits ORDER BY id DESC LIMIT 50").fetchall()
            bal_row = None
        db.close()
        return web.json_response({
            "credits": [dict(r) for r in rows],
            "balance": bal_row[0] if bal_row else None,
        })
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)


async def handle_credit_redeem(request):
    """POST /screen/credit/redeem — {"target":"jordan","minutes":30}"""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)

    target = data.get("target", "")
    # Validate minutes: a non-int crashed (500), and a NEGATIVE value passed the
    # `minutes > balance` check (−30 > balance is False) to redeem time with no
    # credit AND flip the override/unblock — a zero-cost bypass.
    try:
        minutes = int(data.get("minutes", 30))
    except (TypeError, ValueError):
        return web.json_response({"error": "minutes must be an integer"}, status=400)
    if minutes < 1:
        return web.json_response({"error": "minutes must be a positive integer"}, status=400)
    if minutes > 5256000:
        return web.json_response({"error": "minutes value is too large"}, status=400)

    requested_group = str(data.get("category") or data.get("group") or "").strip()
    known_groups = sorted(set(_ACTIVITY_CATEGORY_GROUPS.values()))
    if requested_group and requested_group not in known_groups:
        return web.json_response({"error": f"Unknown category: {requested_group}", "valid": known_groups}, status=400)

    balance = _credit_balances.get(target, 0)
    if minutes > balance:
        return web.json_response({"error": f"Insufficient credits: {balance} available, {minutes} requested"}, status=400)

    # What is left now. Read before the debit: when this fails, it costs no credits.
    now, info = datetime.now(), _cfg("family").get(target) or {}
    today_key, day_end = now.strftime("%Y-%m-%d"), _budget_day_end(now)
    left = _limits_left(target, info, today_key)
    budget = _member_budget_payload(target, info, now) or {}
    budget_left = budget["daily_minutes"] - budget["used_minutes"] if budget else None

    # Debit credits (mark oldest unredeemed as redeemed)
    try:
        db = sqlite3.connect(str(DB_PATH))
        remaining = minutes
        rows = db.execute(
            "SELECT id, minutes, timestamp, granted_by FROM credits WHERE member=? AND redeemed=0 ORDER BY id ASC",
            (target,),
        ).fetchall()
        for row_id, row_min, earned_at, granted_by in rows:
            if remaining <= 0:
                break
            if row_min > remaining:
                # Partial redemption: split the row. What is left was earned at the
                # same moment, so it does not count as earned today.
                db.execute(
                    "UPDATE credits SET minutes=?, redeemed=1, redeemed_at=? WHERE id=?",
                    (remaining, datetime.now().isoformat(), row_id)
                )
                db.execute(
                    "INSERT INTO credits (timestamp, member, reason, minutes, granted_by, redeemed) "
                    "VALUES (?, ?, ?, ?, ?, 0)",
                    (earned_at, target, f"Leftover from ID {row_id}", row_min - remaining, granted_by)
                )
                remaining = 0
            else:
                db.execute("UPDATE credits SET redeemed=1, redeemed_at=? WHERE id=?",
                           (datetime.now().isoformat(), row_id))
                remaining -= row_min
        db.commit()
        bal = db.execute("SELECT COALESCE(SUM(minutes), 0) FROM credits WHERE member=? AND redeemed=0", (target,)).fetchone()
        _credit_balances[target] = bal[0] if bal else 0
        db.close()
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

    # Apply override (same as existing override mechanism). More time that runs goes on.
    override_until = max(now, _overrides.get("shared", now)) + timedelta(minutes=minutes)
    _overrides["shared"] = override_until
    _persist_override("shared", override_until, "until")  # a restart must not cut it to 2 hours
    _log_enforcement(target, "credit_redeem", f"redeemed {minutes}min credits", [])

    # Lift any content-aware activity hard-stop for this member. The shared
    # override above only reopens the SHARED-device curfew — it does NOT touch
    # the per-MAC category block that _activity_on_hard_stop placed on the kid's
    # PERSONAL devices when they hit a content cap, so before this earn->redeem
    # unblocked nothing on the phone/iPad. For each group we BOTH (a) extend the cap
    # (per-day bonus) AND (b) unblock the kid's personal MACs for the group's services.
    #
    # Which groups: the ones whose limit or budget is spent, and the ones that got a credit
    # earlier today. With `category` it is only that one.
    pot, bonus_today = budgets.BUDGET_GROUPS, _activity_bonus_minutes.setdefault(today_key, {})
    bonus_budget = _budget_bonus_minutes.setdefault(day_end, {})
    groups = {requested_group} if requested_group else {
        *(g for g, minutes_left in left.items() if minutes_left <= 0),
        *(g for member, g in bonus_today if member == target),
        *(pot if budget_left is not None and (budget_left <= 0 or target in bonus_budget) else ())}

    # Each one gets the minutes on top of what the child had left, from now on. The limit and
    # the budget must both have room for that, so neither ends the credit earlier. The budget
    # is 1 pot, so all of its groups open, and it grows by the whole credit: what was left for
    # the other groups, or came from another credit, stays there. All of it changes before the
    # first await: a round that is closing something right now sees it at its next step.
    macs, more_budget = set(), 0
    for group in sorted(groups):
        of_limit, of_budget = left.get(group), budget_left if group in pot else None
        rooms = [room for room in (of_limit, of_budget) if room is not None]
        if not rooms:
            continue
        room = max(0, min(rooms)) + minutes
        if of_budget is not None:
            more_budget = minutes + max(0, -of_budget)
        if of_limit is not None and room > of_limit:
            bonus_today[(target, group)] = bonus_today.get((target, group), 0) + room - of_limit
            macs |= _end_closures("day", target, group)
    if more_budget:
        bonus_budget[target] = bonus_budget.get(target, 0) + more_budget
        macs |= _end_closures("budget", target)
    log.info("CREDIT REDEEM: %s +%dmin for %s, budget +%dmin, opens %s",
             target, minutes, sorted(groups), more_budget, sorted(macs))

    async with _shared_session() as session:
        reason = f"credit redeem +{minutes}min"
        failures = await _open_for_more_time(session, "shared", reason)
        macs -= {row["mac"] for row in failures}  # named already, and the rounds ask them again
        failures += _refused(target, [
            {"mac": mac, "ok": await _reopen_services(session, mac, reason), "error": "unblock_failed"}
            for mac in sorted(macs)])
        late = _did_not_obey(failures)

        await _sonos_warning(session, f"{target.capitalize()} utilise {minutes} minutes de crédit."
                             f"{'' if late else ' Appareils débloqués.'}")
        await _notify_parents(session, f"Credit redeemed: {target.capitalize()}",
                              f"{minutes} min redeemed. Override until {override_until.strftime('%H:%M')}. Balance: {_credit_balances.get(target, 0)} min.{late}", "info")

    payload = {"status": "redeemed", "target": target, "minutes": minutes, "override_until": override_until.isoformat(), "balance": _credit_balances.get(target, 0)}
    if failures:
        payload["failures"] = failures
    return web.json_response(payload)


# ── Feature 3: Weekly Digest ─────────────────────────────────

def _fmt_mins(mins):
    """252 -> '4h12'; 25 -> '25 min' (FR digest style)."""
    h, m = divmod(int(mins), 60)
    return f"{h}h{m:02d}" if h else f"{m} min"


async def _app_usage_data(session, begin_ts, end_ts):
    """Per-child app minutes via the bridge's /host/:mac/app-usage
    (box-native AppTimeUsage), aggregated across each child's personal
    devices, sorted desc. {member: [{app, category, totalMins}]}; empty
    members omitted. Degrades to {} on any gap."""
    out = {}
    for member, info in (_cfg("family") or {}).items():
        if not isinstance(info, dict) or info.get("role") != "child":
            continue
        totals = {}
        cats = {}
        for dev in info.get("personal_devices") or []:
            mac = str((dev or {}).get("mac") or "").upper()
            if not mac:
                continue
            res = await _bridge_get(
                session, f"/host/{mac}/app-usage?begin={int(begin_ts)}&end={int(end_ts)}")
            for app, stats in ((res or {}).get("appTimeUsage") or {}).items():
                try:
                    mins = float((stats or {}).get("totalMins") or 0)
                except (TypeError, ValueError):
                    continue
                if mins > 0:
                    totals[app] = totals.get(app, 0.0) + mins
                    cats.setdefault(app, str((stats or {}).get("category") or ""))
        if totals:
            out[member] = [
                {"app": app, "category": cats.get(app, ""), "totalMins": round(m)}
                for app, m in sorted(totals.items(), key=lambda kv: -kv[1])
            ]
    return out


async def _app_usage_lines(session, begin_ts, end_ts):
    """Per-child top-3 app usage lines for the weekly digest (FR style)."""
    lines = []
    for member, apps in (await _app_usage_data(session, begin_ts, end_ts)).items():
        top = apps[:3]
        if top:
            rendered = " · ".join(f"{a['app'].capitalize()} {_fmt_mins(a['totalMins'])}" for a in top)
            lines.append(f"{member.capitalize()} apps: {rendered}")
    return lines


async def _send_weekly_digest(session):
    """Generate and send weekly screen time summary."""
    global _digest_sent_date
    now = datetime.now()
    week_ago = (now - timedelta(days=7)).isoformat()
    today_str = now.strftime("%Y-%m-%d")

    try:
        db = sqlite3.connect(str(DB_PATH))

        # Count enforcement actions
        blocks = db.execute(
            "SELECT COUNT(*) FROM enforcement_log WHERE action='block' AND timestamp > ?", (week_ago,)
        ).fetchone()[0]
        overrides = db.execute(
            "SELECT COUNT(*) FROM enforcement_log WHERE reason LIKE '%override%' AND timestamp > ?", (week_ago,)
        ).fetchone()[0]

        # Per-child lines — roster-driven (v4 fix): every `role: child`
        # member gets a blocked-nights line + bedtime average from ITS OWN
        # rows, so a second child appears too.
        child_lines = []
        for member in sorted(m for m, i in _cfg("family").items()
                             if isinstance(i, dict) and i.get("role") == "child"):
            # Curfew blocks log target='personal:<member>'; manual member
            # blocks log target='<member>' — count nights across both.
            nights = db.execute(
                "SELECT COUNT(DISTINCT DATE(timestamp)) FROM enforcement_log "
                "WHERE action='block' AND target IN (?, ?) AND timestamp > ?",
                (member, f"personal:{member}", week_ago),
            ).fetchone()[0]
            child_lines.append(f"{member.capitalize()}: bloqué {nights}/7 nuits")

            # Average phone-off time (when the child's phone goes offline
            # after curfew).
            phone_offs = db.execute(
                "SELECT timestamp FROM presence_log WHERE member=? AND online=0 AND timestamp > ? ORDER BY timestamp",
                (member, week_ago),
            ).fetchall()
            bedtimes = []
            for (ts,) in phone_offs:
                try:
                    dt = datetime.fromisoformat(ts)
                    if dt.hour >= 20 or dt.hour < 4:  # Evening/night entries only
                        bedtimes.append(dt.hour * 60 + dt.minute)
                except Exception:
                    pass
            if bedtimes:
                avg_min = sum(bedtimes) / len(bedtimes)
                avg_h, avg_m = int(avg_min // 60), int(avg_min % 60)
                child_lines.append(
                    f"{member.capitalize()} téléphone éteint en moy: {avg_h}:{avg_m:02d}")

        # Credits earned
        credits_earned = db.execute(
            "SELECT COALESCE(SUM(minutes), 0) FROM credits WHERE timestamp > ?", (week_ago,)
        ).fetchone()[0]

        # Discovered devices
        discoveries = db.execute(
            "SELECT COUNT(*) FROM discovery_log WHERE timestamp > ?", (week_ago,)
        ).fetchone()[0]

        db.close()

        # Format message
        date_range = f"{(now - timedelta(days=7)).strftime('%b %d')}-{now.strftime('%b %d')}"
        msg_lines = [f"📊 Rapport hebdo ({date_range})"]
        msg_lines.extend(child_lines)
        msg_lines.append(f"Dérogations: {overrides}")
        if credits_earned:
            msg_lines.append(f"Crédit gagné: {credits_earned} min")
        if discoveries:
            msg_lines.append(f"Nouveaux appareils: {discoveries}")

        # Per-app analytics (box-native AppTimeUsage via the bridge) — the
        # line Apple Screen Time can't write. Best-effort: never blocks the
        # digest.
        try:
            week_ts = (now - timedelta(days=7)).timestamp()
            msg_lines.extend(await _app_usage_lines(session, week_ts, now.timestamp()))
        except Exception as e:
            log.warning(f"weekly digest app-usage skipped: {e}")

        digest_text = "\n".join(msg_lines)
        log.info(f"WEEKLY DIGEST:\n{digest_text}")

        # Send via Force Flow notification (iPhone push)
        await _notify_parents(session, "Rapport hebdo Screen Time", digest_text, "info")

        # Also send via Signal
        await _send_signal_digest(digest_text)

        _digest_sent_date = today_str

    except Exception as e:
        log.error(f"Weekly digest failed: {e}", exc_info=True)


SIGNAL_RPC_URL = os.environ.get("SIGNAL_RPC_URL", "http://127.0.0.1:8080/api/v1/rpc")


def _signal_id_from_sot(field):
    """Per-setup Signal identifier from the Sanctum SoT (instance.yaml).

    Returns the configured value or None — we NEVER fall back to a baked-in
    number, so an unconfigured (e.g. fresh beta) box skips the digest rather
    than texting whoever the developer happened to hardcode. ``field`` is
    'account' (the sending number) or 'target' (the recipient).
    """
    try:
        import pathlib
        sot = pathlib.Path.home() / ".sanctum" / "instance.yaml"
        data = yaml.safe_load(sot.read_text()) or {}
        sig = ((data.get("notifications") or {}).get("signal")) or {}
        return sig.get(field) or None
    except Exception:
        return None


# Env override wins (set by the launch wrapper); else the Sanctum SoT; else
# None -> the digest is skipped (fail-closed, no hardcoded recipient).
SIGNAL_ACCOUNT = os.environ.get("SIGNAL_ACCOUNT") or _signal_id_from_sot("account")
SIGNAL_DIGEST_RECIPIENT = os.environ.get("SIGNAL_DIGEST_RECIPIENT") or _signal_id_from_sot("target")


async def _send_signal_to(recipient, message):
    """Send one Signal message via the local signal-cli RPC.

    Raises on transport failure — callers decide whether that is fatal
    (the wind-down notice swallows it; enforcement never depends on chat).
    """
    async with _shared_session() as session:
        payload = {
            "jsonrpc": "2.0",
            "method": "send",
            "params": {"account": SIGNAL_ACCOUNT, "recipient": recipient, "message": message},
            "id": 1,
        }
        async with session.post(SIGNAL_RPC_URL, json=payload,
                                headers={"Content-Type": "application/json"}, timeout=10) as resp:
            if resp.status != 200:
                raise RuntimeError(f"signal RPC HTTP {resp.status}")
    return True


def _imessage_osascript_cmd(recipient, message):
    """osascript argv for an iMessage send. Recipient/message ride ARGV into
    `on run argv` — never interpolated into the script body, so quotes and
    backslashes in a message cannot escape into AppleScript."""
    script = (
        'on run argv\n'
        'set theTo to item 1 of argv\n'
        'set theMsg to item 2 of argv\n'
        'tell application "Messages"\n'
        'set theService to 1st account whose service type = iMessage\n'
        'send theMsg to participant theTo of theService\n'
        'end tell\n'
        'end run'
    )
    return ["osascript", "-e", script, "--", str(recipient), str(message)]


async def _send_imessage_to(recipient, message):
    """Send one iMessage via Messages.app (osascript).

    First daemon-side send triggers a one-time macOS Automation prompt
    ("python3 wants to control Messages") — approve once, lifetime grant.
    Raises on failure — callers decide (the wind-down notice swallows it).
    """
    import subprocess

    def _send():
        return subprocess.run(_imessage_osascript_cmd(recipient, message),
                              capture_output=True, text=True, timeout=15)

    r = await asyncio.to_thread(_send)
    if r.returncode != 0:
        raise RuntimeError(f"osascript rc={r.returncode}: {(r.stderr or '').strip()[:200]}")
    return True


async def _send_signal_digest(message):
    """Send digest via Signal JSON-RPC."""
    if not SIGNAL_ACCOUNT or not SIGNAL_DIGEST_RECIPIENT:
        log.warning(
            "Weekly digest NOT sent: Signal account/recipient unconfigured "
            "(set notifications.signal.{account,target} in instance.yaml or the "
            "SIGNAL_ACCOUNT/SIGNAL_DIGEST_RECIPIENT env). Refusing a hardcoded number."
        )
        return
    try:
        await _send_signal_to(SIGNAL_DIGEST_RECIPIENT, message)
        log.info("Weekly digest sent via Signal")
    except Exception as e:
        log.error(f"Signal digest error: {e}")


async def handle_digest(request):
    """GET /screen/digest?days=7 — generate digest data as JSON."""
    try:
        days = int(request.query.get("days", "7"))
    except ValueError:
        return web.json_response({"error": "days parameter must be an integer"}, status=400)
    since = (datetime.now() - timedelta(days=days)).isoformat()
    now = datetime.now()

    try:
        db = sqlite3.connect(str(DB_PATH))
        blocks = db.execute("SELECT COUNT(*) FROM enforcement_log WHERE action='block' AND timestamp > ?", (since,)).fetchone()[0]
        overrides = db.execute("SELECT COUNT(*) FROM enforcement_log WHERE reason LIKE '%override%' AND timestamp > ?", (since,)).fetchone()[0]
        nights = db.execute("SELECT COUNT(DISTINCT DATE(timestamp)) FROM enforcement_log WHERE action='block' AND timestamp > ?", (since,)).fetchone()[0]

        credits_earned = 0
        try:
            credits_earned = db.execute("SELECT COALESCE(SUM(minutes), 0) FROM credits WHERE timestamp > ?", (since,)).fetchone()[0]
        except Exception:
            pass

        db.close()
        return web.json_response({
            "period_days": days,
            "nights_enforced": nights,
            "total_blocks": blocks,
            "overrides_used": overrides,
            "credits_earned": credits_earned,
        })
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)


# ── Feature 6: Guest Device Handling ──────────────────────────

async def handle_guests(request):
    """GET /screen/guests — list active guest devices."""
    guests = []
    expire_hours = (_cfg("guest_rules") or {}).get("expire_hours", 24)
    for mac, info in _guest_devices.items():
        first_seen = info.get("first_seen", "")
        disc = _discovered_devices.get(mac) or {}
        guests.append({
            "mac": mac,
            "name": info.get("name", "Unknown"),
            "ip": info.get("ip") or disc.get("ip", ""),
            "first_seen": first_seen,
            "last_seen": info.get("last_seen", ""),
            "online": mac in _host_online_cache,
            "curfew_applied": info.get("curfew_applied", False),
            "auto_paused_curfew": info.get("auto_paused_curfew", False),
            "parent_approved": info.get("parent_approved", False),
            "fw_groups": disc.get("fw_groups", []),
            "columbo_lead": _columbo_host_lead(mac),
        })
    return web.json_response({"guests": guests, "count": len(guests)})


async def handle_guest_approve(request):
    """POST /screen/guest/approve — {"mac":"...","approved":true}"""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"error": "body must be a JSON object"}, status=400)

    raw_mac = data.get("mac", "")
    cand = raw_mac.strip().upper() if isinstance(raw_mac, str) else ""
    mac = cand if (cand and cand in _guest_devices) else _normalize_mac(raw_mac)
    if not mac:
        return web.json_response({"error": "invalid MAC address"}, status=400)
    approved = bool(data.get("approved", True))

    if mac in _guest_devices:
        _guest_devices[mac]["parent_approved"] = approved
        _persist_guest(mac, _guest_devices[mac])
        action = "approved" if approved else "unapproved"
        log.info(f"GUEST {action}: {mac} ({_guest_devices[mac].get('name', '?')})")
        return web.json_response({"status": action, "mac": mac})

    return web.json_response({"error": "Guest device not found"}, status=404)


async def handle_guest_remove(request):
    """POST /screen/guest/remove — {"mac":"..."}"""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"error": "body must be a JSON object"}, status=400)

    raw_mac = data.get("mac", "")
    cand = raw_mac.strip().upper() if isinstance(raw_mac, str) else ""
    mac = cand if (cand and cand in _guest_devices) else _normalize_mac(raw_mac)
    if not mac:
        return web.json_response({"error": "invalid MAC address"}, status=400)
    if mac in _guest_devices:
        name = _guest_devices[mac].get("name", "?")
        if _guest_devices[mac].get("auto_paused_curfew"):
            async with _shared_session() as session:
                res = await _unblock_mac(session, mac, "guest manually removed")
                if res is None:
                    log.error(f"Failed to unblock guest device {mac} ({name}) on Firewalla bridge")
                    return web.json_response({"error": "Firewalla bridge call failed"}, status=502)
        _persist_remove_guest(mac)
        del _guest_devices[mac]
        log.info(f"GUEST REMOVED: {mac} ({name})")
        return web.json_response({"status": "removed", "mac": mac})

    return web.json_response({"error": "Guest device not found"}, status=404)



# ── Activity HTTP ─────────────────────────────────────────────

async def handle_screen_activity(request):
    """GET /screen/activity?member=jordan&window=86400&by=group

    Returns the kid's activity rollup for the given window:
      {
        member, window_seconds,
        total_minutes,
        by: "group" | "category",
        categories: { "video_streaming": 92, ... },
        divided_attention_now: bool,                # 2+ entertainment groups active
        active_entertainment_groups_now: [...],     # which groups are live right now
      }

    Designed for the Holocron panel and for Sonos-nudge decision-making.
    """
    member = request.query.get("member", "").strip()
    if not member:
        return web.json_response({"error": "member required"}, status=400)
    info = (_cfg("family") or {}).get(member)
    if not info:
        return web.json_response({"error": f"unknown member: {member}"}, status=404)

    try:
        window = int(request.query.get("window", 86400))
    except ValueError:
        return web.json_response({"error": "window must be integer seconds"}, status=400)
    by = request.query.get("by", "group")
    if by not in ("group", "category"):
        return web.json_response({"error": "by must be 'group' or 'category'"}, status=400)

    macs: list[str] = []
    if info.get("phone_mac"):
        macs.append(info["phone_mac"].upper())
    for dev in info.get("personal_devices", []):
        if dev.get("mac"):
            macs.append(dev["mac"].upper())

    db = sqlite3.connect(str(DB_PATH))
    try:
        categories = _activity_aggregate_minutes(db, macs, window, by=by)
        total = _activity_member_total_minutes(db, macs, window)
        divided = _activity_divided_attention_now(db, macs, lookback_seconds=300)
    finally:
        db.close()

    active_groups: set[str] = set()
    for cats in divided.values():
        for cat in cats:
            g = _activity_group_for(cat)
            if g in {"video_streaming", "gaming", "social"}:
                active_groups.add(g)

    return web.json_response({
        "member": member,
        "window_seconds": window,
        "total_minutes": total,
        "by": by,
        "categories": categories,
        "divided_attention_now": len(active_groups) >= 2,
        "active_entertainment_groups_now": sorted(active_groups),
    })


async def handle_screen_activity_evaluate(request):
    """GET /screen/activity/evaluate?dry_run=1

    Evaluate activity thresholds for every configured child and dispatch
    the resulting decisions (Sonos nudges, auto-overrides, parent pings).

    `dry_run=1` runs the evaluation path without firing Sonos / block
    calls — useful for the test harness and for parent-dashboard peeking.
    Dry-run still reads the real DB and returns the same decision shape.
    """
    dry_run = request.query.get("dry_run", "") in ("1", "true", "yes")

    if dry_run:
        # Mimic dispatch without wiring real side effects: loop through the
        # same evaluation path but replace callables with no-ops.
        today = datetime.now().strftime("%Y-%m-%d")
        _activity_reset_state_for(today)
        results: dict[str, list[dict]] = {}
        for member, info in (_cfg("family") or {}).items():
            if info.get("role") != "child":
                continue
            limits = _activity_effective_limits(member, info.get("activity_limits") or {}, today)
            if not limits:
                continue
            macs = _activity_member_macs(member)
            if not macs:
                continue
            db = sqlite3.connect(str(DB_PATH))
            try:
                by_group = _activity_aggregate_minutes(db, macs, 86400, by="group")
                divided = _activity_divided_attention_now(db, macs, lookback_seconds=300)
            finally:
                db.close()
            last_marks = dict(_activity_nudge_marks.get(today, {}).get(member, {}))
            decisions = list(_activity_evaluate_thresholds(member, limits, by_group, last_marks))
            ent_groups = set()
            for cats in divided.values():
                for cat in cats:
                    g = _activity_group_for(cat)
                    if g in {"video_streaming", "gaming", "social"}:
                        ent_groups.add(g)
            # Preview what the next real tick would announce. Nothing is
            # stored: a dry run opens no episode and counts no event.
            overlap_min = (min(by_group.get(g, 0) for g in ent_groups)
                           if len(ent_groups) >= 2 else 0)
            da = _activity_divided_step(
                member, limits, ent_groups, overlap_min,
                _activity_divided_events.get(today, {}).get(member, 0),
                _activity_divided_episode.get(member),
                time.time(),
            ).decision
            if da:
                decisions.append(da)
            results[member] = [
                {
                    "action": d.action.value,
                    "group": d.group,
                    "minutes": d.current_minutes,
                    "limit": d.limit_minutes,
                    "mark": d.nudge_mark_crossed,
                    "message": d.message,
                }
                for d in decisions
            ]
        return web.json_response({"dry_run": True, "by_member": results})

    # Real evaluation + dispatch
    async with _shared_session() as session:
        summary = await _evaluate_and_dispatch_activity(session)
    return web.json_response({"dry_run": False, "by_member": summary})


async def handle_screen_limits(request):
    """GET /screen/limits[?member=jordan] — READ-ONLY view a KID can see.

    Shows the requesting kid today usage vs caps (incl. any redeemed-credit
    bonus), remaining minutes per group, current continuous-session minutes,
    credit balance, and what was earned today. A scoped read-only KID TOKEN
    restricts the caller to its own member; a parent/loopback caller may pass
    ?member to inspect any child.

    Privacy: returns NO device MACs, NO sibling data, NO schedule — only the
    member own time picture."""
    kid_member = _resolve_kid_token_member(request)
    if kid_member:
        member = kid_member  # a kid token can ONLY ever see its own member
    else:
        member = request.query.get("member", "").strip()
    if not member:
        return web.json_response({"error": "member required"}, status=400)
    info = (_cfg("family") or {}).get(member)
    if not info or info.get("role") != "child":
        return web.json_response({"error": f"unknown child: {member}"}, status=404)

    today = datetime.now().strftime("%Y-%m-%d")
    _activity_reset_state_for(today)
    limits = info.get("activity_limits") or {}
    eff_limits = _activity_effective_limits(member, limits, today)
    macs = _activity_member_macs(member)
    grace = int((_cfg("binge") or {}).get("gap_grace_minutes", 5))

    db = sqlite3.connect(str(DB_PATH))
    try:
        by_group = _activity_aggregate_minutes(db, macs, 86400, by="group") if macs else {}
        sessions = (_activity_session_minutes(db, macs, gap_grace_minutes=grace,
                    by="group") if macs else {})
        bal_row = db.execute(
            "SELECT COALESCE(SUM(minutes),0) FROM credits WHERE member=? AND redeemed=0",
            (member,)).fetchone()
        edu_earned = _credits_granted_today(db, member, "auto:educational")
        steps_earned = _credits_granted_today(db, member, "auto:steps")
    finally:
        db.close()
    balance = int(bal_row[0] or 0) if bal_row else 0

    groups = {}
    for group, gcfg in (eff_limits or {}).items():
        if group == "divided_attention" or not isinstance(gcfg, dict):
            continue
        used = int(by_group.get(group, 0))
        cap = _activity_cap_minutes(gcfg)
        groups[group] = {
            "used_minutes": used,
            "cap_minutes": cap,
            "remaining_minutes": max(0, cap - used) if cap is not None else None,
            "session_minutes": int(sessions.get(group, 0)),
        }

    payload = {
        "member": member,
        "date": today,
        "groups": groups,
        "credit_balance_minutes": balance,
        "earned_today": {"educational": edu_earned, "steps": steps_earned},
        "enforced": _activity_caps_enforce(),
    }
    # v4 budgets: present only when the child has a configured `budget`
    # (absent config = feature off = no key). MAC-free by construction, so
    # the kid-scoped view stays privacy-clean.
    budget = _member_budget_payload(member, info)
    if budget is not None:
        payload["budget"] = budget
    return web.json_response(payload)


async def handle_screen_activity_steps(request):
    """POST /screen/activity/steps — ingest a member step samples for the day
    and (SHADOW by default) report the screen-time minutes they WOULD earn.

    Body: {"target":"jordan","samples":[{"steps":N,"distance_m":M,"source":...,
    "manual":bool,"device":...}, ...]}  — a single pre-aggregated sample may be
    passed as a top-level {"steps":N,...} instead of a list.

    Provenance + plausibility filtering (activity.earn) drops hand-entered /
    3rd-party Health samples and step counts that cannot reconcile with the
    reported walking distance, then maps the accepted steps to a CAPPED reward
    (its own sub-cap, default 20 min/day).

    SHADOW + UNARMED by default (activity_earn_enforce falsy): never writes the
    ledger; returns what it WOULD grant. Idempotent SET crediting: desired =
    capped f(steps_today); only the positive delta vs what auto:steps already
    granted today is written when armed (last-write-wins, not +=), so re-posting
    the same day cumulative steps never double-credits."""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)

    target = str(data.get("target", "")).strip()
    info = (_cfg("family") or {}).get(target)
    if not info or info.get("role") != "child":
        return web.json_response({"error": f"unknown child: {target}"}, status=400)

    raw = data.get("samples")
    if raw is None:
        # tolerate a single top-level sample
        raw = {k: data[k] for k in ("steps", "distance_m", "distance", "source",
                                    "manual", "device") if k in data}
    samples = _earn_parse_step_samples(raw)
    steps_today = _earn_accepted_steps(samples)

    cfg = _earn_block("activity_earn", info)
    spm = int(cfg.get("steps_per_minute", 1000))
    cap = int(cfg.get("daily_cap_minutes", 20))
    desired = _earn_steps_to_minutes(steps_today, steps_per_minute=spm, cap_minutes=cap)

    armed = _activity_earn_enforce()
    today = datetime.now().strftime("%Y-%m-%d")
    db = sqlite3.connect(str(DB_PATH))
    try:
        already = _credits_granted_today(db, target, "auto:steps")
        bal_row = db.execute(
            "SELECT COALESCE(SUM(minutes),0) FROM credits WHERE member=? AND redeemed=0",
            (target,)).fetchone()
        balance = int(bal_row[0] or 0) if bal_row else 0
    finally:
        db.close()
    delta = max(0, desired - already)

    granted = 0
    if not armed:
        shadow = _activity_earn_shadow.setdefault(today, {})
        key = (target, "steps")
        if shadow.get(key) != desired:
            shadow[key] = desired
            log.info(
                "ACTIVITY EARN [SHADOW - not enforced]: %s %d steps -> would grant "
                "%d reward-min today (already %d, +%d, cap %d)",
                target, steps_today, desired, already, delta, cap)
    elif delta > 0:
        try:
            res = await handle_credit_grant(_SynthRequest(
                {"target": target, "minutes": delta, "reason": f"steps {steps_today}",
                 "granted_by": "auto:steps"}))
            if getattr(res, "status", 200) == 200:
                granted = delta
                balance += delta
                log.info("ACTIVITY EARN: %s +%d reward-min (steps=%d, day total %d/%d)",
                         target, delta, steps_today, desired, cap)
            else:
                log.warning("ACTIVITY EARN: grant for %s returned %s",
                            target, getattr(res, "status", "?"))
        except Exception as e:
            log.error("ACTIVITY EARN grant failed for %s: %s", target, e)

    return web.json_response({
        "target": target,
        "accepted_steps": steps_today,
        "desired_reward_minutes": desired,
        "already_granted": already,
        "delta": delta,
        "granted": granted,
        "enforced": armed,
        "balance": balance,
    })


# ── PWA Serving ───────────────────────────────────────────────

PWA_DIR = Path.home() / ".sanctum" / "screen-time" / "pwa"


#: A browser asks each time if its copy is still the newest one. Without this it can show
#: an old page for days.
_ASK_EACH_TIME = {"Cache-Control": "no-cache"}


async def handle_pwa_index(request):
    """GET /pwa/ — serve the PWA HTML."""
    index = PWA_DIR / "index.html"
    if index.exists():
        return web.FileResponse(index, headers=_ASK_EACH_TIME)
    return web.json_response({"error": "PWA not deployed"}, status=404)


async def handle_pwa_file(request):
    """GET /pwa/{filename} — serve PWA static files."""
    filename = request.match_info.get("filename", "")
    # Security: no path traversal
    if ".." in filename or "/" in filename:
        return web.json_response({"error": "forbidden"}, status=403)
    filepath = PWA_DIR / filename
    if filepath.exists():
        return web.FileResponse(filepath, headers=_ASK_EACH_TIME)
    return web.json_response({"error": "not found"}, status=404)


# ── One-App UI Serving (engine side) ─────────────────────────────────
#
# The built React app (ui/dist) is served at /app/. The deploy script
# copies the dist into ~/.sanctum/screen-time/ui-dist/ ($SCREEN_UI_DIST
# overrides, for dev/tests). Honest 404 JSON when nothing is deployed;
# index.html fallback for client-side routes (SPA routing). /screen/* is
# untouched (different prefix), and these files are deliberately NOT
# auth-gated: screen_auth_guard covers /screen/* only — the bearer token
# gates the API calls the app makes, never the static shell.

UI_DIST_DIR = Path.home() / ".sanctum" / "screen-time" / "ui-dist"


def _ui_dist_dir():
    """Deployed UI dist directory: $SCREEN_UI_DIST override, else UI_DIST_DIR."""
    env = os.environ.get("SCREEN_UI_DIST", "").strip()
    return Path(env) if env else UI_DIST_DIR


def _ui_not_deployed_response(dist):
    return web.json_response(
        {"error": "UI not deployed",
         "detail": f"no built app at {dist} — the deploy script copies "
                   "ui/dist there (set SCREEN_UI_DIST to override)"},
        status=404)


async def handle_app_index(request):
    """GET /app/ — serve the one-app UI shell (index.html)."""
    dist = _ui_dist_dir()
    index = dist / "index.html"
    if index.is_file():
        return web.FileResponse(index, headers=_ASK_EACH_TIME)
    return _ui_not_deployed_response(dist)


async def handle_app_file(request):
    """GET /app/{path} — static assets, index.html fallback for client routes."""
    dist = _ui_dist_dir()
    index = dist / "index.html"
    if not index.is_file():
        return _ui_not_deployed_response(dist)
    rel = request.match_info.get("path", "")
    # Security: resolve and require containment in the dist dir — catches
    # `..` traversal in any form (raw, encoded, mid-path) and symlink escapes.
    root = os.path.realpath(dist)
    filepath = os.path.realpath(os.path.join(root, rel))
    if not filepath.startswith(root + os.sep):
        return web.json_response({"error": "forbidden"}, status=403)
    in_assets = rel.startswith("assets/")  # each build gives these files new names
    if os.path.isfile(filepath):
        return web.FileResponse(filepath, headers={
            "Cache-Control": "public, max-age=31536000, immutable"} if in_assets else _ASK_EACH_TIME)
    if in_assets:
        return web.json_response({"error": "not found"}, status=404)  # no page instead of a script
    # No such file → client-side route (e.g. /app/schedule): serve the shell.
    return web.FileResponse(index, headers=_ASK_EACH_TIME)


# ── Write-side: devices.yaml mutation API ─────────────────────────────
#
# These endpoints let the Holocron parent UI edit screen-time settings
# (study_mode, per-layer schedules, screen MAC lists) without manual yaml
# editing. Every mutation goes through `_apply_devices_yaml_change` which:
#   1. Snapshots the file to devices.yaml.bak-<op>-<ts>
#   2. Loads + mutates in-memory
#   3. Atomic-writes via tmpfile + rename
#   4. Round-trips the YAML to detect serialization drift
#   5. Appends a JSONL audit line to ~/.sanctum/logs/devices-yaml-changes.jsonl
#   6. Hot-reloads _config in-process (_load_config, as /screen/reload does).
#      It does not restart the program: see the note at the end of the function.
#
# Auth: gated by screen_auth_guard (loopback OR parent control token) like every
# other /screen/* route — do NOT re-introduce a no-auth posture here; a kid is
# on the same LAN and these endpoints rewrite curfew config on disk.

YAML_CHANGE_LOG = Path.home() / ".sanctum" / "logs" / "devices-yaml-changes.jsonl"
FORCE_FLOW_LAUNCHD_LABEL = "com.sanctum.force-flow"

# Time format = HH:MM, 24-hour (00:00 – 23:59).
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# MAC format = uppercase colon-separated octets, after .upper().
_MAC_RE = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")

# ISO date YYYY-MM-DD (we additionally call strptime to catch e.g. 02-30).
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _validate_hhmm(s):
    """True if s is a valid HH:MM string."""
    return isinstance(s, str) and bool(_HHMM_RE.match(s))


def _validate_iso_date(s):
    """True if s is a valid YYYY-MM-DD date string."""
    if not isinstance(s, str) or not _ISO_DATE_RE.match(s):
        return False
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _normalize_mac(m):
    """Upper-case + validate. Returns normalized MAC or None if invalid."""
    if not isinstance(m, str):
        return None
    up = m.strip().upper()
    return up if _MAC_RE.match(up) else None


def _sq(s):
    """Wrap a string as a single-quoted YAML scalar so ruamel emits 'X' instead
    of bare X.

    Why: HH:MM strings (`23:45`), ISO dates (`2026-01-31`), and MAC addresses
    (`AA:BB:...`) all look like YAML 1.1 sexagesimal numbers or special types
    when emitted unquoted. The existing devices.yaml quotes them as `'23:45'`.
    Wrapping in SingleQuotedScalarString preserves that style on round-trip
    AND ensures any downstream PyYAML 1.1 reader (or even ruamel itself when
    re-loaded) reads them back as strings.

    Falls back to the raw value when ruamel.yaml isn't available (tests don't
    need it on the read path).
    """
    try:
        from ruamel.yaml.scalarstring import SingleQuotedScalarString
        return SingleQuotedScalarString(s)
    except ImportError:
        return s


# Snapshot retention: every devices.yaml write copies the file to a
# .bak-<op>-<ts> sibling for operator recovery, but nothing ever pruned them —
# an UNBOUNDED on-disk failure mode on the family-critical enforcement host.
# A write-loop or just
# steady parent edits would grow the dir without limit and could exhaust the
# volume Force Flow runs on. Bound it: keep the most-recent DEVICES_BAK_KEEP
# snapshots, delete the rest. Recovery intent is preserved (the freshest
# snapshots are exactly the ones an operator would reach for); pruning is
# best-effort and never raises into the write path.
DEVICES_BAK_KEEP = 20


def _prune_devices_snapshots(keep=DEVICES_BAK_KEEP):
    """Delete all but the newest `keep` devices.yaml.bak-* snapshots.

    Bounded, fail-soft cleanup. Sorts by mtime (newest first) and unlinks the
    tail. Any error is logged, never propagated — a prune failure must not turn
    a successful config write into an HTTP 500.
    """
    try:
        pattern = f"{DEVICES_PATH.name}.bak-*"
        snaps = sorted(
            DEVICES_PATH.parent.glob(pattern),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in snaps[keep:]:
            try:
                stale.unlink()
            except OSError as e:
                log.warning(f"_prune_devices_snapshots: could not remove {stale}: {e}")
    except Exception as e:
        log.error(f"_prune_devices_snapshots failed: {e}")


def _log_yaml_change(op, summary, snapshot_path):
    """Append one JSONL line per yaml mutation (0600, O_NOFOLLOW)."""
    try:
        if YAML_CHANGE_LOG.is_symlink():
            raise OSError(f"refusing symlinked yaml change log: {YAML_CHANGE_LOG}")
        YAML_CHANGE_LOG.parent.mkdir(parents=True, exist_ok=True)
        line = {
            "ts": datetime.now().isoformat(),
            "op": op,
            "summary": summary,
            "snapshot": str(snapshot_path),
        }
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(YAML_CHANGE_LOG), flags, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, default=str) + "\n")
    except Exception as e:
        log.error(f"_log_yaml_change failed: {e}")


# Kickstart debounce (coalescing window). Every /screen/* write that mutates
# devices.yaml schedules a SIGTERM-then-respawn of Force Flow. A burst of writes
# (a parent saving several fields, a UI that fires N rapid PATCHes, a future
# bulk-import) used to spawn N respawns — each one SIGTERMs the process the
# previous respawn just started, an UNBOUNDED self-DoS on the family-critical
# enforcement host. Bound it: the FIRST write arms a single delayed respawn;
# subsequent writes inside the window fold into that one pending respawn instead
# of arming their own. The single-edit path is unchanged (one write → exactly
# one respawn after the delay), so existing behaviour is byte-identical; only a
# burst is collapsed. The delay also lets the last write's HTTP response flush.
_KICKSTART_DELAY_S = 0.5
_KICKSTART_COALESCE_S = 3.0
_kickstart_lock = threading.Lock()
_kickstart_pending = False


def _do_kickstart():
    """Run the launchctl kickstart. Caller IS Force Flow → this respawns us."""
    try:
        uid = os.getuid()
        subprocess.run(
            ["launchctl", "kickstart", "-k",
             f"gui/{uid}/{FORCE_FLOW_LAUNCHD_LABEL}"],
            capture_output=True, timeout=10,
        )
    except Exception as e:
        # We're in a daemon thread post-response — log only.
        log.error(f"_do_kickstart failed: {e}")


def _delayed_kickstart():
    """Schedule ONE Force Flow respawn, coalescing rapid successive calls.

    Off-thread so the in-flight HTTP response flushes first. If a respawn is
    already pending within the coalescing window, this call is folded into it
    (returns immediately) rather than arming a second SIGTERM that would kill
    the respawn the first one started.
    """
    global _kickstart_pending
    with _kickstart_lock:
        if _kickstart_pending:
            # A respawn is already armed; this write rides on it.
            log.debug("_delayed_kickstart: respawn already pending, coalescing")
            return
        _kickstart_pending = True

    try:
        # Drain the coalescing window: any writes arriving in this span share
        # the single respawn we're about to fire (they hit the early-return
        # above). _KICKSTART_DELAY_S still lets the response flush.
        time.sleep(max(_KICKSTART_DELAY_S, _KICKSTART_COALESCE_S))
        _do_kickstart()
    finally:
        with _kickstart_lock:
            _kickstart_pending = False


def _apply_devices_yaml_change(mutate_fn, *, op):
    """Atomic, audit-logged, force-flow-kickstarted yaml mutation.

    mutate_fn(cfg: dict) -> summary: dict
        Receives the parsed yaml document (a ruamel CommentedMap, which
        behaves like a dict for read/write), mutates it in place, returns
        a diff-summary dict. Raises ValueError to abort the write (the
        caller will turn this into HTTP 400). Raises any other exception
        to signal an internal error (HTTP 500).

    Returns {"snapshot_path": str, "summary": dict}.

    Why ruamel.yaml: PyYAML's safe_dump strips all comments and re-flows
    quoting on round-trip, which would erase the operator's hand-authored
    documentation in devices.yaml (study_mode block comments, TODO MAC
    discovery hints on placeholder screens, etc.) on every write. ruamel
    is the canonical Python YAML lib for round-trip-preserving edits.

    On any failure between snapshot and rename, the snapshot is left in
    place so the operator can recover. On success the delayed kickstart
    is fired off-thread.
    """
    from ruamel.yaml import YAML

    if not DEVICES_PATH.exists():
        raise RuntimeError(f"devices.yaml not found at {DEVICES_PATH}")

    safe_op = re.sub(r"[^A-Za-z0-9_.-]", "_", str(op))[:64] or "edit"
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    snapshot = DEVICES_PATH.parent / f"{DEVICES_PATH.name}.bak-{safe_op}-{ts}"
    if snapshot.is_symlink():
        raise RuntimeError(f"refusing symlinked snapshot path: {snapshot}")
    shutil.copy2(DEVICES_PATH, snapshot)
    try:
        os.chmod(snapshot, 0o600)
    except OSError:
        pass

    ry = YAML(typ="rt")          # round-trip mode (preserves comments + quoting)
    ry.preserve_quotes = True
    ry.width = 80                # default PyYAML/ruamel width — matches the
                                 # source-of-truth devices.yaml line-wrap style
                                 # for long _note: '...' single-quoted values
    ry.indent(mapping=2, sequence=2, offset=0)  # match existing 2-space style

    with DEVICES_PATH.open("r") as fh:
        cfg = ry.load(fh)
    if cfg is None:
        cfg = {}

    summary = mutate_fn(cfg)

    tmp = DEVICES_PATH.with_suffix(DEVICES_PATH.suffix + ".tmp")
    with tmp.open("w") as fh:
        ry.dump(cfg, fh)

    # Round-trip validation — load the written tmp file with stock PyYAML
    # (independent reader, strips ruamel-specific types) and compare to a
    # PyYAML-flavored snapshot of the in-memory tree. Mismatch means the
    # ruamel dump corrupted structure → refuse the write, preserve snapshot.
    import io
    buf = io.StringIO()
    ry.dump(cfg, buf)
    plain_cfg = yaml.safe_load(buf.getvalue())
    reread = yaml.safe_load(tmp.read_text())
    if reread != plain_cfg:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(
            "yaml round-trip mismatch — refusing to write "
            f"(snapshot preserved at {snapshot})"
        )

    # Live path may be a symlink into the machine config repo (durability);
    # replace the TARGET, not the link, or the first write orphans the repo copy.
    tmp.replace(DEVICES_PATH.resolve())
    _log_yaml_change(op, summary, snapshot)
    # Bound the snapshot dir AFTER this write's snapshot is recorded, so the
    # just-made snapshot is always among those retained.
    _prune_devices_snapshots()
    # Apply the write NOW, in-process — the same _load_config() /screen/reload
    # runs (we are on the event-loop thread; every caller is a sync call inside
    # an async handler). A restart through launchctl could fail silently, and
    # then a change of the parents stays on disk without effect.
    _load_config()

    return {"snapshot_path": str(snapshot), "summary": summary}


# ── Endpoint 1: POST /screen/study-mode/<child> ──────────────────────
#
# Updates family.<child>.schedule.study_mode AND mirrors the same study_mode
# block onto the shared screens: all of them, unless the caller names some
# in `screens: [list]`.
#
# Body keys (all optional — only present ones are merged into the existing
# study_mode block; this preserves keys the caller doesn't touch):
#   enabled: bool
#   curfew:  "HH:MM"
#   wake:    "HH:MM"
#   until:   "YYYY-MM-DD"
#   screens: list[str]  — which screens to mirror onto (default = every screen)

def _schedule_for_write(entry):
    """The `schedule` of a child or a screen, ready to take one more layer.

    Without layers, an entry lives by its own `curfew` and `wake`, or by 22:00
    and 07:00. The first layer ends that. So these hours become the `weekday`
    layer first: who sets Friday must not move Monday. `curfew: off` is false
    in YAML 1.1. It means no curfew, so it stays empty."""
    schedule = entry.get("schedule")
    if not schedule:
        hours = {}
        for key, default in (("curfew", "22:00"), ("wake", "07:00")):
            value = entry.get(key, default)
            none = value is None or str(value).strip().lower() in ("", "off", "no", "false")
            hours[key] = None if none else _sq(_public_clock(value) or str(value))
        schedule = entry["schedule"] = {"weekday": hours}
    return schedule


async def handle_screen_study_mode(request):
    """POST /screen/study-mode/<child>"""
    child = request.match_info.get("child", "")
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"error": "body must be a JSON object"}, status=400)

    # Validate inputs before snapshotting anything.
    updates = {}
    if "enabled" in data:
        if not isinstance(data["enabled"], bool):
            return web.json_response({"error": "enabled must be a boolean"}, status=400)
        updates["enabled"] = data["enabled"]
    if "curfew" in data:
        if not _validate_hhmm(data["curfew"]):
            return web.json_response({"error": "curfew must be HH:MM"}, status=400)
        updates["curfew"] = _sq(data["curfew"])
    if "wake" in data:
        if not _validate_hhmm(data["wake"]):
            return web.json_response({"error": "wake must be HH:MM"}, status=400)
        updates["wake"] = _sq(data["wake"])
    if "until" in data:
        # null is a sentinel meaning "no expiry" — we delete the key from
        # the existing study_mode block (so the lockdown becomes open-ended).
        # The frontend api.ts uses this for the "clear end date" UI affordance.
        if data["until"] is None:
            updates["until"] = None  # delete-sentinel; handled in mutate()
        elif not _validate_iso_date(data["until"]):
            return web.json_response({"error": "until must be YYYY-MM-DD or null"}, status=400)
        else:
            updates["until"] = _sq(data["until"])

    if not updates:
        return web.json_response(
            {"error": "no updatable fields provided (enabled, curfew, wake, until)"},
            status=400,
        )

    screens_list = data.get("screens")
    if screens_list is not None and (
            not isinstance(screens_list, list) or not all(isinstance(s, str) for s in screens_list)):
        return web.json_response({"error": "screens must be a list of strings"}, status=400)

    # Pre-check target existence against on-disk YAML (not in-memory _config)
    # so the error fires before we snapshot.
    on_disk = yaml.safe_load(DEVICES_PATH.read_text()) or {}
    family = on_disk.get("family") or {}
    if child not in family:
        return web.json_response(
            {"error": f"unknown child: {child}",
             "valid": sorted(family.keys())},
            status=400,
        )
    screens = on_disk.get("screens") or {}
    if screens_list is None:
        screens_list = list(screens)
    unknown_screens = [s for s in screens_list if s not in screens]
    if unknown_screens:
        return web.json_response(
            {"error": "unknown screen(s)", "unknown": unknown_screens,
             "valid": sorted(screens.keys())},
            status=400,
        )

    applied_to = []

    def _merge(existing):
        """Apply updates onto existing dict; None values delete the key."""
        merged = dict(existing or {})
        for k, v in updates.items():
            if v is None:
                merged.pop(k, None)
            else:
                merged[k] = v
        return merged

    def mutate(cfg):
        fam = cfg.setdefault("family", {})
        fam_entry = fam.setdefault(child, {})
        sched = _schedule_for_write(fam_entry)
        sched["study_mode"] = _merge(sched.get("study_mode"))
        applied_to.append(child)

        scr = cfg.setdefault("screens", {})
        for screen_key in screens_list:
            scr_entry = scr.setdefault(screen_key, {})
            scr_sched = _schedule_for_write(scr_entry)
            scr_sched["study_mode"] = _merge(scr_sched.get("study_mode"))
            applied_to.append(screen_key)

        return {
            "child": child,
            "updated_fields": sorted(updates.keys()),
            "screens_touched": list(screens_list),
        }

    try:
        result = _apply_devices_yaml_change(mutate, op="study-mode")
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception as e:
        log.error(f"study-mode write failed: {e}")
        return web.json_response({"error": "internal error", "detail": str(e)}, status=500)

    return web.json_response({
        "ok": True,
        "applied_to": applied_to,
        "snapshot_path": result["snapshot_path"],
        "summary": result["summary"],
    })


# ── Endpoint 2: POST /screen/schedule/<target> ───────────────────────
#
# Updates exactly one schedule layer (weekday/weekend/holiday/study_mode)
# at exactly one target (child name OR screen id). Sets curfew + wake on
# that layer; leaves all other layers untouched.

VALID_SCHEDULE_LAYERS = (
    "weekday", "weekend", "holiday", "study_mode",
    "friday", "saturday", "sunday",
)


async def handle_screen_schedule_write(request):
    """POST /screen/schedule/<target>"""
    target = request.match_info.get("target", "")
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"error": "body must be a JSON object"}, status=400)

    layer = data.get("layer", "")
    curfew = data.get("curfew", "")
    wake = data.get("wake", "")

    if layer not in VALID_SCHEDULE_LAYERS:
        return web.json_response(
            {"error": f"layer must be one of {list(VALID_SCHEDULE_LAYERS)}"},
            status=400,
        )
    if not _validate_hhmm(curfew):
        return web.json_response({"error": "curfew must be HH:MM"}, status=400)
    if not _validate_hhmm(wake):
        return web.json_response({"error": "wake must be HH:MM"}, status=400)
    if layer in ("friday", "saturday", "sunday") and _parse_time(curfew)[0] < 12:
        # These rows count from midnight to midnight. 00:30 in the row of
        # Saturday would close the night of Friday, not the one of Saturday.
        return web.json_response(
            {"error": f"the {layer} row counts for that day alone, so its curfew must be 12:00 or later"}, status=400)

    # Resolve target: child takes precedence over screen of same name (the
    # current YAML has no overlap, but be explicit). Pre-check on disk.
    on_disk = yaml.safe_load(DEVICES_PATH.read_text()) or {}
    family = on_disk.get("family") or {}
    screens = on_disk.get("screens") or {}

    if target in family:
        target_kind = "family"
    elif target in screens:
        target_kind = "screens"
    else:
        return web.json_response(
            {"error": f"unknown target: {target}",
             "valid_family": sorted(family.keys()),
             "valid_screens": sorted(screens.keys())},
            status=400,
        )

    before_snapshot = {}
    after_snapshot = {}

    def mutate(cfg):
        entry = cfg[target_kind].setdefault(target, {})
        sched = _schedule_for_write(entry)
        before_snapshot["value"] = {k: str(v) for k, v in (sched.get(layer) or {}).items()}
        # For study_mode, preserve any existing enabled/until keys when
        # only curfew + wake are being set; for the other layers there
        # are no extra keys to preserve.
        if layer == "study_mode":
            merged = dict(sched.get(layer) or {})
            merged["curfew"] = _sq(curfew)
            merged["wake"] = _sq(wake)
            sched[layer] = merged
        else:
            sched[layer] = {"curfew": _sq(curfew), "wake": _sq(wake)}
        after_snapshot["value"] = {k: str(v) for k, v in sched[layer].items()}
        return {
            "target": target,
            "target_kind": target_kind,
            "layer": layer,
            "before": before_snapshot["value"],
            "after": after_snapshot["value"],
        }

    try:
        result = _apply_devices_yaml_change(mutate, op=f"schedule-{layer}")
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception as e:
        log.error(f"schedule write failed: {e}")
        return web.json_response({"error": "internal error", "detail": str(e)}, status=500)

    return web.json_response({
        "ok": True,
        "target": target,
        "layer": layer,
        "before": before_snapshot["value"],
        "after": after_snapshot["value"],
        "snapshot_path": result["snapshot_path"],
    })


# ── POST /screen/mirror/<target> — mirror registry stamp ──────────────
#
# Rung 2 of the enforcement ladder: platform-native parental
# controls (Apple Downtime, Quest Family Center, Switch/Steam/Xbox family
# apps) enforce their own copy of our schedule. We don't fight closed APIs —
# we record WHEN each target's mirror was configured and against WHICH
# schedule (sha256, see _schedule_hash), then /screen/status flags `stale`
# the moment the schedule config drifts from what the platform still
# enforces. Auth: gated by screen_auth_guard like every other /screen/*
# mutation (parent token or loopback; kid + agent tokens rejected).

async def handle_screen_mirror_stamp(request):
    """POST /screen/mirror/<target> — {"platform": "apple_downtime"}

    Stamps the target's `mirror:` block in devices.yaml with the platform
    name, configured_at=now, and the CURRENT schedule_hash — through the
    same snapshot + atomic-write + audit + kickstart pipeline as every
    other yaml mutation. Target is a family member or a screen (the two
    kinds that carry a schedule to mirror).
    """
    target = request.match_info.get("target", "")
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"error": "body must be a JSON object"}, status=400)

    platform = data.get("platform")
    if not isinstance(platform, str) or not platform.strip():
        return web.json_response({"error": "platform required (non-empty string)"}, status=400)
    platform = platform.strip()

    # Resolve target: child takes precedence over screen of same name —
    # identical resolution to handle_screen_schedule_write. Pre-check on disk.
    on_disk = yaml.safe_load(DEVICES_PATH.read_text()) or {}
    family = on_disk.get("family") or {}
    screens = on_disk.get("screens") or {}

    if target in family:
        target_kind = "family"
    elif target in screens:
        target_kind = "screens"
    else:
        return web.json_response(
            {"error": f"unknown target: {target}",
             "valid_family": sorted(family.keys()),
             "valid_screens": sorted(screens.keys())},
            status=400,
        )

    stamped = {}

    def mutate(cfg):
        entry = cfg[target_kind].setdefault(target, {})
        # Hash the schedule as it exists at stamp time — the platform wizard
        # the parent just completed mirrored exactly this config.
        sched_hash = _schedule_hash(entry)
        now_iso = datetime.now().isoformat()
        entry["mirror"] = {
            "platform": _sq(platform),
            "configured_at": _sq(now_iso),
            "schedule_hash": _sq(sched_hash),
        }
        stamped.update({"platform": platform, "configured_at": now_iso,
                        "schedule_hash": sched_hash})
        return {
            "target": target,
            "target_kind": target_kind,
            "platform": platform,
            "schedule_hash": sched_hash,
        }

    try:
        result = _apply_devices_yaml_change(mutate, op="mirror-stamp")
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception as e:
        log.error(f"mirror stamp failed: {e}")
        return web.json_response({"error": "internal error", "detail": str(e)}, status=500)

    return web.json_response({
        "ok": True,
        "target": target,
        "mirror": stamped,
        "snapshot_path": result["snapshot_path"],
    })


# ── Endpoint 3: POST /screen/screens/<screen>/macs ───────────────────
#
# Add / remove / set the macs[] list on a single screen entry. Exactly one
# of {add, remove, set} must be present. Adding an existing MAC is a no-op
# (idempotent); removing an absent MAC is a no-op.

async def handle_screen_macs(request):
    """POST /screen/screens/<screen>/macs"""
    screen = request.match_info.get("screen", "")
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"error": "body must be a JSON object"}, status=400)

    present = [k for k in ("add", "remove", "set") if k in data]
    if len(present) != 1:
        return web.json_response(
            {"error": "body must contain exactly one of {add, remove, set}"},
            status=400,
        )
    action = present[0]
    raw_macs = data[action]
    if not isinstance(raw_macs, list) or not all(isinstance(m, str) for m in raw_macs):
        return web.json_response(
            {"error": f"{action} must be a list of MAC strings"}, status=400,
        )

    normalized = []
    invalid = []
    for m in raw_macs:
        n = _normalize_mac(m)
        if n is None:
            invalid.append(m)
        else:
            normalized.append(n)
    if invalid:
        return web.json_response(
            {"error": "invalid MAC format", "invalid": invalid,
             "expected": "AA:BB:CC:DD:EE:FF (hex, colon-separated)"},
            status=400,
        )

    on_disk = yaml.safe_load(DEVICES_PATH.read_text()) or {}
    screens = on_disk.get("screens") or {}
    if screen not in screens:
        return web.json_response(
            {"error": f"unknown screen: {screen}",
             "valid": sorted(screens.keys())},
            status=400,
        )

    before_state = []
    after_state = []

    def mutate(cfg):
        scr = cfg["screens"][screen]
        # Preserve the existing on-disk casing of pre-existing entries while
        # comparing case-insensitively. Round-trip via upper().
        existing_raw = list(scr.get("macs") or [])
        before_state.extend(existing_raw)
        existing_norm = [m.upper() for m in existing_raw if isinstance(m, str)]

        # Strip any comment-token attached to the `macs` key before
        # mutating. The original devices.yaml has inline TODO continuation
        # comments on placeholder screens (e.g. nintendo_switch_2,
        # steam_deck) — when we replace the `macs:` value, ruamel's
        # round-trip dumper has nowhere coherent to put those multi-line
        # continuation comments and emits malformed YAML
        # (`steam_deck: name: Steam Deck` on one line, etc.). Clearing
        # here drops the TODO; that's acceptable because the TODO's
        # purpose ("operator, add a MAC") is exactly what this endpoint
        # fulfills. No-op when no comment is attached.
        try:
            if hasattr(scr, "ca") and "macs" in getattr(scr.ca, "items", {}):
                del scr.ca.items["macs"]
        except Exception:
            pass

        if action == "add":
            updated = list(existing_raw)
            updated_upper = list(existing_norm)
            for m in normalized:
                if m not in updated_upper:
                    updated.append(m)
                    updated_upper.append(m)
            scr["macs"] = updated
        elif action == "remove":
            to_remove = set(normalized)
            scr["macs"] = [
                m for m in existing_raw
                if (m.upper() if isinstance(m, str) else m) not in to_remove
            ]
        else:  # set
            # Dedupe while preserving first-occurrence order.
            seen = set()
            new_list = []
            for m in normalized:
                if m not in seen:
                    seen.add(m)
                    new_list.append(m)
            scr["macs"] = new_list

        after_state.extend(scr["macs"])
        return {
            "screen": screen,
            "action": action,
            "before_count": len(before_state),
            "after_count": len(after_state),
        }

    try:
        result = _apply_devices_yaml_change(mutate, op=f"macs-{action}")
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception as e:
        log.error(f"macs write failed: {e}")
        return web.json_response({"error": "internal error", "detail": str(e)}, status=500)

    return web.json_response({
        "ok": True,
        "screen": screen,
        "before": before_state,
        "after": after_state,
        "snapshot_path": result["snapshot_path"],
    })


# ── Registration ──────────────────────────────────────────────

# ─── Feature 9: add or remove a device, and holidays ─────────
#
# Goal: a parent (or grandparent) can add a new device, remove one, or fix
# the school calendar from the Holocron UI in one click each — never
# touching YAML. Apple-way: auto-classify from the name so the operator
# doesn't have to know the difference between "screen" / "shared" /
# "personal". It has the same atomic ruamel write + audit trail +
# round-trip validation as the other yaml-mutation endpoints; strict
# input validation (MAC regex, name length, slug normalization, child
# existence); idempotent retry semantics (duplicate add is detected and
# returned as 409 with the existing slot, not 500).

# Auto-classify ladder — name patterns → category, in priority order.
# Each entry: (compiled_regex, category, owner_required, label_for_ui)
# `owner_required=True` means we'll ask the operator which child the
# device belongs to (the only child by default, if there is just 1).
_DEVICE_CLASS_RULES = [
    # Personal: per-kid wearables/phones/tablets. Owner required.
    (re.compile(r"\b(iphone|ipad|airpods?|watch|macbook|imac)\b", re.I),
     "personal", True, "personal device"),
    # Shared: gaming consoles + handhelds. No owner: anyone in the home.
    (re.compile(r"\b(ps[345]|playstation|switch|xbox|steam\s*deck|nintendo)\b", re.I),
     "shared", False, "gaming device"),
    # Screens: TVs + monitors + projectors. No owner.
    (re.compile(r"\b(tv|television|monitor|projector|apple\s*tv|chromecast|roku|firestick)\b", re.I),
     "screen", False, "screen"),
]


def _classify_device_from_name(name):
    """Return ('screen'|'shared'|'personal', owner_required: bool, label: str).
    Default to 'shared' if nothing matches, the safest choice: an unknown
    device gets the shared curfew and no owner."""
    for rule, category, owner_req, label in _DEVICE_CLASS_RULES:
        if rule.search(name or ""):
            return (category, owner_req, label)
    return ("shared", False, "shared device (auto-classified default)")


def _slugify_for_yaml(s):
    """Lower-snake-case slug for YAML keys. ASCII-only, no shell metas."""
    base = re.sub(r"[^a-zA-Z0-9]+", "_", (s or "").strip()).strip("_").lower()
    return base or "unnamed"


def _all_known_macs(cfg):
    """Walk the on-disk devices.yaml dict and yield every MAC that a parent
    has classified, with its slot label. Used for duplicate detection.

    Format reminder: family.<kid>.personal_devices is a LIST of dicts
    (each has name + mac), top-level shared_devices is a DICT of slug
    -> dict, screens is a DICT of slug -> { macs: [list] }."""
    macs = {}
    for fam_key, fam in (cfg.get("family") or {}).items():
        for i, dev in enumerate(fam.get("personal_devices") or []):
            m = (dev or {}).get("mac")
            if m:
                macs[m.upper()] = f"family.{fam_key}.personal_devices[{i}]"
    for slug, dev in (cfg.get("shared_devices") or {}).items():
        m = (dev or {}).get("mac")
        if m:
            macs[m.upper()] = f"shared_devices.{slug}"
    for slug, scr in (cfg.get("screens") or {}).items():
        for m in (scr or {}).get("macs") or []:
            if m:
                macs[m.upper()] = f"screens.{slug}"
    return macs


# --- GET /screen/devices/classify?name=...&mac=... ---------------------------
#
# Pre-flight for the UI: lets the front-end show the parent the live
# classification preview as they type the name, plus a duplicate-MAC
# check. Read-only — no yaml mutation. Returns:
#   { category, owner_required, label, duplicate_at?: str }

async def handle_screen_devices_classify(request):
    """GET /screen/devices/classify?name=...&mac=..."""
    name = request.rel_url.query.get("name", "")
    mac_raw = request.rel_url.query.get("mac", "")
    category, owner_req, label = _classify_device_from_name(name)
    response = {
        "category": category,
        "owner_required": owner_req,
        "label": label,
    }
    if mac_raw:
        normalized = _normalize_mac(mac_raw)
        if normalized:
            try:
                on_disk = yaml.safe_load(DEVICES_PATH.read_text()) or {}
                existing = _all_known_macs(on_disk).get(normalized)
                if existing:
                    response["duplicate_at"] = existing
            except Exception as e:
                log.warning(f"classify: duplicate check failed: {e}")
        else:
            response["mac_invalid"] = True
    return web.json_response(response)


# --- POST /screen/devices/add -----------------------------------------------
#
# Body:
#   name:     required, 1-60 chars, used to derive the YAML slug + classify
#   mac:      required, AA:BB:CC:DD:EE:FF format (accepts hyphens too)
#   child:    required iff category==personal AND there's >1 child
#   category: optional override — must be one of {screen, shared, personal}
#
# Returns 200 with the slug + slot + classification reason on success.
# Returns 409 with the existing slot on duplicate-MAC.
# Returns 400 on validation failure with a message in plain words.

async def handle_screen_devices_add(request):
    """POST /screen/devices/add"""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"error": "body must be a JSON object"}, status=400)

    name = (data.get("name") or "").strip()
    if not name or len(name) > 60:
        return web.json_response(
            {"error": "name required (1-60 characters)"},
            status=400,
        )
    mac = _normalize_mac(data.get("mac", ""))
    if mac is None:
        return web.json_response(
            {"error": "MAC required in AA:BB:CC:DD:EE:FF format"},
            status=400,
        )

    auto_cat, owner_req, label = _classify_device_from_name(name)
    category = (data.get("category") or auto_cat).strip().lower()
    if category not in ("screen", "shared", "personal"):
        return web.json_response(
            {"error": f"category must be screen, shared, or personal (got: {category!r})"},
            status=400,
        )
    override = data.get("category") and data["category"] != auto_cat

    child = (data.get("child") or "").strip()

    # Validate child existence for personal devices.
    on_disk = yaml.safe_load(DEVICES_PATH.read_text()) or {}
    family = on_disk.get("family") or {}
    if category == "personal":
        if not child:
            if len(family) == 1:
                child = next(iter(family.keys()))
            else:
                return web.json_response(
                    {
                        "error": "personal devices need an owner",
                        "valid_children": sorted(family.keys()),
                    },
                    status=400,
                )
        if child not in family:
            return web.json_response(
                {
                    "error": f"unknown child: {child!r}",
                    "valid_children": sorted(family.keys()),
                },
                status=400,
            )

    # Duplicate-MAC detection across every slot.
    existing_slot = _all_known_macs(on_disk).get(mac)
    if existing_slot:
        return web.json_response(
            {
                "error": "this MAC is already assigned",
                "existing_slot": existing_slot,
            },
            status=409,
        )

    slug = _slugify_for_yaml(name)

    def mutate(cfg):
        nonlocal slug
        if category == "personal":
            fam = cfg.setdefault("family", {})
            kid = fam.setdefault(child, {})
            # personal_devices is a LIST of {name, mac} dicts in the
            # canonical devices.yaml shape.
            personal = kid.setdefault("personal_devices", [])
            if not isinstance(personal, list):
                # Defensive: if somehow it's a dict, normalize to list.
                personal = [v for v in personal.values()] if isinstance(personal, dict) else []
                kid["personal_devices"] = personal
            personal.append({"name": name, "mac": mac})
            slug = f"{child}_personal[{len(personal) - 1}]"
            return {"op": "add_personal", "slug": slug, "child": child,
                    "mac": mac, "name": name,
                    "classification_reason": label,
                    "category_overridden": override}
        if category == "shared":
            shared = cfg.setdefault("shared_devices", {})
            original = slug
            i = 2
            while slug in shared:
                slug = f"{original}_{i}"
                i += 1
            shared[slug] = {"name": name, "mac": mac}
            return {"op": "add_shared", "slug": slug, "mac": mac, "name": name,
                    "classification_reason": label,
                    "category_overridden": override}
        # category == screen
        screens = cfg.setdefault("screens", {})
        original = slug
        i = 2
        while slug in screens:
            slug = f"{original}_{i}"
            i += 1
        screens[slug] = {
            "name": name,
            "macs": [mac],
            "schedule": {"study_mode": {"enabled": False, "curfew": "21:00", "wake": "07:00"}},
        }
        return {"op": "add_screen", "slug": slug, "mac": mac, "name": name,
                "classification_reason": label,
                "category_overridden": override}

    try:
        result = _apply_devices_yaml_change(mutate, op=f"add_{category}")
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception as e:
        log.exception("add device failed")
        return web.json_response({"error": f"internal error: {e}"}, status=500)

    return web.json_response({
        "success": True,
        "category": category,
        "slug": result["summary"]["slug"],
        "snapshot": result["snapshot_path"],
        "classification_reason": label,
        "category_overridden": override,
    })


# --- DELETE /screen/devices/{mac} -------------------------------------------
#
# Symmetric undo path. Removes the device from whichever slot owns it; if
# the MAC sits inside a screen's `macs` list, it's pulled from that list
# (the screen itself stays in case there are other MACs).

async def handle_screen_devices_remove(request):
    """DELETE /screen/devices/{mac}"""
    mac = _normalize_mac(request.match_info.get("mac", ""))
    if mac is None:
        return web.json_response(
            {"error": "MAC required in AA:BB:CC:DD:EE:FF format"},
            status=400,
        )

    on_disk = yaml.safe_load(DEVICES_PATH.read_text()) or {}
    slot = _all_known_macs(on_disk).get(mac)
    if not slot:
        return web.json_response(
            {"error": "MAC not found in any slot", "mac": mac},
            status=404,
        )

    def mutate(cfg):
        if slot.startswith("family."):
            # slot is "family.<kid>.personal_devices[N]" — find by MAC
            # rather than parsing the index (indices shift after deletes).
            parts = slot.split(".", 2)
            fam_key = parts[1]
            personal = (cfg["family"][fam_key].get("personal_devices") or [])
            new_list = [d for d in personal if (d.get("mac") or "").upper() != mac]
            cfg["family"][fam_key]["personal_devices"] = new_list
            return {"op": "remove_personal", "from": slot, "mac": mac,
                    "remaining_devices": len(new_list)}
        if slot.startswith("shared_devices."):
            slug = slot.split(".", 1)[1]
            del cfg["shared_devices"][slug]
            return {"op": "remove_shared", "from": slot, "mac": mac}
        if slot.startswith("screens."):
            slug = slot.split(".", 1)[1]
            scr = cfg["screens"][slug]
            macs = list(scr.get("macs") or [])
            macs = [m for m in macs if m.upper() != mac]
            scr["macs"] = macs
            return {"op": "remove_from_screen", "from": slot, "mac": mac,
                    "remaining_macs": len(macs)}
        raise RuntimeError(f"unhandled slot path: {slot}")

    try:
        result = _apply_devices_yaml_change(mutate, op="remove_device")
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception as e:
        log.exception("remove device failed")
        return web.json_response({"error": f"internal error: {e}"}, status=500)

    return web.json_response({
        "success": True,
        "removed_from": slot,
        "snapshot": result["snapshot_path"],
    })


# --- Holidays.yaml editor ---------------------------------------------------
#
# Format on disk:
#   holidays:
#     - name: "Congé de Noël"
#       start: "2025-12-23"
#       end:   "2026-01-06"     # optional; single-day holidays omit end
#
# Same security model as devices: ruamel round-trip, atomic write, audit.

# v4 fix: the editors below operate on HOLIDAYS_PATH — the SAME file
# _load_holidays() reads (~/.sanctum/screen-time/holidays.yaml). v3 kept a
# second constant pointing at the repo checkout, so a POSTed holiday was
# written where enforcement never looked.
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _apply_holidays_text_edit(edit_fn, *, op):
    """Text-level edit pipeline for holidays.yaml — replaces the ruamel
    round-trip helper. Why text-level: ruamel re-indented the operator's
    `  - name:` style (2-space sequence offset) to `- name:` (0-offset),
    which yaml.safe_load accepts but the operator notices. Text-level
    edits preserve the original style byte-for-byte and ONLY change the
    lines being added or removed.

    `edit_fn(text, on_disk_cfg) -> (new_text, summary)`:
        - text:         the original file text.
        - on_disk_cfg:  yaml.safe_load(text) for validation/dedup logic.
        - returns the modified text + a summary dict.
        - Raises ValueError to abort (caller → HTTP 400).

    Guarantees identical to _apply_devices_yaml_change: snapshot before
    write, atomic rename, yaml.safe_load post-validation to detect the
    edit-fn producing malformed YAML, audit log.
    """
    if not HOLIDAYS_PATH.exists():
        raise RuntimeError(f"holidays.yaml not found at {HOLIDAYS_PATH}")

    safe_op = re.sub(r"[^A-Za-z0-9_.-]", "_", str(op))[:64] or "edit"
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    snapshot = HOLIDAYS_PATH.parent / f"{HOLIDAYS_PATH.name}.bak-{safe_op}-{ts}"
    if snapshot.is_symlink():
        raise RuntimeError(f"refusing symlinked snapshot path: {snapshot}")
    shutil.copy2(HOLIDAYS_PATH, snapshot)
    try:
        os.chmod(snapshot, 0o600)
    except OSError:
        pass

    text = HOLIDAYS_PATH.read_text()
    on_disk_cfg = yaml.safe_load(text) or {"holidays": []}

    new_text, summary = edit_fn(text, on_disk_cfg)

    # Validate: the post-edit text must parse + give a structurally
    # well-formed holidays document. If parse fails or the structure
    # is malformed, refuse the write — the snapshot is preserved.
    try:
        reread = yaml.safe_load(new_text)
    except yaml.YAMLError as e:
        raise RuntimeError(f"text edit produced invalid YAML: {e} (snapshot {snapshot})")
    if not isinstance(reread, dict) or not isinstance(reread.get("holidays"), list):
        raise RuntimeError(f"text edit corrupted document shape (snapshot {snapshot})")

    tmp = HOLIDAYS_PATH.with_suffix(HOLIDAYS_PATH.suffix + ".tmp")
    tmp.write_text(new_text)
    # Same symlink-aware replace as _apply_devices_yaml_change above.
    tmp.replace(HOLIDAYS_PATH.resolve())
    _log_yaml_change(f"holidays.{op}", summary, snapshot)
    return {"snapshot_path": str(snapshot), "summary": summary}


def _detect_holidays_indent(text):
    """Return the column position of the `-` for the first holiday entry,
    so new entries match the operator's style. Defaults to 2 (the
    canonical Quebec-school-calendar style)."""
    for line in text.splitlines():
        m = re.match(r"^(\s*)-\s+name:", line)
        if m:
            return len(m.group(1))
    return 2  # default to the operator's preferred style


def _quote_holiday_name(name):
    """Quote the name the same way the existing file does: double-quoted
    with embedded apostrophes left as-is (YAML allows that), so the diff
    against the operator's style stays minimal."""
    if '"' in name:
        # Operator-authored names don't contain double-quotes in practice;
        # fall back to single-quoted with internal `''` escaping.
        return "'" + name.replace("'", "''") + "'"
    return '"' + name + '"'


async def handle_screen_holidays_list(request):
    """GET /screen/holidays — list every holiday currently configured.
    Read-only; the same guard as the rest of /screen/*."""
    try:
        on_disk = yaml.safe_load(HOLIDAYS_PATH.read_text()) or {}
        return web.json_response({
            "holidays": on_disk.get("holidays") or [],
            "path": str(HOLIDAYS_PATH),
        })
    except Exception as e:
        return web.json_response({"error": f"failed to read holidays: {e}"}, status=500)


async def handle_screen_holidays_add(request):
    """POST /screen/holidays — add {name, start, end?, kind?}."""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    name = (data.get("name") or "").strip()
    start = (data.get("start") or "").strip()
    end = (data.get("end") or "").strip() or None
    kind = (data.get("kind") or "").strip().lower() or None
    if not name or len(name) > 80:
        return web.json_response({"error": "name required (1-80 characters)"}, status=400)
    if kind is not None and kind not in ("holiday", "exam"):
        return web.json_response(
            {"error": "kind must be 'holiday' or 'exam'"},
            status=400,
        )
    if not _DATE_RE.match(start):
        return web.json_response(
            {"error": "start date required in YYYY-MM-DD format"},
            status=400,
        )
    try:
        _real_datetime.strptime(start, "%Y-%m-%d")
    except ValueError:
        return web.json_response(
            {"error": f"invalid calendar start date: {start}"},
            status=400,
        )
    if end and not _DATE_RE.match(end):
        return web.json_response(
            {"error": "end date must be in YYYY-MM-DD format (or omitted for single-day)"},
            status=400,
        )
    if end:
        try:
            _real_datetime.strptime(end, "%Y-%m-%d")
        except ValueError:
            return web.json_response(
                {"error": f"invalid calendar end date: {end}"},
                status=400,
            )
    if end and end < start:
        return web.json_response({"error": "end date is before start date"}, status=400)

    # Duplicate-name detection (case-insensitive).
    on_disk = yaml.safe_load(HOLIDAYS_PATH.read_text()) or {}
    existing = [h.get("name", "") for h in (on_disk.get("holidays") or [])]
    if any(e.casefold() == name.casefold() for e in existing):
        return web.json_response(
            {"error": f"a holiday named {name!r} already exists"},
            status=409,
        )

    def edit(text, on_disk_cfg):
        indent = _detect_holidays_indent(text)
        pad = " " * indent
        inner_pad = " " * (indent + 2)
        name_q = _quote_holiday_name(name)
        new_block = [f'{pad}- name: {name_q}',
                     f'{inner_pad}start: "{start}"']
        if end:
            new_block.append(f'{inner_pad}end: "{end}"')
        if kind == "exam":
            new_block.append(f'{inner_pad}kind: "exam"')
        new_block_str = "\n".join(new_block) + "\n"

        # Locate the last existing holiday entry and append after its block.
        # Strategy: find every line that starts a holiday entry (the `- name:`
        # at column `indent`), and the SECTION END (next blank line or
        # non-holiday-indent line).
        lines = text.splitlines(keepends=True)
        last_entry_end = None
        in_holidays = False
        for i, line in enumerate(lines):
            stripped = line.rstrip("\n")
            if re.match(r"^holidays\s*:\s*$", stripped):
                in_holidays = True
                continue
            if in_holidays:
                # End of holidays block: top-level key (column 0, not `-`)
                # OR a clearly out-of-section line.
                if stripped and not stripped.startswith(" ") and not stripped.startswith("-"):
                    break
                if re.match(r"^\s*\S", stripped):
                    last_entry_end = i + 1  # right after this line

        if last_entry_end is None:
            # Empty holidays list or no holidays key — append at end of file
            # with a `holidays:` header if needed.
            if "holidays:" not in text:
                trailing_nl = "" if text.endswith("\n") else "\n"
                new_text = text + trailing_nl + "holidays:\n" + new_block_str
            else:
                # `holidays:` exists but no entries — append after that key.
                new_text = re.sub(
                    r"(^holidays\s*:\s*(\[\s*\])?\s*$)",
                    r"holidays:\n" + new_block_str.rstrip("\n"),
                    text, count=1, flags=re.MULTILINE,
                )
        else:
            new_text = "".join(lines[:last_entry_end]) + new_block_str + "".join(lines[last_entry_end:])

        summary = {"op": "add", "name": name, "start": start, "end": end}
        if kind == "exam":
            summary["kind"] = "exam"
        return new_text, summary

    try:
        result = _apply_holidays_text_edit(edit, op="add")
    except Exception as e:
        log.exception("add holiday failed")
        return web.json_response({"error": f"internal error: {e}"}, status=500)

    # Hot-reload the in-memory cache so subsequent curfew checks pick up the
    # new holiday without waiting for force-flow restart.
    try:
        _load_holidays()
    except Exception as e:
        log.warning(f"holiday cache reload failed: {e}")

    return web.json_response({
        "success": True,
        "added": result["summary"],
        "snapshot": result["snapshot_path"],
    })


async def handle_screen_holidays_remove(request):
    """DELETE /screen/holidays/{name} — name is URL-encoded."""
    from urllib.parse import unquote
    name = unquote(request.match_info.get("name", "")).strip()
    if not name:
        return web.json_response({"error": "name required"}, status=400)
    on_disk = yaml.safe_load(HOLIDAYS_PATH.read_text()) or {}
    holidays = on_disk.get("holidays") or []
    if not any(h.get("name", "").casefold() == name.casefold() for h in holidays):
        return web.json_response(
            {"error": f"no holiday named {name!r}"},
            status=404,
        )

    def _parse_entry_name(line: str, indent: int):
        prefix = " " * indent
        m = re.match(r"^" + prefix + r"-\s+name:\s*(?P<raw>.+?)\s*$", line)
        if not m:
            return None
        try:
            val = yaml.safe_load(m.group("raw"))
        except yaml.YAMLError:
            return None
        return str(val).strip() if isinstance(val, str) else None

    def edit(text, on_disk_cfg):
        indent = _detect_holidays_indent(text)
        lines = text.splitlines(keepends=True)
        out = []
        removed = 0
        i = 0
        name_lc = name.casefold()
        while i < len(lines):
            parsed_name = _parse_entry_name(lines[i].rstrip("\n"), indent)
            if parsed_name is not None and parsed_name.casefold() == name_lc:
                # Found the entry. Skip its lines: the `- name:` line plus
                # every subsequent indented continuation line (start, end,
                # any other keys) until the next `- name:` or de-indent.
                j = i + 1
                continuation_indent = indent + 2
                while j < len(lines):
                    nxt = lines[j].rstrip("\n")
                    if not nxt.strip():
                        # Blank line within block — keep going only if the
                        # NEXT non-blank line is still part of this entry.
                        j += 1
                        continue
                    # Continuation: indented strictly more than `- name:` level.
                    leading = len(nxt) - len(nxt.lstrip(" "))
                    if leading >= continuation_indent:
                        j += 1
                    else:
                        break
                removed += 1
                i = j
            else:
                out.append(lines[i])
                i += 1
        return "".join(out), {"op": "remove", "name": name, "removed": removed}

    try:
        result = _apply_holidays_text_edit(edit, op="remove")
    except Exception as e:
        log.exception("remove holiday failed")
        return web.json_response({"error": f"internal error: {e}"}, status=500)

    try:
        _load_holidays()
    except Exception as e:
        log.warning(f"holiday cache reload failed: {e}")

    return web.json_response({
        "success": True,
        "removed": result["summary"],
        "snapshot": result["snapshot_path"],
    })


# ── Security: authenticate the /screen/* control plane ────────────────
# The program binds 127.0.0.1:4077, until you change --host. What reaches this
# API from elsewhere comes
# through a proxy that terminates on our loopback, for example Tailscale
# Serve or a TLS terminator. So a child on the home Wi-Fi can open a
# connection. We gate every /screen/* route with a POSITIVE auth check — a
# genuine on-box caller is trusted, every other peer must present the parent
# control token. A loopback socket peer is not by itself proof of an on-box
# caller: both proxies stamp X-Forwarded-For, and loopback-plus-forwarding-
# header is read as REMOTE (_request_is_local). Fail closed: if no token is
# configured, remote access is refused outright (the kid cannot mutate, and the
# family roster is not disclosed). Reads are gated too: GET /screen/status etc.
# leak children's names + device MACs + schedules.
SCREEN_CONTROL_TOKEN_FILE = Path.home() / ".sanctum" / "secrets" / "screen-control-token"
def _resolve_self_ips():
    """This host's own IP addresses — a process ON this box may reach force-flow
    via the host's LAN/Tailscale/bridge IP rather than 127.0.0.1 (cron jobs,
    sentinels, HomeAssistant, tools using the discovery resolver). Those source
    IPs are still 'self': an off-box peer cannot forge the host's own IP as its
    TCP source (it could not complete the handshake), so exempting them is safe.

    Union of (1) the current primary outbound IP — tracks the live Wi-Fi/subnet,
    so it follows a change of network — and (2) the resolver-declared lan/ts/
    bridge IPs for this host. No hardcoded literals; empty on a host without the
    resolver, in which case only true loopback is exempt.
    """
    ips = set()
    try:
        sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sk.connect(("10.255.255.255", 1))  # no packets sent; just sets local addr
            ips.add(sk.getsockname()[0])
        finally:
            sk.close()
    except OSError:
        pass
    try:
        ep = json.loads((Path.home() / ".sanctum" / "endpoints.json").read_text(encoding="utf-8"))
        entry = (ep.get("hosts") or {}).get(socket.gethostname().split(".")[0]) or {}
        for key in ("lan_ip", "ts_ip", "bridge_ip"):
            val = entry.get(key)
            if isinstance(val, str) and val.strip():
                ips.add(val.strip())
    except (OSError, ValueError, AttributeError):
        pass
    return frozenset(ips)


_SELF_IPS = _resolve_self_ips()


def _resolve_self_macs():
    """All interface MACs of the host running enforcement (uppercased).

    Used as an UNBLOCKABLE floor in _block_mac: mac-pausing the enforcement
    host severs Sanctum from the Firewalla and is unrecoverable remotely.
    """
    import re as _re
    import subprocess as _sp
    macs: set[str] = set()
    try:
        # launchd PATH for the sanctum daemon is often /usr/bin:/bin — ifconfig
        # lives in /sbin. A PATH miss leaves _SELF_MACS empty, and then
        # nothing protects this host from its own block.
        ifconfig = "/sbin/ifconfig" if Path("/sbin/ifconfig").exists() else "ifconfig"
        out = _sp.run([ifconfig], capture_output=True, text=True, timeout=5).stdout
        for m in _re.finditer(r"ether ([0-9a-f]{2}(?::[0-9a-f]{2}){5})", out):
            macs.add(m.group(1).upper())
    except Exception:
        pass
    return frozenset(macs)


_SELF_MACS = _resolve_self_macs()


def _is_loopback_peer(remote):
    """True iff the request peer is this host itself (an on-box process).

    request.remote is the kernel-validated socket peer (never header-derived),
    so this only ever sees real IP literals. Self = loopback (127.0.0.0/8, ::1,
    v4-mapped-v6 loopback) OR one of this host's own IPs (see _resolve_self_ips,
    which covers a self-call via the LAN/Tailscale/bridge address). Exact/segment
    matches so a crafted string like '::1abc' cannot slip a loose prefix test.
    """
    if not remote:
        return False
    if remote == "::1" or remote.startswith("127.") or remote.startswith("::ffff:127."):
        return True
    bare = remote[7:] if remote.startswith("::ffff:") else remote
    return bare in _SELF_IPS


# Tailscale Serve in HTTP mode reaches this app from 127.0.0.1 but adds these
# headers. A raw TCP forward adds none: behind one, every tailnet device would
# look like an on-box process and need no token. Any of them on a
# loopback connection means the real caller is elsewhere; a local process that
# forges one only makes itself stricter.
_FORWARDING_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "Forwarded")


def _forwarded_client(request):
    """The proxied caller's address when a forwarding header is present, else None.

    The rightmost X-Forwarded-For hop is the one our proxy appended; hops to its
    left are client-supplied. 'unknown' when no address parses, so the request
    is still treated as remote."""
    headers = getattr(request, "headers", None) or {}
    if not any(h in headers for h in _FORWARDING_HEADERS):
        return None
    hops = [h.strip() for h in headers.get("X-Forwarded-For", "").split(",") if h.strip()]
    return hops[-1] if hops else "unknown"


def _request_is_local(request):
    """A genuine on-box caller: loopback/self socket peer AND not proxied."""
    if _forwarded_client(request) is not None:
        return False
    try:
        sk = request.transport.get_extra_info('socket')
        if sk and getattr(sk, 'family', None) == socket.AF_UNIX:
            return True
    except Exception:
        pass
    return _is_loopback_peer(request.remote)


def _request_peer(request):
    """Identity for rate limiting and logs — the proxied client when forwarded."""
    return _forwarded_client(request) or request.remote


def _get_screen_control_token():
    """Parent control token: env override, then the secrets file (O_NOFOLLOW). '' when unset."""
    tok = os.environ.get("SCREEN_CONTROL_TOKEN", "").strip()
    if tok:
        return tok
    try:
        return _read_text_nofollow(Path(SCREEN_CONTROL_TOKEN_FILE), encoding="utf-8").strip()
    except (OSError, ValueError):
        # OSError: missing/unreadable/symlink. ValueError: non-UTF-8 token file
        # (UnicodeDecodeError). Either way, treat as "no token configured".
        return ""


SCREEN_KID_TOKEN_DIR = Path.home() / ".sanctum" / "secrets"


def _kid_tokens():
    """Map of read-only KID token -> member. A kid token is a SCOPED, read-only
    credential: it authorizes GET /screen/limits for ONE member and nothing else
    (it cannot mutate, cannot read the roster, cannot see a sibling). Source: a
    per-member `limits_token` in devices.yaml family config (the testable
    source), plus optional secrets files ~/.sanctum/secrets/screen-kid-token-
    <member>. Empty map when none configured."""
    out = {}
    for member, info in (_cfg("family") or {}).items():
        if (info or {}).get("role") != "child":
            continue
        tok = str((info or {}).get("limits_token") or "").strip()
        if tok:
            out[tok] = member
        if not re.match(r"^[A-Za-z0-9_-]+$", str(member)):
            continue
        try:
            ftok = _read_text_nofollow(
                SCREEN_KID_TOKEN_DIR / f"screen-kid-token-{member}", encoding="utf-8"
            ).strip()
            if ftok:
                out[ftok] = member
        except (OSError, ValueError):
            pass
    return out


def _resolve_kid_token_member(request):
    """The member a presented read-only kid token authorizes, or None. The token
    rides the bearer Authorization header (or X-Screen-Kid-Token). Constant-time
    compare against every configured kid token."""
    provided = request.headers.get("Authorization", "")
    if provided.startswith("Bearer "):
        provided = provided[7:].strip()
    if not provided:
        provided = request.headers.get("X-Screen-Kid-Token", "").strip()
    if not provided:
        return None
    matched = None
    for tok, member in _kid_tokens().items():
        if hmac.compare_digest(provided, tok):
            matched = member
    return matched


_LOCAL_HOSTNAMES = frozenset(
    h for h in (
        socket.gethostname().lower(),
        socket.gethostname().split(".")[0].lower(),
    ) if h
)


def _is_trusted_local_host(host: str) -> bool:
    """True iff `host` is a loopback, self-IP, local mDNS, tailnet, or local hostname."""
    h = (host or "").strip().lower()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if not h:
        return False
    if h in ("localhost", "::1") or h.startswith("127.") or h in _SELF_IPS:
        return True
    if h in _LOCAL_HOSTNAMES or h.endswith(".local") or h.endswith(".ts.net"):
        return True
    return False


def _local_host_header_ok(request) -> bool:
    """Defend tokenless loopback endpoints against DNS-rebinding attacks.

    A rebinding page at `http://rebind.attacker.com:4077` connects to 127.0.0.1
    from the victim's own browser with no forwarding headers, so socket peer is
    127.0.0.1 — but the browser sends `Host: rebind.attacker.com:4077`.
    """
    headers = getattr(request, "headers", None) or {}
    raw_host = (headers.get("Host") or "").strip()
    if not raw_host:
        return True
    if any(ch in raw_host for ch in ("@", "/", "\\", " ", "\t", "\r", "\n")):
        return False
    if raw_host.startswith("["):
        end = raw_host.find("]")
        if end == -1:
            return False
        host = raw_host[1:end]
    else:
        host = raw_host.split(":", 1)[0]
    return _is_trusted_local_host(host)


def _local_browser_origin_ok(request) -> bool:
    """Defend tokenless loopback endpoints against cross-origin browser CSRF.

    Any webpage open in Safari/Chrome/Firefox on this Mac can issue a simple
    cross-origin POST (`mode: 'no-cors'`, `Content-Type: text/plain`) to
    `http://127.0.0.1:4077/screen/*` with no CORS preflight. The browser attaches
    `Origin` (and `Sec-Fetch-Site: cross-site`); local daemons/CLIs send neither.
    """
    headers = getattr(request, "headers", None) or {}
    origin = (headers.get("Origin") or "").strip()
    sec_site = (headers.get("Sec-Fetch-Site") or "").strip().lower()
    if origin:
        low = origin.lower()
        if low == "file://" or low.startswith(("app://", "capacitor://", "ionic://")):
            return True
        if low == "null":
            return False
        try:
            parsed = urlparse(origin)
        except ValueError:
            return False
        if parsed.scheme not in ("http", "https"):
            return False
        if parsed.username or parsed.password or not parsed.hostname:
            return False
        return _is_trusted_local_host(parsed.hostname)
    if sec_site == "cross-site":
        return False
    return True


def _local_request_trusted_context(request) -> tuple[bool, str]:
    """Verify Host and Origin/Sec-Fetch-Site for tokenless local requests."""
    if not _local_host_header_ok(request):
        return False, "invalid_host_header"
    if not _local_browser_origin_ok(request):
        return False, "cross_origin_forbidden"
    return True, ""


def _screen_request_authorized(request):
    """Authorized iff the request carries the bearer token OR is a trusted local call.

    Constant-time token compare; no token configured → only trusted loopback allowed.
    """
    if _screen_has_parent_control_token(request):
        return True
    if _request_is_local(request):
        ok_ctx, _ = _local_request_trusted_context(request)
        return ok_ctx
    return False


# ── Parent unlock gate for interactive /screen/* writes ───────────────────
# When ~/.sanctum/secrets/parent-unlock-policy.json has enabled=true, browser-
# like callers (Electron Holocron, Safari/Chrome on this box) must hold an
# open parent-unlock session before POST/DELETE. Daemon/cron callers (no
# Origin, no browser/Electron UA) keep working on loopback without a session.
# Parent control bearer always bypasses — scripts that present the token are
# intentional operators.
_PARENT_UNLOCK_POLICY = Path.home() / ".sanctum" / "secrets" / "parent-unlock-policy.json"
_PARENT_UNLOCK_STATE = Path.home() / ".sanctum" / "state" / "parent-unlock-state.json"
_PARENT_UNLOCK_MAX_TTL_S = 86400  # hard ceiling (24h) — rejects inf / year-2099 tampering


def _parent_unlock_enabled():
    p = Path(_PARENT_UNLOCK_POLICY)
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return False
    except OSError as exc:
        log.warning("parent_unlock_policy stat failed (%s) — failing closed", exc)
        return True
    # Policy file exists on disk: symlinks, world-writable perms, or corrupt JSON
    # MUST fail closed (True) so file tampering cannot disable the unlock gate.
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or (st.st_mode & 0o002) != 0:
        log.warning("parent_unlock_policy unsafe mode/symlink (%s) — failing closed", p)
        return True
    try:
        data = json.loads(_read_text_nofollow(p, encoding="utf-8"))
        if not isinstance(data, dict):
            log.warning("parent_unlock_policy non-object JSON (%s) — failing closed", p)
            return True
        return bool(data.get("enabled"))
    except (OSError, ValueError, TypeError) as exc:
        log.warning("parent_unlock_policy parse failed (%s) — failing closed", exc)
        return True


def _parent_unlock_session_open():
    """True when shared unlocked_until is finite, bounded, and in the future."""
    s = Path(_PARENT_UNLOCK_STATE)
    try:
        st = os.lstat(s)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            log.warning("parent_unlock_state symlink/non-regular refused: %s", s)
            return False
        if (st.st_mode & 0o002) != 0:
            log.warning("parent_unlock_state world-writable refused: %s", s)
            return False
        data = json.loads(_read_text_nofollow(s, encoding="utf-8"))
        if not isinstance(data, dict):
            return False
        until = float(data.get("unlocked_until") or 0)
        if not math.isfinite(until):
            return False
        now = time.time()
        return now < until <= (now + _PARENT_UNLOCK_MAX_TTL_S)
    except (OSError, ValueError, TypeError):
        return False


def _screen_has_parent_control_token(request):
    expected = _get_screen_control_token()
    if not expected:
        return False
    provided = request.headers.get("Authorization", "")
    if provided.startswith("Bearer "):
        provided = provided[7:].strip()
    return bool(provided) and hmac.compare_digest(provided, expected)


def _screen_looks_interactive(request):
    """Heuristic: browser/Electron UI vs daemon/cron.

    Daemons (ha-green-bridge, curl without UA polish) do not send Origin and
    do not claim to be Electron/Mozilla. Interactive UIs always do one of those.
    """
    if request.headers.get("Origin"):
        return True
    ua = (request.headers.get("User-Agent") or "").lower()
    if "electron" in ua or "mozilla" in ua or "chrome" in ua or "safari" in ua:
        return True
    # Sec-Fetch-* is browser-only
    if request.headers.get("Sec-Fetch-Site") or request.headers.get("Sec-Fetch-Mode"):
        return True
    return False


def _screen_parent_write_allowed(request):
    """When parent unlock is enabled, interactive writes need an open session
    (or the parent control bearer). Daemons and non-interactive loopback keep
    working. When unlock is disabled, always allow (auth already passed).
    """
    if not _parent_unlock_enabled():
        return True
    if _screen_has_parent_control_token(request):
        return True
    if not _screen_looks_interactive(request):
        return True
    return _parent_unlock_session_open()


# Origins allowed to call /screen/* from a BROWSER on this box. The Electron
# Holocron ships with webSecurity handling; this exists for the vite dev
# server + headless visual verification. Loopback-only origins — never a LAN
# origin here (the auth guard below stays the real gate for non-loopback).
_SCREEN_CORS_ORIGINS = {
    "http://127.0.0.1:3333",
    "http://localhost:3333",
}

def _screen_cors_headers(request):
    origin = request.headers.get("Origin", "")
    if origin in _SCREEN_CORS_ORIGINS:
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, Authorization",
            "Vary": "Origin",
        }
    return {}


@web.middleware
async def screen_cors(request, handler):
    """CORS for the local Holocron dev origins on /screen/* only."""
    if not request.path.startswith("/screen/"):
        return await handler(request)
    cors = _screen_cors_headers(request)
    if request.method == "OPTIONS" and cors:
        return web.Response(status=204, headers=cors)
    resp = await handler(request)
    if cors:
        resp.headers.update(cors)
    return resp


# ── v4 auth hardening: failed-auth rate limit ────────────────────────
# Per-peer-IP sliding window: more than AUTH_FAIL_MAX failed auths on
# /screen/* inside AUTH_FAIL_WINDOW_SECONDS trips an AUTH_LOCKOUT_SECONDS
# lockout for that IP. The lockout refuses WRONG tokens only: a right token
# still works. Loopback/self IPs are NEVER rate-limited:
# the engine, Holocron, and HA must be structurally unable to lock
# themselves out. In-proc state only (mirrors _bridge_cb): a restart clears
# it, which fails open — acceptable, the token itself is still required.
AUTH_FAIL_WINDOW_SECONDS = 60
AUTH_FAIL_MAX = 5
AUTH_LOCKOUT_SECONDS = 300
_auth_fail_log = {}   # peer ip -> deque of failure timestamps (time.time())
_auth_lockouts = {}   # peer ip -> lockout expiry (time.time())


def _auth_lockout_remaining(remote, now=None):
    """Seconds left in an active lockout for this peer (0.0 when clear).
    Expired entries are cleaned up on read."""
    now = time.time() if now is None else now
    until = _auth_lockouts.get(remote, 0.0)
    if until > now:
        return until - now
    if remote in _auth_lockouts:
        del _auth_lockouts[remote]
    return 0.0


def _auth_record_failure(remote, now=None):
    """Record a failed auth from a rate-limitable peer. Returns True when
    this failure trips the lockout (> AUTH_FAIL_MAX inside the window)."""
    now = time.time() if now is None else now
    window = _auth_fail_log.setdefault(remote, deque())
    window.append(now)
    while window and window[0] <= now - AUTH_FAIL_WINDOW_SECONDS:
        window.popleft()
    if len(window) > AUTH_FAIL_MAX:
        _auth_lockouts[remote] = now + AUTH_LOCKOUT_SECONDS
        del _auth_fail_log[remote]
        log.warning(
            f"screen auth rate limit: {remote} locked out for "
            f"{AUTH_LOCKOUT_SECONDS}s (> {AUTH_FAIL_MAX} failed auths in "
            f"{AUTH_FAIL_WINDOW_SECONDS}s)")
        return True
    return False


def _auth_presented_credential(request):
    """True when the caller actually PRESENTED something to authenticate with.

    The lockout exists to throttle GUESSING,
    and a request with no Authorization header at all has guessed nothing. This
    guard already draws that exact line one case over — a valid agent token used
    outside its scope is "not a brute-force guess" and deliberately never feeds
    the limiter, "an agent bug must not lock its LAN peer out". A client that
    forgot the header is the same kind of bug: a page that sends no token would
    lock the parent's own phone out of enforcement control for 300 s.

    Anything PRESENTED still counts — a wrong token, an empty `Bearer `, a
    `Basic` header, any non-empty value — because to guess you must offer a
    value. Verified before changing this: the token is read ONLY from the
    Authorization header (no query-param or cookie path exists), and the 401
    body is byte-identical for "no header" and "wrong token", so this
    distinction gives an attacker no oracle and costs nothing defensively.
    """
    return bool(request.headers.get("Authorization", "").strip())


def _auth_rate_limited_response(remote):
    remaining = int(_auth_lockouts.get(remote, 0.0) - time.time())
    retry_after = max(remaining, 1)
    return web.json_response(
        {"error": "rate_limited", "retry_after_seconds": retry_after},
        status=429, headers={"Retry-After": str(retry_after)})


# ── v4 audit trail: who did what, when, with which outcome ───────────


def _screen_request_actor(request):
    """Token identity for the audit trail: 'parent' (control token),
    'kid:<member>' (read-only kid token), 'agent:<device>' (paired device
    agent), 'loopback' (on-box caller with no token), else 'unknown'
    (unauthenticated attempt). Checked in that order so an on-box Holocron
    presenting the parent bearer audits as 'parent', not 'loopback'."""
    expected = _get_screen_control_token()
    provided = request.headers.get("Authorization", "")
    if provided.startswith("Bearer "):
        provided = provided[7:].strip()
    if expected and provided and hmac.compare_digest(provided, expected):
        return "parent"
    member = _resolve_kid_token_member(request)
    if member:
        return f"kid:{member}"
    agent_device = _resolve_agent_token_device(request)
    if agent_device:
        return f"agent:{agent_device}"
    if _request_is_local(request):
        return "loopback"
    forwarded = _forwarded_client(request)
    if forwarded:
        return f"forwarded:{forwarded}"
    return "unknown"


async def _audit_request_details(request):
    """(target, summary) for an audit row — best-effort peek at path params
    + JSON body. Reading the body here is safe even after the handler ran:
    aiohttp caches the payload, so request.json() is repeatable."""
    target = None
    for key in ("target", "child", "screen", "member", "mac", "name"):
        if key in request.match_info:
            target = request.match_info[key]
            break
    summary = None
    try:
        body = await request.json()
        summary = json.dumps(body, sort_keys=True, default=str)[:300]
        if target is None and isinstance(body, dict):
            for key in ("target", "who", "member", "child", "device", "mac"):
                val = body.get(key)
                if val:
                    target = val if isinstance(val, str) else json.dumps(val)
                    break
    except Exception:
        pass  # empty / non-JSON body — row still lands, just without summary
    return target, summary


async def _audit_mutation(request, status):
    """Write an audit_log row for a mutating (POST/DELETE) /screen/* request.
    Every mutation lands here — authorized, 401 and 429 alike (the refusals
    ARE the forensics). Fail-soft: an audit write failure never breaks the
    request it describes (same doctrine as _persist_block)."""
    if request.method not in ("POST", "DELETE"):
        return
    try:
        actor = _screen_request_actor(request)
        target, summary = await _audit_request_details(request)
        db = sqlite3.connect(str(DB_PATH))
        db.execute(
            "INSERT INTO audit_log (ts, actor, method, path, target, summary, status) "
            "VALUES (?,?,?,?,?,?,?)",
            (datetime.now().isoformat(), actor, request.method, request.path,
             target, summary, int(status)))
        db.commit()
        db.close()
    except Exception as e:
        log.error(f"audit_log write failed for {request.method} {request.path}: {e}")


@web.middleware
async def screen_auth_guard(request, handler):
    """Reject unauthenticated non-loopback access to the /screen/* control plane.

    Closes the LAN-kid bypass: a kid's phone is non-loopback with no token → 401,
    so it cannot lift a curfew, mint credit, rewrite a schedule, or read the
    family roster. Genuine on-box callers are exempt; a loopback connection that
    carries a forwarding header is a proxied remote caller (_forwarded_client).

    v4 hardening: repeated failed auths from one peer IP trip a 300s lockout
    (429 for a wrong token, never for a right one; loopback/self never limited),
    and every mutating request writes an audit_log row (see _audit_mutation).
    """
    if request.path == "/screen/liveness":
        # PII-free liveness probe (see handle_screen_liveness): the one
        # /screen/ route a token-less off-box pager must reach — never
        # auth-gated, never rate-limited.
        return await handler(request)
    if not request.path.startswith("/screen/"):
        return await handler(request)
    peer = _request_peer(request)
    rate_limitable = not _request_is_local(request)
    # A lockout throttles WRONG credentials; it never refuses a right one.
    # "Counting" and "refusing" are two knobs, not one. To refuse a right token
    # would shut a parent out for 5 minutes after a client bug. The defence
    # against guessing is the per-IP rate limit plus a long random token, not
    # the extra 300 s a successful guesser would have to wait.
    if (rate_limitable and _auth_lockout_remaining(peer) > 0
            and not _screen_request_authorized(request)):
        log.warning(
            f"screen_auth_guard: 429 {request.method} {request.path} from "
            f"{peer} (auth lockout active)")
        resp = _auth_rate_limited_response(peer)
        await _audit_mutation(request, resp.status)
        return resp
    if request.path == "/screen/agent/register":
        # The single-use pairing code IS the credential here — checked in the
        # handler (which feeds the same rate limiter on a bad code, so code
        # brute-force trips the lockout above exactly like token brute-force).
        # A bad code is the handler's 403, never the guard's 401.
        resp = await handler(request)
        await _audit_mutation(request, getattr(resp, "status", 200))
        return resp
    if request.path == "/screen/limits" and request.method == "GET":
        # Scoped read-only kid view: parent/loopback OR a valid read-only kid
        # token. The kid token is honoured ONLY for this one read route.
        if _screen_request_authorized(request) or _resolve_kid_token_member(request):
            return await handler(request)
        if (rate_limitable and _auth_presented_credential(request)
                and _auth_record_failure(peer)):
            return _auth_rate_limited_response(peer)
        log.warning(
            f"screen_auth_guard: 401 GET /screen/limits from {peer}")
        return web.json_response({"error": "unauthorized"}, status=401)
    if not _screen_request_authorized(request):
        agent_device = _resolve_agent_token_device(request)
        if agent_device:
            if request.path in _AGENT_TOKEN_PATHS:
                # Agent-scoped routes. Deliberately NOT audited: policy is a
                # GET, and beat is a 60s heartbeat — auditing every beat
                # would bury the parental-mutation forensics in telemetry.
                return await handler(request)
            # A VALID credential outside its scope is a misbehaving agent,
            # not a brute-force guess — 403, and it never feeds the rate
            # limiter (an agent bug must not lock its LAN peer out).
            log.warning(
                f"screen_auth_guard: 403 {request.method} {request.path} from "
                f"{peer} (agent token '{agent_device}' out of scope)")
            resp = web.json_response(
                {"error": "forbidden",
                 "detail": "agent tokens are valid only for "
                           "/screen/agent/policy and /screen/agent/beat"},
                status=403)
            await _audit_mutation(request, resp.status)
            return resp
        if _request_is_local(request):
            ok_ctx, ctx_err = _local_request_trusted_context(request)
            if not ok_ctx:
                log.warning(
                    f"screen_auth_guard: 403 {ctx_err} {request.method} "
                    f"{request.path} from {peer}"
                )
                resp = web.json_response({"error": ctx_err}, status=403)
                await _audit_mutation(request, resp.status)
                return resp
        if (rate_limitable and _auth_presented_credential(request)
                and _auth_record_failure(peer)):
            resp = _auth_rate_limited_response(peer)
        else:
            log.warning(
                f"screen_auth_guard: 401 {request.method} {request.path} from {peer}"
            )
            resp = web.json_response({"error": "unauthorized"}, status=401)
        await _audit_mutation(request, resp.status)
        return resp
    # Parent unlock: interactive POST/DELETE need an open unlock session
    # when policy is enabled (Holocron UI / browser). Daemon loopback + bearer
    # control token still pass. GETs stay open after normal auth.
    if request.method in ("POST", "DELETE", "PUT", "PATCH") and not _screen_parent_write_allowed(request):
        log.warning(
            f"screen_auth_guard: 403 parent_unlock_required "
            f"{request.method} {request.path} from {peer}"
        )
        resp = web.json_response(
            {
                "error": "parent_unlock_required",
                "detail": "Unlock with Touch ID or PIN in Holocron / Command Center",
            },
            status=403,
        )
        await _audit_mutation(request, resp.status)
        return resp
    resp = await handler(request)
    await _audit_mutation(request, getattr(resp, "status", 200))
    return resp


async def handle_screen_audit(request):
    """GET /screen/audit?days=7 — the mutation audit trail (parent/loopback).

    Returns the audit_log rows the guard wrote for POST/DELETE /screen/*
    requests. Gated by screen_auth_guard like every other /screen route; kid
    tokens are only honoured for GET /screen/limits, so off-box this is
    parent-token-only.
    """
    try:
        days = max(1, min(int(request.query.get("days", "7")), 90))
    except ValueError:
        days = 7
    since = (datetime.now() - timedelta(days=days)).isoformat()
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.row_factory = sqlite3.Row
        entries = [dict(r) for r in db.execute(
            "SELECT id, ts, actor, method, path, target, summary, status "
            "FROM audit_log WHERE ts > ? ORDER BY ts DESC, id DESC LIMIT 500",
            (since,)).fetchall()]
        db.close()
        return web.json_response({
            "period_days": days, "since": since,
            "entries": entries, "count": len(entries)})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)


# ── Agent API: device agents — pairing, register, policy, beat ───────────────
# The on-device rung: a Rust agent on a kid's PC pairs once via a
# parent-minted single-use code, then polls its policy and posts heartbeats
# with a per-device token. Token scoping is structural: an agent token
# authorizes ONLY _AGENT_TOKEN_PATHS (guard enforces), and only a sha256 of
# the token is ever stored (agent_devices table).

AGENT_PAIRING_TTL_SECONDS = 600
_AGENT_TOKEN_PATHS = ("/screen/agent/policy", "/screen/agent/beat")
_agent_pairing_codes = {}  # code -> {"device": str, "expires": time.time()}


def _agent_device_slug(name):
    """Slug a personal-device display name into an agent device id:
    "Jordan's PC" -> "jordans-pc". Lowercase, apostrophes dropped, every other
    non-alphanumeric run collapsed to one hyphen."""
    s = re.sub(r"['’]", "", str(name).lower())
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def _agent_resolve_device(device):
    """Resolve an agent device id to what it enforces, or None when unknown.

    Namespace (parents structurally unreachable — same doctrine as the Pause
    Button: only kid surfaces are enumerable):
      * a `role: child` family member name  -> the kid's whole policy surface
      * a screens key                       -> that screen
      * a slug of a child's personal-device name -> that one device, which
        inherits its OWNER's schedule/holds/budget

    Returns {"kind": "member"|"screen"|"personal", "target": hold/curfew
    target key, "member": owner (member/personal only), "info": schedule
    source dict, "device_entry": the personal-device dict (personal only)}.
    """
    if not device or not isinstance(device, str):
        return None
    family = _cfg("family")
    info = family.get(device)
    if info and info.get("role") == "child":
        return {"kind": "member", "target": device, "member": device,
                "info": info}
    scr = _cfg("screens").get(device)
    if scr:
        return {"kind": "screen", "target": device, "info": scr}
    for member, minfo in family.items():
        if (minfo or {}).get("role") != "child":
            continue
        for dev in (minfo or {}).get("personal_devices", []):
            if _agent_device_slug(dev.get("name", "")) == device:
                return {"kind": "personal", "target": member, "member": member,
                        "info": minfo, "device_entry": dev}
    return None


def _resolve_agent_token_device(request):
    """The device a presented agent token authorizes, or None. Compares the
    sha256 of the bearer against every stored hash (constant-time per row;
    the table is a handful of devices). Fail-closed: any DB trouble = None."""
    provided = request.headers.get("Authorization", "")
    if provided.startswith("Bearer "):
        provided = provided[7:].strip()
    if not provided:
        return None
    digest = hashlib.sha256(provided.encode("utf-8")).hexdigest()
    try:
        db = sqlite3.connect(str(DB_PATH))
        rows = db.execute(
            "SELECT device, token_sha256 FROM agent_devices").fetchall()
        db.close()
    except Exception as e:
        log.error(f"agent token lookup: {e}")
        return None
    for device, stored in rows:
        if stored and hmac.compare_digest(digest, stored):
            return device
    return None


def _purge_expired_pairing_codes(now=None):
    now = time.time() if now is None else now
    for code in [c for c, e in _agent_pairing_codes.items()
                 if e["expires"] <= now]:
        del _agent_pairing_codes[code]


async def handle_screen_agent_pairing(request):
    """POST /screen/agent/pairing {device} → {pairing_code, expires_in}.

    Parent-token route (guard-gated like every other /screen mutation). Mints
    a single-use, 10-minute code the agent installer exchanges for its
    long-lived device token via /screen/agent/register.
    """
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    device = (body or {}).get("device")
    if not _agent_resolve_device(device):
        return web.json_response(
            {"error": f"unknown device: {device!r} — pair a child member, "
                      "a screen key, or a personal-device slug"}, status=400)
    _purge_expired_pairing_codes()
    code = secrets.token_hex(8)
    _agent_pairing_codes[code] = {
        "device": device, "expires": time.time() + AGENT_PAIRING_TTL_SECONDS}
    log.info(f"agent pairing code minted for '{device}' "
             f"(ttl {AGENT_PAIRING_TTL_SECONDS}s)")
    return web.json_response({
        "device": device, "pairing_code": code,
        "expires_in": AGENT_PAIRING_TTL_SECONDS})


async def handle_screen_agent_register(request):
    """POST /screen/agent/register {pairing_code, device, platform} →
    {agent_token} (returned ONCE — only its sha256 is stored).

    The pairing code is the credential (guard passes this route through).
    Single-use ON PRESENTATION: a wrong-device or expired presentation burns
    the code too — a mistyped exchange means re-pairing, never a second shot
    at a live code. Bad codes feed the failed-auth rate limiter, so pairing
    brute-force from a LAN peer trips the same 300s lockout as token
    brute-force. Re-registering a device rotates its token (old sha replaced).
    """
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    code = (body or {}).get("pairing_code")
    device = (body or {}).get("device")

    def _refuse(reason):
        if not _request_is_local(request):
            _auth_record_failure(_request_peer(request))
        log.warning(f"agent register refused from {_request_peer(request)}: {reason}")
        return web.json_response({"error": "invalid pairing code"}, status=403)

    entry = _agent_pairing_codes.pop(code, None) if code else None
    if entry is None:
        return _refuse(f"unknown code for device {device!r}")
    if entry["expires"] <= time.time():
        return _refuse(f"expired code for device {device!r}")
    if entry["device"] != device:
        return _refuse(
            f"device mismatch (code for {entry['device']!r}, got {device!r})")
    platform = str((body or {}).get("platform") or "unknown")
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.execute(
            "INSERT OR REPLACE INTO agent_devices "
            "(device, platform, token_sha256, created_at, last_seen) "
            "VALUES (?,?,?,?,NULL)",
            (device, platform, digest, datetime.now().isoformat()))
        db.commit()
        db.close()
    except Exception as e:
        log.error(f"agent register DB ({device}): {e}")
        return web.json_response({"error": "storage failure"}, status=500)
    log.info(f"agent registered: device='{device}' platform='{platform}'")
    return web.json_response({"device": device, "agent_token": token})


def _compute_agent_policy(device, now=None):
    """Compute the full policy dict for one resolved agent device (or None)."""
    now = datetime.now() if now is None else now
    desc = _agent_resolve_device(device)
    if not desc:
        return None
    info = desc["info"]
    curfew, wake, _sched_type = _get_effective_schedule(info, now)
    mode = "allow"
    active_hold = None
    try:
        db = sqlite3.connect(str(DB_PATH))
        pin_holds = [
            h for h in holds.active_holds(db, now, target=desc["target"])
            if h.kind in ("manual", "pause")
        ]
        db.close()
        if pin_holds:
            # Prefer pause over manual if both exist; pick latest expiry.
            pin_holds.sort(
                key=lambda h: (h.kind == "pause", h.expires_at or ""),
                reverse=True,
            )
            active_hold = pin_holds[0]
    except Exception as e:
        log.error(f"agent policy hold check ({device}): {e}")
        if desc["target"] in _manual_blocks:
            active_hold = holds.Hold(
                target=desc["target"], kind="manual", reason="mirror",
                created_by="engine", created_at=now.isoformat(),
                expires_at=datetime.fromtimestamp(_next_wake_unix(info)).isoformat(),
            )
    pinned = active_hold is not None
    curfew_active = bool(curfew and wake) and _window_blocks(curfew, wake, now)
    entry = desc.get("device_entry") or {}
    warn_minutes = 0
    try:
        warn_minutes = int(entry.get("wind_down_minutes",
                                     info.get("wind_down_minutes", 0)) or 0)
    except (TypeError, ValueError):
        warn_minutes = 0
    # Same rule as personal-device enforcement: an unexpired member override
    # opens the curfew; a manual or pause hold still locks.
    grant_until = _overrides.get(desc["target"])
    if grant_until is not None and now >= grant_until:
        grant_until = None
    if pinned or (curfew_active and grant_until is None):
        mode = "lock"
    elif warn_minutes > 0 and curfew and wake:
        c_h, c_m = _parse_time(curfew)
        curfew_dt = now.replace(hour=c_h, minute=c_m, second=0, microsecond=0)
        if curfew_dt <= now:
            curfew_dt += timedelta(days=1)
        if (curfew_dt - now).total_seconds() <= warn_minutes * 60:
            mode = "warn"
    budget_remaining = None
    member = desc.get("member")
    if member:
        payload = _member_budget_payload(member, info, now=now)
        if payload:
            budget_remaining = payload["remaining_minutes"]
    if desc["kind"] == "personal":
        gated = list(entry.get("gated_processes", []) or [])
    elif desc["kind"] == "member":
        gated = [p for dev in info.get("personal_devices", [])
                 for p in (dev.get("gated_processes", []) or [])]
    else:
        gated = list(info.get("gated_processes", []) or [])
    body = {
        "device": device,
        "mode": mode,
        "curfew_at": _public_clock(curfew),
        "wake_at": _public_clock(wake),
        "warn_minutes": warn_minutes,
        "budget_remaining_minutes": budget_remaining,
        "gated_processes": gated,
        "server_time": now.isoformat(),
    }
    body.update(
        apple_screen.directive(
            mode,
            grant_until,
            hold_kind=active_hold.kind if active_hold else None,
            hold_expires_at=active_hold.expires_at if active_hold else None,
            curfew_at=_public_clock(curfew),
            wake_at=_public_clock(wake),
            reason=active_hold.reason if active_hold and active_hold.reason else None,
            now=now,
        )
    )
    return body


async def handle_screen_agent_policy(request):
    """GET /screen/agent/policy → the device's current directive.

    Device identity comes from the agent token; parent/loopback callers may
    instead name a device by `?device=` (debugging what an agent would see).
    Mode ladder: lock (active manual/pause hold on the device's target, or
    curfew active without an unexpired member override) > warn (inside the
    optional `wind_down_minutes` window before curfew) > allow. `server_time`
    is the authoritative clock — the agent trusts it over the local one.
    """
    device = _resolve_agent_token_device(request) or request.query.get("device")
    body = _compute_agent_policy(device)
    if body is None:
        return web.json_response(
            {"error": "no device (agent token or ?device= required)"},
            status=400)
    return web.json_response(body)


async def _apple_notify_targets(targets, action, *, expires_at=None, reason=None):
    """Best-effort APNs push to paired iOS agents affected by `targets`.

    Fail-soft: missing APNs credentials or Apple network hiccups never roll
    back Firewalla enforcement. Records `last_push_id` + `last_push_sent_at`
    when APNs accepts the alert so GET /screen/apple tracks confirmation.
    """
    target_set = set(targets or [])
    if not target_set:
        return []
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT d.device, d.token_sha256, a.apns_token, a.apns_env "
            "FROM agent_devices d "
            "LEFT JOIN apple_agent_state a ON a.device = d.device "
            "WHERE lower(COALESCE(d.platform, '')) = 'ios'"
        ).fetchall()
        db.close()
    except Exception as e:
        log.error(f"apple notify DB query: {e}")
        return []

    results = []
    now_iso = datetime.now().isoformat()
    for row in rows:
        dev = row["device"]
        desc = _agent_resolve_device(dev)
        if not desc:
            continue
        if dev not in target_set and desc["target"] not in target_set:
            continue
        if not row["apns_token"]:
            results.append({"device": dev, "status": "skipped", "reason": "no_apns_token"})
            continue
        res = await apple_push.send_push(
            apns_token=row["apns_token"],
            token_sha256=row["token_sha256"],
            action=action,
            expires_at=expires_at,
            reason=reason,
            apns_env=row["apns_env"],
        )
        entry = {"device": dev, **res}
        results.append(entry)
        if res.get("status") == "sent" and res.get("push_id"):
            try:
                db = sqlite3.connect(str(DB_PATH))
                db.execute(
                    "INSERT INTO apple_agent_state "
                    "(device, last_push_id, last_push_sent_at) VALUES (?,?,?) "
                    "ON CONFLICT(device) DO UPDATE SET "
                    "last_push_id=excluded.last_push_id, "
                    "last_push_sent_at=excluded.last_push_sent_at",
                    (dev, res["push_id"], now_iso),
                )
                db.commit()
                db.close()
            except Exception as e:
                log.error(f"apple notify DB stamp ({dev}): {e}")
    return results


def _agent_activity_category(foreground_app):
    """Category for agent-reported minutes. A foreground app that maps into a
    known content category (steam.exe → steam → gaming) meters against the
    kid's budget; anything else lands as the neutral 'agent_active' (counted
    as screen time, never mis-billed to an entertainment group)."""
    if not foreground_app:
        return "agent_active"
    base = str(foreground_app).lower().replace("\\", "/").rsplit("/", 1)[-1]
    if base.endswith(".exe"):
        base = base[:-4]
    return base if _activity_group_for(base) else "agent_active"


def _agent_beat_mac(desc):
    """The MAC agent-reported minutes meter against. Member/personal beats use
    a MAC in the member's activity set (budget-countable); screens use the
    screen's first MAC."""
    if desc["kind"] == "personal":
        mac = (desc.get("device_entry") or {}).get("mac")
        if mac:
            return mac.upper()
    member = desc.get("member")
    if member:
        macs = _activity_member_macs(member)
        if macs:
            return macs[0]
    macs = desc["info"].get("macs", [])
    return macs[0].upper() if macs else None


async def handle_screen_agent_beat(request):
    """POST /screen/agent/beat {active_minutes?, foreground_app?} → 200.

    Heartbeat (agent-token only): stamps agent_devices.last_seen, and when the
    agent reports active minutes, lands them as category_activity rows with
    source='agent' over the just-elapsed minute buckets — the same table the
    network connectors feed, so budgets meter agent-observed time for free.
    """
    device = _resolve_agent_token_device(request)
    desc = _agent_resolve_device(device) if device else None
    if not desc:
        return web.json_response(
            {"error": "no device (agent token required)"}, status=400)
    try:
        body = await request.json()
    except Exception:
        body = {}
    minutes = (body or {}).get("active_minutes")
    if minutes is not None and (
            isinstance(minutes, bool) or not isinstance(minutes, int)
            or not 0 <= minutes <= 1440):
        return web.json_response(
            {"error": "active_minutes must be an integer 0..1440"}, status=400)
    try:
        apple_fields = apple_screen.parse_beat(body or {})
    except apple_screen.BeatError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    now = datetime.now()
    now_iso = now.isoformat()
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.execute("UPDATE agent_devices SET last_seen=? WHERE device=?",
                   (now_iso, device))
        if any(v is not None for v in apple_fields.values()):
            sh = apple_fields["shielded"]
            pid = apple_fields["push_id"]
            db.execute(
                "INSERT INTO apple_agent_state "
                "(device, shielded, authorization, apns_token, apns_env, "
                " last_push_acked_id, last_push_acked_at, last_source, "
                " schedule_count, app_version, reported_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(device) DO UPDATE SET "
                "shielded=COALESCE(excluded.shielded, apple_agent_state.shielded), "
                "authorization=COALESCE(excluded.authorization, apple_agent_state.authorization), "
                "apns_token=COALESCE(excluded.apns_token, apple_agent_state.apns_token), "
                "apns_env=COALESCE(excluded.apns_env, apple_agent_state.apns_env), "
                "last_push_acked_id=COALESCE(excluded.last_push_acked_id, apple_agent_state.last_push_acked_id), "
                "last_push_acked_at=COALESCE(excluded.last_push_acked_at, apple_agent_state.last_push_acked_at), "
                "last_source=COALESCE(excluded.last_source, apple_agent_state.last_source), "
                "schedule_count=COALESCE(excluded.schedule_count, apple_agent_state.schedule_count), "
                "app_version=COALESCE(excluded.app_version, apple_agent_state.app_version), "
                "reported_at=excluded.reported_at",
                (
                    device,
                    None if sh is None else int(sh),
                    apple_fields["authorization"],
                    apple_fields["apns_token"],
                    apple_fields["apns_env"],
                    pid,
                    now_iso if pid else None,
                    apple_fields["source"],
                    apple_fields["schedule_count"],
                    apple_fields["app_version"],
                    now_iso,
                ),
            )
        if minutes:
            mac = _agent_beat_mac(desc)
            category = _agent_activity_category(
                (body or {}).get("foreground_app"))
            if mac:
                bucket_now = int(now.timestamp() // 60)
                for i in range(minutes):
                    db.execute(
                        "INSERT OR REPLACE INTO category_activity "
                        "(minute_bucket, mac, category, seconds, source) "
                        "VALUES (?,?,?,?,?)",
                        (bucket_now - i, mac, category, 60, "agent"))
        db.commit()
        db.close()
    except Exception as e:
        log.error(f"agent beat DB ({device}): {e}")
        return web.json_response({"error": "storage failure"}, status=500)
    return web.json_response({"ok": True, "server_time": now_iso})


async def handle_screen_apple(request):
    """GET /screen/apple — paired iOS agents, live directive, and canary verdict.

    Read-only. Parent token or loopback (same guard as /screen/psn). Never
    exposes raw APNs device tokens or agent tokens.
    """
    now = datetime.now()
    apns_cfg, apns_err = apple_push.load_config()
    try:
        db = sqlite3.connect(str(DB_PATH))
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT d.device, d.platform, d.created_at, d.last_seen, "
            "a.shielded, a.authorization, a.apns_token, a.apns_env, "
            "a.last_push_id, a.last_push_sent_at, "
            "a.last_push_acked_id, a.last_push_acked_at, "
            "a.last_source, a.schedule_count, a.app_version, a.reported_at "
            "FROM agent_devices d "
            "LEFT JOIN apple_agent_state a ON a.device = d.device "
            "WHERE lower(COALESCE(d.platform, '')) = 'ios' "
            "ORDER BY d.device"
        ).fetchall()
        db.close()
    except Exception as e:
        log.error(f"screen apple DB query: {e}")
        return web.json_response({"error": "storage failure"}, status=500)

    devices = []
    for r in rows:
        dev = r["device"]
        pol = _compute_agent_policy(dev, now=now) or {}
        shielded = None if r["shielded"] is None else bool(r["shielded"])
        state = {
            "shielded": shielded,
            "authorization": r["authorization"],
            "reported_at": r["reported_at"],
            "last_seen": r["last_seen"],
            "last_push_id": r["last_push_id"],
            "last_push_sent_at": r["last_push_sent_at"],
            "last_push_acked_id": r["last_push_acked_id"],
            "last_push_acked_at": r["last_push_acked_at"],
        }
        expected_shield = pol.get("shield", "off")
        canary = apple_screen.assess_canary(state, expected_shield, now)
        devices.append({
            "device": dev,
            "mode": pol.get("mode", "allow"),
            "shield": expected_shield,
            "hold_kind": pol.get("hold_kind"),
            "hold_expires_at": pol.get("hold_expires_at"),
            "grant_until": pol.get("grant_until"),
            "shielded": shielded,
            "authorization": r["authorization"],
            "apns_registered": bool(r["apns_token"]),
            "apns_env": r["apns_env"],
            "last_push_id": r["last_push_id"],
            "last_push_sent_at": r["last_push_sent_at"],
            "last_push_acked_id": r["last_push_acked_id"],
            "last_push_acked_at": r["last_push_acked_at"],
            "last_source": r["last_source"],
            "schedule_count": r["schedule_count"],
            "app_version": r["app_version"],
            "last_seen": r["last_seen"],
            "reported_at": r["reported_at"],
            "canary": canary,
        })
    return web.json_response({
        "clears_system_downtime": False,
        "enforcement": "on_device",
        "limit": apple_screen.LIMITATION,
        "apns_configured": apns_cfg is not None,
        "apns_status": "ready" if apns_cfg is not None else (apns_err or "no_credentials"),
        "devices": devices,
        "server_time": now.isoformat(),
    })


async def handle_screen_apple_push(request):
    """POST /screen/apple/push {device, action?, minutes?, reason?} — parent-gated push nudge.

    Sends an HMAC-signed APNs alert to one paired iOS device (used for live
    canaries, force-quit tests, or manual re-nudges). Defaults to the device's
    current live policy directive.
    """
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON object required"}, status=400)
    device = str(body.get("device") or "").strip()
    if not device or not _agent_resolve_device(device):
        return web.json_response({"error": f"unknown device: {device!r}"}, status=400)
    pol = _compute_agent_policy(device)
    if pol is None:
        return web.json_response({"error": f"unknown device: {device!r}"}, status=400)

    action = str(body.get("action") or "").strip().lower()
    if not action or action == "sync":
        action = "lock" if pol["mode"] == "lock" else "allow"
    if action not in ("lock", "allow"):
        return web.json_response({"error": "action must be lock, allow, or sync"}, status=400)

    minutes = body.get("minutes")
    expires_at = pol.get("hold_expires_at") if action == "lock" else pol.get("grant_until")
    if minutes is not None:
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 1 <= minutes <= 720:
            return web.json_response({"error": "minutes must be an integer 1..720"}, status=400)
        expires_at = (datetime.now() + timedelta(minutes=minutes)).isoformat()
    elif action == "lock" and not expires_at:
        # Safety invariant: never push a lock with no on-device end time.
        expires_at = (datetime.now() + timedelta(minutes=30)).isoformat()

    reason = str(body.get("reason") or "parent_push").strip()[:64] or "parent_push"
    results = await _apple_notify_targets([device], action, expires_at=expires_at, reason=reason)
    if not results:
        return web.json_response(
            {"error": f"device {device!r} is not paired as an iOS agent"}, status=404)
    return web.json_response({
        "device": device,
        "action": action,
        "expires_at": expires_at,
        "result": results[0],
    })


# ── Holocron-facing routes: compat / app-usage / wind-down ───────────────
# The panel never holds the bridge token; these proxy/assess server-side.

_COMPAT_KNOWN_MODELS = frozenset(
    {"red", "blue", "blueplus", "purple", "purplese", "navy", "gold", "gse", "goldpro", "pse"})
_COMPAT_CAPACITY = {"red": 1000}   # platform/*/Platform.js
_COMPAT_DEFAULT_CAPACITY = 3000


async def handle_screen_compat(request):
    """GET /screen/compat — can the paired box enforce what Sanctum promises?

    Checks the model and its limits, and does the qos check that
    the Holocron wind-down control gates on. Always 200 with an honest
    verdict — the panel renders state, never an error wall.
    """
    checks = []
    async with _shared_session() as session:
        info = await _bridge_get(session, "/info")
        if info is None:
            return web.json_response({
                "verdict": "FAIL",
                "box": None,
                "checks": [{"name": "bridge", "status": "FAIL",
                            "detail": "bridge GET /info returned no response",
                            "fix": "check com.sanctum.firewalla"}],
            })
        policies = await _bridge_get(session, "/policies")

    box = info.get("box") or {}
    caps = info.get("capabilities") or {}
    model = str(box.get("model") or "").lower()
    mode = str(caps.get("box_mode") or box.get("mode") or "").lower()

    if caps.get("enforcement_ready"):
        checks.append({"name": "box-link", "status": "PASS",
                       "detail": "bridge paired and box API live", "fix": None})
    else:
        checks.append({"name": "box-link", "status": "FAIL",
                       "detail": "bridge reachable but box API not ready",
                       "fix": "check pairing keys + box connectivity"})

    in_path = mode in ("router", "dhcp")
    checks.append({"name": "mode",
                   "status": "PASS" if in_path else "WARN",
                   "detail": (f"{mode} mode — box is in the traffic path" if in_path
                              else f"{mode or 'unknown'} mode — enforcement depends on per-device monitoring"),
                   "fix": None if in_path else "keep Monitoring ON for every kid device"})

    capacity = _COMPAT_CAPACITY.get(model, _COMPAT_DEFAULT_CAPACITY)
    count = policies.get("count") if isinstance(policies, dict) else None
    if isinstance(count, int):
        pct = 100 * count / capacity
        status = "PASS" if pct < 60 else ("WARN" if pct < 90 else "FAIL")
        checks.append({"name": "capacity", "status": status,
                       "detail": f"{count}/{capacity} policy rules used ({pct:.0f}%)",
                       "fix": None if status == "PASS" else "purge stale rules (bridge /policies/purge)"})
    else:
        checks.append({"name": "capacity", "status": "WARN",
                       "detail": f"could not read the box policy count (cap {capacity})",
                       "fix": "retry; check bridge GET /policies"})

    checks.append({"name": "model",
                   "status": "PASS" if model in _COMPAT_KNOWN_MODELS else "WARN",
                   "detail": (f"{model} — known platform" if model in _COMPAT_KNOWN_MODELS
                              else f"{model or 'unknown'} — not validated; expected to work"),
                   "fix": None})

    qos_model, qos_engine = bool(caps.get("qos")), caps.get("qos_engine")
    if qos_model and qos_engine is True:
        checks.append({"name": "qos", "status": "PASS",
                       "detail": "QoS engine live — wind-down available", "fix": None})
    elif qos_model:
        checks.append({"name": "qos", "status": "WARN",
                       "detail": "box supports QoS but Smart Queue is off — wind-down inert",
                       "fix": "enable via bridge POST /system/qos or the Firewalla app"})
    else:
        checks.append({"name": "qos", "status": "WARN",
                       "detail": "this box model has no QoS engine — wind-down unavailable",
                       "fix": None})

    statuses = {c["status"] for c in checks}
    verdict = "FAIL" if "FAIL" in statuses else ("WARN" if "WARN" in statuses else "PASS")
    return web.json_response({"verdict": verdict, "box": box, "checks": checks})


async def handle_screen_app_usage(request):
    """GET /screen/app-usage?days=7 — per-child app minutes via the box's
    native AppTimeUsage tracker. Empty members/apps on any gap."""
    try:
        days = max(1, min(int(request.query.get("days", "7")), 31))
    except (TypeError, ValueError):
        days = 7
    end_ts = int(time.time())
    begin_ts = end_ts - days * 86400
    members = {}
    async with _shared_session() as session:
        data = await _app_usage_data(session, begin_ts, end_ts)
    for member, apps in data.items():
        members[member] = {"apps": apps}
    return web.json_response({"members": members, "days": days})


async def handle_screen_winddown(request):
    """POST /screen/winddown {member, minutes, mbit?} — configure bedtime
    wind-down. minutes 0 removes the keys (feature off). ruamel-preserving
    write via _apply_devices_yaml_change (snapshot + audit + kickstart)."""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"error": "body must be a JSON object"}, status=400)

    member = str(data.get("member") or "")
    minutes = data.get("minutes")
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not (0 <= minutes <= 240):
        return web.json_response({"error": "minutes must be an integer 0-240 (0 = off)"}, status=400)
    mbit = data.get("mbit")
    if mbit is not None:
        if not isinstance(mbit, (int, float)) or isinstance(mbit, bool) or not (0 < float(mbit) <= 100):
            return web.json_response({"error": "mbit must be a number in (0, 100]"}, status=400)

    on_disk = yaml.safe_load(DEVICES_PATH.read_text()) or {}
    fam = on_disk.get("family") or {}
    entry = fam.get(member)
    if not isinstance(entry, dict):
        return web.json_response({"error": f"unknown member: {member}",
                                  "valid": sorted(fam.keys())}, status=400)
    if entry.get("role") != "child":
        return web.json_response({"error": f"{member} is not a child"}, status=400)

    def mutate(cfg):
        m = cfg.setdefault("family", {}).setdefault(member, {})
        if minutes == 0:
            m.pop("wind_down_minutes", None)
            m.pop("wind_down_mbit", None)
        else:
            m["wind_down_minutes"] = minutes
            if mbit is not None:
                m["wind_down_mbit"] = mbit
        return {"member": member, "minutes": minutes, "mbit": mbit}

    try:
        result = _apply_devices_yaml_change(mutate, op="winddown")
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception as e:
        log.error(f"winddown write failed: {e}")
        return web.json_response({"error": "internal error", "detail": str(e)}, status=500)

    return web.json_response({"ok": True, "member": member, "minutes": minutes,
                              "mbit": mbit, "snapshot_path": result["snapshot_path"]})


def _slowlane_target_macs(target):
    """(macs, error_response) — the MACs a slow lane on this target throttles.
    Same resolution + error shapes as handle_screen_block: 'shared', a screen
    key, or a child member (macpause-opted personal devices)."""
    family = _cfg("family")
    if target == "shared":
        macs = [d["mac"].upper() for d in _cfg("shared_devices").values()]
    elif target in _cfg("screens"):
        macs = _screen_enforce_macs(target, _cfg("screens")[target])
    elif target in family and family[target].get("role") == "child":
        macs = _personal_enforce_macs(family[target], member=target)
        if not macs:
            return None, web.json_response(
                {"error": f"{target} has no enforceable personal devices "
                          f"(opt in with enforce_personal: macpause)"}, status=400)
    else:
        return None, web.json_response(
            {"error": f"Unknown target: {target}"}, status=400)
    if not macs:
        return None, web.json_response(
            {"error": f"No MACs configured for target: {target}"}, status=400)
    return macs, None


async def handle_screen_slowlane(request):
    """POST /screen/slowlane — {"target": "jordan"|"shared"|"living_room_tv",
                                "mbit": 1-50, "duration_minutes": 1-480}

    The manual slow lane. Throttles every MAC of the
    target through the box QoS path (POST /host/<mac>/throttle {mbit,
    expire}) with a MANDATORY expiry — duration_minutes is required, the box
    TTL is authoritative and lifts the throttle even if this engine dies.
    NOT a block: no hold is recorded; the mutation audit row comes from the
    auth guard like every POST /screen/* request. While active,
    /screen/status exposes `slowlane: {mbit, expires_at}` on the target.
    Capability-gated exactly like winddown: no box QoS engine → honest 501.
    Returns 200 only when EVERY MAC throttled; any failure → 502 with
    `failures[]` and NO status entry (a partial throttle self-expires
    box-side; the surface never claims more than the box delivered).
    """
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)

    mbit = data.get("mbit")
    if (not isinstance(mbit, (int, float)) or isinstance(mbit, bool)
            or not SLOWLANE_MBIT_MIN <= float(mbit) <= SLOWLANE_MBIT_MAX):
        return web.json_response(
            {"error": f"mbit must be a number "
                      f"{SLOWLANE_MBIT_MIN}-{SLOWLANE_MBIT_MAX}"}, status=400)
    minutes = data.get("duration_minutes")
    if (not isinstance(minutes, int) or isinstance(minutes, bool)
            or not 1 <= minutes <= SLOWLANE_MAX_MINUTES):
        return web.json_response(
            {"error": f"duration_minutes is required: an integer "
                      f"1-{SLOWLANE_MAX_MINUTES} (nothing indefinite exists "
                      f"in v4)"}, status=400)

    target = data.get("target", "")
    macs, err = _slowlane_target_macs(target)
    if err:
        return err

    expires_dt = datetime.now() + timedelta(minutes=minutes)
    outcomes = []
    async with _shared_session() as session:
        if not await _bridge_qos_ready(session):
            return web.json_response(
                {"error": "slow lane unavailable: the box has no QoS engine "
                          "(unsupported model or Smart Queue off)"}, status=501)
        expire_ts = int(expires_dt.timestamp())
        for mac in macs:
            r = await _bridge_post(session, f"/host/{mac}/throttle",
                                   {"mbit": mbit, "expire": expire_ts})
            outcomes.append({"mac": mac, "ok": bool(r and r.get("success")),
                             "error": (r or {}).get("error") or "no response"})

    failures = _refused(target, outcomes)
    if failures:
        log.warning(f"SLOWLANE {target}: {len(failures)}/{len(macs)} MAC(s) "
                    f"failed — no status entry recorded")
        return web.json_response({"error": "throttle incomplete",
                                  "target": target, "failures": failures},
                                 status=502)

    _slowlane[target] = {"mbit": mbit, "expires_at": expires_dt.isoformat()}
    log.info(f"SLOWLANE: {target} -> {mbit}mbit for {minutes}min "
             f"({len(macs)} device(s), until {expires_dt.strftime('%H:%M')})")
    return web.json_response({"status": "slowlane", "target": target,
                              "mbit": mbit,
                              "expires_at": expires_dt.isoformat(),
                              "throttled": macs})


async def handle_screen_slowlane_clear(request):
    """DELETE /screen/slowlane/{target} — lift the slow lane now.

    Unthrottles every MAC of the target. 200 only when every unthrottle
    confirmed; any failure → 502 with `failures[]` and the status entry is
    KEPT — the box may still be throttling, and the surface stays honest
    until the authoritative box TTL runs out or a retried DELETE succeeds.
    Clearing a target with no live entry is still a 200 (idempotent: the box
    TTL may already have lifted it, or a restart dropped the mirror)."""
    target = request.match_info.get("target", "")
    macs, err = _slowlane_target_macs(target)
    if err:
        return err

    outcomes = []
    async with _shared_session() as session:
        for mac in macs:
            r = await _bridge_post(session, f"/host/{mac}/unthrottle", {})
            outcomes.append({"mac": mac, "ok": bool(r and r.get("success")),
                             "error": (r or {}).get("error") or "no response"})
    failures = _refused(target, outcomes)
    if failures:
        log.warning(f"SLOWLANE CLEAR {target}: {len(failures)}/{len(macs)} "
                    f"MAC(s) still throttled — entry kept (box TTL is "
                    f"authoritative)")
        return web.json_response({"error": "unthrottle incomplete",
                                  "target": target, "failures": failures},
                                 status=502)
    _slowlane.pop(target, None)
    log.info(f"SLOWLANE CLEARED: {target} ({len(macs)} device(s))")
    return web.json_response({"status": "slowlane_cleared", "target": target})


# ── Honest coverage report ───────────────────────────────────────────────
#
# docs/ENFORCEMENT-MODEL.md describes this route: it reports each personal
# device as `hard-pause` when enforced and `presence-only` when not.
# This is the read-only honesty surface a parent must consult BEFORE trusting a
# curfew. It makes no bridge call and mutates nothing — it reads in-memory state
# only, so a None ("UNKNOWN") last-verified-block is reported truthfully when a
# device has never been verified rather than fabricating "not blocked".

# Per-class known bypasses, from the doctrine taxonomy. Surfaced verbatim so a
# parent reads the same honest caveats the docs carry.
_COVERAGE_BYPASSES = {
    "hard-pause": [],
    "services-dns": [
        "Defeatable on a device the kid fully controls: public DNS, "
        "Private Relay / encrypted DNS, or a VPN. Backstopped by a "
        "fail-closed pause after the grace window.",
    ],
    "presence-only": [
        "Not a block — used to detect awake/asleep only. The phone is "
        "unenforced on this network unless opted into MAC-pause.",
    ],
    "cellular-invisible": [
        "Off your network entirely (5G / hotspot) — not enforceable by a "
        "network box. Apple Screen Time on the device is the only fix.",
    ],
}


def _host_for_mac(mac):
    """Latest polled host dict for a MAC (upper-cased), or None. Read-only."""
    mac = (mac or "").upper()
    for h in _all_hosts_cache:
        if (h.get("mac") or "").upper() == mac:
            return h
    return None


def _coverage_device(mac, name, enforcement_class):
    """One device's coverage row: class + tri-state last-verified-block.

    last_verified_block is True / False / None(=UNKNOWN), reusing _host_blocked's
    fail-closed tri-state — None when the device was never seen or the box gave
    no truthful signal (a sleeping curfewed phone is UNKNOWN, never "unblocked").
    """
    blocked = _host_blocked(_host_for_mac(mac))
    return {
        "mac": (mac or "").upper(),
        "name": name,
        "enforcement_class": enforcement_class,
        # tri-state: true=verified blocked, false=verified allowed, null=unknown
        "last_verified_block": blocked,
        "known_bypasses": _COVERAGE_BYPASSES.get(enforcement_class, []),
    }


async def handle_screen_coverage(request):
    """GET /screen/coverage — honest per-device enforcement-class report.

    Read-only. For every enrolled device, reports the enforcement class it
    falls into (hard-pause / services-dns / presence-only) and a tri-state
    last-verified-block. Built from what a parent must verify before trusting a
    curfew, not a structural mirror of internal dicts. No bridge call, no
    mutation — safe to poll.
    """
    devices = []

    # Personal devices: presence-only by default; hard-pause iff opted into the
    # network MAC-pause path (enforce_personal: macpause / per-device enforce).
    for member, info in _cfg("family").items():
        if info.get("role") != "child":
            continue
        enforced_macs = {m.upper() for m in _personal_enforce_macs(info, member=member)}
        for dev in info.get("personal_devices", []):
            mac = (dev.get("mac") or "").upper()
            if not mac:
                continue
            cls = "hard-pause" if mac in enforced_macs else "presence-only"
            row = _coverage_device(mac, dev.get("name", mac), cls)
            row["owner"] = member
            devices.append(row)

    # Shared devices: always hard-pause (the console/PC primitive).
    for key, dev in _cfg("shared_devices").items():
        mac = (dev.get("mac") or "").upper()
        if not mac:
            continue
        row = _coverage_device(mac, dev.get("name", key), "hard-pause")
        row["shared_key"] = key
        devices.append(row)

    # Screens: services-dns when mode==services, else hard-pause. A screen can
    # carry several MACs (e.g. an Apple TV with wired + wireless interfaces).
    for key, screen in _cfg("screens").items():
        cls = "services-dns" if screen.get("mode") == "services" else "hard-pause"
        for mac in _screen_enforce_macs(key, screen):
            row = _coverage_device(mac, screen.get("name", key), cls)
            row["screen_key"] = key
            devices.append(row)

    summary = {"hard-pause": 0, "services-dns": 0, "presence-only": 0}
    for d in devices:
        summary[d["enforcement_class"]] = summary.get(d["enforcement_class"], 0) + 1

    return web.json_response({
        "timestamp": datetime.now().isoformat(),
        "devices": devices,
        "summary": summary,
        # Standing caveat that holds for EVERY class — cellular escapes a
        # network box, and a powered-off Mac stops enforcement entirely.
        "global_caveats": [
            "Cellular / 5G / hotspot is invisible to a network box "
            "(cellular-invisible) — Apple Screen Time on the device is the "
            "only fix.",
            "Enforcement runs on this Mac; if it is powered off or asleep, all "
            "curfews stop. The liveness heartbeat is the tell.",
        ],
    })


async def handle_screen_flow(request):
    """GET /screen/flow — the one-glance aggregate behind Holocron's Screen
    Flow hero. Answers, in one payload and zero MACs:
    who is present -> awake -> on which screens -> what content group is
    flowing -> minutes remaining today -> when curfew lands (with wind-down
    phase + homework state), plus the pulse of the home (screens on, quiet state,
    7-day rhythm). Read-only; same auth posture as the rest of /screen/*."""
    now = datetime.now()
    now_ts = time.time()
    today = now.strftime("%Y-%m-%d")
    phone_idle_min = _cfg("notifications").get("phone_idle_minutes", 10)

    db = sqlite3.connect(str(DB_PATH))
    try:
        members = []
        all_family_macs = []
        for member, info in _cfg("family").items():
            if info.get("role") != "child":
                continue
            hours = _curfew_fields(member, info, now)
            phone_on = _phone_presence.get(member, False)
            last_seen = _phone_last_seen.get(member, 0)
            idle_sec = now_ts - last_seen if last_seen else None
            awake = phone_on or (idle_sec is not None and idle_sec < phone_idle_min * 60)

            macs = _activity_member_macs(member)
            all_family_macs.extend(macs)
            by_group_now = _activity_aggregate_minutes(db, macs, 3600, by="group") if macs else {}
            by_group_day = _activity_aggregate_minutes(db, macs, 86400, by="group") if macs else {}
            # "Flowing" requires ≥2 real minutes this hour — embedded SDK /
            # tracker traffic classifies as an app with ~0 floored minutes
            # and must not headline the hero ("Facebook · 0 min" is noise,
            # not delight).
            FLOW_MIN = 2
            flowing = max(by_group_now, key=lambda g: by_group_now[g]) if by_group_now else None
            if flowing is not None and by_group_now[flowing] < FLOW_MIN:
                flowing = None
            # App-level texture: the dominant individual service this hour
            # ("YouTube · 34 min" beats "vidéo en cours").
            by_app_now = _activity_aggregate_minutes(db, macs, 3600, by="category") if macs else {}
            flowing_app = max(by_app_now, key=lambda a: by_app_now[a]) if by_app_now else None
            if flowing_app is not None and by_app_now[flowing_app] < FLOW_MIN:
                flowing_app = None
            flowing_app_minutes = int(by_app_now[flowing_app]) if flowing_app else 0

            eff = _activity_effective_limits(member, info.get("activity_limits") or {}, today)
            remaining = {}
            for group, gcfg in (eff or {}).items():
                if group == "divided_attention" or not isinstance(gcfg, dict):
                    continue
                cap = _activity_cap_minutes(gcfg)
                if cap is not None:
                    remaining[group] = max(0, cap - int(by_group_day.get(group, 0)))

            bal_row = db.execute(
                "SELECT COALESCE(SUM(minutes),0) FROM credits WHERE member=? AND redeemed=0",
                (member,)).fetchone()

            wd_state = _winddown_state.get(member, {})
            wd_phases = (info.get("winddown") or {}).get("phases", [])
            wd_phase = None
            triggered = [idx for idx, closes in wd_state.items() if closes > now]
            if triggered and not hours["curfew_active"]:
                wd_phase = max(triggered)

            hw = _homework_mode.get(member) or {}
            hw_until = hw.get("until")

            members.append({
                "key": member,
                "name": member.replace("_", " ").title(),
                "present": phone_on,
                "awake": awake,
                "flowing_group": flowing,
                "flowing_app": flowing_app,
                "flowing_app_minutes": flowing_app_minutes,
                "minutes_by_group_today": {g: int(v) for g, v in by_group_day.items()},
                "remaining_minutes": remaining,
                "credit_balance_minutes": int(bal_row[0] or 0) if bal_row else 0,
                "curfew": {
                    "time": hours["curfew"],
                    "wake": hours["wake"],
                    "schedule_type": hours["schedule_type"],
                    "active": hours["curfew_active"],
                    "minutes_until": hours["minutes_until_curfew"],
                    "override_until": _overrides.get(member, "").isoformat()
                        if member in _overrides else None,
                    "winddown_phase": wd_phase,
                    "winddown_phase_count": len(wd_phases),
                },
                "homework_until": hw_until.isoformat()
                    if hasattr(hw_until, "isoformat") else hw_until,
            })

        # A screen counts as ON when content actually FLOWED through it in the
        # last 15 min — not when its MAC merely answers ARP. Apple TVs hold
        # network presence 24/7 while asleep; equating that with "screen on"
        # would keep the home permanently "awake" and the quiet state
        # unreachable. Network presence is still exposed as `online`.
        screens = []
        screens_on = 0
        for key, screen in _cfg("screens").items():
            smacs = _screen_enforce_macs(key, screen)
            online = any(m in _host_online_cache for m in smacs)
            recent = _activity_aggregate_minutes(db, smacs, 900, by="group") if smacs else {}
            active = sum(recent.values()) > 0
            if active:
                screens_on += 1
            screens.append({
                "key": key,
                "name": screen.get("name", key),
                "online": online,
                "active": active,
                "blocked": key in _blocked_screens,
            })

        # 7-day rhythm: total active minutes across all family devices,
        # one bucket per local day (oldest first). Powers the week sparkline.
        rhythm = []
        day_start = datetime(now.year, now.month, now.day)
        for d in range(6, -1, -1):
            day_end = day_start - timedelta(days=d - 1)
            totals = _activity_aggregate_minutes(
                db, all_family_macs, 86400,
                now_ts=day_end.timestamp(), by="group") if all_family_macs else {}
            rhythm.append({
                "date": (day_start - timedelta(days=d)).strftime("%Y-%m-%d"),
                "minutes": int(sum(totals.values())),
            })
    finally:
        db.close()

    # Quiet = nothing FLOWING anywhere — no active screens, no member device
    # streaming content. Presence deliberately not a factor: a family asleep
    # at home is exactly what "la maison est tranquille" means.
    quiet = screens_on == 0 and all(m["flowing_group"] is None for m in members)
    return web.json_response({
        "timestamp": now.isoformat(),
        "members": members,
        "haus": {
            "screens_on": screens_on,
            "screens_total": len(screens),
            "screens": screens,
            "quiet": quiet,
            "shared_blocked": "shared" in _blocked_shared,
            "rhythm_7d": rhythm,
        },
    })


async def handle_screen_psn(request):
    """GET /screen/psn — PlayStation Family playtime. ?refresh=1 reads Sony again.

    Read-only. Parent token or loopback, same as the rest of /screen/*.
    The cached view is also on the ps5 row of GET /screen/status.
    """
    force = request.query.get("refresh") == "1"
    body = await psn_family.refresh(force=force)
    return web.json_response(body)


async def handle_screen_nintendo(request):
    """GET /screen/nintendo — Switch parental-controls playtime. ?refresh=1 reads again.

    Read-only. Parent token or loopback, same as the rest of /screen/*.
    The cached view is also on the Switch row of GET /screen/status.
    """
    force = request.query.get("refresh") == "1"
    body = await nintendo_parental.refresh(force=force)
    return web.json_response(body)


async def handle_screen_xbox(request):
    """GET /screen/xbox — Xbox Family Safety playtime. ?refresh=1 reads again.

    Read-only. Parent token or loopback, same as the rest of /screen/*.
    The cached view is also on the Xbox row of GET /screen/status.
    """
    force = request.query.get("refresh") == "1"
    body = await xbox_family.refresh(force=force)
    return web.json_response(body)


def register_screen_routes(app):
    """Register all screen time routes on the Force Flow app."""
    # Gate the whole /screen/* control plane before anything else. Appended here
    # (register runs before the app freezes) so the entire auth fix lives in
    # this module — no force_flow.py change required.
    # CORS first in the list = outermost: even a 401 from the auth guard
    # carries the headers, so a browser can SHOW the 401 instead of an
    # opaque network error, and OPTIONS preflights never hit routing.
    if screen_cors not in app.middlewares:
        app.middlewares.insert(0, screen_cors)
    if screen_auth_guard not in app.middlewares:
        app.middlewares.append(screen_auth_guard)
    app.router.add_get("/screen/status", handle_screen_status)
    app.router.add_get("/screen/psn", handle_screen_psn)
    app.router.add_get("/screen/nintendo", handle_screen_nintendo)
    app.router.add_get("/screen/xbox", handle_screen_xbox)
    app.router.add_get("/screen/apple", handle_screen_apple)
    app.router.add_post("/screen/apple/push", handle_screen_apple_push)
    app.router.add_get("/screen/flow", handle_screen_flow)
    app.router.add_get("/screen/liveness", handle_screen_liveness)
    app.router.add_get("/screen/coverage", handle_screen_coverage)
    app.router.add_get("/screen/compat", handle_screen_compat)
    app.router.add_get("/screen/app-usage", handle_screen_app_usage)
    app.router.add_post("/screen/winddown", handle_screen_winddown)
    # Manual slow lane (QoS throttle with mandatory expiry)
    app.router.add_post("/screen/slowlane", handle_screen_slowlane)
    app.router.add_delete("/screen/slowlane/{target}", handle_screen_slowlane_clear)
    app.router.add_post("/screen/override", handle_screen_override)
    app.router.add_post("/screen/block", handle_screen_block)
    app.router.add_post("/screen/unblock", handle_screen_unblock)
    # v4 group actions: the Pause Button
    app.router.add_post("/screen/pause", handle_screen_pause)
    app.router.add_post("/screen/resume", handle_screen_resume)
    app.router.add_get("/screen/report", handle_screen_report)
    # v4 auth hardening: mutation audit trail (rows written by the guard)
    app.router.add_get("/screen/audit", handle_screen_audit)
    # Device-agent surface (pairing/register/policy/beat)
    app.router.add_post("/screen/agent/pairing", handle_screen_agent_pairing)
    app.router.add_post("/screen/agent/register", handle_screen_agent_register)
    app.router.add_get("/screen/agent/policy", handle_screen_agent_policy)
    app.router.add_post("/screen/agent/beat", handle_screen_agent_beat)
    app.router.add_get("/screen/devices", handle_screen_devices)
    app.router.add_post("/screen/assign", handle_screen_assign)
    app.router.add_post("/screen/reload", handle_screen_reload)
    app.router.add_get("/screen/schedule", handle_screen_schedule)
    # Feature 4: Homework mode
    app.router.add_post("/screen/homework", handle_homework)
    app.router.add_get("/screen/homework/status", handle_homework_status)
    # Feature 5: Credits
    app.router.add_post("/screen/credit", handle_credit_grant)
    app.router.add_get("/screen/credits", handle_credit_list)
    app.router.add_post("/screen/credit/redeem", handle_credit_redeem)
    # Feature 3: Digest
    app.router.add_get("/screen/digest", handle_digest)
    # Feature 6: Guests
    app.router.add_get("/screen/guests", handle_guests)
    app.router.add_post("/screen/guest/approve", handle_guest_approve)
    app.router.add_post("/screen/guest/remove", handle_guest_remove)
    # Feature 7: Activity tracking (hardware-agnostic per-kid per-category)
    app.router.add_get("/screen/activity", handle_screen_activity)
    app.router.add_get("/screen/activity/evaluate", handle_screen_activity_evaluate)
    app.router.add_post("/screen/activity/steps", handle_screen_activity_steps)
    # Pillar (e): scoped read-only kid view of earned/remaining time
    app.router.add_get("/screen/limits", handle_screen_limits)
    # Write-side yaml mutation API for Holocron UI
    app.router.add_post("/screen/study-mode/{child}", handle_screen_study_mode)
    app.router.add_post("/screen/schedule/{target}", handle_screen_schedule_write)
    # Mirror registry: stamp a platform-native parental-control
    # mirror against the target's current schedule hash.
    app.router.add_post("/screen/mirror/{target}", handle_screen_mirror_stamp)
    app.router.add_post("/screen/screens/{screen}/macs", handle_screen_macs)
    # Feature 9: add or remove a device, and holidays
    app.router.add_post("/screen/devices/add", handle_screen_devices_add)
    app.router.add_delete("/screen/devices/{mac}", handle_screen_devices_remove)
    app.router.add_get("/screen/devices/classify", handle_screen_devices_classify)
    app.router.add_get("/screen/holidays", handle_screen_holidays_list)
    app.router.add_post("/screen/holidays", handle_screen_holidays_add)
    app.router.add_delete("/screen/holidays/{name}", handle_screen_holidays_remove)
    # PWA — served at both / and /pwa/ for convenience
    app.router.add_get("/", handle_pwa_index)
    app.router.add_get("/pwa/", handle_pwa_index)
    app.router.add_get("/pwa/{filename}", handle_pwa_file)
    # One-app UI: built React app at /app/ —
    # static with index fallback; NOT auth-gated (guard covers /screen/* only).
    app.router.add_get("/app", handle_app_index)
    app.router.add_get("/app/", handle_app_index)
    app.router.add_get("/app/{path:.*}", handle_app_file)
    app.on_startup.append(_start_loop)
    # Cleanup order matters: cancel the loop task BEFORE closing the shared
    # session, or a mid-cleanup tick lazily re-creates the session after
    # close ("Unclosed client session" at exit). aiohttp fires on_cleanup
    # in registration order.
    app.on_cleanup.append(_cancel_loop)
    app.on_cleanup.append(_close_shared_session)
    log.info("Screen Time v3 routes: status, override, block, unblock, pause, resume, report, devices, assign, reload, schedule, homework, credits, digest, guests, study-mode/schedule/macs")


LOOP_RESTART_DELAY_S = 60


async def _supervise_screen_time_loop(app):
    # Fail-LOUD supervisor: when the loop dies in a bare task, nobody sees the
    # exception, and the sibling HTTP coroutine keeps /health green.
    # Every death gets a CRITICAL traceback and a restart after
    # LOOP_RESTART_DELAY_S; a persistent death-loop leaves the liveness
    # heartbeat stale, which external liveness probes watch.
    while True:
        try:
            await _screen_time_loop(app)
            log.critical(
                "enforcement loop RETURNED (should be infinite) — restarting in %ss",
                LOOP_RESTART_DELAY_S,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.critical(
                "enforcement loop DIED — restarting in %ss",
                LOOP_RESTART_DELAY_S,
                exc_info=True,
            )
        await asyncio.sleep(LOOP_RESTART_DELAY_S)


def _psn_holiday_window(now=None):
    """Return (wake_min, curfew_min, use_weekend_limit) for PS5 on holidays/exam days.

    Sony PSN Family only holds a static Mon-Sun weekly schedule, so weekday
    holidays keep the school-day hours and the school-day cap unless
    aligned for today. Sets ``use_weekend_limit=True`` on true school holiday
    days off (the same cap as Sony's weekend) and ``False`` on exam days /
    ordinary nights. Returns None on school/regular weekend days, during study
    mode, or whenever a parent hold or manual screen block is active.
    """
    now = now or datetime.now()
    screens = _cfg("screens") or {}
    ps5_key = None
    ps5_cfg = None
    for key, cfg in screens.items():
        if psn_family.screen_tracks_psn(key, cfg):
            ps5_key, ps5_cfg = key, cfg
            break
    if not ps5_cfg:
        return None
    if ps5_key in _blocked_screens:
        return None
    child_targets = {
        m for m, info in (_cfg("family") or {}).items()
        if isinstance(info, dict) and info.get("role") == "child"
    }
    watch_targets = child_targets | {ps5_key}
    try:
        db = sqlite3.connect(str(DB_PATH))
        try:
            for h in holds.active_holds(db, now):
                if h.target in watch_targets:
                    return None
        finally:
            db.close()
    except Exception:
        pass
    hol_entry = _holiday_entry(now.date())
    hol_day = bool(hol_entry is not None and not _is_exam_holiday_entry(hol_entry))
    exam_day = _is_exam_day(now)
    afternoon = now.replace(hour=14, minute=0, second=0, microsecond=0)
    morning = now.replace(hour=10, minute=0, second=0, microsecond=0)
    hol_night = _is_holiday_night(afternoon)
    if not (hol_day or exam_day or hol_night):
        return None
    _, wake_str, morning_layer = _get_effective_schedule(ps5_cfg, morning)
    curfew_str, _, evening_layer = _get_effective_schedule(ps5_cfg, afternoon)
    if morning_layer == "study" or evening_layer == "study":
        return None
    wh, wm = house_schedule.parse_clock(wake_str)
    ch, cm = house_schedule.parse_clock(curfew_str)
    wake_m = wh * 60 + wm
    curfew_m = ch * 60 + cm
    if curfew_m <= wake_m:
        return None
    return (wake_m, curfew_m, hol_day)


async def _start_loop(app):
    app["screen_time_task"] = asyncio.create_task(_supervise_screen_time_loop(app))
    app["parachute_selftest_task"] = asyncio.create_task(_parachute_selftest())
    app["psn_family_task"] = asyncio.create_task(
        psn_family.poll_forever(holiday_window_fn=_psn_holiday_window)
    )
    app["nintendo_parental_task"] = asyncio.create_task(nintendo_parental.poll_forever())
    app["xbox_family_task"] = asyncio.create_task(xbox_family.poll_forever())


async def _cancel_loop(app):
    for key in (
        "screen_time_task",
        "parachute_selftest_task",
        "psn_family_task",
        "nintendo_parental_task",
        "xbox_family_task",
    ):
        task = app.get(key)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
