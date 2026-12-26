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
    assert child["wake"] == "08:30"            # not 15:00, the hour of Friday
    assert child["next_wake"] == SATURDAY_MORNING
    row = next(s for s in status["screens"] if s["key"] == screen)
    assert (row["wake"], row["next_wake"]) == ("08:30", SATURDAY_MORNING)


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


WEEK = {
    "weekday": {"curfew": "20:30", "wake": "07:00"},
    "weekend": {"curfew": "22:00", "wake": "08:30"},
    "holiday": {"curfew": "22:15", "wake": "09:30"},
}
FRIDAY_ONLY = {
    "weekday": {"curfew": None, "wake": None},
    "friday": {"curfew": "22:00", "wake": "08:00"},
}


async def _hours(st, schedule):
    """What the status says about a child and a screen with these hours. Both must say the same."""
    screen = next(iter(st._config["screens"]))
    st._config["family"]["jordan"]["schedule"] = schedule
    st._config["screens"][screen]["schedule"] = schedule
    status = await _status(st)
    rows = [next(c for c in status["children"] if c["name"] == "jordan"),
            next(s for s in status["screens"] if s["key"] == screen)]
    keys = ("curfew", "wake", "curfew_active", "minutes_until_curfew", "next_wake")
    child, row = ([r[k] for k in keys] for r in rows)
    assert child == row
    return child


@pytest.mark.parametrize("moment, hours", [
    # Sunday. The hours before noon belong to Saturday night, but the next curfew is a school one.
    (datetime(2026, 7, 19, 9, 30), ["20:30", "07:00", False, 660.0, "2026-07-20T07:00:00"]),
    # Friday, after a school night: this evening is a weekend one.
    (datetime(2026, 7, 24, 9, 30), ["22:00", "08:30", False, 750.0, "2026-07-25T08:30:00"]),
    # The last day off.
    (datetime(2026, 10, 14, 10, 0), ["20:30", "07:00", False, 630.0, "2026-10-15T07:00:00"]),
])
async def test_a_morning_counts_to_the_curfew_of_this_evening(clock, moment, hours):
    assert await _hours(clock(moment), WEEK) == hours


@pytest.mark.parametrize("moment, active, minutes", [
    (datetime(2026, 7, 16, 23, 10), False, 80.0),
    (datetime(2026, 7, 17, 0, 10), False, 20.0),
    (datetime(2026, 7, 17, 0, 31), True, 0),
])
async def test_a_curfew_after_midnight_is_counted_from_the_evening_on(clock, moment, active, minutes):
    hours = await _hours(clock(moment), {"weekday": {"curfew": "00:30", "wake": "07:00"}})
    assert hours == ["00:30", "07:00", active, minutes, "2026-07-17T07:00:00"]


async def test_no_curfew_comes(clock):
    hours = await _hours(clock(datetime(2026, 7, 21, 10, 0)), FRIDAY_ONLY)
    assert hours == [None, None, False, 0, "2026-07-22T07:00:00"]   # the end of a pause "until the wake"


async def test_a_curfew_of_friday_alone_ends_at_midnight(clock):
    hours = await _hours(clock(datetime(2026, 7, 17, 22, 15)), FRIDAY_ONLY)
    assert hours == ["22:00", "00:00", True, 0, "2026-07-18T00:00:00"]


async def test_the_status_sends_clocks_only(clock):
    """YAML 1.1 reads 21:30 without quotes as 1290, and `off` as false."""
    st = clock(datetime(2026, 7, 16, 20, 30))
    assert (await _hours(st, {"weekday": {"curfew": 1290, "wake": 420}}))[:4] == ["21:30", "07:00", False, 60.0]
    assert (await _hours(st, {"weekday": {"curfew": False, "wake": "07:00"}}))[:4] == [None, None, False, 0]
    week = json.loads((await st.handle_screen_schedule(type("Request", (), {"query": {}}))).text)
    assert week["schedules"]["jordan"]["effective_curfew"] is None
    st = clock(datetime(2026, 7, 16, 22, 30))
    assert (await _hours(st, {"weekday": {"curfew": 1290, "wake": 420}}))[:4] == ["21:30", "07:00", True, 0]
    week = json.loads((await st.handle_screen_schedule(type("Request", (), {"query": {}}))).text)["schedules"]["jordan"]
    assert (week["effective_curfew"], week["effective_wake"]) == ("21:30", "07:00")


