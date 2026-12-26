"""Today's console extra time. No live grant, and no weekly rewrite."""

import asyncio
import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

import nintendo_parental
import psn_family
import xbox_family
import console_grant


@pytest.fixture(autouse=True)
def _restore_console_caches():
    saved = (
        copy.deepcopy(psn_family._cache),
        copy.deepcopy(xbox_family._cache),
        copy.deepcopy(nintendo_parental._cache),
    )
    yield
    psn_family._cache, xbox_family._cache, nintendo_parental._cache = saved


def _psn(status):
    psn_family._cache = status
    return psn_family.plan_today_grant(status, 30)


def test_playstation_skips_an_uncapped_day():
    plan = _psn({
        "configured": True,
        "error": None,
        "reason": "unrestricted",
        "today_limit_seconds": None,
    })
    assert plan["status"] == "skipped"
    assert plan["reason"] == "uncapped"


def test_playstation_adds_fifteen_minute_steps_on_a_capped_day():
    plan = _psn({
        "configured": True,
        "error": None,
        "reason": "within_limit",
        "today_limit_seconds": 14400,
    })
    assert plan["status"] == "grant"
    assert plan["seconds"] == 1800
    short = psn_family.plan_today_grant(
        {"configured": True, "error": None, "reason": "zero_limit", "today_limit_seconds": 0},
        1,
    )
    assert short["seconds"] == 900


def test_playstation_grant_refuses_the_weekly_schedule():
    async def run():
        client = type("Client", (), {})()

        async def add_time(member, seconds):
            return True

        client.add_time = add_time
        client.set_today_limit = add_time
        client.update_todays_playtime = add_time
        client.set_daily_limit = lambda *_a, **_k: None
        client.set_schedule_day = lambda *_a, **_k: None
        psn_family._refuse_except_today(client)
        try:
            client.set_daily_limit("child", 0)
            return False
        except psn_family.PsnFamilyWriteDisabled:
            pass
        try:
            client.set_schedule_day("child", 4)
        except psn_family.PsnFamilyWriteDisabled:
            return True
        return False

    assert asyncio.run(run()) is True


def test_playstation_grant_calls_add_time_only_after_a_fresh_cap():
    calls = []

    class Member:
        class identity:
            account_id = "child-1"
            display_name = "Jordan Mercer"
            online_id = "example-player"

    class Playtime:
        today_limit_seconds = 14400

    class Client:
        tokens = None

        async def get_children(self):
            return [Member()]

        async def get_playtime(self, account_id):
            assert account_id == "child-1"
            return Playtime()

        async def add_time(self, member, seconds):
            calls.append(seconds)
            return True

        async def close(self):
            calls.append("closed")

        def set_daily_limit(self, *_a, **_k):
            raise AssertionError("weekly limit")

    psn_family._cache = {
        "configured": True,
        "error": None,
        "reason": "within_limit",
        "today_limit_seconds": 14400,
    }

    async def opener():
        return Client(), None

    row = asyncio.run(psn_family.grant_today(30, opener=opener))
    assert row["status"] == "granted"
    assert row["minutes"] == 30
    assert calls == [1800, "closed"]


def test_pytest_does_not_open_a_live_grant_client(monkeypatch):
    """The full suite warms the read cache. That must not grant on the consoles."""

    def boom(*_args, **_kwargs):
        raise AssertionError("live grant client")

    monkeypatch.setattr(psn_family, "_open_grant_client", boom)
    monkeypatch.setattr(xbox_family, "_post_allow_until", boom)
    monkeypatch.setattr(nintendo_parental, "_open_grant_api", boom)
    psn_family._cache = {
        "configured": True,
        "error": None,
        "reason": "within_limit",
        "today_limit_seconds": 14400,
    }
    xbox_family._cache = {
        "configured": True,
        "error": None,
        "reason": "within_limit",
        "remaining_seconds": 3600,
        "child": "Jordan",
        "children": [{"name": "Jordan", "user_id": "child-1"}],
    }
    nintendo_parental._cache = {
        "configured": True,
        "error": None,
        "reason": "within_limit",
        "devices": [{
            "device_id": "switch-1",
            "name": "Nintendo Switch 1",
            "today_limit_seconds": 180,
        }],
    }

    playstation = asyncio.run(psn_family.grant_today(30))
    window = asyncio.run(
        psn_family.grant_today_window(datetime(2026, 11, 27, 23, 0))
    )
    xbox = asyncio.run(xbox_family.grant_allow_until(30))
    nintendo = asyncio.run(
        nintendo_parental.grant_extra(30, ["nintendo_switch_1"])
    )
    assert playstation["reason"] == "test_guard"
    assert window["reason"] == "test_guard"
    assert xbox["reason"] == "test_guard"
    assert nintendo["reason"] == "test_guard"


