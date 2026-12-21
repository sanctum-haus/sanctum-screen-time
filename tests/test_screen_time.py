"""Tests for the Screen Time parental control system.

Covers: schedule resolution, curfew detection, API endpoints,
enforcement logic, auto-discovery, credits, and homework mode.
"""
import sqlite3
from datetime import date, datetime, time, timedelta
from unittest.mock import patch, AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase, TestClient, TestServer

# ── Schedule Resolution ───────────────────────────────────────


class TestScheduleResolution:
    """Test _get_effective_schedule() — weekday/weekend/holiday logic."""

    def test_weekday_schedule(self, patched_module):
        st = patched_module
        info = st._cfg("family")["jordan"]
        # Monday at 20:00
        with patch("screen_time.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 4, 13, 20, 0)  # Monday
            mock_dt.strptime = datetime.strptime
            curfew, wake, stype = st._get_effective_schedule(info, datetime(2026, 4, 13, 20, 0))
        assert curfew == "21:30"
        assert wake == "07:00"
        assert stype == "weekday"

    def test_friday_night_is_weekend(self, patched_module):
        st = patched_module
        info = st._cfg("family")["jordan"]
        curfew, wake, stype = st._get_effective_schedule(info, datetime(2026, 4, 17, 21, 0))  # Friday
        assert curfew == "23:00"
        assert wake == "09:00"
        assert stype == "weekend"

    def test_saturday_night_is_weekend(self, patched_module):
        st = patched_module
        info = st._cfg("family")["jordan"]
        curfew, wake, stype = st._get_effective_schedule(info, datetime(2026, 4, 18, 21, 0))  # Saturday
        assert curfew == "23:00"
        assert stype == "weekend"

    def test_sunday_is_weekday(self, patched_module):
        st = patched_module
        info = st._cfg("family")["jordan"]
        curfew, wake, stype = st._get_effective_schedule(info, datetime(2026, 4, 19, 20, 0))  # Sunday
        assert curfew == "21:30"
        assert stype == "weekday"

    def test_holiday_overrides_weekday(self, patched_module):
        st = patched_module
        info = st._cfg("family")["jordan"]
        # Dec 25 2026 is a Friday — holiday should override weekend
        curfew, wake, stype = st._get_effective_schedule(info, datetime(2026, 12, 25, 20, 0))
        assert curfew == "23:00"
        assert stype == "holiday"

    def test_custom_holiday(self, patched_module):
        st = patched_module
        info = st._cfg("family")["jordan"]
        # Oct 14 2026 is a Wednesday — custom holiday. Tuesday night preceding should be relaxed.
        curfew, wake, stype = st._get_effective_schedule(info, datetime(2026, 10, 13, 20, 0))
        assert curfew == "23:00"
        assert stype == "holiday"

        # Wednesday night of the holiday (preceding school day Thursday) should be strict.
        curfew, wake, stype = st._get_effective_schedule(info, datetime(2026, 10, 14, 20, 0))
        assert curfew == "21:30"
        assert stype == "weekday"

    def test_legacy_format_no_schedule_dict(self, patched_module, legacy_config):
        st = patched_module
        info = legacy_config["family"]["jordan"]
        curfew, wake, stype = st._get_effective_schedule(info)
        assert curfew == "21:30"
        assert wake == "07:00"
        assert stype == "legacy"

    def test_screen_with_schedule(self, patched_module):
        st = patched_module
        screen = st._cfg("screens")["test_appletv"]
        curfew, wake, stype = st._get_effective_schedule(screen, datetime(2026, 4, 17, 21, 0))  # Friday
        assert curfew == "23:30"
        assert stype == "weekend"

    def test_screen_legacy_format(self, patched_module):
        st = patched_module
        screen = st._cfg("screens")["test_tv"]
        curfew, wake, stype = st._get_effective_schedule(screen)
        assert curfew == "22:00"
        assert stype == "legacy"


# ── Curfew Detection ─────────────────────────────────────────


class TestCurfewDetection:
    """Test _is_curfew_active() and _minutes_until()."""

    def test_active_after_curfew(self, patched_module):
        st = patched_module
        with patch("screen_time.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 4, 13, 22, 0)
            assert st._is_curfew_active("21:30", "07:00") is True

    def test_inactive_before_curfew(self, patched_module):
        st = patched_module
        with patch("screen_time.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 4, 13, 21, 0)
            assert st._is_curfew_active("21:30", "07:00") is False

    def test_inactive_during_day(self, patched_module):
        st = patched_module
        with patch("screen_time.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 4, 13, 14, 0)
            assert st._is_curfew_active("21:30", "07:00") is False

    def test_active_at_2am(self, patched_module):
        st = patched_module
        with patch("screen_time.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 4, 13, 2, 0)
            assert st._is_curfew_active("21:30", "07:00") is True

    def test_inactive_after_wake(self, patched_module):
        st = patched_module
        with patch("screen_time.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 4, 13, 8, 0)
            assert st._is_curfew_active("21:30", "07:00") is False

    def test_minutes_until_positive(self, patched_module):
        st = patched_module
        with patch("screen_time.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 4, 13, 21, 0)
            mins = st._minutes_until("21:30")
            assert 29 <= mins <= 31

    def test_minutes_until_negative_after_curfew(self, patched_module):
        st = patched_module
        with patch("screen_time.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 4, 13, 22, 0)
            mins = st._minutes_until("21:30")
            assert mins < 0


# ── Holiday Detection ─────────────────────────────────────────


class TestHolidayDetection:

    def test_is_holiday_ranged(self, patched_module):
        st = patched_module
        is_hol, name = st._is_holiday(datetime(2026, 12, 25))
        assert is_hol is True
        assert name == "Test Holiday"

    def test_is_not_holiday(self, patched_module):
        st = patched_module
        is_hol, _ = st._is_holiday(datetime(2026, 6, 15))
        assert is_hol is False

    def test_custom_holiday_date(self, patched_module):
        st = patched_module
        is_hol, name = st._is_holiday(datetime(2026, 10, 14))
        assert is_hol is True

    def test_march_break(self, patched_module):
        st = patched_module
        is_hol, name = st._is_holiday(datetime(2027, 3, 3))
        assert is_hol is True
        assert "March Break" in name


# ── Auto-Discovery ────────────────────────────────────────────


class TestAutoDiscovery:

    def test_private_mac_detection(self, patched_module):
        st = patched_module
        assert st._is_private_mac("F6:2A:B9:00:0A:10") is True   # Bit 1 set
        assert st._is_private_mac("3C:8C:F8:00:0A:10") is False  # Bit 1 not set

    def test_hostname_matching_jordan(self, patched_module):
        st = patched_module
        owner, _ = st._find_owner_by_hostname("Jordan's iPhone")
        assert owner == "jordan"

    def test_hostname_matching_unknown(self, patched_module):
        st = patched_module
        owner, _ = st._find_owner_by_hostname("Galaxy-S10")
        assert owner is None

    def test_gaming_oui_classification(self, patched_module):
        st = patched_module
        cat, mfr = st._classify_mac("7C:BB:8A:00:0A:10")
        assert cat == "gaming"
        assert "Nintendo" in mfr

    def test_infrastructure_excluded(self, patched_module):
        st = patched_module
        cat, _ = st._classify_mac("94:9F:3E:00:0A:10")
        assert cat == "infrastructure"

    def test_valve_steam_deck(self, patched_module):
        st = patched_module
        cat, mfr = st._classify_mac("2C:A1:F2:00:0A:30")
        assert cat == "valve"

    def test_unknown_device(self, patched_module):
        st = patched_module
        cat, _ = st._classify_mac("AA:AA:AA:00:0A:10", "Random Device")
        assert cat == "unknown"


# ── Weekend Detection ─────────────────────────────────────────


class TestWeekendDetection:

    def test_friday_is_weekend_night(self, patched_module):
        st = patched_module
        assert st._is_weekend_night(datetime(2026, 4, 17, 21, 0)) is True  # Friday

    def test_saturday_is_weekend_night(self, patched_module):
        st = patched_module
        assert st._is_weekend_night(datetime(2026, 4, 18, 21, 0)) is True  # Saturday

    def test_sunday_is_not_weekend_night(self, patched_module):
        st = patched_module
        assert st._is_weekend_night(datetime(2026, 4, 19, 21, 0)) is False  # Sunday

    def test_wednesday_is_not_weekend_night(self, patched_module):
        st = patched_module
        assert st._is_weekend_night(datetime(2026, 4, 15, 21, 0)) is False  # Wednesday


# ── Config Safety ─────────────────────────────────────────────


class TestConfigSafety:

    def test_cfg_returns_empty_dict_for_none(self, patched_module):
        st = patched_module
        st._config["shared_devices"] = None
        result = st._cfg("shared_devices")
        assert result == {}

    def test_cfg_returns_value_when_present(self, patched_module):
        st = patched_module
        result = st._cfg("family")
        assert "jordan" in result

    def test_cfg_returns_default_for_missing_key(self, patched_module):
        st = patched_module
        result = st._cfg("nonexistent", {"fallback": True})
        assert result == {"fallback": True}


# ── Credits DB ────────────────────────────────────────────────


class TestCreditsDB:

    def test_credit_table_exists(self, patched_module, tmp_db):
        st = patched_module
        db = sqlite3.connect(str(tmp_db))
        cursor = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='credits'")
        assert cursor.fetchone() is not None
        db.close()

    def test_guest_devices_table_exists(self, patched_module, tmp_db):
        st = patched_module
        db = sqlite3.connect(str(tmp_db))
        cursor = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='guest_devices'")
        assert cursor.fetchone() is not None
        db.close()

    def test_enforcement_log_table(self, patched_module, tmp_db):
        st = patched_module
        db = sqlite3.connect(str(tmp_db))
        db.execute("INSERT INTO enforcement_log (timestamp, target, action, reason, macs) VALUES (?,?,?,?,?)",
                   (datetime.now().isoformat(), "test", "block", "test", "AA:BB:CC:DD:EE:FF"))
        db.commit()
        row = db.execute("SELECT COUNT(*) FROM enforcement_log").fetchone()
        assert row[0] == 1
        db.close()


# ── API Endpoint Tests (aiohttp test client) ─────────────────


@pytest.fixture
def app(patched_module):
    """Create a test aiohttp app with screen time routes."""
    st = patched_module
    application = web.Application()
    st.register_screen_routes(application)
    return application


@pytest.fixture
async def client(app, aiohttp_client):
    """aiohttp test client."""
    return await aiohttp_client(app)


@pytest.mark.asyncio
async def test_status_endpoint(client):
    resp = await client.get("/screen/status")
    assert resp.status == 200
    data = await resp.json()
    assert "children" in data
    assert "screens" in data
    assert "shared_devices" in data
    assert data["children"][0]["name"] == "jordan"


@pytest.mark.asyncio
async def test_schedule_endpoint(client):
    resp = await client.get("/screen/schedule?child=jordan")
    assert resp.status == 200
    data = await resp.json()
    assert "schedules" in data
    assert "jordan" in data["schedules"]
    sched = data["schedules"]["jordan"]
    assert "weekday" in sched
    assert "weekend" in sched
    assert sched["weekday"]["curfew"] == "21:30"
    for key in ("friday", "saturday", "sunday", "holiday", "study_mode"):
        assert key in sched


def test_public_clock_reads_yaml_minutes(patched_module):
    st = patched_module
    assert st._public_clock(1290) == "21:30"
    assert st._public_clock(time(16, 0)) == "16:00"
    assert st._public_clock("07:00") == "07:00"
    assert st._public_clock(None) is None
    assert st._public_clock("") is None


@pytest.mark.asyncio
async def test_schedule_endpoint_names_each_day(client, patched_module):
    """Named days and study_mode reach the parent screen as HH:MM and a date."""
    st = patched_module
    sched = st._cfg("family")["jordan"]["schedule"]
    saved = {key: sched.get(key) for key in ("friday", "study_mode")}
    sched["friday"] = {"curfew": 23 * 60, "wake": time(16, 0)}
    sched["study_mode"] = {
        "curfew": "20:00",
        "wake": "07:00",
        "enabled": False,
        "until": date(2026, 12, 1),
    }
    try:
        resp = await client.get("/screen/schedule?child=jordan")
        assert resp.status == 200
        body = await resp.json()
        jordan = body["schedules"]["jordan"]
        assert jordan["friday"] == {"curfew": "23:00", "wake": "16:00"}
        assert jordan["study_mode"]["curfew"] == "20:00"
        assert jordan["study_mode"]["enabled"] is False
        assert jordan["study_mode"]["until"] == "2026-12-01"
        assert jordan["saturday"] == {}
        assert jordan["sunday"] == {}
    finally:
        for key, value in saved.items():
            if value is None:
                sched.pop(key, None)
            else:
                sched[key] = value


@pytest.mark.asyncio
async def test_override_max_limit(client):
    resp = await client.post("/screen/override", json={"target": "shared", "minutes": 999})
    assert resp.status == 400
    data = await resp.json()
    assert "Max" in data.get("error", "")


@pytest.mark.asyncio
async def test_homework_start_stop(client):
    # Start
    resp = await client.post("/screen/homework", json={"target": "jordan", "action": "start", "minutes": 60})
    assert resp.status == 200
    data = await resp.json()
    assert data["status"] == "started"

    # Check status
    resp = await client.get("/screen/homework/status")
    data = await resp.json()
    assert "jordan" in data
    assert data["jordan"]["active"] is True

    # Stop
    resp = await client.post("/screen/homework", json={"target": "jordan", "action": "stop"})
    assert resp.status == 200


@pytest.mark.asyncio
async def test_credit_grant_and_balance(client):
    resp = await client.post("/screen/credit", json={
        "target": "jordan", "reason": "Test chore", "minutes": 15, "granted_by": "dan"
    })
    assert resp.status == 200
    data = await resp.json()
    assert data["balance"] == 15

    resp = await client.get("/screen/credits?target=jordan")
    data = await resp.json()
    assert data["balance"] == 15
    assert len(data["credits"]) == 1


@pytest.mark.asyncio
async def test_credit_daily_cap(client):
    # Grant up to cap
    for i in range(6):
        await client.post("/screen/credit", json={"target": "jordan", "reason": f"task{i}", "minutes": 15, "granted_by": "dan"})
    # This should exceed 90 min cap
    resp = await client.post("/screen/credit", json={"target": "jordan", "reason": "over", "minutes": 15, "granted_by": "dan"})
    assert resp.status == 400
    data = await resp.json()
    assert "cap" in data.get("error", "").lower() or "Daily" in data.get("error", "")


@pytest.mark.asyncio
async def test_credit_redeem_insufficient(client):
    resp = await client.post("/screen/credit/redeem", json={"target": "jordan", "minutes": 999})
    assert resp.status == 400
    data = await resp.json()
    assert "Insufficient" in data.get("error", "")


@pytest.mark.asyncio
async def test_guests_empty(client):
    resp = await client.get("/screen/guests")
    assert resp.status == 200
    data = await resp.json()
    assert data["count"] == 0


@pytest.mark.asyncio
async def test_digest_endpoint(client):
    resp = await client.get("/screen/digest?days=7")
    assert resp.status == 200
    data = await resp.json()
    assert "nights_enforced" in data
    assert "total_blocks" in data


@pytest.mark.asyncio
async def test_reload_endpoint(client):
    resp = await client.post("/screen/reload")
    assert resp.status == 200
    data = await resp.json()
    assert data["status"] == "reloaded"


@pytest.mark.asyncio
async def test_pwa_serves_html(client):
    resp = await client.get("/")
    assert resp.status == 200
    text = await resp.text()
    assert "<!DOCTYPE html>" in text


@pytest.mark.asyncio
async def test_pwa_manifest(client):
    resp = await client.get("/pwa/manifest.json")
    assert resp.status == 200
    data = await resp.json()
    assert "name" in data


@pytest.mark.asyncio
async def test_block_unknown_target(client):
    resp = await client.post("/screen/block", json={"target": "nonexistent"})
    assert resp.status == 400


@pytest.mark.asyncio
async def test_homework_unknown_member(client):
    resp = await client.post("/screen/homework", json={"target": "nobody", "action": "start"})
    assert resp.status == 400


# ── Layer 1 — Honest API + Bounded State (regressions for 2026-04-24) ─

class TestHonestUnblockAPI:
    """Lock in honest /screen/unblock semantics: 200 only on full success.

    Tonight's incident: API returned 200 + `{"status":"unblocked"}` while one
    MAC silently stayed at acl=False and three Living Room MACs kept 115
    stale DNS blocks. Jordan had no TV. The bug was the handler not
    propagating per-MAC results from _unblock_mac.
    """

    @pytest.mark.asyncio
    async def test_unblock_returns_502_when_any_mac_fails(self, client, patched_module):
        st = patched_module
        # Two TV MACs configured. _unblock_mac succeeds for first, fails for second.
        with patch.object(st, "_unblock_mac", new=AsyncMock(side_effect=[{"ok": True}, None])), \
             patch.object(st, "_unblock_services", new=AsyncMock(return_value={"ok": True, "cleaned": 0, "failures": []})):
            resp = await client.post("/screen/unblock", json={"target": "test_appletv"})
        assert resp.status == 502
        body = await resp.json()
        assert body["status"] == "unblocked_partial"
        assert len(body["failures"]) == 1
        assert body["failures"][0]["error"] == "unblock_failed"

    @pytest.mark.asyncio
    async def test_unblock_returns_502_when_unrules_drift(self, client, patched_module):
        st = patched_module
        # MAC ACL flips fine, but stale DNS rules can't be cleared.
        drifting = AsyncMock(return_value={
            "ok": False, "cleaned": 0,
            "failures": [{"mac": "DD:EE:FF:00:0A:31", "stage": "delete", "pid": 481}],
        })
        with patch.object(st, "_unblock_mac", new=AsyncMock(return_value={"ok": True})), \
             patch.object(st, "_unblock_services", new=drifting):
            resp = await client.post("/screen/unblock", json={"target": "test_appletv"})
        assert resp.status == 502
        body = await resp.json()
        assert "unrules_drift" in body["failures"][0]["error"]

    @pytest.mark.asyncio
    async def test_unblock_200_when_every_mac_clean(self, client, patched_module, monkeypatch):
        st = patched_module
        # Outside curfew: success must NOT plant a long re-enforce skip
        # (2026-07-24: 12h post-unblock override skipped the next curfew).
        monkeypatch.setattr(st, "_target_curfew_active", lambda t: False)
        with patch.object(st, "_unblock_mac", new=AsyncMock(return_value={"ok": True})), \
             patch.object(st, "_unblock_services", new=AsyncMock(return_value={"ok": True, "cleaned": 0, "failures": []})):
            resp = await client.post("/screen/unblock", json={"target": "test_appletv"})
        assert resp.status == 200
        body = await resp.json()
        assert body["status"] == "unblocked"
        assert body["failures"] == []
        assert "test_appletv" not in st._overrides


class TestHonestBlockAPI:
    """Symmetrical contract for /screen/block."""

    @pytest.mark.asyncio
    async def test_block_returns_502_on_partial_failure(self, client, patched_module):
        # test_appletv is mode=services: manual blocks stay DNS-only (hub-safe,
        # 2026-07-24), so the partial failure is injected at _block_services.
        st = patched_module
        with patch.object(st, "_block_services", new=AsyncMock(side_effect=[None, {"ok": True}])):
            resp = await client.post("/screen/block", json={"target": "test_appletv"})
        assert resp.status == 502
        body = await resp.json()
        assert body["status"] == "blocked_partial"
        assert len(body["failures"]) == 1

    @pytest.mark.asyncio
    async def test_block_returns_502_on_full_path_failure(self, client, patched_module):
        # test_tv has no mode -> pause-mode: the full-MAC path keeps the same
        # honesty contract (regression guard for the services-mode reroute).
        st = patched_module
        with patch.object(st, "_block_mac", new=AsyncMock(side_effect=[None])):
            resp = await client.post("/screen/block", json={"target": "test_tv"})
        assert resp.status == 502
        body = await resp.json()
        assert body["status"] == "blocked_partial"
        assert len(body["failures"]) == 1


class TestRuleExpiryPropagation:
    """B — every _block_services call must carry an expire fence.

    Stale rules without expiry are how 115 permanent DNS blocks accumulated
    on the Living Room MACs since 2026-04-18.
    """

    @pytest.mark.asyncio
    async def test_block_services_passes_expire_to_bridge(self, patched_module):
        st = patched_module
        captured = {}

        async def fake_post(session, path, data=None):
            captured["path"] = path
            captured["data"] = data
            return {"success": True}

        with patch.object(st, "_bridge_post", new=fake_post):
            async with __import__("aiohttp").ClientSession() as session:
                expire_ts = int(datetime(2026, 4, 25, 9, 0).timestamp())
                await st._block_services(session, "AA:BB:CC:DD:EE:01",
                                         ["netflix"], "test", expire_at=expire_ts)
        assert captured["path"].endswith("/rules")
        assert captured["data"]["expire"] == expire_ts
        assert captured["data"]["action"] == "block"

    @pytest.mark.asyncio
    async def test_block_services_warns_when_expire_missing(self, patched_module, caplog):
        st = patched_module

        async def fake_post(session, path, data=None):
            return {"success": True}

        import logging
        with patch.object(st, "_bridge_post", new=fake_post), caplog.at_level(logging.WARNING):
            async with __import__("aiohttp").ClientSession() as session:
                await st._block_services(session, "AA:BB:CC:DD:EE:01", ["tiktok"], "test")
        assert any("without expire" in r.message for r in caplog.records)


class TestNextWakeUnix:
    """Helper used to compute rule expiry — must produce a future timestamp."""

    def test_next_wake_today_when_before_wake(self, patched_module):
        st = patched_module
        info = st._cfg("family")["jordan"]
        # Tuesday 03:00 — wake is 07:00 same day (weekday schedule)
        dt = datetime(2026, 4, 14, 3, 0)
        expire_at = st._next_wake_unix(info, dt=dt, buffer_seconds=0)
        assert expire_at == int(datetime(2026, 4, 14, 7, 0).timestamp())

    def test_next_wake_tomorrow_when_past_wake(self, patched_module):
        st = patched_module
        info = st._cfg("family")["jordan"]
        # Tuesday 22:00 — next wake is 07:00 the following day
        dt = datetime(2026, 4, 14, 22, 0)
        expire_at = st._next_wake_unix(info, dt=dt, buffer_seconds=0)
        assert expire_at == int(datetime(2026, 4, 15, 7, 0).timestamp())

    def test_buffer_added(self, patched_module):
        st = patched_module
        info = st._cfg("family")["jordan"]
        dt = datetime(2026, 4, 14, 3, 0)
        base = st._next_wake_unix(info, dt=dt, buffer_seconds=0)
        with_buffer = st._next_wake_unix(info, dt=dt, buffer_seconds=3600)
        assert with_buffer - base == 3600


class TestLayer2Reconciler:
    """Reconciler converges intended (force-flow belief) vs observed (Firewalla truth).

    The 2026-04-25 outage masked drift because force-flow only tracked its own
    in-memory _blocked_screens. The reconciler closes that loop.
    """

    @pytest.mark.asyncio
    async def test_no_drift_when_aligned(self, patched_module):
        st = patched_module
        # Neither screen blocked. test_tv (pause): acl=True → allowed.
        # test_appletv (services): conf absent → allowed. Both aligned.
        async def host_get(session, path):
            return {"policy": {"acl": True}}
        with patch.object(st, "_bridge_get", new=host_get), \
             patch.object(st, "_firewalla_conf_present", return_value=False), \
             patch.object(st, "_apply_block_macs", new=AsyncMock()) as block_mock, \
             patch.object(st, "_apply_unblock_macs", new=AsyncMock()) as unblock_mock, \
             patch.object(st, "_notify_parents", new=AsyncMock()) as notify:
            async with __import__("aiohttp").ClientSession() as session:
                await st._reconcile_screens(session)
        block_mock.assert_not_called()
        unblock_mock.assert_not_called()
        notify.assert_not_called()
        assert "test_appletv" not in st._drift_state

    @pytest.mark.asyncio
    async def test_drift_logged_but_no_alarm_below_threshold(self, patched_module):
        st = patched_module
        # Mark intended as blocked, observed as allowed → drift.
        # test_appletv is services-mode: conf absent → observed allowed.
        st._blocked_screens["test_appletv"] = True
        async def host_get(session, path):
            return {"policy": {"acl": True}}  # test_tv allowed (not blocked)
        with patch.object(st, "_bridge_get", new=host_get), \
             patch.object(st, "_firewalla_conf_present", return_value=False), \
             patch.object(st, "_block_services", new=AsyncMock(return_value={"ok": True})), \
             patch.object(st, "_apply_block_macs", new=AsyncMock(return_value=[])), \
             patch.object(st, "_apply_unblock_macs", new=AsyncMock()), \
             patch.object(st, "_notify_parents", new=AsyncMock()) as notify:
            async with __import__("aiohttp").ClientSession() as session:
                await st._reconcile_screens(session)
        assert "test_appletv" in st._drift_state
        # No alarm yet — under threshold.
        notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_alarm_fires_once_after_drift_threshold(self, patched_module):
        st = patched_module
        st._blocked_screens["test_appletv"] = True
        # Pre-seed drift past the alarm threshold but well under the fail-closed
        # grace, so this exercises the warn alarm (once) without escalating.
        st._drift_state["test_appletv"] = {
            "since": datetime.now() - timedelta(seconds=st.DRIFT_ALARM_SECONDS + 10),
            "alarm_sent": False,
        }
        async def host_get(session, path):
            return {"policy": {"acl": True}}
        with patch.object(st, "_bridge_get", new=host_get), \
             patch.object(st, "_firewalla_conf_present", return_value=False), \
             patch.object(st, "_block_services", new=AsyncMock(return_value={"ok": True})), \
             patch.object(st, "_apply_block_macs", new=AsyncMock(return_value=[])), \
             patch.object(st, "_apply_unblock_macs", new=AsyncMock()), \
             patch.object(st, "_notify_parents", new=AsyncMock()) as notify:
            async with __import__("aiohttp").ClientSession() as session:
                await st._reconcile_screens(session)
                # Second pass — alarm should NOT fire again.
                await st._reconcile_screens(session)
        assert notify.call_count == 1
        assert st._drift_state["test_appletv"]["alarm_sent"] is True

    @pytest.mark.asyncio
    async def test_skips_silently_when_bridge_unreachable(self, patched_module):
        st = patched_module
        # Bridge returns None for the pause-mode screen (test_tv) — outage
        # scenario like 2026-04-25 → that screen must be skipped silently.
        # test_appletv (services) is taken out of play by reporting its conf
        # present (blocked == intended) so it simply converges; services mode
        # has no separate "unreachable" signal (the conf helper collapses SSH
        # errors to absent, which the fail-closed grace window absorbs).
        st._blocked_screens["test_appletv"] = True
        async def host_get(session, path):
            return None
        with patch.object(st, "_bridge_get", new=host_get), \
             patch.object(st, "_firewalla_conf_present", return_value=True), \
             patch.object(st, "_block_services", new=AsyncMock(return_value={"ok": True})), \
             patch.object(st, "_apply_block_macs", new=AsyncMock()) as block_mock, \
             patch.object(st, "_apply_unblock_macs", new=AsyncMock()), \
             patch.object(st, "_notify_parents", new=AsyncMock()) as notify:
            async with __import__("aiohttp").ClientSession() as session:
                await st._reconcile_screens(session)
        # Pause-mode screen skipped (None), services screen converged → no pause,
        # no alarm. The bridge outage is the bridge watchdog's job to flag.
        block_mock.assert_not_called()
        notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_drift_clears_on_convergence(self, patched_module):
        st = patched_module
        st._drift_state["test_appletv"] = {
            "since": datetime.now() - timedelta(seconds=10),
            "alarm_sent": False,
        }
        # No screens blocked + observed allowed = aligned. test_appletv
        # (services): conf absent → allowed.
        async def host_get(session, path):
            return {"policy": {"acl": True}}
        with patch.object(st, "_bridge_get", new=host_get), \
             patch.object(st, "_firewalla_conf_present", return_value=False), \
             patch.object(st, "_notify_parents", new=AsyncMock()):
            async with __import__("aiohttp").ClientSession() as session:
                await st._reconcile_screens(session)
        assert "test_appletv" not in st._drift_state


class TestLayer2Reaper:
    """Reaper sweeps stale DNS-block rules nightly at REAPER_HOUR."""

    @pytest.mark.asyncio
    async def test_no_op_outside_reaper_hour(self, patched_module):
        st = patched_module
        not_reaper_hour = (st.REAPER_HOUR + 6) % 24
        with patch("screen_time.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 4, 26, not_reaper_hour, 30)
            mock_dt.strptime = datetime.strptime
            with patch.object(st, "_bridge_get", new=AsyncMock()) as bridge_mock:
                async with __import__("aiohttp").ClientSession() as session:
                    await st._reap_stale_rules(session)
        bridge_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_runs_at_reaper_hour_and_marks_done(self, patched_module):
        st = patched_module
        st._reaper_last_run = None
        with patch("screen_time.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 4, 26, st.REAPER_HOUR, 5)
            mock_dt.strptime = datetime.strptime
            with patch.object(st, "_bridge_get", new=AsyncMock(return_value={"policies": []})), \
                 patch.object(st, "_unblock_services", new=AsyncMock()), \
                 patch.object(st, "_notify_parents", new=AsyncMock()):
                async with __import__("aiohttp").ClientSession() as session:
                    await st._reap_stale_rules(session)
        assert st._reaper_last_run == "2026-04-26"

    @pytest.mark.asyncio
    async def test_idempotent_within_same_day(self, patched_module):
        st = patched_module
        st._reaper_last_run = "2026-04-26"
        with patch("screen_time.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 4, 26, st.REAPER_HOUR, 5)
            mock_dt.strptime = datetime.strptime
            with patch.object(st, "_bridge_get", new=AsyncMock()) as bridge_mock:
                async with __import__("aiohttp").ClientSession() as session:
                    await st._reap_stale_rules(session)
        bridge_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_currently_blocked_screens(self, patched_module):
        """Reaper only cleans rules on screens that should NOT be blocked.
        Screens currently in _blocked_screens have legitimate rules — leave them alone."""
        st = patched_module
        st._reaper_last_run = None
        st._blocked_screens["test_appletv"] = True  # shouldn't be touched
        captured = []
        async def fake_bridge_get(session, path):
            captured.append(path)
            return {"policies": []}
        with patch("screen_time.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 4, 26, st.REAPER_HOUR, 5)
            mock_dt.strptime = datetime.strptime
            with patch.object(st, "_bridge_get", new=fake_bridge_get), \
                 patch.object(st, "_unblock_services", new=AsyncMock()), \
                 patch.object(st, "_notify_parents", new=AsyncMock()):
                async with __import__("aiohttp").ClientSession() as session:
                    await st._reap_stale_rules(session)
        # Verify no /policies?mac=... path queried any test_appletv MAC
        appletv_macs = ["DD:EE:FF:00:0A:31", "DD:EE:FF:00:0A:32"]
        for mac in appletv_macs:
            assert not any(mac in p for p in captured), \
                f"reaper queried {mac} but test_appletv was blocked — should be skipped"


class TestUnblockServicesHonestReturn:
    """C — _unblock_services must propagate per-policy delete failures."""

    @pytest.mark.asyncio
    async def test_returns_ok_when_bulk_endpoint_succeeds(self, patched_module):
        st = patched_module
        with patch.object(st, "_bridge_post",
                          new=AsyncMock(return_value={"success": True, "cleaned": 7})), \
             patch.object(st, "_purge_dnsmasq_residual", return_value=0):
            async with __import__("aiohttp").ClientSession() as session:
                result = await st._unblock_services(session, "AA:BB:CC:DD:EE:01", [], "test")
        assert result["ok"] is True
        assert result["cleaned"] == 7
        assert result["failures"] == []

    @pytest.mark.asyncio
    async def test_purges_stale_confs_when_bridge_lies(self, patched_module):
        """MSP policy:delete lies (success but leaves policy_N.conf). Unblock
        must purge the residue on the box so the device is really unblocked,
        not NXDOMAIN'd until the next r2d2 sweep (the AppleTV-loses-Netflix bug)."""
        st = patched_module
        with patch.object(st, "_bridge_post",
                          new=AsyncMock(return_value={"success": True, "cleaned": 0})), \
             patch.object(st, "_purge_dnsmasq_residual", return_value=2) as purge:
            async with __import__("aiohttp").ClientSession() as session:
                result = await st._unblock_services(session, "AA:BB:CC:DD:EE:01", [], "wake")
        assert result["ok"] is True
        assert result["cleaned"] == 2          # bridge 0 + 2 stale confs purged
        assert result["failures"] == []
        purge.assert_called_once()
        assert purge.call_args[0][0] == "AA:BB:CC:DD:EE:01"

    @pytest.mark.asyncio
    async def test_reports_failures_when_individual_deletes_fail(self, patched_module):
        st = patched_module

        async def post_fail(session, path, data=None):
            return None  # bulk endpoint unavailable

        async def get_policies(session, path):
            return {"policies": [
                {"pid": 100, "type": "dns", "action": "block",
                 "scope": ["AA:BB:CC:DD:EE:01"]},
                {"pid": 101, "type": "dns", "action": "block",
                 "scope": ["AA:BB:CC:DD:EE:01"]},
            ]}

        async def delete_mixed(session, path):
            # First delete succeeds, second fails
            if path.endswith("/100"):
                return {"success": True}
            return {"success": False, "error": "policy still referenced"}

        with patch.object(st, "_bridge_post", new=post_fail), \
             patch.object(st, "_bridge_get", new=get_policies), \
             patch.object(st, "_bridge_delete", new=delete_mixed), \
             patch.object(st, "_purge_dnsmasq_residual", return_value=0):
            async with __import__("aiohttp").ClientSession() as session:
                result = await st._unblock_services(session, "AA:BB:CC:DD:EE:01", [], "test")
        assert result["ok"] is False
        assert result["cleaned"] == 1
        assert len(result["failures"]) == 1
        assert result["failures"][0]["pid"] == 101


class TestVerifyAcl:
    """Fix 1 — _verify_acl must honour the bridge's tri-state acl semantic.

    The bridge signals "allowed" with acl=None (or True) and "blocked" with
    acl=False — confirmed by _observed_screen_state's `acl is not False`. The
    old `return acl is expected` made _verify_acl(expected=True) return
    `None is True` == False after a clean unblock, firing a spurious UNBLOCK
    ESCALATION and making every unblock look like a failure.
    """

    @pytest.mark.asyncio
    async def test_expected_true_passes_for_none(self, patched_module):
        st = patched_module
        with patch.object(st, "_bridge_get", new=AsyncMock(return_value={"policy": {"acl": None}})):
            async with __import__("aiohttp").ClientSession() as session:
                assert await st._verify_acl(session, "AA:BB:CC:DD:EE:01", expected=True) is True

    @pytest.mark.asyncio
    async def test_expected_true_passes_for_true(self, patched_module):
        st = patched_module
        with patch.object(st, "_bridge_get", new=AsyncMock(return_value={"policy": {"acl": True}})):
            async with __import__("aiohttp").ClientSession() as session:
                assert await st._verify_acl(session, "AA:BB:CC:DD:EE:01", expected=True) is True

    @pytest.mark.asyncio
    async def test_expected_true_fails_for_false(self, patched_module):
        st = patched_module
        with patch.object(st, "_bridge_get", new=AsyncMock(return_value={"policy": {"acl": False}})):
            async with __import__("aiohttp").ClientSession() as session:
                assert await st._verify_acl(session, "AA:BB:CC:DD:EE:01", expected=True) is False

    @pytest.mark.asyncio
    async def test_expected_false_passes_for_false(self, patched_module):
        st = patched_module
        with patch.object(st, "_bridge_get", new=AsyncMock(return_value={"policy": {"acl": False}})):
            async with __import__("aiohttp").ClientSession() as session:
                assert await st._verify_acl(session, "AA:BB:CC:DD:EE:01", expected=False) is True

    @pytest.mark.asyncio
    async def test_expected_false_fails_for_none(self, patched_module):
        st = patched_module
        with patch.object(st, "_bridge_get", new=AsyncMock(return_value={"policy": {"acl": None}})):
            async with __import__("aiohttp").ClientSession() as session:
                assert await st._verify_acl(session, "AA:BB:CC:DD:EE:01", expected=False) is False

    @pytest.mark.asyncio
    async def test_expected_false_fails_for_true(self, patched_module):
        st = patched_module
        with patch.object(st, "_bridge_get", new=AsyncMock(return_value={"policy": {"acl": True}})):
            async with __import__("aiohttp").ClientSession() as session:
                assert await st._verify_acl(session, "AA:BB:CC:DD:EE:01", expected=False) is False


class TestBoundedExpiryWired:
    """Fix 2 — every _block_services caller must pass a bounded expire_at.

    _next_wake_unix was restored but unwired, so every block was unbounded
    (the "without expire" warning + no bridge TTL), reproducing the
    2026-04-18 stale-rule accumulation. This drives the screen service-curfew
    path and asserts _block_services receives a non-None expire_at in the
    future.
    """

    @pytest.mark.asyncio
    async def test_screen_curfew_passes_bounded_expire(self, patched_module):
        st = patched_module
        now_ts = datetime.now().timestamp()
        block_services = AsyncMock(return_value={"ok": True})
        # Curfew active everywhere: winddown loop short-circuits, shared/full-block
        # screens go via _block_mac, so _block_services is exercised only by the
        # service-mode screen (test_appletv).
        with patch.object(st, "_is_curfew_active", return_value=True), \
             patch.object(st, "_block_services", new=block_services), \
             patch.object(st, "_block_mac", new=AsyncMock(return_value={"ok": True})), \
             patch.object(st, "_unblock_mac", new=AsyncMock(return_value={"ok": True})), \
             patch.object(st, "_unblock_services", new=AsyncMock(return_value={"ok": True})), \
             patch.object(st, "_notify_parents", new=AsyncMock()), \
             patch.object(st, "_sonos_warning", new=AsyncMock()):
            async with __import__("aiohttp").ClientSession() as session:
                await st._enforce_curfews(session)
        assert block_services.await_count > 0, "service-mode screen should have been blocked"
        for call in block_services.await_args_list:
            expire_at = call.kwargs.get("expire_at")
            assert expire_at is not None, f"expire_at missing on {call}"
            assert expire_at > now_ts, f"expire_at {expire_at} not in the future"


class TestConftestResetsRecoveryGlobals:
    """Fix 3 — patched_module must reset the recovery-era globals.

    Without these resets a test that seeds _drift_state / _wake_verified /
    the activity dicts leaks that state into the next test that takes the
    fixture, producing order-coupled passes/failures. These two ordered
    tests prove the fixture starts each test from a clean slate: the first
    pollutes every global, the second asserts the fresh fixture cleared it.
    """

    RECOVERY_GLOBALS = [
        "_drift_state",
        "_reaper_last_run",
        "_wake_verified",
        "_winddown_blocked_macs",
        "_activity_nudge_marks",
        "_activity_divided_events",
        "_activity_divided_episode",
        "_activity_hard_stopped",
    ]

    def test_a_pollute_recovery_globals(self, patched_module):
        st = patched_module
        st._drift_state["test_appletv"] = {"since": datetime.now(), "alarm_sent": True}
        st._reaper_last_run = "2099-01-01"
        st._wake_verified["test_appletv"] = "2099-01-01"
        st._winddown_blocked_macs["jordan"] = {"AA:BB:CC:DD:EE:01"}
        st._activity_nudge_marks["2099-01-01"] = {"jordan": {"gaming": 90}}
        st._activity_divided_events["2099-01-01"] = {"jordan": 3}
        st._activity_divided_episode["jordan"] = object()
        st._activity_hard_stopped["2099-01-01"] = {("jordan", "gaming")}
        # Sanity: the pollution actually landed.
        assert st._drift_state and st._reaper_last_run and st._wake_verified

    def test_b_fixture_started_clean(self, patched_module):
        st = patched_module
        assert st._drift_state == {}
        assert st._reaper_last_run is None
        assert st._wake_verified == {}
        assert st._winddown_blocked_macs == {}
        assert st._activity_nudge_marks == {}
        assert st._activity_divided_events == {}
        assert st._activity_divided_episode == {}
        assert st._activity_hard_stopped == {}


class TestReconcilerPartialDrift:
    """Fix 4 — reconciler must not mask partial drift on multi-MAC screens.

    For an intended-blocked screen the old `observed_blocked = any(blocked)`
    treated the screen as fully blocked the moment ONE MAC was blocked, so a
    sibling MAC that failed to block (or stayed paused after wake — this
    morning's incident) was never re-enforced. The direction-aware fix requires
    ALL MACs blocked (`all(...)`) to call an intended-blocked screen converged;
    otherwise it's drift and we re-enforce.

    test_appletv is services-mode with MACs DD:EE:FF:00:0A:31 and ...03. Here the
    conf is present (blocked) for the first and absent (allowed) for the second —
    a genuine partial block. _observed_screen_state maps that to
    {..02: False(blocked), ..03: True(allowed)}; no None value, so the
    reconciler's outage skip does not fire. Within the fail-closed grace, the
    re-enforce is a DNS re-block (`_block_services`), not a MAC pause.
    """

    @pytest.mark.asyncio
    async def test_partial_block_detected_as_drift_and_reblocked(self, patched_module):
        st = patched_module
        st._blocked_screens["test_appletv"] = True  # intended blocked

        def conf_present(mac, services):
            return mac == "DD:EE:FF:00:0A:31"  # only this MAC actually blocked

        async def host_get(session, path):
            return {"policy": {"acl": None}}    # test_tv stays allowed

        with patch.object(st, "_bridge_get", new=host_get), \
             patch.object(st, "_firewalla_conf_present", side_effect=conf_present), \
             patch.object(st, "_block_services", new=AsyncMock(return_value={"ok": True})) as reenforce_mock, \
             patch.object(st, "_apply_block_macs", new=AsyncMock(return_value=[])) as pause_mock, \
             patch.object(st, "_apply_unblock_macs", new=AsyncMock()) as unblock_mock, \
             patch.object(st, "_notify_parents", new=AsyncMock()):
            async with __import__("aiohttp").ClientSession() as session:
                await st._reconcile_screens(session)

        # Drift recorded and DNS re-enforcement attempted (not a MAC pause).
        assert "test_appletv" in st._drift_state
        reenforce_mock.assert_awaited()
        pause_mock.assert_not_called()
        unblock_mock.assert_not_called()

    @pytest.mark.asyncio
    async def test_full_block_is_convergence_no_reblock(self, patched_module):
        st = patched_module
        st._blocked_screens["test_appletv"] = True

        async def host_get(session, path):
            return {"policy": {"acl": None}}    # test_tv stays allowed (intended)

        with patch.object(st, "_bridge_get", new=host_get), \
             patch.object(st, "_firewalla_conf_present", return_value=True), \
             patch.object(st, "_block_services", new=AsyncMock(return_value={"ok": True})) as reenforce_mock, \
             patch.object(st, "_apply_block_macs", new=AsyncMock(return_value=[])) as pause_mock, \
             patch.object(st, "_apply_unblock_macs", new=AsyncMock()) as unblock_mock, \
             patch.object(st, "_notify_parents", new=AsyncMock()):
            async with __import__("aiohttp").ClientSession() as session:
                await st._reconcile_screens(session)

        assert "test_appletv" not in st._drift_state
        reenforce_mock.assert_not_called()
        pause_mock.assert_not_called()
        unblock_mock.assert_not_called()


class TestServicesAwareObservedState:
    """Layer 3 Fix 1 — `_observed_screen_state` must be mode-aware.

    For a `mode: services` screen (test_appletv: DNS streaming-block, NOT a MAC
    pause) the Firewalla ACL is never False even when the screen is correctly
    DNS-blocked, so the ACL path reports it permanently "allowed" and the
    reconciler sees false drift — and would over-pause the screen, killing the
    HomeKit hub on that AppleTV. Ground truth for services mode is therefore the
    presence of the screen's blocked_services DNS confs on the box, checked via
    the injectable module-level helper `_firewalla_conf_present` (monkeypatched
    here — never real SSH in a unit test).

    The state convention is unchanged: {mac: bool|None} where True=allowed,
    False=blocked, None=unreachable.
    """

    @pytest.mark.asyncio
    async def test_services_conf_present_means_blocked(self, patched_module):
        st = patched_module
        # conf present on the box for every MAC → screen observed as BLOCKED,
        # i.e. allowed=False for each MAC.
        with patch.object(st, "_firewalla_conf_present", return_value=True):
            state = await st._observed_screen_state(None, "test_appletv")
        assert state == {
            "DD:EE:FF:00:0A:31": False,
            "DD:EE:FF:00:0A:32": False,
        }

    @pytest.mark.asyncio
    async def test_services_conf_absent_means_allowed(self, patched_module):
        st = patched_module
        # conf absent → screen observed as ALLOWED (allowed=True) → drift when
        # we intend it blocked.
        with patch.object(st, "_firewalla_conf_present", return_value=False):
            state = await st._observed_screen_state(None, "test_appletv")
        assert state == {
            "DD:EE:FF:00:0A:31": True,
            "DD:EE:FF:00:0A:32": True,
        }

    @pytest.mark.asyncio
    async def test_services_mode_acl_true_does_not_manufacture_drift(self, patched_module):
        st = patched_module
        # Supersedes the old "never consults ACL" contract. The 2026-05-30 change
        # ADDED an ACL consult to services-mode so a real MAC-pause is detected —
        # but the original invariant is preserved: ACL=True (allowed) must NOT
        # manufacture "blocked". With the DNS conf absent and the MAC not paused
        # (acl None/True), the screen reads ALLOWED, so the reconciler never
        # fail-closed-pauses a correctly-unblocked HomeKit hub.
        with patch.object(st, "_bridge_get", new=AsyncMock(return_value={"policy": {"acl": None}})), \
             patch.object(st, "_firewalla_conf_present", return_value=False) as conf:
            state = await st._observed_screen_state(None, "test_appletv")
        assert all(v is True for v in state.values())  # allowed — no false drift
        assert conf.call_count == 2  # conf helper is still consulted per MAC

    async def test_services_mode_mac_pause_counts_as_blocked(self, patched_module):
        st = patched_module
        # The 2026-05-30 ADD: ACL=False (MAC paused, e.g. after a fail-closed
        # escalation) counts as blocked even with no DNS conf, so the reconciler
        # stops reporting drift on a device that IS in fact blocked via iptables.
        with patch.object(st, "_bridge_get", new=AsyncMock(return_value={"policy": {"acl": False}})), \
             patch.object(st, "_firewalla_conf_present", return_value=False):
            state = await st._observed_screen_state(None, "test_appletv")
        assert all(v is False for v in state.values())  # blocked via MAC-pause

    @pytest.mark.asyncio
    async def test_services_helper_receives_mac_and_blocked_services(self, patched_module):
        st = patched_module
        with patch.object(st, "_firewalla_conf_present", return_value=True) as conf:
            await st._observed_screen_state(None, "test_appletv")
        # Helper is called with the (uppercased) MAC and the screen's
        # blocked_services list so it can confirm a service-domain conf.
        called_macs = {c.args[0] for c in conf.call_args_list}
        assert called_macs == {"DD:EE:FF:00:0A:31", "DD:EE:FF:00:0A:32"}
        for c in conf.call_args_list:
            assert c.args[1] == ["netflix", "youtube"]

    @pytest.mark.asyncio
    async def test_pause_mode_still_uses_acl(self, patched_module):
        st = patched_module
        # test_tv has no `mode` → pause-mode → keep the existing ACL check and
        # never touch the conf helper.
        with patch.object(st, "_bridge_get",
                          new=AsyncMock(return_value={"policy": {"acl": False}})), \
             patch.object(st, "_firewalla_conf_present", return_value=True) as conf:
            state = await st._observed_screen_state(None, "test_tv")
        assert state == {"DD:EE:FF:00:0A:30": False}  # acl False → blocked
        conf.assert_not_called()

    @pytest.mark.asyncio
    async def test_services_unreachable_maps_to_none_not_drift(self, patched_module):
        st = patched_module
        # SSH/transport error → helper returns None → observed state is None
        # (unreachable). The reconciler skips on None, so a Firewalla SSH
        # blackout NEVER reads as drift and never fail-closed-pauses the
        # HomeKit hub on a box we simply could not reach.
        with patch.object(st, "_firewalla_conf_present", return_value=None):
            state = await st._observed_screen_state(None, "test_appletv")
        assert state == {
            "DD:EE:FF:00:0A:31": None,
            "DD:EE:FF:00:0A:32": None,
        }

    def test_firewalla_conf_present_none_on_ssh_unreachable(self, patched_module):
        st = patched_module
        # rc 255 = ssh transport failure → None (unknown), NOT False (absent).
        cp255 = st.subprocess.CompletedProcess(args=[], returncode=255, stdout="", stderr="ssh: connect")
        with patch.object(st, "_resolve_service_domains", return_value=["netflix.com"]), \
             patch.object(st.subprocess, "run", return_value=cp255):
            assert st._firewalla_conf_present("DD:EE:FF:00:0A:31", ["netflix"]) is None
        # timeout/exception → also None (unreachable), never False.
        with patch.object(st, "_resolve_service_domains", return_value=["netflix.com"]), \
             patch.object(st.subprocess, "run", side_effect=Exception("timeout")):
            assert st._firewalla_conf_present("DD:EE:FF:00:0A:31", ["netflix"]) is None

    @pytest.mark.asyncio
    async def test_services_screen_converges_no_drift_no_pause(self, patched_module):
        """End to end through the reconciler: services screen intended-blocked,
        conf present → converged. No drift recorded, NO MAC pause (the bug)."""
        st = patched_module
        st._blocked_screens["test_appletv"] = True

        async def host_get(session, path):
            return {"policy": {"acl": None}}  # test_tv (pause) stays allowed

        with patch.object(st, "_bridge_get", new=host_get), \
             patch.object(st, "_firewalla_conf_present", return_value=True), \
             patch.object(st, "_apply_block_macs", new=AsyncMock(return_value=[])) as block_mock, \
             patch.object(st, "_apply_unblock_macs", new=AsyncMock()) as unblock_mock, \
             patch.object(st, "_notify_parents", new=AsyncMock()) as notify:
            async with __import__("aiohttp").ClientSession() as session:
                await st._reconcile_screens(session)

        assert "test_appletv" not in st._drift_state
        block_mock.assert_not_called()
        unblock_mock.assert_not_called()
        notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_services_screen_conf_absent_is_drift(self, patched_module):
        """Services screen intended-blocked but conf absent → drift recorded and
        a DNS re-enforce (`_block_services`, NOT a MAC pause) attempted — within
        grace, so no escalation."""
        st = patched_module
        st._blocked_screens["test_appletv"] = True

        async def host_get(session, path):
            return {"policy": {"acl": None}}  # test_tv stays allowed

        with patch.object(st, "_bridge_get", new=host_get), \
             patch.object(st, "_firewalla_conf_present", return_value=False), \
             patch.object(st, "_block_services", new=AsyncMock(return_value={"ok": True})) as reenforce_mock, \
             patch.object(st, "_apply_block_macs", new=AsyncMock(return_value=[])) as pause_mock, \
             patch.object(st, "_apply_unblock_macs", new=AsyncMock()) as unblock_mock, \
             patch.object(st, "_notify_parents", new=AsyncMock()):
            async with __import__("aiohttp").ClientSession() as session:
                await st._reconcile_screens(session)

        assert "test_appletv" in st._drift_state
        reenforce_mock.assert_awaited()      # DNS re-enforce attempted (per MAC)
        pause_mock.assert_not_called()       # NOT a MAC pause within grace
        unblock_mock.assert_not_called()
        # No escalation flag yet — we are within the fail-closed grace window.
        assert not st._drift_state["test_appletv"].get("escalated")


class TestFailClosedEscalation:
    """Layer 3 Fix 2 — time-boxed fail-closed escalation to a full-MAC pause.

    When a screen is intended-blocked but stays observed-NOT-blocked for longer
    than FAIL_CLOSED_GRACE_SECONDS, the reconciler escalates to a full-MAC pause
    (`_apply_block_macs`) as the fail-closed last resort and fires a Force Flow
    *critical* alert. The grace (1200s = 20 min) is deliberately >= the Layer-2
    conf-gen sentinel's 20-min heal cycle, so a transient conf-gen wedge gets
    auto-healed (firemain restart) BEFORE the reconciler sacrifices the HomeKit
    hub by pausing the whole AppleTV. Escalation happens once per drift episode.
    """

    def test_grace_is_at_least_confgen_heal_cycle(self, patched_module):
        st = patched_module
        # The conf-gen sentinel heals on a 20-min (1200s) cycle. The fail-closed
        # grace must be >= that so a transient wedge is healed before we pause.
        assert st.FAIL_CLOSED_GRACE_SECONDS >= 1200
        # And it must be strictly larger than the (much shorter) drift *alarm*
        # threshold — we warn long before we pause.
        assert st.FAIL_CLOSED_GRACE_SECONDS > st.DRIFT_ALARM_SECONDS

    @pytest.mark.asyncio
    async def test_escalates_to_pause_after_grace(self, patched_module):
        st = patched_module
        st._blocked_screens["test_appletv"] = True
        # Drift older than the fail-closed grace → escalate to pause.
        st._drift_state["test_appletv"] = {
            "since": datetime.now() - timedelta(seconds=st.FAIL_CLOSED_GRACE_SECONDS + 60),
            "alarm_sent": True,   # already alarmed earlier in the episode
            "escalated": False,
        }

        async def host_get(session, path):
            return {"policy": {"acl": None}}  # test_tv stays allowed

        with patch.object(st, "_bridge_get", new=host_get), \
             patch.object(st, "_firewalla_conf_present", return_value=False), \
             patch.object(st, "_apply_block_macs", new=AsyncMock(return_value=[])) as block_mock, \
             patch.object(st, "_apply_unblock_macs", new=AsyncMock()), \
             patch.object(st, "_notify_parents", new=AsyncMock()) as notify:
            async with __import__("aiohttp").ClientSession() as session:
                await st._reconcile_screens(session)

        # Full-MAC pause applied to the screen's MACs.
        block_mock.assert_awaited()
        paused_macs = block_mock.await_args.args[1]
        assert set(paused_macs) == {"DD:EE:FF:00:0A:31", "DD:EE:FF:00:0A:32"}
        # Critical alert fired.
        assert notify.await_count == 1
        assert notify.await_args.args[3] == "critical"
        # Episode marked escalated.
        assert st._drift_state["test_appletv"]["escalated"] is True

    @pytest.mark.asyncio
    async def test_no_escalation_within_grace(self, patched_module):
        st = patched_module
        st._blocked_screens["test_appletv"] = True
        # Drift past the alarm threshold but UNDER the fail-closed grace → only
        # the ordinary drift alarm + DNS re-enforce; NO pause, NO critical.
        st._drift_state["test_appletv"] = {
            "since": datetime.now() - timedelta(seconds=st.DRIFT_ALARM_SECONDS + 10),
            "alarm_sent": False,
            "escalated": False,
        }

        async def host_get(session, path):
            return {"policy": {"acl": None}}

        # Distinguish the DNS re-enforce block (services path) from a fail-closed
        # MAC pause: the re-enforce goes through _block_services, the pause
        # through _apply_block_macs. Within grace _apply_block_macs must NOT be
        # called for the services screen.
        with patch.object(st, "_bridge_get", new=host_get), \
             patch.object(st, "_firewalla_conf_present", return_value=False), \
             patch.object(st, "_apply_block_macs", new=AsyncMock(return_value=[])) as pause_mock, \
             patch.object(st, "_block_services", new=AsyncMock(return_value={"ok": True})) as reenforce_mock, \
             patch.object(st, "_apply_unblock_macs", new=AsyncMock()), \
             patch.object(st, "_notify_parents", new=AsyncMock()) as notify:
            async with __import__("aiohttp").ClientSession() as session:
                await st._reconcile_screens(session)

        pause_mock.assert_not_called()
        reenforce_mock.assert_awaited()  # DNS re-enforce still happens
        # The ordinary drift WARNING alarm fires, but never a critical pause alert.
        assert notify.await_count == 1
        assert notify.await_args.args[3] == "warn"
        assert not st._drift_state["test_appletv"]["escalated"]

    @pytest.mark.asyncio
    async def test_escalates_only_once_per_episode(self, patched_module):
        st = patched_module
        st._blocked_screens["test_appletv"] = True
        st._drift_state["test_appletv"] = {
            "since": datetime.now() - timedelta(seconds=st.FAIL_CLOSED_GRACE_SECONDS + 60),
            "alarm_sent": True,
            "escalated": False,
        }

        async def host_get(session, path):
            return {"policy": {"acl": None}}

        with patch.object(st, "_bridge_get", new=host_get), \
             patch.object(st, "_firewalla_conf_present", return_value=False), \
             patch.object(st, "_block_services", new=AsyncMock(return_value={"ok": True})), \
             patch.object(st, "_apply_block_macs", new=AsyncMock(return_value=[])) as block_mock, \
             patch.object(st, "_apply_unblock_macs", new=AsyncMock()), \
             patch.object(st, "_notify_parents", new=AsyncMock()) as notify:
            async with __import__("aiohttp").ClientSession() as session:
                await st._reconcile_screens(session)
                # Second cycle in the SAME drift episode — no re-escalation.
                await st._reconcile_screens(session)

        # Pause + critical alert each fired exactly once across both cycles.
        block_mock.assert_awaited_once()
        critical_calls = [c for c in notify.await_args_list if c.args[3] == "critical"]
        assert len(critical_calls) == 1
        assert st._drift_state["test_appletv"]["escalated"] is True

    @pytest.mark.asyncio
    async def test_escalation_state_clears_on_convergence(self, patched_module):
        st = patched_module
        st._blocked_screens["test_appletv"] = True
        # Episode that already escalated.
        st._drift_state["test_appletv"] = {
            "since": datetime.now() - timedelta(seconds=st.FAIL_CLOSED_GRACE_SECONDS + 60),
            "alarm_sent": True,
            "escalated": True,
        }

        async def host_get(session, path):
            return {"policy": {"acl": None}}

        # Conf now present → screen converged → drift state (incl. escalated)
        # must be cleared so the next episode can escalate afresh.
        with patch.object(st, "_bridge_get", new=host_get), \
             patch.object(st, "_firewalla_conf_present", return_value=True), \
             patch.object(st, "_apply_block_macs", new=AsyncMock(return_value=[])) as block_mock, \
             patch.object(st, "_apply_unblock_macs", new=AsyncMock()), \
             patch.object(st, "_notify_parents", new=AsyncMock()):
            async with __import__("aiohttp").ClientSession() as session:
                await st._reconcile_screens(session)

        assert "test_appletv" not in st._drift_state
        block_mock.assert_not_called()


# =============================================================================
# 2026-05-30 hardening pass — six behavioral fixes
#
# Captures the Apple TV partial-pause incident's lessons as regression
# tests so the next person who touches the reconciler doesn't have to
# learn them at 21:30 on a curfew night.
# =============================================================================
class Test20260530Hardening:

    # --- _drift_state persistence -----------------------------------------

    def test_drift_state_save_and_load_roundtrip(self, patched_module, tmp_path):
        """Drift episode survives a force-flow restart instead of resetting
        the 1200s grace timer to zero (which used to grant another 20-minute
        exposure window mid-curfew)."""
        st = patched_module
        st._DRIFT_STATE_PATH = str(tmp_path / "drift_state.json")
        st._drift_state["first_floor_appletv"] = {
            "since": st.datetime(2026, 5, 30, 21, 0, 0),
            "alarm_sent": True,
            "escalated": False,
        }
        st._drift_state_save()

        st._drift_state.clear()
        st._drift_state_load()
        loaded = st._drift_state["first_floor_appletv"]
        assert isinstance(loaded["since"], st.datetime)
        assert loaded["since"].hour == 21
        assert loaded["alarm_sent"] is True
        assert loaded["escalated"] is False

    def test_drift_state_load_tolerates_missing_file(self, patched_module, tmp_path):
        """A first-boot or a wiped state file must not crash startup."""
        st = patched_module
        st._DRIFT_STATE_PATH = str(tmp_path / "nope.json")
        st._drift_state_load()  # no exception
        assert st._drift_state == {}

    # --- Partial-pause retry (the canary of the night) --------------------

    # Driven via asyncio.run() rather than pytest-asyncio so these run in any
    # environment — the rest of the suite is pytest-asyncio-only and the
    # plugin isn't installed by default on macOS system Python (PEP-668). We
    # don't want the canary test to share that silent-skip fate.

    def test_failclose_partial_keeps_escalated_false_for_retry(self, patched_module):
        """The 2026-05-30 8 PM Apple TV bug: _apply_block_macs returned
        2/3 ok, the reconciler set escalated=True unconditionally, and the
        third MAC never got retried. Fix: escalated stays False on partial
        failure so the next tick re-attempts."""
        import asyncio
        st = patched_module
        st._config["screens"] = {
            "first_floor_appletv": {
                "name": "First Floor Apple TV",
                "mode": "services",
                "blocked_services": ["streaming"],
                "macs": ["REDACTED-MAC", "A8:51:AB:00:0A:10", "44:67:55:00:0A:10"],
                "schedule": {"study_mode": {"enabled": True, "curfew": "21:00", "wake": "07:00"}},
            }
        }
        st._blocked_screens["first_floor_appletv"] = True
        st._drift_state["first_floor_appletv"] = {
            "since": st.datetime.now() - st.timedelta(seconds=2000),
            "alarm_sent": True,
            "escalated": False,
        }
        partial = [
            {"mac": "REDACTED-MAC", "ok": False, "error": "block_failed"},
            {"mac": "A8:51:AB:00:0A:10", "ok": True, "error": None},
            {"mac": "44:67:55:00:0A:10", "ok": True, "error": None},
        ]

        # state[mac] semantics: True=allowed, False=blocked. We want
        # intended_blocked=True (because key in _blocked_screens), observed=
        # allowed (True for each MAC) — drift detected, fail-closed branch
        # entered, partial apply returns.
        async def fake_observed(*_a, **_kw):
            return {m.upper(): True for m in
                    st._config["screens"]["first_floor_appletv"]["macs"]}
        st._observed_screen_state = fake_observed

        async def run():
            with patch.object(st, "_apply_block_macs",
                              new=AsyncMock(return_value=partial)) as block_mock, \
                 patch.object(st, "_notify_parents", new=AsyncMock()):
                async with __import__("aiohttp").ClientSession() as session:
                    await st._reconcile_screens(session)
                return block_mock
        block_mock = asyncio.run(run())

        # escalated MUST be False so the next reconciler tick retries.
        assert st._drift_state["first_floor_appletv"]["escalated"] is False
        block_mock.assert_called_once()

    def test_failclose_full_success_sets_escalated_true(self, patched_module):
        """Conversely, when every MAC pauses cleanly, escalated must flip
        true so we don't page the operator again the next tick."""
        import asyncio
        st = patched_module
        st._config["screens"] = {
            "scr": {
                "name": "Test Screen",
                "mode": "services",
                "blocked_services": ["streaming"],
                "macs": ["AA:BB:CC:DD:EE:01"],
                "schedule": {"study_mode": {"enabled": True, "curfew": "21:00", "wake": "07:00"}},
            }
        }
        st._blocked_screens["scr"] = True
        st._drift_state["scr"] = {
            "since": st.datetime.now() - st.timedelta(seconds=2000),
            "alarm_sent": True,
            "escalated": False,
        }
        full_ok = [{"mac": "AA:BB:CC:DD:EE:01", "ok": True, "error": None}]

        async def fake_observed(*_a, **_kw):
            return {"AA:BB:CC:DD:EE:01": True}
        st._observed_screen_state = fake_observed

        async def run():
            with patch.object(st, "_apply_block_macs", new=AsyncMock(return_value=full_ok)), \
                 patch.object(st, "_notify_parents", new=AsyncMock()):
                async with __import__("aiohttp").ClientSession() as session:
                    await st._reconcile_screens(session)
        asyncio.run(run())

        assert st._drift_state["scr"]["escalated"] is True

    # --- _is_any_child_curfew_active helper -------------------------------

    # NOTE: these two tests previously seeded st._config["children"] — a key the
    # real devices.yaml NEVER has (the schema is family.<member> with role==child).
    # The helper read that same non-existent key, so test+prod shared the bug and
    # the helper silently always returned False in production. Re-derived from the
    # real on-disk schema (family/role==child + effective schedule).
    def _set_only_child(self, st, start, end):
        st._config["family"] = {
            "kid": {
                "role": "child",
                "schedule": {
                    "weekday": {"curfew": start, "wake": end},
                    "weekend": {"curfew": start, "wake": end},
                    "holiday": {"curfew": start, "wake": end},
                },
            }
        }

    def test_is_any_child_curfew_active_returns_true_inside_window(self, patched_module):
        """Helper drives the unknown-device-during-curfew gate."""
        st = patched_module
        # Window BRACKETS the current wall-clock so the test is hour-independent.
        now = st.datetime.now()
        start = (now - st.timedelta(minutes=10)).strftime("%H:%M")
        end = (now + st.timedelta(minutes=10)).strftime("%H:%M")
        self._set_only_child(st, start, end)
        assert st._is_any_child_curfew_active() is True

    def test_is_any_child_curfew_active_returns_false_outside_window(self, patched_module):
        st = patched_module
        # Window starts 30 min from now and ends 60 min from now — we're outside.
        now = st.datetime.now()
        start = (now + st.timedelta(minutes=30)).strftime("%H:%M")
        end = (now + st.timedelta(minutes=60)).strftime("%H:%M")
        self._set_only_child(st, start, end)
        assert st._is_any_child_curfew_active() is False


# =============================================================================
# 2026-05-30 grandma-friendly device + holidays editors (Feature 9)
#
# Backend pure-function + helper coverage. The HTTP handlers are exercised
# by curl smoke + the shared _apply_devices_yaml_change pipeline is already
# locked by TestMacsEditor; tests here protect the classifier regexes and
# the _all_known_macs walker from accidental regression.
# =============================================================================
class TestGrandmaFriendlyEditors:

    @pytest.mark.parametrize("name,expected_category,expected_owner_req", [
        ("Jordan's iPhone",          "personal", True),
        ("iPad Pro",                 "personal", True),
        ("Dan's MacBook Pro",       "personal", True),
        ("Apple Watch Series 9",     "personal", True),
        ("PS5",                      "shared",   False),
        ("Nintendo Switch 2",        "shared",   False),
        ("Xbox Series X",            "shared",   False),
        ("Steam Deck",               "shared",   False),
        ("Living Room TV",           "screen",   False),
        ("First Floor Apple TV",     "screen",   False),  # `tv` token wins; Apple TV is a screens-slot device
        ("Kitchen Television",       "screen",   False),
        ("Chromecast Ultra",         "screen",   False),
        ("Mystery Device",           "shared",   False),  # Default = shared
        ("",                         "shared",   False),  # Empty = default
    ])
    def test_classifier_recognizes_common_names(self, patched_module, name, expected_category, expected_owner_req):
        st = patched_module
        category, owner_required, _label = st._classify_device_from_name(name)
        assert category == expected_category, f"{name!r} → {category} (expected {expected_category})"
        assert owner_required == expected_owner_req

    def test_all_known_macs_handles_list_personal_devices(self, patched_module):
        """family.<kid>.personal_devices is a LIST of dicts on disk. The
        walker must enumerate it correctly — the 2026-05-30 first iteration
        of _all_known_macs assumed it was a dict-of-slug-to-dict and threw
        AttributeError on .items(). This test pins the shape."""
        st = patched_module
        cfg = {
            "family": {
                "jordan": {
                    "personal_devices": [
                        {"name": "Jordan's iPhone", "mac": "AA:BB:CC:DD:EE:01"},
                        {"name": "Jordan's iPad",   "mac": "AA:BB:CC:DD:EE:02"},
                    ]
                }
            },
            "shared_devices": {"ps5": {"name": "PS5", "mac": "AA:BB:CC:DD:EE:03"}},
            "screens": {
                "appletv": {"name": "Apple TV",
                            "macs": ["AA:BB:CC:DD:EE:04", "AA:BB:CC:DD:EE:05"]},
            },
        }
        macs = st._all_known_macs(cfg)
        assert macs["AA:BB:CC:DD:EE:01"] == "family.jordan.personal_devices[0]"
        assert macs["AA:BB:CC:DD:EE:02"] == "family.jordan.personal_devices[1]"
        assert macs["AA:BB:CC:DD:EE:03"] == "shared_devices.ps5"
        assert macs["AA:BB:CC:DD:EE:04"] == "screens.appletv"
        assert macs["AA:BB:CC:DD:EE:05"] == "screens.appletv"

    def test_slugify_for_yaml_is_safe(self, patched_module):
        """No shell metacharacters, no path traversal, no unicode surprise.
        The slug is used as a YAML key and an audit-log token — it can't
        carry anything that would mis-parse downstream."""
        st = patched_module
        cases = [
            ("Jordan's iPhone",         "jordan_s_iphone"),
            ("Apple TV (Living Room)",  "apple_tv_living_room"),
            ("../../etc/passwd",        "etc_passwd"),
            ("`rm -rf /`",              "rm_rf"),
            ("",                        "unnamed"),
            ("   ",                     "unnamed"),
        ]
        for raw, expected in cases:
            assert st._slugify_for_yaml(raw) == expected, f"{raw!r} → {st._slugify_for_yaml(raw)!r} (expected {expected!r})"


# =============================================================================
# Holidays.yaml byte-preservation contract
#
# Tonight's drift report ("comments and indentation get lost on every save")
# turned out to be a holidays-only issue: ruamel.yaml normalized the
# operator's `  - name:` (2-space sequence offset) to `- name:` (0-offset).
# Fixed by switching holidays to a text-level edit pipeline. These tests
# pin "add+remove leaves the file byte-identical" so the bug can't sneak
# back in via a refactor.
# =============================================================================
class TestHolidaysByteRoundtrip:

    def test_add_then_remove_is_net_zero_for_canonical_style(self, patched_module, tmp_path):
        """Operator's canonical Quebec-school-calendar style: `  - name:` at
        2-space indent, double-quoted values. Adding then removing must
        produce a file byte-identical to the original."""
        st = patched_module
        original = (
            '# Operator-authored header comment.\n'
            '\n'
            'holidays:\n'
            '  - name: "Congé de Noël"\n'
            '    start: "2025-12-22"\n'
            '    end: "2026-01-02"\n'
            '  - name: "Semaine de relâche"\n'
            '    start: "2026-02-28"\n'
            '    end: "2026-03-06"\n'
        )
        target = tmp_path / "holidays.yaml"
        target.write_text(original)
        st.HOLIDAYS_PATH = target

        def add_edit(text, on_disk_cfg):
            # Replicate the production add path: indent-aware, double-quoted.
            indent = st._detect_holidays_indent(text)
            pad = " " * indent
            inner = " " * (indent + 2)
            block = (
                f'{pad}- name: "Test Holiday"\n'
                f'{inner}start: "2026-08-01"\n'
                f'{inner}end: "2026-08-02"\n'
            )
            return text + block, {"op": "add"}
        st._apply_holidays_text_edit(add_edit, op="add")

        def remove_edit(text, on_disk_cfg):
            lines = text.splitlines(keepends=True)
            indent = st._detect_holidays_indent(text)
            entry_re = __import__("re").compile(
                r"^" + (r" " * indent) + r"-\s+name:\s*[\"']?Test Holiday[\"']?\s*$"
            )
            out, i = [], 0
            while i < len(lines):
                if entry_re.match(lines[i].rstrip("\n")):
                    j = i + 1
                    cont = indent + 2
                    while j < len(lines):
                        s = lines[j].rstrip("\n")
                        if not s.strip():
                            j += 1; continue
                        leading = len(s) - len(s.lstrip(" "))
                        if leading >= cont:
                            j += 1
                        else:
                            break
                    i = j
                else:
                    out.append(lines[i]); i += 1
            return "".join(out), {"op": "remove"}
        st._apply_holidays_text_edit(remove_edit, op="remove")

        assert target.read_text() == original, "byte-roundtrip drift detected"

    def test_indent_detector_recognizes_operator_styles(self, patched_module):
        """Detector returns 2 for the canonical Quebec style, 0 for the
        ruamel-normalized form, 2 as a safe default for empty files."""
        st = patched_module
        # Canonical operator style.
        assert st._detect_holidays_indent(
            "holidays:\n  - name: Congé\n    start: 2025-12-22\n"
        ) == 2
        # ruamel-normalized form (what we used to write).
        assert st._detect_holidays_indent(
            "holidays:\n- name: Congé\n  start: 2025-12-22\n"
        ) == 0
        # Empty file → safe default.
        assert st._detect_holidays_indent("") == 2
        # No holidays entries → safe default.
        assert st._detect_holidays_indent("holidays:\n") == 2

    def test_quote_holiday_name_prefers_double_quotes(self, patched_module):
        """Match the operator's style: double-quotes, even for names
        with apostrophes (YAML allows that)."""
        st = patched_module
        assert st._quote_holiday_name("Congé de Pâques") == '"Congé de Pâques"'
        assert st._quote_holiday_name("Vacances d'été") == '"Vacances d\'été"'
        # Fallback when a name contains an actual double-quote (extreme edge):
        assert st._quote_holiday_name('She said "hi"').startswith("'")


# =============================================================================
# Apple + military hardening (2026-06-15) — additive, non-enforcement safe-wins.
# SST-6 hostile-input validation, SST-7 /screen/coverage honesty route,
# SST-8 kickstart debounce, SST-9 liveness heartbeat, SST-10 adversarial
# classification regression gate.
# =============================================================================
class TestHostileMinutesInput:
    """SST-6: handle_homework / handle_credit_grant int() must reject malformed
    input with a clean 400 — never crash (500) and never set a past-dated /
    no-op window from a negative value."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", ["abc", "", "12x", None, "3.5", [], {}])
    async def test_homework_non_int_minutes_400_not_500(self, client, bad):
        resp = await client.post(
            "/screen/homework", json={"target": "jordan", "action": "start", "minutes": bad})
        assert resp.status == 400, f"minutes={bad!r} should be 400, got {resp.status}"
        data = await resp.json()
        assert "integer" in data.get("error", "").lower()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", [0, -1, -120])
    async def test_homework_nonpositive_minutes_rejected(self, client, bad):
        resp = await client.post(
            "/screen/homework", json={"target": "jordan", "action": "start", "minutes": bad})
        assert resp.status == 400
        data = await resp.json()
        assert "positive" in data.get("error", "").lower()

    @pytest.mark.asyncio
    async def test_homework_valid_minutes_still_starts(self, client):
        resp = await client.post(
            "/screen/homework", json={"target": "jordan", "action": "start", "minutes": 60})
        assert resp.status == 200
        data = await resp.json()
        assert data["status"] == "started"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", ["abc", "", None, "x9"])
    async def test_credit_grant_non_int_minutes_400_not_500(self, client, bad):
        resp = await client.post(
            "/screen/credit", json={"target": "jordan", "reason": "t", "minutes": bad, "granted_by": "dan"})
        assert resp.status == 400, f"minutes={bad!r} should be 400, got {resp.status}"
        data = await resp.json()
        assert "integer" in data.get("error", "").lower()


class TestCoverageRoute:
    """SST-7: GET /screen/coverage — read-only honesty surface. Asserts the
    documented taxonomy shape and the tri-state semantics."""

    @pytest.mark.asyncio
    async def test_coverage_shape_and_classes(self, client):
        resp = await client.get("/screen/coverage")
        assert resp.status == 200
        data = await resp.json()
        assert set(data) >= {"timestamp", "devices", "summary", "global_caveats"}
        # Every device row carries the documented fields.
        for d in data["devices"]:
            assert set(d) >= {"mac", "name", "enforcement_class",
                              "last_verified_block", "known_bypasses"}
            assert d["enforcement_class"] in (
                "hard-pause", "services-dns", "presence-only")
        # sample_config: jordan's phone/ipad are NOT opted into macpause →
        # presence-only; the shared console is hard-pause; the services-mode
        # AppleTV is services-dns.
        by_class = {}
        for d in data["devices"]:
            by_class.setdefault(d["enforcement_class"], []).append(d["name"])
        # Jordan is a child, and since the 2026-08-05 doctrine network
        # MAC-pause is the DEFAULT for children — the Wi-Fi curfew is the
        # floor, Apple Screen Time is the extra layer. So his phone is
        # hard-pause, not presence-only. This assertion predated that change
        # (there is a dedicated presence-only case below on an opted-out
        # member; this row is about the default).
        assert "Jordan's iPhone" in by_class.get("hard-pause", [])
        assert "Test Console" in by_class.get("hard-pause", [])
        assert "Test Apple TV" in by_class.get("services-dns", [])

    @pytest.mark.asyncio
    async def test_coverage_tri_state_unknown_when_never_verified(self, client, patched_module):
        """A device never seen in the host cache must report
        last_verified_block: null (UNKNOWN), never a fabricated False."""
        st = patched_module
        st._all_hosts_cache = []   # nothing ever polled
        resp = await client.get("/screen/coverage")
        data = await resp.json()
        assert data["devices"], "expected enrolled devices"
        assert all(d["last_verified_block"] is None for d in data["devices"])

    @pytest.mark.asyncio
    async def test_coverage_macpause_optin_flips_to_hard_pause(self, client, patched_module):
        """When a child opts a phone into macpause, coverage must report it as
        hard-pause (the contract docs/ENFORCEMENT-MODEL.md §3 promises)."""
        st = patched_module
        st._config["family"]["jordan"]["enforce_personal"] = "macpause"
        resp = await client.get("/screen/coverage")
        data = await resp.json()
        phone = next(d for d in data["devices"] if d["name"] == "Jordan's iPhone")
        assert phone["enforcement_class"] == "hard-pause"


class TestKickstartDebounce:
    """SST-8: rapid successive yaml writes coalesce into ONE Force Flow respawn,
    bounding the self-DoS. The single-edit path is unchanged."""

    def test_burst_coalesces_to_one_respawn(self, patched_module, monkeypatch):
        import time as _time
        st = patched_module
        calls = []
        monkeypatch.setattr(st, "_do_kickstart", lambda: calls.append(1))
        # A SMALL but REAL window: the first thread must HOLD _kickstart_pending
        # during the window while the burst arrives (a no-op sleep would
        # serialize the threads and defeat the coalescing under test). Capture
        # the REAL sleep before patching — st.time IS the time module, so the
        # patch is global; a naive re-import would recurse into the patch.
        _real_sleep = _time.sleep
        monkeypatch.setattr(st.time, "sleep", lambda *_a, **_k: _real_sleep(0.25))
        st._kickstart_pending = False

        import threading
        threads = [threading.Thread(target=st._delayed_kickstart) for _ in range(5)]
        for t in threads:
            t.start()   # fire the burst as fast as the GIL allows
        for t in threads:
            t.join(timeout=5)

        # The invariant: a burst of 5 writes never fires 5 respawns. In practice
        # exactly 1 (the first arms, the other 4 fold into it).
        assert len(calls) == 1, f"expected 1 coalesced respawn, got {len(calls)}"
        assert st._kickstart_pending is False  # flag released

    def test_single_write_still_respawns_once(self, patched_module, monkeypatch):
        st = patched_module
        calls = []
        monkeypatch.setattr(st, "_do_kickstart", lambda: calls.append(1))
        monkeypatch.setattr(st.time, "sleep", lambda *_a, **_k: None)
        st._kickstart_pending = False
        st._delayed_kickstart()
        assert len(calls) == 1


class TestLivenessHeartbeat:
    """SST-9: the emitter writes a sentinel with last-tick + active-curfew count
    and advances its mtime. (Off-box reader/pager is deferred — roadmap R1.)"""

    def test_emit_writes_sentinel_with_shape(self, patched_module, tmp_path):
        st = patched_module
        hb = tmp_path / "screen-time" / "heartbeat.json"
        st.HEARTBEAT_PATH = hb
        st._emit_heartbeat()
        assert hb.exists()
        import json as _json
        payload = _json.loads(hb.read_text())
        assert set(payload) >= {"last_tick", "active_curfews", "pid"}
        assert isinstance(payload["active_curfews"], int)
        # ISO parseable
        datetime.fromisoformat(payload["last_tick"])

    def test_emit_advances_mtime(self, patched_module, tmp_path):
        st = patched_module
        hb = tmp_path / "screen-time" / "heartbeat.json"
        st.HEARTBEAT_PATH = hb
        st._emit_heartbeat()
        first = hb.stat().st_mtime_ns
        # Force a distinct mtime then re-emit.
        import os as _os
        _os.utime(hb, ns=(first - 10_000_000, first - 10_000_000))
        st._emit_heartbeat()
        assert hb.stat().st_mtime_ns > (first - 10_000_000)

    def test_active_curfew_count_matches_helper(self, patched_module):
        st = patched_module
        # _count_active_curfews must agree with the any() gate it generalizes.
        n = st._count_active_curfews()
        assert (n > 0) == st._is_any_child_curfew_active()


class TestAdversarialClassificationGate:
    """SST-10: a known-blocked MAC re-presenting a friendly hostname must NOT
    silently downgrade its enforcement class / auto-bind without a parent's
    explicit /screen/assign. This documents the DEFERRED fix (roadmap R2) — it
    is xfail today because the classifier is name-trusting by design and the
    real fix changes LIVE classification behaviour (out of scope this run)."""

    @pytest.mark.xfail(
        reason="Deferred R2: hostname-driven trust + private-MAC auto-add fix "
               "changes live enforcement classification — branch + gate only.",
        strict=False,
    )
    def test_hostile_rename_does_not_relax_class(self, patched_module):
        st = patched_module
        # A MAC we are actively hard-pausing during curfew.
        blocked_mac = "DE:AD:BE:EF:00:01"
        st._blocked_screens["test_tv"] = True
        # The device re-presents itself with a kid-friendly personal-device name.
        category, owner_required, _label = st._classify_device_from_name("Jordan's iPhone")
        # The fix (when landed) must NOT let a friendly rename reclassify a MAC
        # that is currently enforced as a screen into a presence-only personal
        # device. Today the classifier is name-only and returns "personal".
        assert category != "personal", (
            "a currently-enforced MAC must not be reclassified to a "
            "presence-only personal device by a hostname rename alone")