@pytest.mark.parametrize("minutes, opens", [
    (45, None),                      # over at 20:15, before the curfew of 20:30
    (75, "2026-07-17T07:00:00"),     # over at 20:45, in the curfew
    (None, None),                    # until the wake
    (27 * 60, "2026-07-18T08:30:00"),   # over in the next night, which is the one of a Friday
])
async def test_a_hold_names_the_curfew_that_follows(clock, minutes, opens):
    st = clock(datetime(2026, 7, 16, 19, 30))
    st._config["family"]["jordan"]["schedule"] = WEEK
    st._config["screens"]["test_tv"]["schedule"] = WEEK
    for target in ("jordan", "test_tv", "shared"):
        st._hold_set(target, "pause", "", "parent", minutes)
    status = await _status(st)
    rows = [next(c for c in status["children"] if c["name"] == "jordan"),
            next(s for s in status["screens"] if s["key"] == "test_tv"), *status["shared_devices"]]
    assert [row["then_curfew_until"] for row in rows] == [opens] * len(rows)


@pytest.mark.parametrize("more_time, opens", [("21:44", "2026-07-17T07:00:00"), ("21:45", "2026-07-17T07:00:00"), ("22:00", None)])
async def test_more_time_that_goes_past_a_hold_leaves_no_curfew_to_name(clock, more_time, opens):
    """A pause until 21:45, in a curfew from 20:30 on. With more time until 22:00 the devices open when the pause ends."""
    st = clock(datetime(2026, 7, 16, 21, 0))
    st._config["family"]["jordan"]["schedule"] = WEEK
    st._config["screens"]["test_tv"]["schedule"] = WEEK
    for target in ("jordan", "test_tv", "shared"):
        st._hold_set(target, "pause", "", "parent", 45)
        st._overrides[target] = datetime.fromisoformat(f"2026-07-16T{more_time}")
    status = await _status(st)
    rows = [next(c for c in status["children"] if c["name"] == "jordan"),
            next(s for s in status["screens"] if s["key"] == "test_tv"), *status["shared_devices"]]
    assert [row["then_curfew_until"] for row in rows] == [opens] * 3


async def test_each_hold_names_the_curfew_of_its_own_hours(clock):
    """A pause that ends on Saturday at 7:15. The family computer waits for the child who sleeps longest."""
    st = clock(datetime(2026, 7, 18, 6, 15))
    st._config["family"] = {
        "jordan": {"role": "child", "curfew": "21:30", "wake": "08:00"}, "riley": {"role": "child", "curfew": "22:00", "wake": "09:00"}}
    st._config["screens"]["test_tv"]["schedule"] = {"weekday": {"curfew": "21:00", "wake": "07:45"}}

    async def opens(minutes):
        for target in ("jordan", "riley", "test_tv", "shared"):
            st._hold_set(target, "pause", "", "parent", minutes)
        status = await _status(st)
        [tv] = [s for s in status["screens"] if s["key"] == "test_tv"]
        return [row["then_curfew_until"] and row["then_curfew_until"][11:16]
                for row in (*status["children"], tv, *status["shared_devices"])]

    assert await opens(60) == ["08:00", "09:00", "07:45", "09:00"]
    assert await opens(120) == [None, "09:00", None, "09:00"]
    assert await opens(180) == [None] * 4


async def test_an_hour_that_cannot_be_read_does_not_hide_the_others(clock):
    st = clock(datetime(2026, 7, 16, 20, 30))
    st._config["family"]["riley"] = {"role": "child", "curfew": "9pm", "wake": "07:00"}
    st._hold_set("riley", "pause", "", "parent", 120)
    status = await _status(st)
    child = next(c for c in status["children"] if c["name"] == "riley")
    assert (child["curfew"], child["wake"], child["curfew_active"]) == (None, None, False)
    assert (child["hold_kind"], child["then_curfew_until"]) == ("pause", None)
    assert next(c for c in status["children"] if c["name"] == "jordan")["curfew"] == "21:30"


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