def test_xbox_skips_when_limits_are_off_and_never_sends_block_until():
    now = datetime(2026, 11, 14, 19, 0, tzinfo=timezone.utc)
    off = xbox_family.plan_allow_until(
        {"configured": True, "error": None, "reason": "unrestricted"},
        30,
        now,
    )
    assert off == {"service": "xbox", "status": "skipped", "reason": "limits_off"}
    open_day = xbox_family.plan_allow_until(
        {
            "configured": True,
            "error": None,
            "reason": "within_limit",
            "remaining_seconds": None,
        },
        30,
        now,
    )
    assert open_day["reason"] == "uncapped"
    capped = xbox_family.plan_allow_until(
        {
            "configured": True,
            "error": None,
            "reason": "within_limit",
            "remaining_seconds": 3600,
        },
        30,
        now,
    )
    assert capped["status"] == "grant"
    until = datetime.strptime(capped["valid_until"], "%Y-%m-%dT%H:%M:%S.000+0000")
    until = until.replace(tzinfo=timezone.utc)
    assert until - now == timedelta(minutes=90)
    body = xbox_family._allow_until_body(capped["valid_until"])
    assert body["overrideType"] == "AllowUntil"
    assert body["target"] == "Xbox"
    assert "BlockUntil" not in body.values()


def test_xbox_guard_refuses_block_until():
    seen = []

    class Api:
        async def send_request(self, endpoint, body=None, headers=None, platform=None, **kwargs):
            seen.append(body["overrideType"])
            return {"json": {}}

        async def async_update_schedule(self, *_a, **_k):
            raise AssertionError("schedule")

    api = Api()
    xbox_family._guard_allow_until(api)

    async def run():
        await api.send_request(
            "override_device_restriction",
            body=xbox_family._allow_until_body("2026-11-14T23:00:00.000+0000"),
        )
        try:
            await api.send_request(
                "override_device_restriction",
                body={"target": "Xbox", "overrideType": "BlockUntil"},
            )
        except xbox_family.XboxWriteDisabled:
            return True
        return False

    assert asyncio.run(run()) is True
    assert seen == ["AllowUntil"]


def test_nintendo_grants_each_paired_switch_once_and_does_not_confirm_bedtime():
    devices = [
        {"name": "Nintendo Switch 1", "device_id": "a", "today_limit_seconds": 3600},
        {"name": "Nintendo Switch 2", "device_id": "b", "today_limit_seconds": 3600},
    ]
    chosen, problem = nintendo_parental.select_grant_devices(
        devices, ["nintendo_switch_1", "nintendo_switch_2"]
    )
    assert problem is None
    assert [row["device_id"] for row in chosen] == ["a", "b"]
    one, problem = nintendo_parental.select_grant_devices(
        [{"name": "", "device_id": "a"}, {"name": "", "device_id": "b"}],
        ["nintendo_switch_1"],
    )
    assert one == []
    assert problem == "ambiguous"

    confirms = []

    class Api:
        async def async_update_extra_playing_time(self, device_id, additional_time=None, cancel=False):
            assert cancel is False
            assert additional_time == 30
            if device_id == "a":
                return {"json": {"nextStepDetail": {"kind": "bedtime"}}}
            return {"json": {}}

        async def async_confirm_extra_playing_time(self, device_id, additional_time, with_bedtime):
            confirms.append(with_bedtime)

    nintendo_parental._cache = {
        "configured": True,
        "error": None,
        "reason": "multiple_devices",
        "devices": devices,
    }
    row = asyncio.run(
        nintendo_parental.grant_extra(
            30,
            ["nintendo_switch_1", "nintendo_switch_2"],
            api=Api(),
        )
    )
    assert row["status"] == "granted"
    assert row["devices"] == ["Nintendo Switch 1", "Nintendo Switch 2"]
    assert confirms == [False]


