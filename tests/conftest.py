"""Fixtures for screen_time tests.

Provides mock config, holidays, DB, and bridge responses so tests
run without hitting real Firewalla or Sonos hardware.
"""
import os
import pwd
import sys
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

# Add parent dir so we can import screen_time
sys.path.insert(0, str(Path(__file__).parent.parent))

# ── hermeticity backstop: the real registry is off-limits, always ────────────
# DEVICES_PATH defaults to ~/.sanctum/screen-time/devices.yaml — the LIVE family
# registry that governs a child's curfew. Per-test fixtures repoint it, but that
# protection is opt-in and, worse, temporary: a `monkeypatch.setattr` guard is
# undone at teardown, so between tests the module global points back at
# production. Any code still running then — a background enforcement task
# outliving its fixture, a lazily-triggered reload — would write the real file.
#
# _load_config() can write (the shared/screen reconciler): the suite has a code
# path that rewrites whatever DEVICES_PATH points at, merely by loading config.
#
# Rebind ONCE at import, before collection, with no teardown to restore: within
# a test session the production path is simply never the value of DEVICES_PATH.
# Fixtures that set their own tmp path still work unchanged.
import tempfile as _tempfile

import screen_time as _screen_time

# $HOME is a made-up folder here (see the conftest.py of the repository).
_REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
_REAL_REGISTRY = _REAL_HOME / ".sanctum" / "screen-time" / "devices.yaml"
_SANDBOX_REGISTRY = Path(_tempfile.mkdtemp(prefix="screentime-test-")) / "devices.yaml"
if Path(_screen_time.DEVICES_PATH) == _REAL_REGISTRY:
    _screen_time.DEVICES_PATH = _SANDBOX_REGISTRY


@pytest.fixture(autouse=True)
def _registry_stays_sandboxed():
    """Fail loudly if a test rebinds DEVICES_PATH back at production."""
    yield
    assert Path(_screen_time.DEVICES_PATH) != _REAL_REGISTRY, \
        "test repointed DEVICES_PATH at the live family registry"


# ── the live tree is off-limits to the engine's state writer ─────────────────
# A test that runs the reconciler (_reconcile_non_screens) saves the drift
# episodes. Without this guard it would write them into the real
# ~/.sanctum/force-flow/drift_state.json. The daemon would then read the
# episodes of a test, or fail on a file that another user owns.
#
# Two parts. The path is rebound once at import, like DEVICES_PATH above. And
# _atomic_write_text, the writer of drift_state.json, devices.yaml and
# heartbeat.json, refuses any destination inside the real ~/.sanctum before a
# byte is written. The refusal is also recorded, because _drift_state_save is
# best-effort and swallows the exception: the autouse check below turns the
# record into a red test.
_REAL_SANCTUM = _REAL_HOME / ".sanctum"
_REAL_DRIFT_STATE = _REAL_SANCTUM / "force-flow" / "drift_state.json"
if Path(_screen_time._DRIFT_STATE_PATH) == _REAL_DRIFT_STATE:
    _screen_time._DRIFT_STATE_PATH = str(_SANDBOX_REGISTRY.parent / "drift_state.json")

_unguarded_atomic_write_text = _screen_time._atomic_write_text


def _in_live_tree(path) -> bool:
    p = Path(path).absolute()
    try:
        resolved = p.resolve()
    except OSError:
        resolved = p
    roots = {_REAL_SANCTUM.absolute(), _REAL_SANCTUM.resolve()}
    return any(root == q or root in q.parents for root in roots for q in (p, resolved))


def _guarded_atomic_write_text(path, content, *args, **kwargs):
    if _in_live_tree(path):
        _guarded_atomic_write_text.refused.append(str(path))
        raise PermissionError(f"the test suite may not write the live tree: {path}")
    return _unguarded_atomic_write_text(path, content, *args, **kwargs)


_guarded_atomic_write_text.refused = []
_screen_time._atomic_write_text = _guarded_atomic_write_text


@pytest.fixture(autouse=True)
def _live_tree_untouched():
    """Fail loudly if a test tried to write the live tree, or pointed the drift file at it."""
    refused = _guarded_atomic_write_text.refused
    start = len(refused)
    yield
    tried = refused[start:]
    assert not tried, f"test tried to write the live tree: {tried}"
    assert Path(_screen_time._DRIFT_STATE_PATH) != _REAL_DRIFT_STATE, \
        "test repointed _DRIFT_STATE_PATH at the live drift file"


