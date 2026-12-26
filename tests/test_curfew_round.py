"""The curfew round at its edges: a curfew that some days do not have, more time that ends, a curfew after midnight."""
import json
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest

FRIDAY_ONLY = {
    "weekday": {"curfew": None, "wake": None},
    "friday": {"curfew": "22:00", "wake": "08:00"},
}


@pytest.fixture
def house(patched_module, monkeypatch):
    """`await house.at(moment)` runs the round 1 time at that moment. Each device obeys. `house.said` is what Sonos said."""
    st = patched_module

    async def each_one_obeys(_session, macs, *_a, **_k):
        return [{"mac": mac, "ok": True, "error": None} for mac in macs]

    for name in ("_apply_block_macs", "_apply_unblock_macs"):
        monkeypatch.setattr(st, name, each_one_obeys)
    for name in ("_block_mac", "_unblock_mac", "_block_services", "_unblock_services"):
        monkeypatch.setattr(st, name, AsyncMock(return_value={"ok": True}))
    monkeypatch.setattr(st, "_notify_parents", AsyncMock())

    class House:
        engine, said = st, []

        async def at(self, *moment):
            stopped = datetime(*moment)

            class StoppedDatetime(datetime):
                @classmethod
                def now(cls, tz=None):
                    return stopped

            monkeypatch.setattr(st, "datetime", StoppedDatetime)
            await st._enforce_curfews(None)

    async def say(_session, message):
        House.said.append(message)

    monkeypatch.setattr(st, "_sonos_warning", say)
    return House()


async def test_a_curfew_of_friday_alone_ends_at_midnight(house):
    """On Saturday these targets have no hours at all. They must not stay closed for that."""
    st = house.engine
    st._config["family"]["jordan"].update(schedule=FRIDAY_ONLY, wind_down_minutes=30)
    st._config["screens"]["test_tv"]["schedule"] = FRIDAY_ONLY
    await house.at(2026, 7, 17, 21, 46)
    assert house.said[:2] == ["Social off.", "Gaming off."] and st._winddown_blocked_macs
    await house.at(2026, 7, 17, 22, 5)
    assert "jordan" in st._blocked_personal and "test_tv" in st._blocked_screens and "shared" in st._blocked_shared
    await house.at(2026, 7, 18, 0, 1)
    assert st._winddown_state["jordan"] == {} and not st._winddown_blocked_macs
    assert "jordan" not in st._blocked_personal and "test_tv" not in st._blocked_screens
    assert "shared" not in st._blocked_shared
    await house.at(2026, 7, 18, 15, 0)
    assert not st._blocked_personal and not st._blocked_shared and "test_tv" not in st._blocked_screens


async def test_a_screen_without_a_curfew_keeps_its_services(house):
    """The row of Friday closes this child at midnight. The TV has no curfew, so the wind-down leaves it alone."""
    st = house.engine
    st._config["family"]["jordan"]["schedule"] = FRIDAY_ONLY
    st._config["screens"] = {"test_tv": {"name": "Test TV", "curfew": None, "macs": ["DD:EE:FF:00:0A:30"]}}
    await house.at(2026, 7, 16, 23, 46)
    assert {call.args[1] for call in st._block_services.await_args_list} == {"CC:DD:EE:00:0A:30"}


async def test_a_parents_block_outlasts_a_curfew_without_hours(house):
    st = house.engine
    st._config["screens"]["test_tv"] = {"name": "Test TV", "curfew": None, "macs": ["DD:EE:FF:00:0A:30"]}
    st._blocked_screens["test_tv"] = True
    st._hold_set("test_tv", "manual", "a parent", "parent")
    assert "test_tv" in st._manual_blocks
    await house.at(2026, 7, 16, 15, 0)
    assert "test_tv" in st._blocked_screens


async def test_more_time_ends_for_a_target_that_the_round_skips(house):
    st = house.engine
    st._config["family"]["jordan"]["enforce_personal"] = "off"
    st._config["screens"]["test_tv"]["curfew"] = None
    for target in ("jordan", "test_tv", "shared"):
        st._overrides[target] = datetime(2026, 7, 16, 21, 25)
    await house.at(2026, 7, 16, 21, 24)
    assert set(st._overrides) == {"jordan", "test_tv", "shared"}
    await house.at(2026, 7, 16, 21, 25)
    assert st._overrides == {}


async def test_more_time_of_a_parent_holds_in_the_curfew(house):
    st, targets = house.engine, {"jordan", "test_tv", "shared"}
    for target in targets:
        st._overrides[target] = datetime(2026, 7, 16, 23, 30)

    def closed():
        return targets & {*st._blocked_personal, *st._blocked_screens, *st._blocked_shared}

    await house.at(2026, 7, 16, 22, 30)
    assert closed() == set()
    await house.at(2026, 7, 16, 23, 30)
    assert closed() == targets