def test_xbox_until_is_the_named_clock_and_expires_on_its_own():
    now = datetime(2026, 11, 27, 15, 0, tzinfo=timezone(timedelta(hours=-5)))
    until = datetime(2026, 11, 27, 23, 0)
    closed = {
        "configured": True,
        "error": None,
        "reason": "outside_window",
        "inside_window": False,
        "remaining_seconds": 0,
    }
    plan = xbox_family.plan_allow_until(closed, 480, now, until=until)
    assert plan["status"] == "grant"
    assert plan["valid_until"] == "2026-11-28T04:00:00.000+0000"
    assert plan["until_clock"] == "23:00"
    body = xbox_family._allow_until_body(plan["valid_until"])
    assert body["overrideType"] == "AllowUntil"
    off = xbox_family.plan_allow_until(
        {"configured": True, "error": None, "reason": "unrestricted"},
        480,
        now,
        until=until,
    )
    assert off["reason"] == "limits_off"
    covered = xbox_family.plan_allow_until(
        {
            "configured": True,
            "error": None,
            "reason": "within_limit",
            "inside_window": True,
            "remaining_seconds": 10 * 3600,
        },
        480,
        now,
        until=until,
    )
    assert covered["reason"] == "already_open"
    note = console_grant.parent_note([plan | {"status": "granted"}])
    assert note == "Xbox until 23:00"


def test_nintendo_outside_hours_confirms_todays_bedtime_only():
    confirms = []

    class Api:
        async def async_update_extra_playing_time(self, device_id, additional_time=None, cancel=False):
            return {"json": {"nextStepDetail": {"kind": "bedtime"}}}

        async def async_confirm_extra_playing_time(self, device_id, additional_time, with_bedtime):
            confirms.append(with_bedtime)
            return {"json": {}}

        async def async_update_play_timer(self, *_a, **_k):
            raise AssertionError("standing bedtime")

    nintendo_parental._cache = {
        "configured": True,
        "error": None,
        "reason": "outside_window",
        "devices": [{
            "name": "Nintendo Switch 1",
            "device_id": "a",
            "today_limit_seconds": 180,
            "reason": "outside_window",
            "inside_window": False,
            "window_end_minutes": 23 * 60,
        }],
    }
    row = asyncio.run(
        nintendo_parental.grant_extra(
            480,
            ["nintendo_switch_1"],
            api=Api(),
            until=datetime(2026, 11, 27, 23, 0),
            now=datetime(2026, 11, 27, 15, 0),
        )
    )
    assert row["status"] == "granted"
    assert row["bedtime_today"] is True
    assert confirms == [True]
    note = console_grant.parent_note([row])
    assert note == "Nintendo extra time through bedtime today"


def test_nintendo_bedtime_confirm_true_is_refused():
    class Api:
        async def async_update_extra_playing_time(self, *_a, **_k):
            return {"json": {}}

        async def async_confirm_extra_playing_time(self, *_a, **_k):
            raise AssertionError("bedtime moved")

    api = Api()
    nintendo_parental._guard_extra_time(api)

    async def run():
        try:
            await api.async_confirm_extra_playing_time("a", 30, True)
        except nintendo_parental.NintendoWriteDisabled:
            return True
        return False

    assert asyncio.run(run()) is True


def test_nintendo_without_a_console_is_a_skip():
    chosen, problem = nintendo_parental.select_grant_devices(
        [], ["nintendo_switch_1", "nintendo_switch_2"]
    )
    assert chosen == []
    assert problem == "no_devices"


