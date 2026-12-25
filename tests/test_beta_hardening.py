"""Rules that keep the curfew closed when something is wrong:

C — _is_any_child_curfew_active read a non-existent 'children' config key, so it
    always returned False and the unknown-device-during-curfew auto-pause never
    fired. Must walk family/role==child like the shared-device enforcement.
D — a single-day holiday (no 'end' key) made _is_holiday raise KeyError, crashing
    the per-tick enforcement loop. Must tolerate single-day + malformed entries.
B — shared/screen curfew onset marked _blocked=True even when _block_mac returned
    None (bridge down) → never retried → device unblocked-but-thinks-blocked.
    Must be fail-CLOSED: only mark blocked when every MAC confirmed.
"""

from datetime import datetime
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest


# ── C: unknown-device curfew gate reads the real family roster ────────


class TestAnyChildCurfewActive:
    def test_active_when_a_child_is_in_curfew(self, patched_module):
        st = patched_module
        with (
            patch.object(st, "_get_effective_schedule", return_value=("21:30", "07:00", "weekday")),
            patch.object(st, "_is_curfew_active", return_value=True),
        ):
            assert st._is_any_child_curfew_active() is True

    def test_inactive_when_no_child_in_curfew(self, patched_module):
        st = patched_module
        with (
            patch.object(st, "_get_effective_schedule", return_value=("21:30", "07:00", "weekday")),
            patch.object(st, "_is_curfew_active", return_value=False),
        ):
            assert st._is_any_child_curfew_active() is False

    def test_ignores_non_child_members(self, patched_module):
        # morgan is role=parent; with only parents "in curfew" the gate stays False.
        st = patched_module
        st._config["family"] = {"morgan": {"role": "parent", "schedule": {}}}
        with (
            patch.object(st, "_get_effective_schedule", return_value=("21:30", "07:00", "weekday")),
            patch.object(st, "_is_curfew_active", return_value=True),
        ):
            assert st._is_any_child_curfew_active() is False


# ── D: holiday check tolerates single-day + malformed entries ─────────


class TestHolidayResilience:
    def test_single_day_holiday_without_end_key(self, patched_module):
        st = patched_module
        st._holidays = {"holidays": [{"name": "PD Day", "start": "2026-04-13"}], "custom": []}
        is_h, name = st._is_holiday(datetime(2026, 4, 13).date())
        assert is_h is True
        assert name == "PD Day"

    def test_single_day_holiday_other_date_is_false(self, patched_module):
        st = patched_module
        st._holidays = {"holidays": [{"name": "PD Day", "start": "2026-04-13"}], "custom": []}
        assert st._is_holiday(datetime(2026, 4, 14).date())[0] is False

    def test_malformed_entry_is_skipped_not_crash(self, patched_module):
        st = patched_module
        st._holidays = {
            "holidays": [
                {"name": "bad-no-dates"},
                {"name": "PD", "start": "2026-04-13", "end": "2026-04-13"},
            ],
            "custom": [],
        }
        assert st._is_holiday(datetime(2026, 4, 13).date())[0] is True


# ── B: fail-closed curfew onset block ─────────────────────────────────


@pytest.mark.asyncio
class TestFailClosedOnsetBlock:
    async def _tick(self, st, block_ret):
        ctx = [
            patch.object(st, "_is_curfew_active", return_value=True),
            patch.object(st, "_block_mac", new=AsyncMock(return_value=block_ret)),
            patch.object(st, "_block_services", new=AsyncMock(return_value=block_ret)),
            patch.object(st, "_unblock_mac", new=AsyncMock(return_value={"ok": True})),
            patch.object(st, "_unblock_services", new=AsyncMock(return_value={"ok": True})),
            patch.object(st, "_apply_block_macs", new=AsyncMock(return_value=[])),
            patch.object(st, "_apply_unblock_macs", new=AsyncMock(return_value=[])),
            patch.object(st, "_notify_parents", new=AsyncMock()),
            patch.object(st, "_sonos_warning", new=AsyncMock()),
        ]
        for c in ctx:
            c.start()
        try:
            async with aiohttp.ClientSession() as s:
                await st._enforce_curfews(s)
        finally:
            for c in ctx:
                c.stop()

    async def test_shared_not_marked_blocked_when_block_fails(self, patched_module):
        st = patched_module
        await self._tick(st, block_ret=None)  # bridge down → _block_mac returns None
        assert "shared" not in st._blocked_shared  # fail-closed: retry next tick

    async def test_shared_marked_blocked_when_block_succeeds(self, patched_module):
        st = patched_module
        await self._tick(st, block_ret={"ok": True})
        assert "shared" in st._blocked_shared

    async def test_screen_not_marked_blocked_when_block_fails(self, patched_module):
        st = patched_module
        await self._tick(st, block_ret=None)
        assert "test_tv" not in st._blocked_screens  # pause-mode screen, fail-closed