async def test_a_console_without_an_address_opens_on_a_day_without_hours(house, monkeypatch):
    """Only the account of its maker closes and opens this Switch."""
    st, release = house.engine, AsyncMock(return_value=[])
    monkeypatch.setattr(st.console_grant, "apply_release", release)
    st._config["screens"] = {"nintendo_switch_1": {"name": "Nintendo Switch 1", "macs": [], "schedule": FRIDAY_ONLY}}
    st._blocked_screens["nintendo_switch_1"] = True
    await house.at(2026, 7, 18, 0, 1)
    assert st._blocked_screens == {}
    release.assert_awaited_once()


async def test_an_hour_that_cannot_be_read_stops_only_its_own_screen(house):
    st = house.engine
    first, second = st._config["screens"]
    st._config["screens"][first] = {**st._config["screens"][first], "schedule": None, "curfew": "9pm"}
    await house.at(2026, 7, 16, 22, 5)
    assert set(st._blocked_screens) == {second}


async def test_the_warnings_of_a_curfew_after_midnight(house):
    st = house.engine
    st._config["family"] = {}
    st._config["screens"] = {"test_tv": {**st._config["screens"]["test_tv"], "curfew": "00:05"}}
    st._config["notifications"]["warn_minutes"] = [10, 5]
    for moment in ((23, 50), (23, 56), (23, 58)):
        await house.at(2026, 7, 16, *moment)
    assert len(house.said) == 1 and "9 minutes" in house.said[0]
    for moment in ((0, 1), (0, 2)):
        await house.at(2026, 7, 17, *moment)
    assert len(house.said) == 2 and "4 minutes" in house.said[1]


async def test_a_curfew_that_begins_at_midnight_is_told_the_evening_before(house):
    """The row of Friday closes this TV on Thursday at midnight. Thursday itself has no hours."""
    st = house.engine
    st._config["family"] = {}
    st._config["screens"] = {"test_tv": {"name": "Test TV", "macs": ["DD:EE:FF:00:0A:30"], "schedule": FRIDAY_ONLY}}
    st._config["notifications"]["warn_minutes"] = [10, 5]
    for moment in ((23, 45), (23, 51), (23, 56)):
        await house.at(2026, 7, 16, *moment)
    assert ["9 minutes" in house.said[0], "4 minutes" in house.said[1], len(house.said)] == [True, True, 2]
    await house.at(2026, 7, 17, 0, 0)
    assert "test_tv" in st._blocked_screens


@pytest.mark.parametrize("offsets, slow_minutes", [((-30, -15), 10), ((-30, -15), 30), ((-60,), 15), ((-90,), 0)])
async def test_each_phase_of_the_wind_down_speaks_1_time(house, monkeypatch, offsets, slow_minutes):
    """The slow-down has a memory of its own. And a phase can begin long before the last hour."""
    st, asked = house.engine, []

    async def bridge(_session, path, _body):
        asked.append(path.rsplit("/", 1)[-1])
        return {"success": True}

    monkeypatch.setattr(st, "_bridge_post", bridge)
    monkeypatch.setattr(st, "_bridge_qos_ready", AsyncMock(return_value=True))
    st._config["screens"] = {}
    st._config["family"]["jordan"].update(wind_down_minutes=slow_minutes, winddown={
        "phases": [{"offset_minutes": offset, "sonos_message": f"phase {offset}"} for offset in offsets]})
    start = datetime(2026, 7, 16, 19, 30)   # the curfew is 21:30
    for i in range(250):
        await house.at(*(start + i * timedelta(seconds=30)).timetuple()[:6])
    assert house.said == [f"phase {offset}" for offset in offsets]
    assert set(asked) == ({"throttle"} if slow_minutes else set())


async def test_the_wind_down_of_a_curfew_after_midnight(house):
    st = house.engine
    st._config["screens"] = {}
    st._config["family"]["jordan"]["schedule"] = {"weekday": {"curfew": "00:10", "wake": "07:00"}}

    async def flow():
        resp = await st.handle_screen_flow(type("Request", (), {"query": {}}))
        row = next(m for m in json.loads(resp.text)["members"] if m["key"] == "jordan")["curfew"]
        return row["time"], row["minutes_until"], row["winddown_phase"]

    await house.at(2026, 7, 16, 10, 0)       # 14 hours before: nothing yet
    assert house.said == []
    await house.at(2026, 7, 16, 23, 41)
    assert house.said == ["Social off."]
    assert await flow() == ("00:10", 29.0, 0)
    await house.at(2026, 7, 16, 23, 56)
    await house.at(2026, 7, 17, 0, 1)
    assert house.said == ["Social off.", "Gaming off."]
    assert await flow() == ("00:10", 9.0, 1)
    assert st._winddown_blocked_macs
    await house.at(2026, 7, 17, 0, 11)
    assert "jordan" in st._blocked_personal
    await house.at(2026, 7, 17, 10, 0)
    assert st._winddown_state["jordan"] == {} and not st._winddown_blocked_macs