def test_child_override_lists_consoles_and_a_tv_does_not():
    screens = {
        "ps5": {"name": "PS5-0A0B0C (Jordan)"},
        "xbox_one": {"name": "Xbox One (shared)"},
        "nintendo_switch_1": {"name": "Nintendo Switch 1"},
        "nintendo_switch_2": {"name": "Nintendo Switch 2"},
        "first_floor_appletv": {"name": "Den Room Apple TV"},
    }
    family = {"jordan": {"role": "child", "schedule": {}}}
    assert console_grant.grant_keys("first_floor_appletv", screens, family) == []
    assert console_grant.grant_keys("ps5", screens, family) == ["ps5"]
    assert console_grant.extra_network_keys("jordan", screens, family) == [
        "ps5",
        "xbox_one",
        "nintendo_switch_1",
        "nintendo_switch_2",
    ]
    assert "first_floor_appletv" not in console_grant.grant_keys("jordan", screens, family)
    screens["steam_deck"] = {"name": "Steam Deck"}
    assert "steam_deck" in console_grant.extra_network_keys("jordan", screens, family)
    note = console_grant.parent_note([{
        "service": "steam",
        "status": "skipped",
        "reason": "no_family_timer",
    }])
    assert "Steam Deck" in note
    assert "network" in note


class _FakeJsonReq:
    def __init__(self, payload):
        self._p = payload
        self.remote = "127.0.0.1"
        self.headers = {}

    async def json(self):
        return self._p


@pytest.mark.asyncio
async def test_override_for_jordan_opens_console_screens(patched_module, monkeypatch):
    st = patched_module
    st._config.setdefault("screens", {})
    st._config["screens"]["ps5"] = {"name": "PS5-0A0B0C (Jordan)"}
    st._config["screens"]["xbox_one"] = {"name": "Xbox One (shared)"}
    st._config["screens"]["first_floor_appletv"] = {"name": "Den Room Apple TV"}
    st._config["family"]["jordan"]["role"] = "child"

    async def quiet(*_a, **_k):
        return True

    async def ps(minutes, **_k):
        return {"service": "playstation", "status": "skipped", "reason": "uncapped"}

    async def xb(minutes, **_k):
        return {"service": "xbox", "status": "skipped", "reason": "limits_off"}

    monkeypatch.setattr(st, "_notify_parents", quiet)
    monkeypatch.setattr(psn_family, "grant_today", ps)
    monkeypatch.setattr(xbox_family, "grant_allow_until", xb)
    resp = await st.handle_screen_override(_FakeJsonReq({"target": "jordan", "minutes": 30}))
    assert resp.status == 200
    body = json.loads(resp.text)
    assert body["target"] == "jordan"
    assert "ps5" in st._overrides
    assert "xbox_one" in st._overrides
    assert "first_floor_appletv" not in st._overrides
    services = {row["service"] for row in body["consoles"]}
    assert services == {"playstation", "xbox"}


@pytest.fixture
def consoles_at(patched_module, monkeypatch):
    """consoles_at(moment) stops the clock and gives (more, engine, calls).

    A Thursday. Jordan's curfew is 21:30. The PS5 closed at 20:00, the Xbox closes at 21:00 and the Switch at 22:00.
    `calls` is what the makers were asked."""
    st, calls = patched_module, []
    for key, name, curfew in (("ps5", "PS5", "20:00"), ("xbox_one", "Xbox One", "21:00"),
                              ("nintendo_switch_1", "Nintendo Switch 1", "22:00")):
        st._config["screens"][key] = {"name": name, "curfew": curfew, "wake": "07:00"}

    def record(*names):
        async def call(*args, until=None, **_k):
            calls.append((*names, *args, *([f"{until:%H:%M}"] if until else [])))
            return {"service": names[0], "status": "skipped", "reason": "uncapped"}
        return call

    async def window(until, **_k):
        calls.append(("playstation hours", f"{until:%H:%M}"))
        return {"service": "playstation", "status": "skipped", "reason": "uncapped"}

    async def quiet(*_a, **_k):
        return True

    monkeypatch.setattr(st, "_notify_parents", quiet)
    monkeypatch.setattr(psn_family, "grant_today", record("playstation"))
    monkeypatch.setattr(psn_family, "grant_today_window", window)
    monkeypatch.setattr(xbox_family, "grant_allow_until", record("xbox"))
    monkeypatch.setattr(nintendo_parental, "grant_extra", record("nintendo"))

    async def release(targets, *_a, **_k):
        more.released = list(targets)
        return []

    monkeypatch.setattr(console_grant, "apply_release", release)

    async def more(**body):
        resp = await st.handle_screen_override(_FakeJsonReq({"target": "jordan", **body}))
        assert resp.status == 200, resp.text
        asked = calls[:]
        calls.clear()
        return asked

    def stop(moment, closed):
        class StoppedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return moment

        monkeypatch.setattr(st, "datetime", StoppedDatetime)
        st._blocked_screens.update({key: True for key in closed})
        return more, st
    return stop


