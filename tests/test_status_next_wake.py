"""GET /screen/status says when a closed screen opens again, and whether a budget acts."""
import json
from datetime import datetime

import pytest

FRIDAY_NIGHT = datetime(2026, 7, 17, 22, 15)
SATURDAY_MORNING = "2026-07-18T08:30:00"

NAMED_DAYS = {
    "weekday": {"curfew": "20:30", "wake": "07:00"},
    "friday": {"curfew": "22:00", "wake": "15:00"},
    "saturday": {"curfew": "22:00", "wake": "08:30"},
}


async def _status(st):
    return json.loads((await st.handle_screen_status(None)).text)


async def _child(st, name="jordan"):
    return next(c for c in (await _status(st))["children"] if c["name"] == name)


@pytest.fixture
def clock(patched_module, monkeypatch):
    """clock(moment) stops the engine's clock there and gives the engine."""
    def stop(moment):
        class StoppedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return moment

        monkeypatch.setattr(patched_module, "datetime", StoppedDatetime)
        return patched_module
    return stop


@pytest.fixture
def friday_night(clock):
    return clock(FRIDAY_NIGHT)


async def test_friday_night_opens_at_the_hour_of_saturday(friday_night):
    st = friday_night
    st._config["family"]["jordan"]["schedule"] = NAMED_DAYS
    screen = next(iter(st._config["screens"]))
    st._config["screens"][screen]["schedule"] = NAMED_DAYS
    status = await _status(st)

    child = next(c for c in status["children"] if c["name"] == "jordan")
    assert child["curfew_active"] is True
    assert child["wake"] == "15:00"            # the hour of Friday
    assert child["next_wake"] == SATURDAY_MORNING
    row = next(s for s in status["screens"] if s["key"] == screen)
    assert (row["wake"], row["next_wake"]) == ("15:00", SATURDAY_MORNING)


async def test_shared_devices_wait_for_the_last_child(friday_night):
    st = friday_night
    st._config["family"] = {
        "jordan": {"role": "child", "schedule": NAMED_DAYS},
        "riley": {"role": "child", "schedule": {"weekend": {"curfew": "21:00", "wake": "10:00"}}},
    }
    status = await _status(st)
    assert status["shared_devices"]
    for device in status["shared_devices"]:
        assert device["next_wake"] == "2026-07-18T10:00:00"


async def test_a_child_who_is_awake_does_not_hold_the_shared_devices(clock):
    st = clock(datetime(2026, 7, 18, 7, 15))   # Saturday: one child is up, one sleeps
    st._config["family"] = {
        "jordan": {"role": "child", "schedule": {"weekend": {"curfew": "21:00", "wake": "07:00"}}},
        "riley": {"role": "child", "schedule": {"weekend": {"curfew": "22:00", "wake": "08:30"}}},
    }
    for device in (await _status(st))["shared_devices"]:
        assert device["next_wake"] == SATURDAY_MORNING


async def test_a_child_without_a_curfew_does_not_hold_the_shared_devices(friday_night):
    st = friday_night
    st._config["family"] = {
        "jordan": {"role": "child", "schedule": NAMED_DAYS},
        "riley": {"role": "child", "curfew": None, "wake": None},
    }
    for device in (await _status(st))["shared_devices"]:
        assert device["next_wake"] == SATURDAY_MORNING


@pytest.mark.parametrize("moment, opens", [
    # 2026-10-14, a Wednesday, is the day off of the test calendar.
    (datetime(2026, 10, 12, 21, 0), "2026-10-13T07:00:00"),   # the night before a school day
    (datetime(2026, 10, 13, 22, 30), "2026-10-14T09:30:00"),  # the night before the day off
    (datetime(2026, 10, 14, 8, 0), "2026-10-14T09:30:00"),    # that morning
    (datetime(2026, 10, 14, 21, 0), "2026-10-15T07:00:00"),   # the evening of the day off
])
async def test_named_days_and_a_day_off_in_the_week(clock, moment, opens):
    st = clock(moment)
    st._config["family"]["jordan"]["schedule"] = {
        **NAMED_DAYS, "holiday": {"curfew": "22:15", "wake": "09:30"}}
    child = await _child(st)
    assert child["curfew_active"] is True
    assert child["next_wake"] == opens


async def test_a_thursday_night_ends_at_the_school_hour_when_only_sunday_has_its_own(clock):
    st = clock(datetime(2026, 7, 16, 22, 15))
    st._config["family"]["jordan"]["schedule"] = {
        "weekday": {"curfew": "20:30", "wake": "07:00"},
        "weekend": {"curfew": "22:30", "wake": "09:00"},
        "sunday": {"curfew": "20:00", "wake": "08:00"},
    }
    assert (await _child(st))["next_wake"] == "2026-07-17T07:00:00"


@pytest.mark.parametrize("budget_on, caps_on, acts", [
    (False, False, False), (True, False, False), (False, True, False), (True, True, True),
])
async def test_a_budget_is_armed_only_when_both_switches_are_on(
        patched_module, budget_on, caps_on, acts):
    st = patched_module
    st._config["family"]["jordan"]["budget"] = {"daily_minutes": 120}
    st._config["budget_enforce"] = budget_on
    st._config["activity_caps_enforce"] = caps_on
    child = await _child(st)
    assert child["budget"]["armed"] is acts

    class Request:
        query = {"member": "jordan"}
        headers = {}
        remote = "127.0.0.1"
        method, path = "GET", "/screen/limits"

        def get(self, key, default=None):
            return default

    limits = json.loads((await st.handle_screen_limits(Request())).text)
    assert limits["enforced"] is caps_on
    assert limits["budget"]["armed"] is acts
