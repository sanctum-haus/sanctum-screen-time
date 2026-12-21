"""Tests for the 2026-07-17 post-ship fixes.

1. _restore_overrides clamps foreign/v3 rows that exceed override_max_minutes
   (the 12h migrated override that kept a console un-curfewed).
2. _bridge_request retries transient connect-class failures once before
   scoring the circuit breaker (EADDRNOTAVAIL / TimeoutError burst flaps).
3. Unblock never plants a multi-hour re-enforce skip that can suppress the
   next curfew (2026-07-24 Den Room Apple TV E2E).
"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta

import pytest

import screen_time as st


# ── 1. Override restore clamp ────────────────────────────────────────────

def _seed_override(target, expires_at):
    db = sqlite3.connect(str(st.DB_PATH))
    db.execute("INSERT OR REPLACE INTO overrides (target, expires_at) VALUES (?,?)",
               (target, expires_at.isoformat()))
    db.commit()
    db.close()


def _db_expiry(target):
    db = sqlite3.connect(str(st.DB_PATH))
    row = db.execute("SELECT expires_at FROM overrides WHERE target=?",
                     (target,)).fetchone()
    db.close()
    return datetime.fromisoformat(row[0]) if row else None


def test_restore_clamps_beyond_cap(patched_module):
    st = patched_module
    st._init_db()
    st._overrides.clear()
    twelve_h = datetime.now() + timedelta(hours=12)
    _seed_override("nintendo_switch_1", twelve_h)

    st._restore_overrides()

    restored = st._overrides["nintendo_switch_1"]
    cap = datetime.now() + timedelta(minutes=120)
    assert restored <= cap + timedelta(seconds=5), \
        "12h foreign override must be clamped to override_max_minutes"
    # The clamped value must also be persisted, or the next restart
    # re-imports the original 12h row.
    assert _db_expiry("nintendo_switch_1") == restored


def test_restore_keeps_legit_override_untouched(patched_module):
    st = patched_module
    st._init_db()
    st._overrides.clear()
    legit = datetime.now() + timedelta(minutes=90)
    _seed_override("jordan", legit)

    st._restore_overrides()

    assert st._overrides["jordan"] == legit
    assert _db_expiry("jordan") == legit


def test_restore_still_prunes_expired(patched_module):
    st = patched_module
    st._init_db()
    st._overrides.clear()
    _seed_override("stale_target", datetime.now() - timedelta(minutes=5))

    st._restore_overrides()

    assert "stale_target" not in st._overrides
    assert _db_expiry("stale_target") is None


# ── 1b. Unblock must not skip the next curfew (2026-07-24) ───────────────

def test_apply_unblock_override_outside_curfew_plants_nothing(patched_module, monkeypatch):
    """Pre-curfew E2E unblock (the 22:13 Den ATV path) must not invent a
    multi-hour override that suppresses 23:00."""
    st = patched_module
    st._init_db()
    st._overrides.clear()
    monkeypatch.setattr(st, "_target_curfew_active", lambda t: False)

    result = st._apply_unblock_override("first_floor_appletv")

    assert result is None
    assert "first_floor_appletv" not in st._overrides
    assert _db_expiry("first_floor_appletv") is None


def test_apply_unblock_override_during_curfew_plants_short_grace(
        patched_module, monkeypatch):
    """Mid-curfew Unblock needs a brief anti-flap grace so the next 30s tick
    does not immediately re-block — but never hours."""
    st = patched_module
    st._init_db()
    st._overrides.clear()
    monkeypatch.setattr(st, "_target_curfew_active", lambda t: True)
    before = datetime.now()

    result = st._apply_unblock_override("first_floor_appletv")

    assert result is not None
    assert "first_floor_appletv" in st._overrides
    grace_cap = before + timedelta(minutes=st.UNBLOCK_CURFEW_GRACE_MINUTES + 1)
    assert result <= grace_cap
    # Hard regression on the historical 12h write path.
    assert result < before + timedelta(hours=1)
    assert _db_expiry("first_floor_appletv") == result


def test_apply_unblock_override_outside_curfew_preserves_parent_override(
        patched_module, monkeypatch):
    """Unblock outside curfew must not clobber a deliberate /screen/override."""
    st = patched_module
    st._init_db()
    st._overrides.clear()
    parent = datetime.now() + timedelta(minutes=90)
    st._overrides["first_floor_appletv"] = parent
    st._persist_override("first_floor_appletv", parent)
    monkeypatch.setattr(st, "_target_curfew_active", lambda t: False)

    result = st._apply_unblock_override("first_floor_appletv")

    assert result is None
    assert st._overrides["first_floor_appletv"] == parent
    assert _db_expiry("first_floor_appletv") == parent


@pytest.mark.asyncio
async def test_handle_unblock_outside_curfew_no_twelve_hour_override(
        patched_module, monkeypatch):
    """Full handler path: successful Unblock pre-curfew leaves no skip."""
    st = patched_module
    st._init_db()
    st._overrides.clear()
    st._config = {
        "screens": {"first_floor_appletv": {
            "macs": ["A8:51:AB:00:0A:10"],
            "mode": "services",
            "blocked_services": ["youtube", "netflix"],
        }},
        "shared_devices": {},
        "family": {},
        "notifications": {"override_max_minutes": 120},
    }
    monkeypatch.setattr(st, "_target_curfew_active", lambda t: False)

    async def _ok_unblock(session, macs, reason):
        return [{"mac": m, "ok": True} for m in macs]

    monkeypatch.setattr(st, "_apply_unblock_macs", _ok_unblock)

    class _Req:
        async def json(self):
            return {"target": "first_floor_appletv"}

    resp = await st.handle_screen_unblock(_Req())
    assert resp.status == 200
    assert "first_floor_appletv" not in st._overrides


# ── 2. Bridge transient retry ────────────────────────────────────────────

class _FakeResp:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return {"ok": True}


class _FlakySession:
    """Raises `exc` for the first `fail_n` request() calls, then succeeds."""

    def __init__(self, fail_n, exc_factory):
        self.calls = 0
        self.fail_n = fail_n
        self.exc_factory = exc_factory

    def request(self, *a, **k):
        self.calls += 1
        if self.calls <= self.fail_n:
            raise self.exc_factory()
        return _FakeResp()


def _reset_breaker():
    st._bridge_cb["consecutive_failures"] = 0
    st._bridge_cb["open_until"] = 0.0
    st._bridge_cb["alerted"] = False


@pytest.fixture
def bridge_env(patched_module, monkeypatch):
    _reset_breaker()
    monkeypatch.setattr(st, "_get_bridge_token", lambda force_refresh=False: "tok")
    # Retry sleeps 1.5s in production; don't slow the suite down.
    monkeypatch.setattr(st.asyncio, "sleep", _instant_sleep)
    yield
    _reset_breaker()


async def _instant_sleep(_seconds):
    return None


@pytest.mark.asyncio
async def test_transient_failure_retried_once_then_success(bridge_env):
    sess = _FlakySession(fail_n=1, exc_factory=asyncio.TimeoutError)
    res = await st._bridge_request(sess, "GET", "/hosts")
    assert res == {"ok": True}
    assert sess.calls == 2, "one transient failure + one successful retry"
    assert st._bridge_cb["consecutive_failures"] == 0, \
        "a recovered transient must not score the breaker"


@pytest.mark.asyncio
async def test_transient_reset_does_not_score_breaker(bridge_env):
    """ConnectionReset after the single retry is a box-side blip, not :1984 down."""
    sess = _FlakySession(fail_n=5, exc_factory=ConnectionResetError)
    res = await st._bridge_request(sess, "GET", "/hosts")
    assert res is None
    assert sess.calls == 2, "exactly one retry — no unbounded retry loop"
    assert st._bridge_cb["consecutive_failures"] == 0, \
        "box-side reset must not open the enforcement breaker"


@pytest.mark.asyncio
async def test_non_transient_failure_not_retried(bridge_env):
    sess = _FlakySession(fail_n=5, exc_factory=lambda: ValueError("boom"))
    res = await st._bridge_request(sess, "GET", "/hosts")
    assert res is None
    assert sess.calls == 1, "non-transient exceptions must fail immediately"
    assert st._bridge_cb["consecutive_failures"] == 1


# ── 3. Wake guard: a MAC held by another target must not be unpaused ─────
# Regression for 2026-07-18 09:00: shared wake unpaused the PS5 MAC while
# the ps5 screen curfew ran until 10:00 (reconciler re-blocked ~32s later).

PS5_MAC = "2C:9E:00:00:0A:10"


def _seed_screen_hold(st, target="ps5"):
    db = sqlite3.connect(str(st.DB_PATH))
    import holds as holds_mod
    holds_mod.put_hold(db, holds_mod.Hold(
        target=target, kind="curfew", reason="test curfew",
        created_by="system", created_at=datetime.now().isoformat(),
        expires_at=None))
    db.close()


def test_mac_held_elsewhere_blocks_shared_wake(patched_module, monkeypatch):
    st = patched_module
    st._init_db()
    _seed_screen_hold(st, "ps5")
    monkeypatch.setattr(
        st, "_target_hold_macs",
        lambda t: [PS5_MAC] if t == "ps5" else [])
    assert st._mac_held_elsewhere(PS5_MAC, "shared") == "ps5", \
        "shared wake must see the ps5 screen's claim on the shared MAC"


def test_mac_held_elsewhere_ignores_own_target(patched_module, monkeypatch):
    st = patched_module
    st._init_db()
    _seed_screen_hold(st, "ps5")
    monkeypatch.setattr(
        st, "_target_hold_macs",
        lambda t: [PS5_MAC] if t == "ps5" else [])
    assert st._mac_held_elsewhere(PS5_MAC, "ps5") is None, \
        "a target's own hold must not block its own wake"


def test_mac_held_elsewhere_free_mac(patched_module):
    st = patched_module
    st._init_db()
    assert st._mac_held_elsewhere("AA:BB:CC:DD:EE:FF", "shared") is None


def test_mac_held_elsewhere_fails_closed_on_db_error(patched_module, monkeypatch):
    st = patched_module
    st._init_db()
    monkeypatch.setattr(st, "DB_PATH", st.DB_PATH.parent / "nonexistent-dir" / "nope.db")
    assert st._mac_held_elsewhere(PS5_MAC, "shared") == "?", \
        "DB failure must report held (wake retries next tick), never open early"


# ── 4. Orphaned schedule-hold sweep (reaper) ─────────────────────────────
# Regression for 2026-07-18: the v3-migrated curfew hold on `jordan` (a
# member with no macpause devices) was unreachable by every wake branch —
# status showed him blocked forever with curfew_active False.


@pytest.mark.asyncio
async def test_reaper_releases_orphan_macless_curfew_hold(patched_module, monkeypatch):
    st = patched_module
    st._init_db()
    _seed_screen_hold(st, "jordan")  # kind=curfew, expires_at=None
    monkeypatch.setattr(st, "_target_hold_macs", lambda t: [])
    monkeypatch.setattr(st, "_target_curfew_active", lambda t: False)

    await st._reap_expired_holds(session=None)

    db = sqlite3.connect(str(st.DB_PATH))
    rows = db.execute("SELECT * FROM holds WHERE target='jordan'").fetchall()
    db.close()
    assert rows == [], "orphan MAC-less curfew hold must be released"


@pytest.mark.asyncio
async def test_reaper_keeps_macless_hold_while_curfew_active(patched_module, monkeypatch):
    st = patched_module
    st._init_db()
    _seed_screen_hold(st, "jordan")
    monkeypatch.setattr(st, "_target_hold_macs", lambda t: [])
    monkeypatch.setattr(st, "_target_curfew_active", lambda t: True)

    await st._reap_expired_holds(session=None)

    db = sqlite3.connect(str(st.DB_PATH))
    rows = db.execute("SELECT * FROM holds WHERE target='jordan'").fetchall()
    db.close()
    assert len(rows) == 1, "hold must survive while its curfew is active"


@pytest.mark.asyncio
async def test_reaper_keeps_hold_with_real_macs(patched_module, monkeypatch):
    st = patched_module
    st._init_db()
    _seed_screen_hold(st, "ps5")
    monkeypatch.setattr(st, "_target_hold_macs", lambda t: [PS5_MAC])
    monkeypatch.setattr(st, "_target_curfew_active", lambda t: False)

    await st._reap_expired_holds(session=None)

    db = sqlite3.connect(str(st.DB_PATH))
    rows = db.execute("SELECT * FROM holds WHERE target='ps5'").fetchall()
    db.close()
    assert len(rows) == 1, \
        "a hold with real MACs is the schedule engine's to release, not the sweep's"