SWITCH = ["nintendo_switch_1"]


async def test_more_time_before_the_curfew_opens_no_console_that_is_closed(consoles_at):
    """15 minutes after the curfew are 15 minutes for the makers too, not the 70 from now on."""
    more, st = consoles_at(datetime(2026, 7, 16, 20, 35), closed=["ps5"])
    assert await more(until="21:45") == [("nintendo", 15, SWITCH, "21:45")]
    assert set(st._overrides) == {"jordan", "nintendo_switch_1"}   # the Xbox closes at 21:00, as usual
    assert "ps5" in st._blocked_screens
    assert more.released == SWITCH             # the makers keep their lock on the other two
    # The second tap adds what the first one did not give.
    assert await more(until="22:00") == [("nintendo", 15, SWITCH, "22:00")]


async def test_a_console_with_the_hours_of_the_child_stays_open_at_the_second_tap(consoles_at):
    more, st = consoles_at(datetime(2026, 7, 16, 21, 10), closed=["xbox_one", "nintendo_switch_1"])
    st._config["screens"]["ps5"]["curfew"] = "21:30"
    assert await more(until="21:45") == [("playstation", 15), ("playstation hours", "21:45")]
    assert await more(until="22:00") == [("playstation", 15), ("playstation hours", "22:00")]
    assert st._overrides == dict.fromkeys(["jordan", "ps5"], datetime(2026, 7, 16, 22, 0))


async def test_a_grant_that_opens_no_console_asks_no_maker(consoles_at):
    more, st = consoles_at(datetime(2026, 7, 16, 20, 35), closed=["ps5", "xbox_one", "nintendo_switch_1"])
    assert await more(until="21:45") == []
    assert set(st._overrides) == {"jordan"}


async def test_a_console_that_opens_later_gets_all_its_minutes(consoles_at):
    """The first grant left the PS5 closed, so the second one gives it the minutes from now on."""
    more, st = consoles_at(datetime(2026, 7, 16, 21, 10), closed=["ps5", "xbox_one", "nintendo_switch_1"])
    assert await more(until="22:00") == []
    consoles_at(datetime(2026, 7, 16, 21, 35), closed=[])
    asked = await more(until="22:30")
    assert ("playstation", 55) in asked and st._overrides["ps5"] == datetime(2026, 7, 16, 22, 30)


async def test_more_time_for_a_child_opens_no_console_that_a_parent_closed(consoles_at):
    more, st = consoles_at(datetime(2026, 7, 16, 21, 50), closed=["ps5", "xbox_one", "nintendo_switch_1"])
    st._hold_set("ps5", "manual", "a parent", "parent")
    assert {call[0] for call in await more(until="22:05")} == {"xbox", "nintendo"}
    assert "ps5" in st._blocked_screens and "ps5" in st._manual_blocks and "ps5" not in st._overrides


