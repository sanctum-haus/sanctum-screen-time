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


@pytest.fixture
def friday_night(patched_module, monkeypatch):
    class StoppedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return FRIDAY_NIGHT

    monkeypatch.setattr(patched_module, "datetime", StoppedDatetime)
    return patched_module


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


@pytest.mark.parametrize("budget_on, caps_on, acts", [
    (False, False, False), (True, False, False), (False, True, False), (True, True, True),
])
async def test_a_budget_is_armed_only_when_both_switches_are_on(
        patched_module, budget_on, caps_on, acts):
    st = patched_module
    st._config["family"]["jordan"]["budget"] = {"daily_minutes": 120}
    st._config["budget_enforce"] = budget_on
    st._config["activity_caps_enforce"] = caps_on
    child = next(c for c in (await _status(st))["children"] if c["name"] == "jordan")
    assert child["budget"]["armed"] is acts