@pytest.fixture
def sample_config():
    """Minimal device registry config for testing."""
    return {
        "family": {
            "jordan": {
                "role": "child",
                "schedule": {
                    "weekday": {"curfew": "21:30", "wake": "07:00"},
                    "weekend": {"curfew": "23:00", "wake": "09:00"},
                    "holiday": {"curfew": "23:00", "wake": "09:00"},
                },
                "phone_mac": "AA:BB:CC:DD:EE:01",
                "personal_devices": [
                    {"name": "Jordan's iPhone", "mac": "AA:BB:CC:DD:EE:01"},
                    {"name": "Jordan's iPad", "mac": "AA:BB:CC:DD:EE:02"},
                ],
                "winddown": {
                    "enabled": True,
                    "phases": [
                        {"offset_minutes": -30, "block_categories": ["social"], "sonos_message": "Social off."},
                        {"offset_minutes": -15, "block_categories": ["gaming"], "sonos_message": "Gaming off."},
                        {"offset_minutes": 0, "block_categories": ["all"], "sonos_message": "Bedtime."},
                    ],
                },
            },
            "morgan": {
                "role": "parent",
                "phone_mac": "BB:CC:DD:00:0A:30",
                "personal_devices": [],
            },
        },
        "shared_devices": {
            "test_console": {"name": "Test Console", "mac": "CC:DD:EE:00:0A:30"},
        },
        "screens": {
            "test_tv": {
                "name": "Test TV",
                "curfew": "22:00",
                "wake": "07:00",
                "macs": ["DD:EE:FF:00:0A:30"],
            },
            "test_appletv": {
                "name": "Test Apple TV",
                "schedule": {
                    "weekday": {"curfew": "22:00", "wake": "07:00"},
                    "weekend": {"curfew": "23:30", "wake": "09:00"},
                },
                "mode": "services",
                "blocked_services": ["netflix", "youtube"],
                "macs": ["DD:EE:FF:00:0A:31", "DD:EE:FF:00:0A:32"],
            },
        },
        "service_categories": {
            "social": ["tiktok", "instagram", "snapchat"],
            "gaming": ["steam", "epicgames", "roblox"],
            "streaming": ["netflix", "youtube"],
        },
        "homework_mode": {
            "blocked_categories": ["gaming", "social", "streaming"],
            "default_duration_minutes": 120,
        },
        "credits": {
            "enabled": True,
            "max_daily_minutes": 90,
        },
        "guest_rules": {
            "enabled": True,
            "curfew": "22:00",
            "expire_hours": 24,
        },
        "notifications": {
            "warn_minutes": [10, 5],
            "parent_notify": True,
            "override_max_minutes": 120,
            "phone_idle_minutes": 10,
        },
        "infrastructure_prefixes": ["48:3F:DA", "94:9F:3E"],
        "oui_categories": {
            "gaming": ["7C:BB:8A", "00:D9:D1"],
            "valve": ["2C:A1:F2"],
        },
        "warning_rooms": ["living_room"],
    }


@pytest.fixture
def sample_holidays():
    """Holiday calendar for testing."""
    return {
        "holidays": [
            {"name": "Test Holiday", "start": "2026-12-25", "end": "2026-12-26"},
            {"name": "March Break", "start": "2027-03-01", "end": "2027-03-05"},
        ],
        "custom": ["2026-10-14"],
    }


@pytest.fixture
def legacy_config():
    """Config using flat curfew/wake (no schedule dict) for backward compat tests."""
    return {
        "family": {
            "jordan": {
                "role": "child",
                "curfew": "21:30",
                "wake": "07:00",
                "phone_mac": "AA:BB:CC:DD:EE:01",
                "personal_devices": [{"name": "Phone", "mac": "AA:BB:CC:DD:EE:01"}],
            },
        },
        "shared_devices": {},
        "screens": {
            "tv": {"name": "TV", "curfew": "22:00", "wake": "07:00", "macs": ["11:22:33:00:0A:10"]},
        },
        "notifications": {"warn_minutes": [10, 5], "override_max_minutes": 120, "phone_idle_minutes": 10},
    }


@pytest.fixture
def tmp_db(tmp_path):
    """Temporary SQLite database path."""
    return tmp_path / "test_usage.db"


@pytest.fixture
def tmp_config_dir(tmp_path, sample_config, sample_holidays):
    """Temporary config directory with devices.yaml and holidays.yaml."""
    import yaml
    config_dir = tmp_path / "screen-time"
    config_dir.mkdir()
    (config_dir / "devices.yaml").write_text(yaml.dump(sample_config))
    (config_dir / "holidays.yaml").write_text(yaml.dump(sample_holidays))
    # PWA directory
    pwa_dir = config_dir / "pwa"
    pwa_dir.mkdir()
    (pwa_dir / "index.html").write_text("<!DOCTYPE html><html><head></head><body>Test PWA</body></html>")
    (pwa_dir / "manifest.json").write_text('{"name":"Test"}')
    return config_dir