async def test_the_bedtime_of_another_child_does_not_keep_a_console_closed(consoles_at):
    """A pause for 1 child stops the consoles for everybody. That is no block of the console itself."""
    more, st = consoles_at(datetime(2026, 7, 16, 21, 50), closed=["ps5", "xbox_one", "nintendo_switch_1"])
    for key in list(st._blocked_screens):
        st._hold_set(key, "pause", "", "parent")
    st._hold_set("xbox_one", "manual", "a parent", "parent")
    assert {call[0] for call in await more(until="22:05")} == {"playstation", "playstation hours", "nintendo"}
    assert set(st._blocked_screens) == set(st._manual_blocks) == {"xbox_one"}


async def test_a_console_whose_hold_cannot_be_read_stays_closed(consoles_at, monkeypatch):
    more, st = consoles_at(datetime(2026, 7, 16, 21, 50), closed=["ps5"])
    st._manual_blocks["ps5"] = "2026-07-17T07:00:00"   # the pin that is left when the database refused the row
    assert {call[0] for call in await more(until="22:05")} == {"xbox", "nintendo"}
    monkeypatch.setattr(st, "DB_PATH", st.DB_PATH.parent)
    assert {call[0] for call in await more(until="22:20")} == {"xbox", "nintendo"}


async def test_a_console_that_missed_the_first_grant_gets_the_second_one(consoles_at):
    """The PS5 was closed at the first tap, and a parent opened it again before the curfew of 21:30."""
    more, st = consoles_at(datetime(2026, 7, 16, 20, 30), closed=["ps5", "xbox_one", "nintendo_switch_1"])
    st._config["screens"]["ps5"]["curfew"] = "21:30"
    assert await more(until="21:45") == []
    del st._blocked_screens["ps5"]
    assert await more(until="22:15") == [("playstation", 45), ("playstation hours", "22:15")]
    assert st._overrides["ps5"] == datetime(2026, 7, 16, 22, 15)


async def test_more_time_in_the_curfew_opens_every_console(consoles_at):
    more, st = consoles_at(datetime(2026, 7, 16, 21, 50), closed=["ps5", "xbox_one"])
    first = await more(until="22:05")
    assert first == [("playstation", 15), ("playstation hours", "22:05"),
                     ("xbox", 15, "22:05"), ("nintendo", 15, SWITCH, "22:05")]
    assert set(st._overrides) == {"jordan", "ps5", "xbox_one", "nintendo_switch_1"}
    assert not st._blocked_screens
    second = await more(until="22:20")
    assert [call[1] for call in second if call[0] in ("playstation", "nintendo")] == [15, 15]


async def test_the_console_with_the_least_time_gets_all_its_minutes(consoles_at):
    more, st = consoles_at(datetime(2026, 7, 16, 21, 50), closed=["ps5", "xbox_one"])
    st._overrides["nintendo_switch_1"] = datetime(2026, 7, 16, 22, 5)
    assert ("playstation", 30) in await more(until="22:20")


async def test_an_earlier_end_adds_nothing_to_a_timer(consoles_at):
    more, st = consoles_at(datetime(2026, 7, 16, 21, 50), closed=["ps5", "xbox_one"])
    await more(until="22:20")
    assert await more(until="22:10") == [("playstation hours", "22:10"), ("xbox", 0, "22:10")]
    assert {f"{end:%H:%M}" for end in st._overrides.values()} == {"22:10"}


async def test_minutes_leave_a_closed_console_closed_before_the_curfew(consoles_at):
    more, st = consoles_at(datetime(2026, 7, 16, 20, 35), closed=["ps5"])
    assert await more(minutes=30) == [("xbox", 30, "21:05"), ("nintendo", 30, SWITCH, "21:05")]
    assert "ps5" in st._blocked_screens and "ps5" not in st._overrides


async def test_a_console_keeps_its_own_longer_time(consoles_at):
    more, st = consoles_at(datetime(2026, 7, 16, 21, 50), closed=["ps5", "xbox_one"])
    st._overrides["nintendo_switch_1"] = longer = datetime(2026, 7, 16, 23, 0)
    assert "nintendo" not in [call[0] for call in await more(until="22:05")]
    assert st._overrides["nintendo_switch_1"] == longer


