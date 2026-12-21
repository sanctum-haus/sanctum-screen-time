"""Xbox playtime is a read. A zero allowance and a parent lock are locks."""

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import xbox_family


def _row(**overrides):
    fields = dict(
        enabled=True,
        allowance_ms=4 * 60 * 60 * 1000,
        intervals=[(10 * 60, 23 * 60)],
        used_ms=90 * 60 * 1000,
        now_minutes=16 * 60,
        locked=False,
        extra_minutes_left=None,
    )
    fields.update(overrides)
    return xbox_family.assess(**fields)


def test_zero_allowance_is_blocked():
    row = _row(allowance_ms=0, used_ms=0)
    assert row["blocked"] is True
    assert row["reason"] == "zero_limit"


def test_limits_off_is_unrestricted():
    row = _row(enabled=False, allowance_ms=0)
    assert row["blocked"] is False
    assert row["reason"] == "unrestricted"
    assert row["today_limit_seconds"] is None


def test_outside_the_hours_is_blocked():
    row = _row(now_minutes=23 * 60 + 30)
    assert row["blocked"] is True
    assert row["reason"] == "outside_window"
    assert row["inside_window"] is False


def test_time_left_is_open():
    row = _row()
    assert row["blocked"] is False
    assert row["reason"] == "within_limit"
    assert row["remaining_seconds"] == 150 * 60
    assert row["today_limit_seconds"] == 4 * 60 * 60


def test_used_up_allowance_is_blocked():
    row = _row(used_ms=4 * 60 * 60 * 1000)
    assert row["blocked"] is True
    assert row["reason"] == "limit_reached"
    assert row["remaining_seconds"] == 0


def test_full_day_allowance_is_not_a_cap():
    row = _row(allowance_ms=24 * 60 * 60 * 1000, used_ms=20 * 60 * 60 * 1000)
    assert row["blocked"] is False
    assert row["reason"] == "within_limit"
    assert row["today_limit_seconds"] is None


def test_limits_on_without_today_is_unknown():
    row = _row(allowance_ms=None, intervals=[])
    assert row["blocked"] is None
    assert row["reason"] == "unknown"


def test_parent_lock_beats_time_left():
    row = _row(locked=True)
    assert row["blocked"] is True
    assert row["reason"] == "platform_locked"


def test_extra_time_is_not_a_lock():
    row = _row(used_ms=4 * 60 * 60 * 1000, extra_minutes_left=30)
    assert row["blocked"] is False
    assert row["reason"] == "within_limit"
    assert row["remaining_seconds"] == 30 * 60


def test_one_child_is_the_verdict():
    child = {"name": "Jordan Mercer", "first_name": "Jordan", "user_id": "1", **_row()}
    summary = xbox_family.summarize([child], None)
    assert summary["blocked"] is False
    assert summary["child"] == "Jordan Mercer"
    assert summary["reason"] == "within_limit"


def test_two_children_need_a_name():
    one = {"name": "Jordan Mercer", "first_name": "Jordan", "user_id": "1", **_row()}
    two = {"name": "Sam Mercer", "first_name": "Sam", "user_id": "2", **_row(locked=True)}
    summary = xbox_family.summarize([one, two], None)
    assert summary["blocked"] is None
    assert summary["reason"] == "multiple_children"
    assert len(summary["children"]) == 2


def test_named_child_is_selected():
    one = {"name": "Jordan Mercer", "first_name": "Jordan", "user_id": "1", **_row()}
    two = {"name": "Sam Mercer", "first_name": "Sam", "user_id": "2", **_row(locked=True)}
    summary = xbox_family.summarize([one, two], "Sam")
    assert summary["blocked"] is True
    assert summary["reason"] == "platform_locked"
    assert summary["child"] == "Sam Mercer"


def test_xbox_screen_carries_the_read():
    assert xbox_family.screen_tracks_xbox("xbox_one", {})
    assert xbox_family.screen_tracks_xbox("xbox_series_x", {})
    assert xbox_family.screen_tracks_xbox("other", {"name": "Xbox One (shared)"})
    assert not xbox_family.screen_tracks_xbox("ps5", {"name": "PS5"})
    assert not xbox_family.screen_tracks_xbox("nintendo_switch_1", {"name": "Nintendo Switch 1"})


def test_block_until_locks_and_allow_until_does_not():
    now = datetime.now(ZoneInfo("America/Toronto"))
    later = (now.replace(microsecond=0) + timedelta(minutes=20)).isoformat()
    past = (now.replace(microsecond=0) - timedelta(minutes=20)).isoformat()
    locked, extra = xbox_family._override_state(
        {
            "lockablePlatforms": [
                {
                    "appliesTo": "Xbox",
                    "overrides": [{"overrideType": "BlockUntil", "validUntil": later}],
                }
            ]
        },
        now,
    )
    assert locked is True
    assert extra is None
    locked, extra = xbox_family._override_state(
        {
            "lockablePlatforms": [
                {
                    "appliesTo": "Xbox",
                    "overrides": [{"overrideType": "AllowUntil", "validUntil": later}],
                }
            ]
        },
        now,
    )
    assert locked is False
    assert extra is not None and extra > 0
    locked, _extra = xbox_family._override_state(
        {
            "lockablePlatforms": [
                {
                    "appliesTo": "Xbox",
                    "overrides": [{"overrideType": "BlockUntil", "validUntil": past}],
                }
            ]
        },
        now,
    )
    assert locked is False


def test_schedule_day_is_read():
    class Account:
        first_name = "Jordan"
        surname = "Mercer"
        user_id = "abc"

    now = datetime(2026, 11, 14, 16, 0, tzinfo=ZoneInfo("America/Toronto"))
    schedule = {
        "appliesTo": "Xbox",
        "enabled": True,
        "dailyRestrictions": {
            "saturday": {
                "allowance": 4 * 60 * 60 * 1000,
                "allottedIntervals": [{"begin": "10:00:00", "end": "23:00:00"}],
            }
        },
    }
    picked = xbox_family._xbox_schedule({"schedules": [schedule, {"appliesTo": "Windows"}]})
    row = xbox_family._child_row(Account(), picked, {"lockablePlatforms": []}, 90 * 60 * 1000, now)
    assert row["blocked"] is False
    assert row["reason"] == "within_limit"
    assert row["name"] == "Jordan Mercer"
    assert row["remaining_seconds"] == 150 * 60


def test_write_methods_are_refused():
    from pyfamilysafety.account import Account
    from pyfamilysafety.api import FamilySafetyAPI

    api = FamilySafetyAPI.__new__(FamilySafetyAPI)
    account = Account(api)

    async def boom(*_args, **_kwargs):
        raise AssertionError("a write reached the network")

    api.send_request = boom
    xbox_family._refuse_writes(api, [account])

    async def run():
        try:
            await account.set_device_limits(None)
        except xbox_family.XboxWriteDisabled:
            return True
        return False

    assert asyncio.run(run()) is True


def test_cache_has_no_token():
    # The suite shares this process. A live read earlier must not leak in.
    xbox_family._cache = xbox_family._empty("no_credentials")
    body = xbox_family.cached_status()
    assert "refresh_token" not in body
    assert "access_token" not in body
    assert body["reason"] == "no_credentials"
