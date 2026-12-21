"""Regression tests for the 2026-07-03 screen-time enforcement-gap fixes.

Covers the deep-audit findings: weekend-night-by-calendar-day, nightly-reaper
scheduled inside curfew, credit cache not rehydrated on boot, shared override
not persisted, and manual Block Now reverted by the reconciler.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime

import pytest

import screen_time as st


class _FakeJsonReq:
    def __init__(self, payload):
        self._p = payload
        self.remote = "127.0.0.1"
        self.headers = {}

    async def json(self):
        return self._p


# ── weekend-night is by NIGHT, not calendar day ──────────────────────────
@pytest.mark.parametrize(
    "dt,expected",
    [
        (datetime(2026, 7, 5, 1, 0), True),    # Sun 01:00 -> still Sat night
        (datetime(2026, 7, 4, 6, 0), True),    # Sat 06:00 -> still Fri night
        (datetime(2026, 7, 3, 6, 0), False),   # Fri 06:00 -> Thu school-morning
        (datetime(2026, 7, 3, 23, 0), True),   # Fri 23:00 -> Fri night
        (datetime(2026, 7, 5, 20, 0), False),  # Sun 20:00 -> Sun (school) night
        (datetime(2026, 7, 4, 22, 0), True),   # Sat 22:00 -> Sat night
    ],
)
def test_is_weekend_night_classifies_by_night_not_calendar_day(dt, expected):
    assert st._is_weekend_night(dt) is expected


def test_reaper_hour_is_clear_of_every_curfew():
    # Curfews run evenings->mornings; the reaper must fire in a window where no
    # screen is legitimately blocked, or the sweep is always a no-op.
    assert st.REAPER_HOUR == 13


# ── credit cache rehydrates from the ledger on boot ──────────────────────
def test_restore_credit_balances_rehydrates_from_db(patched_module):
    st = patched_module
    st._init_db()
    db = sqlite3.connect(str(st.DB_PATH))
    db.execute(
        "INSERT INTO credits (timestamp, member, reason, minutes, granted_by) "
        "VALUES (?,?,?,?,?)",
        (datetime.now().isoformat(), "jordan", "chores", 30, "parent"),
    )
    db.execute(
        "INSERT INTO credits (timestamp, member, reason, minutes, granted_by) "
        "VALUES (?,?,?,?,?)",
        (datetime.now().isoformat(), "jordan", "reading", 15, "parent"),
    )
    db.commit()
    db.close()
    st._credit_balances = {}  # simulate a restart wiping the in-memory cache
    st._restore_credit_balances()
    assert st._credit_balances.get("jordan") == 45  # not the 0 that would reject redeem


# ── manual Block Now sets a hold; explicit actions clear it ──────────────
@pytest.mark.asyncio
async def test_manual_block_sets_hold_and_unblock_clears_it(patched_module, monkeypatch):
    st = patched_module
    st._config = {
        "screens": {"basement_tv": {"macs": ["AA:BB:CC:DD:EE:01"]}},
        "shared_devices": {},
    }

    async def _ok_block(session, macs, reason):
        return [{"mac": m, "ok": True} for m in macs]

    async def _ok_unblock(session, macs, reason):
        return [{"mac": m, "ok": True} for m in macs]

    monkeypatch.setattr(st, "_apply_block_macs", _ok_block)
    monkeypatch.setattr(st, "_apply_unblock_macs", _ok_unblock)

    await st.handle_screen_block(_FakeJsonReq({"target": "basement_tv"}))
    assert st._blocked_screens.get("basement_tv") is True
    assert "basement_tv" in st._manual_blocks  # the hold the reconciler respects

    await st.handle_screen_unblock(_FakeJsonReq({"target": "basement_tv"}))
    assert "basement_tv" not in st._manual_blocks  # explicit unblock cancels it


def test_manual_blocks_global_exists():
    # The reconciler revert branches reference _manual_blocks; it must exist as a
    # module global (else a NameError takes down the enforcement loop).
    assert isinstance(st._manual_blocks, dict)


@pytest.mark.asyncio
async def test_manual_block_persistence(patched_module, monkeypatch):
    st = patched_module
    st._config = {
        "screens": {"basement_tv": {"macs": ["AA:BB:CC:DD:EE:01"]}},
        "shared_devices": {},
    }

    async def _ok_block(session, macs, reason):
        return [{"mac": m, "ok": True} for m in macs]

    monkeypatch.setattr(st, "_apply_block_macs", _ok_block)

    # 1. Trigger manual block
    await st.handle_screen_block(_FakeJsonReq({"target": "basement_tv"}))
    assert st._blocked_screens.get("basement_tv") is True
    assert "basement_tv" in st._manual_blocks

    # Check DB entry exists
    db = sqlite3.connect(str(st.DB_PATH))
    row = db.execute("SELECT category FROM blocked_state WHERE target=?", ("basement_tv",)).fetchone()
    db.close()
    assert row is not None
    assert row[0] == "manual"

    # 2. Reset memory state and restore
    st._blocked_screens.clear()
    st._manual_blocks.clear()
    assert "basement_tv" not in st._manual_blocks
    assert "basement_tv" not in st._blocked_screens

    st._restore_blocked_state()
    # v4: the mirror carries the hold's EXPIRY (ISO string) restored from the
    # holds table — not the v3 bare True that re-armed the block forever.
    expires = st._manual_blocks.get("basement_tv")
    assert expires is not None
    assert datetime.fromisoformat(expires) > datetime.now()  # next-wake default
    assert st._blocked_screens.get("basement_tv") is True


@pytest.mark.asyncio
async def test_override_persistence(patched_module):
    st = patched_module
    st._config = {
        "family": {
            "jordan": {
                "role": "child",
                "phone_mac": "AA:BB:CC:DD:EE:01",
                "personal_devices": [],
            }
        },
        "shared_devices": {
            "shared": {"name": "Shared Console", "mac": "CC:DD:EE:00:0A:30"}
        },
        "notifications": {"override_max_minutes": 120}
    }

    # 1. Create a temporary override via handle_screen_override
    await st.handle_screen_override(_FakeJsonReq({"target": "shared", "minutes": 30}))
    assert "shared" in st._overrides

    # Check DB entry exists
    db = sqlite3.connect(str(st.DB_PATH))
    row = db.execute("SELECT expires_at FROM overrides WHERE target=?", ("shared",)).fetchone()
    db.close()
    assert row is not None

    # 2. Clear in-memory _overrides and restore
    st._overrides.clear()
    assert "shared" not in st._overrides

    st._restore_overrides()
    assert "shared" in st._overrides
    expiry = st._overrides["shared"]
    diff = (expiry - datetime.now()).total_seconds()
    assert 25 * 60 < diff < 35 * 60


def test_midnight_spanning_holiday_curfew(patched_module):
    st = patched_module
    st._holidays = {
        "holidays": [
            {"name": "Thanksgiving Monday", "start": "2026-10-12", "end": "2026-10-12"}
        ],
        "custom": []
    }

    # Sunday night Oct 11, preceding the holiday Monday, should be holiday night
    assert st._is_holiday_night(datetime(2026, 10, 11, 23, 30)) is True

    # Monday morning Oct 12, still Sunday night logically, should be holiday night
    assert st._is_holiday_night(datetime(2026, 10, 12, 1, 30)) is True

    # Monday night Oct 12, preceding school Tuesday, should NOT be holiday night
    assert st._is_holiday_night(datetime(2026, 10, 12, 23, 30)) is False


@pytest.mark.asyncio
async def test_credit_partitioning_on_partial_redeem(patched_module, monkeypatch):
    st = patched_module
    st._init_db()
    db = sqlite3.connect(str(st.DB_PATH))
    db.execute(
        "INSERT INTO credits (timestamp, member, reason, minutes, granted_by, redeemed) "
        "VALUES (?,?,?,?,?,0)",
        (datetime.now().isoformat(), "jordan", "chores", 60, "parent")
    )
    db.commit()
    db.close()

    # Rehydrate
    st._restore_credit_balances()
    assert st._credit_balances.get("jordan") == 60

    # Partially redeem 15 minutes
    async def _mock_unblock(session, macs, reason):
        return []
    monkeypatch.setattr(st, "_apply_unblock_macs", _mock_unblock)

    await st.handle_credit_redeem(_FakeJsonReq({"target": "jordan", "minutes": 15}))

    # Verify the remaining balance in memory is 45 minutes
    assert st._credit_balances.get("jordan") == 45

    # Verify DB has correct partitions:
    db = sqlite3.connect(str(st.DB_PATH))
    redeemed = db.execute("SELECT minutes FROM credits WHERE member='jordan' AND redeemed=1").fetchall()
    unredeemed = db.execute("SELECT minutes FROM credits WHERE member='jordan' AND redeemed=0").fetchall()
    db.close()

    assert sum(r[0] for r in redeemed) == 15
    assert sum(u[0] for u in unredeemed) == 45


@pytest.mark.asyncio
async def test_guest_auto_pause_sweeper(patched_module, monkeypatch):
    st = patched_module
    st._init_db()

    # Seed guest_devices DB table
    db = sqlite3.connect(str(st.DB_PATH))
    db.execute(
        "INSERT INTO guest_devices (mac, name, first_seen, last_seen, auto_paused_curfew) "
        "VALUES (?,?,?,?,?)",
        ("GUEST-MAC", "Guest Laptop", datetime.now().isoformat(), datetime.now().isoformat(), 1)
    )
    db.commit()
    db.close()

    # Restore guests
    st._restore_guest_devices()
    assert "GUEST-MAC" in st._guest_devices
    assert st._guest_devices["GUEST-MAC"]["auto_paused_curfew"] is True

    # Mock curfew check to be inactive
    monkeypatch.setattr(st, "_is_any_child_curfew_active", lambda: False)

    # Capture unblocks
    unblocked_macs = []
    async def _mock_unblock_mac(session, mac, reason):
        unblocked_macs.append(mac)
        return {"ok": True}
    monkeypatch.setattr(st, "_unblock_mac", _mock_unblock_mac)

    class DummySession:
        pass

    # Run sweeper
    await st._sweep_guest_devices(DummySession())

    # Assert MAC was unblocked
    assert "GUEST-MAC" in unblocked_macs
    # Assert auto_paused_curfew is now False in memory and DB
    assert st._guest_devices["GUEST-MAC"]["auto_paused_curfew"] is False

    db = sqlite3.connect(str(st.DB_PATH))
    row = db.execute("SELECT auto_paused_curfew FROM guest_devices WHERE mac='GUEST-MAC'").fetchone()
    db.close()
    assert row[0] == 0


def test_midnight_aggregation_reset():
    from activity.aggregator import record_observation, aggregate_minutes, member_total_minutes
    from activity.connectors import ActivityObservation
    import screen_time as st

    # Create in-memory DB and setup schema
    db = sqlite3.connect(":memory:")
    db.executescript(st._ACTIVITY_SCHEMA_SQL)

    mac = "AA:BB:CC:DD:EE:01"
    
    # We check at Friday July 10, 2026 at 10:00 AM
    now_ts = datetime(2026, 7, 10, 10, 0, 0).timestamp()
    
    # Yesterday is Thursday July 9
    yesterday_ts1 = datetime(2026, 7, 9, 20, 0, 0).timestamp()
    yesterday_ts2 = datetime(2026, 7, 9, 20, 1, 0).timestamp()
    
    # Today is Friday July 10
    today_ts1 = datetime(2026, 7, 10, 8, 0, 0).timestamp()
    today_ts2 = datetime(2026, 7, 10, 8, 1, 0).timestamp()

    # Record 2 minutes of activity yesterday
    record_observation(db, ActivityObservation(mac=mac, hostname="youtube.com", seconds=60, bytes_in=100, bytes_out=100, category="youtube", source="test"), now_ts=yesterday_ts1)
    record_observation(db, ActivityObservation(mac=mac, hostname="youtube.com", seconds=60, bytes_in=100, bytes_out=100, category="youtube", source="test"), now_ts=yesterday_ts2)
    
    # Record 2 minutes of activity today
    record_observation(db, ActivityObservation(mac=mac, hostname="youtube.com", seconds=60, bytes_in=100, bytes_out=100, category="youtube", source="test"), now_ts=today_ts1)
    record_observation(db, ActivityObservation(mac=mac, hostname="youtube.com", seconds=60, bytes_in=100, bytes_out=100, category="youtube", source="test"), now_ts=today_ts2)

    # Query with window_seconds = 86400 (24h)
    # The new midnight-aligned window should only count today's 2 minutes (yesterday is excluded)
    res_agg = aggregate_minutes(db, [mac], window_seconds=86400, now_ts=now_ts)
    assert res_agg.get("youtube") == 2

    res_total = member_total_minutes(db, [mac], window_seconds=86400, now_ts=now_ts)
    assert res_total == 2

    # Query with standard 1h window (3600 seconds) - should return 0 minutes since activity is older
    res_agg_1h = aggregate_minutes(db, [mac], window_seconds=3600, now_ts=now_ts)
    assert res_agg_1h.get("youtube", 0) == 0

    db.close()


# ── manual Block Now on a services-mode screen stays DNS-only (hub-safe) ──
# 2026-07-23 23:32: manual block on first_floor_appletv (HomeKit hub,
# mode=services) took the full-MAC path and killed the hub until wake.
@pytest.mark.asyncio
async def test_manual_block_services_mode_stays_dns_only(patched_module, monkeypatch):
    st = patched_module
    st._config = {
        "screens": {"den_appletv": {
            "macs": ["A8:51:AB:00:0A:10"],
            "mode": "services",
            "blocked_services": ["netflix", "crunchyroll"],
            "schedule": {"weekday": {"curfew": "23:00", "wake": "10:00"},
                         "weekend": {"curfew": "23:00", "wake": "10:00"},
                         "holiday": {"curfew": "23:00", "wake": "10:00"}},
        }},
        "shared_devices": {},
    }
    svc_calls, full_calls = [], []

    async def _spy_services(session, mac, services, reason="curfew", expire_at=None):
        svc_calls.append({"mac": mac, "services": list(services),
                          "expire_at": expire_at})
        return {"ok": True}

    async def _spy_full(session, macs, reason):
        full_calls.append(list(macs))
        return [{"mac": m, "ok": True} for m in macs]

    monkeypatch.setattr(st, "_block_services", _spy_services)
    monkeypatch.setattr(st, "_apply_block_macs", _spy_full)

    resp = await st.handle_screen_block(
        _FakeJsonReq({"target": "den_appletv", "minutes": 45}))
    assert resp.status == 200
    assert not full_calls, "services-mode screen must NEVER take the full-MAC path"
    assert svc_calls and svc_calls[0]["services"] == ["netflix", "crunchyroll"]
    # DNS rules must be bounded (2026-04-18 stale-rule lesson): explicit
    # minutes -> now+45m expiry on the bridge rule.
    assert svc_calls[0]["expire_at"] is not None
    assert "den_appletv" in st._manual_blocks  # hold semantics unchanged


@pytest.mark.asyncio
async def test_manual_block_services_mode_default_expiry_is_next_wake(
        patched_module, monkeypatch):
    st = patched_module
    st._config = {
        "screens": {"den_appletv": {
            "macs": ["A8:51:AB:00:0A:10"],
            "mode": "services",
            "blocked_services": ["netflix"],
            "schedule": {"weekday": {"curfew": "23:00", "wake": "10:00"},
                         "weekend": {"curfew": "23:00", "wake": "10:00"},
                         "holiday": {"curfew": "23:00", "wake": "10:00"}},
        }},
        "shared_devices": {},
    }
    seen = {}

    async def _spy_services(session, mac, services, reason="curfew", expire_at=None):
        seen["expire_at"] = expire_at
        return {"ok": True}

    monkeypatch.setattr(st, "_block_services", _spy_services)

    resp = await st.handle_screen_block(_FakeJsonReq({"target": "den_appletv"}))
    assert resp.status == 200
    # No minutes given -> rule bound to the screen's own next wake, mirroring
    # the curfew path (never an un-expiring rule).
    assert seen["expire_at"] is not None
    import time as _time
    assert seen["expire_at"] > _time.time()