def _friday_window():
    return {
        "configured": True,
        "error": None,
        "reason": "outside_window",
        "window_start_minutes": 930,
        "window_end_minutes": 1350,
    }


def test_playable_hours_open_early_and_return_at_the_usual_start():
    now = datetime(2026, 11, 27, 14, 23)
    until = datetime(2026, 11, 27, 22, 30)
    plan = psn_family.plan_today_window(_friday_window(), now, until)
    assert now.weekday() == 4
    assert plan["status"] == "grant"
    assert plan["weekday"] == 4
    assert plan["window_start_minutes"] == 14 * 60 + 15
    assert plan["window_end_minutes"] == 22 * 60 + 30
    assert plan["original_start"] == 930
    assert plan["original_end"] == 1350
    assert plan["restore_at"] == "2026-11-27T15:30:00"


def test_short_playable_hours_return_when_the_request_ends():
    now = datetime(2026, 11, 27, 14, 23)
    until = datetime(2026, 11, 27, 15, 0)
    plan = psn_family.plan_today_window(_friday_window(), now, until)
    assert plan["window_start_minutes"] == 14 * 60 + 15
    assert plan["window_end_minutes"] == 22 * 60 + 30
    assert plan["restore_at"] == "2026-11-27T15:00:00"


def test_playable_hours_already_covering_the_request_are_left_alone():
    now = datetime(2026, 11, 27, 18, 0)
    until = datetime(2026, 11, 27, 22, 30)
    plan = psn_family.plan_today_window(_friday_window(), now, until)
    assert plan == {
        "service": "playstation",
        "status": "skipped",
        "reason": "already_open",
    }
    note = console_grant.parent_note([plan])
    assert note == ""


def test_a_later_end_is_put_back_when_that_end_arrives():
    now = datetime(2026, 11, 27, 22, 0)
    until = datetime(2026, 11, 27, 23, 15)
    plan = psn_family.plan_today_window(_friday_window(), now, until)
    assert plan["window_start_minutes"] == 930
    assert plan["window_end_minutes"] == 23 * 60 + 15
    assert plan["restore_at"] == "2026-11-27T23:15:00"


def test_a_second_open_keeps_the_standing_friday_hours():
    now = datetime(2026, 11, 27, 14, 40)
    until = datetime(2026, 11, 27, 23, 0)
    status = _friday_window()
    status["window_start_minutes"] = 14 * 60 + 15
    plan = psn_family.plan_today_window(
        status,
        now,
        until,
        original={"original_start": 930, "original_end": 1350},
    )
    assert plan["original_start"] == 930
    assert plan["original_end"] == 1350
    assert plan["window_start_minutes"] == 14 * 60 + 15
    assert plan["window_end_minutes"] == 23 * 60
    assert plan["restore_at"] == "2026-11-27T23:00:00"
    note = console_grant.parent_note([plan | {"status": "granted"}])
    assert note == "PlayStation hours 14:15–23:00, usual hours return at 23:00"


def test_window_write_binds_the_real_schedule_method(monkeypatch):
    """The refused instance method must not be what the one-day write calls."""
    seen = {}

    async def class_schedule(self, member_id, schedule):
        seen["schedule"] = schedule
        return True

    async def class_day(self, member, weekday, **kwargs):
        assert "duration_seconds" not in kwargs
        return await self.set_playtime_schedule(member.member_id, [kwargs])

    import psnfamily as lib

    monkeypatch.setattr(lib.OhanaClient, "set_playtime_schedule", class_schedule)
    monkeypatch.setattr(lib.OhanaClient, "set_schedule_day", class_day)

    class Member:
        member_id = "child-1"

    class Client:
        async def set_playtime_schedule(self, *_a, **_k):
            raise psn_family.PsnFamilyWriteDisabled("refused")

    client = Client()
    ok = asyncio.run(
        psn_family._write_one_day_window(client, Member(), 4, 855, 1350)
    )
    assert ok is True
    assert seen["schedule"] == [{"window_start_minutes": 855, "window_end_minutes": 1350}]
    with pytest.raises(psn_family.PsnFamilyWriteDisabled):
        asyncio.run(client.set_playtime_schedule("child-1", []))