@pytest.fixture
def patched_module(tmp_config_dir, tmp_db):
    """Import screen_time with patched paths so it uses temp files."""
    import screen_time as st
    st.DEVICES_PATH = tmp_config_dir / "devices.yaml"
    st.HOLIDAYS_PATH = tmp_config_dir / "holidays.yaml"
    st.DB_PATH = tmp_db
    st.PWA_DIR = tmp_config_dir / "pwa"
    # The one-app UI: point the dist dir at a tmp path
    # that does NOT exist — the default test posture is "not deployed", and
    # a real ~/.sanctum/screen-time/ui-dist must never leak into tests.
    st.UI_DIST_DIR = tmp_config_dir / "ui-dist"
    # Self-advertised identity guard: the live Columbo oracle must
    # never leak in. Absent by default = the guard is blind and adoption behaves
    # as before; tests that exercise the guard write this file themselves.
    st.FW_IDENTITY_PATH = tmp_config_dir / "fw-identity.json"
    st._fw_identity_cache = {"mtime": None, "doc": None}
    st._identity_throttle = {}
    st._config = {}
    st._holidays = {}
    st._known_macs = set()
    st._phone_presence = {}
    st._phone_last_seen = {}
    st._blocked_personal = {}
    st._blocked_shared = {}
    st._blocked_screens = {}
    st._overrides = {}
    st._manual_blocks = {}
    st._warnings_sent = {}
    st._discovered_devices = {}
    st._mac_live_names = {}
    st._winddown_state = {}
    st._slowdown_state = {}
    st._homework_mode = {}
    st._credit_balances = {}
    st._guest_devices = {}
    st._digest_sent_date = None
    st._all_hosts_cache = []
    st._host_online_cache = set()
    st._bridge_token = "test-token"
    # Layer 2 / recovery-era globals — reset so tests don't order-couple
    # (a seeded _drift_state or activity dict must not leak into the next test).
    st._drift_state = {}
    st._reaper_last_run = None
    st._wake_verified = {}
    st._winddown_blocked_macs = {}
    st._activity_nudge_marks = {}
    st._activity_divided_events = {}
    st._activity_divided_episode = {}
    st._activity_hard_stopped = {}
    # Content-aware activity caps: reset the lazily-built connector
    # list + the shadow-mode once-per-day bookkeeping so a connector/state built
    # in one test can't leak into the next.
    st._activity_connectors = None
    st._activity_shadow_stopped = {}
    # Redeemed-credit per-category cap bonuses: reset so a bonus
    # written by a redeem test can't leak a raised cap into the next test.
    st._activity_bonus_minutes = {}
    # Shadow earn + anti-binge bookkeeping —
    # reset so a would-grant / binge level logged in one test cannot leak.
    st._activity_earn_shadow = {}
    st._activity_binge_shadow = {}
    # Budgets: once-per-logical-day shadow marker — reset so
    # an "exhausted" logged in one test can't suppress the marker in the next.
    st._budget_shadow_logged = {}
    st._budget_stopped = {}
    st._budget_bonus_minutes = {}
    # Service rules: what holds on a device, and the devices that wait for theirs.
    st._service_closures = {}
    st._service_rules_due = {}
    st._service_locks = {}
    # Failed-auth rate limiter — reset
    # so a lockout tripped in one test can't 429 an unrelated test's requests,
    # and stale failure windows can't order-couple.
    st._auth_fail_log = {}
    st._auth_lockouts = {}
    # Agent API: in-flight single-use pairing codes —
    # reset so a code minted in one test can't be redeemed (or counted) in the
    # next. agent_devices rows live in the per-test tmp DB and need no reset.
    st._agent_pairing_codes = {}
    # Mirror registry: per-target schedule hashes —
    # repopulated by _load_config below, but reset explicitly so a hash from a
    # previous test's config can never leak a false stale/fresh verdict.
    st._schedule_hashes = {}
    # Slow lane: in-memory mirror of live box-side
    # throttles (box TTL authoritative) — reset so a throttle recorded in one
    # test can't surface in another test's /screen/status.
    st._slowlane = {}
    # Bridge circuit breaker: reset so an open breaker left by a
    # bridge-failure test doesn't make _reconcile_screens early-return (skipping
    # all escalation) in the next test. Same order-coupling guard as above.
    st._bridge_cb = {"consecutive_failures": 0, "open_until": 0.0,
                     "opened_at": 0.0, "alerted": False}
    st.CB_OPEN_SECONDS = st._CB_OPEN_SECONDS_DEFAULT
    # Content-feed breaker — isolated from _bridge_cb.
    # Reset so an open feed breaker / stale stamp from one test can't leak into
    # the next (same order-coupling guard as the enforcement breaker above).
    st._feed_cb = {"consecutive_failures": 0, "open_until": 0.0,
                   "opened_at": 0.0, "alerted": False}
    st._feed_last_success_ts = 0.0
    st.FEED_CB_OPEN_SECONDS = st._FEED_CB_OPEN_SECONDS_DEFAULT
    # Shared HTTP session: the module-global survives across
    # per-test event loops, and .closed stays False after its owning loop
    # dies — a later test would silently reuse a dead-loop session. Drop it;
    # the next _shared_session() use lazily re-creates it on the live loop.
    st._http_session = None
    st._load_config()
    st._load_holidays()
    st._init_db()
    return st