# ── E: override input validation (defense-in-depth behind auth) ───────


class _FakeJsonReq:
    def __init__(self, payload):
        self._p = payload
        self.remote = "127.0.0.1"
        self.headers = {}

    async def json(self):
        return self._p


@pytest.mark.asyncio
class TestOverrideValidation:
    async def _ov(self, st, payload):
        return await st.handle_screen_override(_FakeJsonReq(payload))

    async def test_negative_minutes_rejected(self, patched_module):
        resp = await self._ov(patched_module, {"target": "shared", "minutes": -50})
        assert resp.status == 400

    async def test_zero_minutes_rejected(self, patched_module):
        resp = await self._ov(patched_module, {"target": "shared", "minutes": 0})
        assert resp.status == 400

    async def test_noninteger_minutes_rejected_not_500(self, patched_module):
        resp = await self._ov(patched_module, {"target": "shared", "minutes": "abc"})
        assert resp.status == 400

    async def test_until_1am_rolls_to_the_coming_night(self, patched_module):
        from datetime import datetime, timedelta
        st = patched_module
        st._config = {
            "family": {},
            "screens": {"ps5": {"name": "PS5"}},
            "notifications": {"override_max_minutes": 120, "override_until_max_hours": 10},
        }
        evening = datetime(2026, 11, 6, 21, 50)
        assert st._parse_parent_until("1am", evening) == datetime(2026, 11, 7, 1, 0)
        assert st._parse_parent_until("01:00", evening) == datetime(2026, 11, 7, 1, 0)
        assert st._parse_parent_until("1:00 am", evening) == datetime(2026, 11, 7, 1, 0)
        target = (datetime.now() + timedelta(hours=3)).replace(second=0, microsecond=0)
        resp = await self._ov(st, {"target": "ps5", "until": target.isoformat(timespec="minutes")})
        assert resp.status == 200
        body = __import__("json").loads(resp.body)
        assert body["override_until"].startswith(target.isoformat(timespec="minutes"))
        assert "ps5" in st._overrides

    async def test_until_and_minutes_rejected(self, patched_module):
        resp = await self._ov(
            patched_module, {"target": "shared", "minutes": 30, "until": "01:00"})
        assert resp.status == 400

    async def test_until_past_the_hour_cap_rejected(self, patched_module):
        st = patched_module
        st._config = {"family": {}, "screens": {}, "notifications": {"override_until_max_hours": 10}}
        resp = await self._ov(st, {"target": "shared", "until": "2099-01-01T01:00"})
        assert resp.status == 400

    async def test_until_grant_survives_restart_past_120_minutes(self, patched_module):
        st = patched_module
        st._config = {
            "family": {},
            "screens": {"ps5": {"name": "PS5"}},
            "notifications": {"override_max_minutes": 120, "override_until_max_hours": 10},
        }
        target = (__import__("datetime").datetime.now() + __import__("datetime").timedelta(hours=3)).replace(second=0, microsecond=0)
        resp = await self._ov(st, {"target": "ps5", "until": target.isoformat(timespec="minutes")})
        assert resp.status == 200
        granted = st._overrides["ps5"]
        st._overrides.clear()
        st._restore_overrides()
        restored = st._overrides["ps5"]
        assert abs((restored - granted).total_seconds()) < 2


@pytest.mark.asyncio
class TestCreditRedeemValidation:
    async def _redeem(self, st, payload):
        return await st.handle_credit_redeem(_FakeJsonReq(payload))

    async def test_negative_minutes_rejected(self, patched_module):
        resp = await self._redeem(patched_module, {"target": "jordan", "minutes": -30})
        assert resp.status == 400

    async def test_noninteger_minutes_rejected(self, patched_module):
        resp = await self._redeem(patched_module, {"target": "jordan", "minutes": "x"})
        assert resp.status == 400