def test_today_window_writes_friday_only_and_the_weekday_comes_back(tmp_path, monkeypatch):
    restore_path = tmp_path / "psn-window-restore.json"
    monkeypatch.setattr(psn_family, "WINDOW_RESTORE_PATH", restore_path)

    class Day:
        def __init__(self, start, end):
            self.window_start_minutes = start
            self.window_end_minutes = end

    class Member:
        class identity:
            account_id = "child-1"
            display_name = "Jordan Mercer"
            online_id = "example-player"

    days = [Day(0, 1440) for _ in range(7)]
    days[4] = Day(930, 1350)

    class Playtime:
        weekly_schedule = days

    playtime = Playtime()
    writes = []

    class Client:
        tokens = None

        async def get_children(self):
            return [Member()]

        async def get_playtime(self, account_id):
            assert account_id == "child-1"
            return playtime

        async def close(self):
            writes.append("closed")

        def set_daily_limit(self, *_a, **_k):
            raise AssertionError("weekly limit")

        def set_schedule_day(self, *_a, **_k):
            raise AssertionError("instance schedule write")

    async def write(_client, _member, weekday, start, end):
        writes.append((weekday, start, end))
        playtime.weekly_schedule[weekday] = Day(start, end)
        return True

    monkeypatch.setattr(psn_family, "_write_one_day_window", write)

    async def opener():
        return Client(), None

    now = datetime(2026, 11, 27, 14, 23)
    until = datetime(2026, 11, 27, 22, 30)
    row = asyncio.run(psn_family.grant_today_window(until, opener=opener, now=now))
    assert row["status"] == "grant"
    assert writes == [(4, 14 * 60 + 15, 22 * 60 + 30), "closed"]
    saved = json.loads(restore_path.read_text())
    assert saved["weekday"] == 4
    assert saved["original_start"] == 930
    assert saved["original_end"] == 1350
    assert saved["restore_at"] == "2026-11-27T15:30:00"

    waiting = asyncio.run(
        psn_family.restore_if_due(datetime(2026, 11, 27, 15, 29), opener=opener)
    )
    assert waiting["status"] == "waiting"
    assert writes == [(4, 14 * 60 + 15, 22 * 60 + 30), "closed"]

    restored = asyncio.run(
        psn_family.restore_if_due(datetime(2026, 11, 27, 15, 30), opener=opener)
    )
    assert restored["status"] == "restored"
    assert writes == [
        (4, 14 * 60 + 15, 22 * 60 + 30),
        "closed",
        (4, 930, 1350),
        "closed",
    ]
    assert not restore_path.exists()
    assert playtime.weekly_schedule[4].window_start_minutes == 930
    assert playtime.weekly_schedule[0].window_start_minutes == 0


@pytest.mark.asyncio
async def test_den_override_does_not_touch_consoles(patched_module, monkeypatch):
    st = patched_module
    st._config.setdefault("screens", {})
    st._config["screens"]["ps5"] = {"name": "PS5-0A0B0C (Jordan)"}
    st._config["screens"]["first_floor_appletv"] = {"name": "Den Room Apple TV"}

    async def quiet(*_a, **_k):
        return True

    async def boom(*_a, **_k):
        raise AssertionError("a TV override must not grant console time")

    monkeypatch.setattr(st, "_notify_parents", quiet)
    monkeypatch.setattr(psn_family, "grant_today", boom)
    monkeypatch.setattr(psn_family, "grant_today_window", boom)
    monkeypatch.setattr(xbox_family, "grant_allow_until", boom)
    monkeypatch.setattr(nintendo_parental, "grant_extra", boom)
    resp = await st.handle_screen_override(
        _FakeJsonReq({"target": "first_floor_appletv", "minutes": 30})
    )
    assert resp.status == 200
    body = json.loads(resp.text)
    assert "consoles" not in body
    assert "ps5" not in st._overrides
