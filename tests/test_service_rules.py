"""The firewall takes all of screen-time's service rules of a device away together.

A pause that ends, a curfew that ends, homework time that ends for 1 child: each one
empties the device. What still holds has to come back: a spent budget until noon, the
homework time of the other child, the evening's wind-down.
"""
import asyncio
import copy
import json
import sqlite3
import time
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock
from urllib.parse import unquote

import pytest
import yaml

PHONE, TABLET, WATCH = "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02", "AA:BB:CC:DD:EE:03"
RILEYS_PHONE = "AA:BB:CC:DD:EE:77"
CONSOLE, TV = "CC:DD:EE:00:0A:30", "DD:EE:FF:00:0A:30"
APPLE_TV = ("DD:EE:FF:00:0A:31", "DD:EE:FF:00:0A:32")
GAMES, VIDEOS = "roblox", "youtube"

#: What the loop does in 1 round, as far as it moves service rules.
ROUND = ("_reap_expired_holds", "_enforce_curfews", "_give_back_service_rules", "_evaluate_and_dispatch_activity",
         "_evaluate_budgets", "_end_homework_time", "_give_back_service_rules")


class Box:
    """A firewall with the habits of the real one: /unrules and /unpause take every rule
    away, and a rule that is there already keeps its first end."""

    def __init__(self, clock):
        self.clock, self.rules, self.paused = clock, {}, set()
        self.silent, self.half = set(), set()   # answers nothing / says that a part failed
        self.stuck = set()                      # keeps its rules, whatever takes them away
        self.asked = []

    async def post(self, _session, path, data=None, *_a, **_k):
        _, _, mac, what = path.split("/")
        self.asked.append((what, mac))
        if mac in self.silent:
            return None
        if what == "rules":
            if mac in self.half:
                return {"success": False, "mac": mac}
            there = self.rules.setdefault(mac, {})
            for service in data["services"]:
                if there.get(service, 0) <= self.clock().timestamp():
                    there[service] = data["expire"]
        elif what == "pause":
            self.paused.add(mac)
        else:
            if what == "unpause":
                self.paused.discard(mac)
            elif mac in self.stuck:
                return {"success": False, "mac": mac}
            if mac not in self.stuck:
                self.rules.pop(mac, None)
        return {"success": True, "verified": True, "cleaned": 0}

    async def get(self, _session, path, *_a, **_k):
        if path == "/hosts":
            return {"hosts": [{"mac": mac, "blocked": mac in self.paused} for mac in (PHONE, TABLET, CONSOLE)]}
        if path.startswith("/host/"):
            return {"blocked": path.split("/")[2] in self.paused}
        mac = unquote(path.partition("?mac=")[2])
        return None if mac in self.silent else {"policies": [
            {"type": "dns", "action": "block", "target": f"{service}.com", "scope": [mac],
             "pid": f"{mac} {service}", "bridge_owned": True} for service in self.closed(mac)]}

    def closed(self, mac):
        """The services that this device cannot reach now."""
        return {s for s, end in self.rules.get(mac, {}).items() if end > self.clock().timestamp()}

    def end_of(self, mac, service):
        return datetime.fromtimestamp(self.rules[mac][service])


class Request:
    def __init__(self, body=None, query=None):
        self.body, self.query = body, query or {}
        self.headers, self.remote = {}, "127.0.0.1"

    async def json(self):
        return self.body


@pytest.fixture
def house(patched_module, monkeypatch):
    """`await house.at(moment)` is 1 round of the engine at that moment."""
    st = patched_module

    class House:
        engine, now, said = st, datetime(2026, 7, 13, 12, 0), []   # a Monday

        def set(self, *moment):
            House.now = datetime(*moment)

        async def at(self, *moment):
            self.set(*moment)
            st._activity_reset_state_for(House.now.strftime("%Y-%m-%d"))
            for step in ROUND:
                await getattr(st, step)(None)

        def used(self, mac, category, minutes):
            """This device was busy with it for so long, until now."""
            first = int(House.now.timestamp() // 60) - minutes
            db = sqlite3.connect(str(st.DB_PATH))
            db.executemany(
                "INSERT INTO category_activity (minute_bucket, mac, category, seconds, bytes_in, bytes_out, source)"
                " VALUES (?,?,?,60,0,0,'test')", [(first + i, mac, category) for i in range(minutes)])
            db.commit()
            db.close()

        async def ask(self, handler, **body):
            resp = await getattr(st, handler)(Request(body))
            return resp.status, json.loads(resp.text)

    class StoppedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return House.now

    class StoppedTime:
        def time(self):
            return House.now.timestamp()

        def __getattr__(self, name):
            return getattr(time, name)

    house = House()
    house.box = Box(lambda: House.now)

    async def tell(_session, title, text, *_a, **_k):
        House.said.append(title)
        House.texts.append(text)
        return True

    House.said, House.texts = [], []
    monkeypatch.setattr(st, "datetime", StoppedDatetime)
    monkeypatch.setattr(st, "time", StoppedTime())
    monkeypatch.setattr("activity.aggregator.time", StoppedTime())
    monkeypatch.setattr(st, "_bridge_post", house.box.post)
    monkeypatch.setattr(st, "_bridge_get", house.box.get)
    monkeypatch.setattr(st, "_purge_dnsmasq_residual", lambda *_a: 0)
    monkeypatch.setattr(st, "_fwblock_fallback_unblock", AsyncMock())
    monkeypatch.setattr(st, "_notify_parents", tell)
    monkeypatch.setattr(st, "_sonos_warning", AsyncMock())
    st._config["family"]["jordan"].pop("winddown")
    st._config["service_categories"] = {"gaming": [GAMES], "social": ["tiktok"], "streaming": [VIDEOS]}
    return house


def spoken(house):
    return [call.args[1] for call in house.engine._sonos_warning.call_args_list]


def spend_2_limits(house):
    house.engine._config["activity_caps_enforce"] = True
    house.engine._config["family"]["jordan"]["activity_limits"] = {
        "gaming": {"hard_stop_at": 30}, "video_streaming": {"hard_stop_at": 30}}
    house.used(PHONE, GAMES, 40)
    house.used(TABLET, VIDEOS, 30)


def spend_a_budget(house, minutes=60):
    house.engine._config.update(budget_enforce=True, activity_caps_enforce=True)
    house.engine._config["family"]["jordan"]["budget"] = {"daily_minutes": minutes}
    house.used(PHONE, GAMES, minutes)


async def test_the_loop_does_these_steps_in_this_order(house, monkeypatch):
    """The other tests play a round with `house.at`. This is the real loop."""
    st, done = house.engine, []

    class OneRound:
        async def sleep(self, seconds):
            if seconds == 30:
                raise asyncio.CancelledError

        def __getattr__(self, name):
            return getattr(asyncio, name)

    def note(step):
        async def run(*_a, **_k):
            done.append(step)
        return run

    for step in set(ROUND):
        monkeypatch.setattr(st, step, note(step))
    for other in ("_sweep_guest_devices", "_poll_presence", "_curfew_start_guest_sweep", "_reconcile_screens",
                  "_reconcile_non_screens", "_reap_stale_rules", "_paused_ledger_sweep", "_poll_activity_once",
                  "_scan_flow_screen_identity", "_activity_educational_earn", "_activity_binge_evaluate"):
        monkeypatch.setattr(st, other, AsyncMock())
    monkeypatch.setattr(st, "_is_any_child_curfew_active", lambda: True)
    monkeypatch.setattr(st, "_emit_heartbeat", lambda: None)
    monkeypatch.setattr(st, "BOOT_GRACE_SECONDS", 0)
    monkeypatch.setattr(st, "asyncio", OneRound())
    with pytest.raises(asyncio.CancelledError):
        await st._screen_time_loop(None)
    assert tuple(done) == ROUND


# ── a spent budget ──────────────────────────────────────────────────────────

async def test_a_spent_budget_closes_the_games_on_every_evening(house):
    """Its day goes from noon to noon. The second evening counts like the first."""
    for day in (13, 14, 15):
        house.set(2026, 7, day, 19, 0)
        spend_a_budget(house)
        await house.at(2026, 7, day, 19, 1)
        assert GAMES in house.box.closed(PHONE) and GAMES in house.box.closed(TABLET), f"the evening of July {day}"
        await house.at(2026, 7, day + 1, 0, 1)
        await house.at(2026, 7, day + 1, 11, 59)
        assert GAMES in house.box.closed(PHONE), f"the morning after July {day}"
        await house.at(2026, 7, day + 1, 12, 1)
        assert house.box.closed(PHONE) == set(), f"noon after July {day}"
    assert len([t for t in house.said if "Activity cap" in t]) == 9   # 3 categories on 3 evenings, each 1 time
    assert all("until noon" in text for title, text in zip(house.said, house.texts) if "Activity cap" in title)


async def test_a_spent_budget_holds_until_noon_without_a_curfew_on_the_phone(house):
    """The block of midnight held until the next midnight, 12 hours into the new budget."""
    house.engine._config["family"]["jordan"]["enforce_personal"] = "off"
    house.set(2026, 7, 13, 19, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 19, 1)
    await house.at(2026, 7, 14, 0, 1)
    assert house.box.end_of(PHONE, GAMES) == datetime(2026, 7, 14, 12, 0)
    await house.at(2026, 7, 14, 12, 1)
    assert house.box.closed(PHONE) == set()


@pytest.mark.parametrize("ending", ["resume", "its own end"])
async def test_a_spent_budget_outlasts_a_pause(house, ending):
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    status, _ = await house.ask("handle_screen_pause", who=["jordan"], duration_minutes=30)
    assert status == 200 and PHONE in house.box.paused
    if ending == "resume":
        house.set(2026, 7, 13, 18, 10)
        status, reply = await house.ask("handle_screen_resume", who=["jordan"])
        assert (status, "jordan" in reply["resumed"]) == (200, True)
    else:
        await house.at(2026, 7, 13, 18, 32)
    assert PHONE not in house.box.paused
    assert GAMES in house.box.closed(PHONE) and GAMES in house.box.closed(TABLET)


async def test_a_parent_who_unblocks_the_child_lifts_the_budget_until_noon(house):
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    status, _ = await house.ask("handle_screen_unblock", target="jordan")
    assert status == 200 and house.box.closed(PHONE) == set()
    for moment in ((13, 18, 5), (13, 22, 0), (14, 0, 1), (14, 8, 0)):
        await house.at(2026, 7, *moment)
        assert house.box.closed(PHONE) == set(), moment
    house.set(2026, 7, 14, 19, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 14, 19, 1)
    assert GAMES in house.box.closed(PHONE)   # a new day, a new budget


async def test_unblock_opens_every_device_of_the_child_also_without_a_curfew_on_them(house):
    """The budget closes the games on all of them, so a parent can open them on all."""
    house.engine._config["family"]["jordan"]["enforce_personal"] = "off"
    status, _ = await house.ask("handle_screen_unblock", target="jordan")
    assert status == 400   # nothing is closed
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    assert GAMES in house.box.closed(PHONE) and GAMES in house.box.closed(TABLET)
    status, _ = await house.ask("handle_screen_unblock", target="jordan")
    await house.at(2026, 7, 13, 18, 2)
    assert status == 200 and house.box.closed(PHONE) == house.box.closed(TABLET) == set()


async def test_more_time_opens_the_phone_and_a_parent_who_unblocks_opens_the_games(house):
    """Each button does 1 thing. The unblock does not cut the more time short."""
    house.set(2026, 7, 13, 21, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 21, 1)
    await house.at(2026, 7, 13, 21, 31)
    assert PHONE in house.box.paused
    await house.ask("handle_screen_override", target="jordan", minutes=30)
    await house.at(2026, 7, 13, 21, 32)
    assert PHONE not in house.box.paused and GAMES in house.box.closed(PHONE)
    status, _ = await house.ask("handle_screen_unblock", target="jordan")
    await house.at(2026, 7, 13, 21, 50)
    assert status == 200 and PHONE not in house.box.paused and house.box.closed(PHONE) == set()
    await house.at(2026, 7, 13, 22, 2)
    assert PHONE in house.box.paused
    await house.at(2026, 7, 14, 7, 1)
    assert PHONE not in house.box.paused and house.box.closed(PHONE) == set()


async def test_more_time_on_a_screen_leaves_the_budget_of_its_child(house):
    """The TV of a child's own room can stand on the child's list too."""
    house.engine._config["family"]["jordan"]["personal_devices"].append({"name": "TV", "mac": TV})
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    assert GAMES in house.box.closed(TV)
    await house.ask("handle_screen_override", target="test_tv", minutes=60)
    await house.at(2026, 7, 13, 18, 2)
    assert GAMES in house.box.closed(TV)


async def test_a_parent_who_unblocks_counts_also_when_nothing_was_closed_yet(house):
    """The firewall was silent for the budget and for the parent. Then it is back."""
    house.box.silent.update({PHONE, TABLET})
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    status, _ = await house.ask("handle_screen_unblock", target="jordan")
    assert status == 502
    house.box.silent.clear()
    await house.at(2026, 7, 13, 18, 30)
    assert house.box.closed(PHONE) == set()


@pytest.mark.parametrize("personal", ["macpause", "off"])
async def test_an_unblock_that_the_firewall_did_not_hear_comes_later(house, personal):
    """The app said that nothing was closed any more, and the games stayed closed until noon."""
    house.engine._config["family"]["jordan"]["enforce_personal"] = personal
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    house.box.silent.update({PHONE, TABLET})
    for _tap in (1, 2):
        status, reply = await house.ask("handle_screen_unblock", target="jordan")
        assert (status, {f["mac"] for f in reply["failures"]}) == (502, {PHONE, TABLET})
    house.box.silent.clear()
    for moment in ((13, 18, 2), (13, 18, 30), (14, 8, 0)):
        await house.at(2026, 7, *moment)
        assert house.box.closed(PHONE) == house.box.closed(TABLET) == set(), moment


async def test_a_parent_who_unblocks_the_child_leaves_the_tv_that_a_parent_closed(house):
    """This TV stands on the child's list. Only its games belong to the child's budget."""
    house.engine._config["family"]["jordan"]["personal_devices"].append({"name": "TV", "mac": TV})
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    await house.ask("handle_screen_block", target="test_tv", minutes=60)
    status, _ = await house.ask("handle_screen_unblock", target="jordan")
    assert status == 200 and house.box.closed(PHONE) == house.box.closed(TV) == set()
    assert TV in house.box.paused and "test_tv" in house.engine._blocked_screens
    await house.at(2026, 7, 13, 18, 5)
    assert TV in house.box.paused and house.box.closed(TV) == set()


@pytest.mark.parametrize("closed_by", ["a block", "a pause"])
async def test_a_late_tv_does_not_hold_back_the_childs_phone(house, closed_by):
    """The TV on the child's list refused, so the block stayed in the books, and the check of
    the devices closed the phone again some minutes later."""
    st = house.engine
    st._config["family"]["jordan"]["personal_devices"].append({"name": "TV", "mac": TV})
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    if closed_by == "a block":
        await house.ask("handle_screen_block", target="jordan", minutes=120)
    else:
        await house.ask("handle_screen_pause", who=["jordan"], duration_minutes=120)
    assert PHONE in house.box.paused
    house.box.stuck.add(TV)
    status, reply = await house.ask("handle_screen_unblock", target="jordan")
    assert (status, [f["mac"] for f in reply["failures"]]) == (502, [TV])
    house.box.stuck.clear()
    for minute in range(2, 20):
        await house.at(2026, 7, 13, 18, minute)
        await st._reconcile_non_screens(None)
        assert PHONE not in house.box.paused, minute
    assert house.box.closed(PHONE) == house.box.closed(TV) == set()


async def test_a_late_tv_leaves_the_phone_its_3_minutes_in_the_curfew(house):
    """The TV is on the child's list, and only a limit is closed there."""
    st = house.engine
    st._config["family"]["jordan"]["personal_devices"].append({"name": "TV", "mac": TV})
    house.set(2026, 7, 13, 21, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 21, 1)
    await house.at(2026, 7, 13, 21, 31)
    assert PHONE in house.box.paused and GAMES in house.box.closed(TV)
    house.box.stuck.add(TV)
    house.set(2026, 7, 13, 22, 0)
    status, reply = await house.ask("handle_screen_unblock", target="jordan")
    assert (status, [f["mac"] for f in reply["failures"]]) == (502, [TV])
    await house.at(2026, 7, 13, 22, 1)
    await st._reconcile_non_screens(None)
    assert PHONE not in house.box.paused
    await house.at(2026, 7, 13, 22, 4)
    assert PHONE in house.box.paused


@pytest.mark.parametrize("late", [[TABLET], [PHONE, TABLET]])
@pytest.mark.parametrize("closed_by", ["a block", "a pause"])
async def test_the_rounds_open_what_did_not_obey_an_unblock(house, monkeypatch, closed_by, late):
    """The check of the devices closed the phone again, and nothing asked the late tablet:
    both stayed closed until the end of the block."""
    st, locks = house.engine, AsyncMock(return_value=[])
    monkeypatch.setattr(st, "_release_console_locks", locks)
    house.set(2026, 7, 13, 18, 0)
    if closed_by == "a block":
        await house.ask("handle_screen_block", target="jordan", minutes=120)
    else:
        await house.ask("handle_screen_pause", who=["jordan"], duration_minutes=120)
    house.box.silent.update(late)
    house.set(2026, 7, 13, 18, 1)
    status, reply = await house.ask("handle_screen_unblock", target="jordan")
    assert (status, [f["mac"] for f in reply["failures"]]) == (502, late)
    locks.assert_awaited_once_with(["jordan"])   # the makers' too: no later step does it
    for minute in range(2, 8):
        await house.at(2026, 7, 13, 18, minute)
        await st._reconcile_non_screens(None)
        assert [mac for mac in (PHONE, TABLET) if mac in house.box.paused] == late, minute
    _, reply = await house.ask("handle_screen_status")
    row = next(row for row in reply["children"] if row["name"] == "jordan")
    assert row["personal_blocked"] and row["hold_kind"] is None   # still closed, and nobody wants that
    house.box.silent.clear()
    await house.at(2026, 7, 13, 18, 8)
    assert not {PHONE, TABLET} & house.box.paused and "jordan" not in st._blocked_personal


async def test_a_late_address_of_a_tv_opens_with_the_next_round(house):
    """The block was still in the books, so nothing asked it again before the end of the block."""
    house.engine._config["screens"]["test_tv"]["macs"] = list(APPLE_TV)
    house.set(2026, 7, 13, 18, 0)
    await house.ask("handle_screen_block", target="test_tv", minutes=120)
    assert set(APPLE_TV) <= house.box.paused
    house.box.silent.add(APPLE_TV[1])
    status, _ = await house.ask("handle_screen_unblock", target="test_tv")
    assert status == 502
    house.box.silent.clear()
    await house.at(2026, 7, 13, 18, 2)
    assert not set(APPLE_TV) & house.box.paused and "test_tv" not in house.engine._blocked_screens


async def test_in_the_curfew_a_late_tablet_leaves_the_child_closed(house):
    """An unblock opens them for some minutes only then."""
    await house.at(2026, 7, 13, 21, 31)
    house.box.silent.add(TABLET)
    house.set(2026, 7, 13, 22, 0)
    status, _ = await house.ask("handle_screen_unblock", target="jordan")
    assert status == 502 and "jordan" not in house.engine._overrides
    await house.at(2026, 7, 13, 22, 1)
    await house.engine._reconcile_non_screens(None)
    assert {PHONE, TABLET} <= house.box.paused
    _, reply = await house.ask("handle_screen_status")
    assert next(row for row in reply["children"] if row["name"] == "jordan")["hold_kind"] == "curfew"


@pytest.mark.parametrize("both", [TV, TABLET])
async def test_the_limits_of_2_children_on_1_device(two_children, both):
    """It opens when the limits of both are over. The unblock of 1 child opened the tablet
    for the other one too, until noon."""
    house = two_children
    family = house.engine._config["family"]
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    family["riley"]["budget"] = {"daily_minutes": 60}
    for child in ("jordan", "riley"):
        family[child]["personal_devices"] = [{"name": "for both", "mac": both}]
    house.used(RILEYS_PHONE, GAMES, 60)
    await house.at(2026, 7, 13, 18, 1)
    assert GAMES in house.box.closed(PHONE) and GAMES in house.box.closed(both)
    await house.ask("handle_screen_unblock", target="jordan")
    await house.at(2026, 7, 13, 18, 2)
    assert house.box.closed(PHONE) == set() and GAMES in house.box.closed(both)
    await house.ask("handle_screen_unblock", target="riley")
    await house.at(2026, 7, 13, 18, 3)
    assert house.box.closed(RILEYS_PHONE) == house.box.closed(both) == set()


async def test_a_tablet_that_moves_to_the_other_child_gets_the_limit_there(two_children):
    """A parent had opened it for the first child, so it stayed open for the other one."""
    house = two_children
    family = house.engine._config["family"]
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    family["riley"]["budget"] = {"daily_minutes": 60}
    house.used(RILEYS_PHONE, GAMES, 60)
    await house.at(2026, 7, 13, 18, 1)
    await house.ask("handle_screen_unblock", target="jordan")
    family["jordan"]["personal_devices"] = []
    family["riley"]["personal_devices"] = [{"name": "iPad", "mac": TABLET}]
    await house.at(2026, 7, 13, 18, 3)
    assert GAMES in house.box.closed(TABLET) and house.box.closed(PHONE) == set()


async def test_a_parent_who_unblocks_the_child_leaves_a_screen_that_its_services_close(house):
    """Its curfew is made of the same rules as the limit."""
    st, apple = house.engine, APPLE_TV[0]
    st._config["screens"]["test_appletv"].update(
        schedule={"weekday": {"curfew": "20:00", "wake": "07:00"}}, blocked_services=["netflix"])
    st._config["family"]["jordan"]["personal_devices"].append({"name": "Apple TV", "mac": apple})
    house.set(2026, 7, 13, 20, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 20, 1)
    assert {"netflix", GAMES} <= house.box.closed(apple)
    status, _ = await house.ask("handle_screen_unblock", target="jordan")
    assert status == 200 and house.box.closed(PHONE) == set()
    assert "netflix" in house.box.closed(apple)


def slow_firewall(house, mac=""):
    """Its first answer about rules (for this device) waits for `held`. `busy` says that it was asked."""
    busy, held, straight = asyncio.Event(), asyncio.Event(), house.box.post

    async def slow(session, path, data=None, *a, **k):
        if path.endswith(f"{mac}/rules") and not busy.is_set():
            busy.set()
            await held.wait()
        return await straight(session, path, data)

    house.engine._bridge_post = slow
    return busy, held


@pytest.mark.parametrize("spend, close", [
    (spend_a_budget, "_evaluate_budgets"), (spend_2_limits, "_evaluate_and_dispatch_activity")])
@pytest.mark.parametrize("tap", ["unblock", "credit"])
async def test_a_tap_while_the_limits_are_closing_opens_all_of_them(house, spend, close, tap):
    """The firewall was still busy with the first group, and the others closed after the tap."""
    house.set(2026, 7, 13, 18, 0)
    spend(house)
    earn(house, 30)
    busy, held = slow_firewall(house)
    closing = asyncio.create_task(getattr(house.engine, close)(None))
    await busy.wait()
    tapped = asyncio.create_task(
        house.ask("handle_screen_unblock", target="jordan") if tap == "unblock"
        else house.ask("handle_credit_redeem", target="jordan", minutes=30))
    await asyncio.sleep(0.01)
    held.set()
    (status, _), _ = await asyncio.gather(tapped, closing)
    assert status == 200
    for minute in (1, 2, 25):
        await house.at(2026, 7, 13, 18, minute)
        assert house.box.closed(PHONE) == house.box.closed(TABLET) == set(), minute
    assert not [title for title in house.said if "Activity cap" in title]


async def test_the_message_does_not_count_a_tv_that_a_parent_opens_at_that_moment(house):
    """Its first address was closed already, so the message said 4 of 2 devices."""
    house.engine._config["family"]["jordan"]["personal_devices"] += [{"name": "TV", "mac": mac} for mac in APPLE_TV]
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    busy, held = slow_firewall(house, APPLE_TV[1])
    closing = asyncio.create_task(house.engine._evaluate_budgets(None))
    await busy.wait()
    tapped = asyncio.create_task(house.ask("handle_screen_unblock", target="test_appletv"))
    await asyncio.sleep(0.01)
    held.set()
    (status, _), _ = await asyncio.gather(tapped, closing)
    assert status == 200 and [house.box.closed(mac) for mac in APPLE_TV] == [set(), set()]
    assert GAMES in house.box.closed(TABLET) and all("2/2" in text for text in house.texts)


async def test_a_tv_that_a_parent_opened_stays_open_when_the_limit_is_tried_again(house):
    """No device had obeyed yet, so each round made the limit again for all of them."""
    house.engine._config["family"]["jordan"]["personal_devices"].append({"name": "TV", "mac": TV})
    house.box.silent.update({PHONE, TABLET, TV})
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    house.box.silent.clear()
    status, _ = await house.ask("handle_screen_unblock", target="test_tv")
    await house.at(2026, 7, 13, 18, 2)
    assert status == 200 and house.box.closed(TV) == set() and GAMES in house.box.closed(PHONE)
    assert "2/2" in house.texts[-1]


# ── a limit follows the settings ────────────────────────────────────────────

async def test_a_limit_holds_on_the_devices_that_are_on_the_childs_list_now(house):
    """The tablet that went to a parent stayed closed, and no tap could open it."""
    family = house.engine._config["family"]
    family["jordan"]["personal_devices"].append({"name": "TV", "mac": TV})
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    await house.ask("handle_screen_unblock", target="test_tv")
    family["morgan"]["personal_devices"] = [{"name": "iPad", "mac": TABLET}]
    family["jordan"]["personal_devices"] = [{"name": "Watch", "mac": WATCH}, {"name": "TV", "mac": TV}]
    await house.at(2026, 7, 13, 18, 5)
    assert house.box.closed(TABLET) == set()
    assert GAMES in house.box.closed(PHONE) and GAMES in house.box.closed(WATCH)
    assert house.box.closed(TV) == set()   # a parent opened it


async def test_the_limits_of_a_child_who_left_the_settings_are_over(house):
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    house.engine._config["family"]["jordan"]["role"] = "parent"
    await house.at(2026, 7, 13, 18, 2)
    assert house.box.closed(PHONE) == house.box.closed(TABLET) == set()


@pytest.mark.parametrize("opened", [True, False])
async def test_a_child_who_is_missing_in_the_settings_for_a_moment(house, opened):
    """A mistake in the file, and a parent repaired it. The limit is spent as before, and what
    the parent had opened stays open."""
    family = house.engine._config["family"]
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    if opened:
        await house.ask("handle_screen_unblock", target="jordan")
    child = family.pop("jordan")
    await house.at(2026, 7, 13, 18, 2)
    assert house.box.closed(PHONE) == set()
    family["jordan"] = child
    await house.at(2026, 7, 13, 18, 3)
    assert (GAMES in house.box.closed(PHONE)) is not opened


@pytest.mark.parametrize("change", ["more minutes", "no limit", "not enforced"])
@pytest.mark.parametrize("spend", [spend_a_budget, spend_2_limits])
async def test_a_limit_that_a_parent_changes_opens_at_once(house, spend, change):
    """The app showed 30 minutes that were left, and «Blocked by a limit» below them."""
    st = house.engine
    child, budget = st._config["family"]["jordan"], spend is spend_a_budget
    house.set(2026, 7, 13, 18, 0)
    spend(house)
    await house.at(2026, 7, 13, 18, 1)
    assert GAMES in house.box.closed(PHONE)
    if change == "not enforced":
        st._config["budget_enforce" if budget else "activity_caps_enforce"] = False
    elif change == "no limit":
        child.pop("budget" if budget else "activity_limits")
    elif budget:
        child["budget"]["daily_minutes"] = 90
    else:
        child["activity_limits"]["gaming"]["hard_stop_at"] = 70
    await house.at(2026, 7, 13, 18, 2)
    assert GAMES not in house.box.closed(PHONE) and "gaming" not in st._limits_that_close("jordan")
    videos_closed = change == "more minutes" and not budget   # this limit is still spent
    assert (VIDEOS in house.box.closed(PHONE)) is videos_closed
    if change == "more minutes":
        house.set(2026, 7, 13, 18, 40)
        house.used(PHONE, GAMES, 30)
        await house.at(2026, 7, 13, 18, 41)
        assert GAMES in house.box.closed(PHONE)
        assert "Activity cap hit" in house.said[-1]


async def test_more_minutes_do_not_end_what_a_parent_opened(house):
    """An unblock lifts the limit for its whole day, also the new one."""
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    await house.ask("handle_screen_unblock", target="jordan")
    child = house.engine._config["family"]["jordan"]
    child["budget"]["daily_minutes"] = 90
    child["personal_devices"].append({"name": "Watch", "mac": WATCH})
    await house.at(2026, 7, 13, 18, 2)
    house.set(2026, 7, 13, 18, 50)
    house.used(PHONE, GAMES, 45)
    await house.at(2026, 7, 13, 18, 51)
    assert house.box.closed(PHONE) == house.box.closed(WATCH) == set()


@pytest.mark.parametrize("more", ["the settings", "a credit"])
@pytest.mark.parametrize("spend", [spend_a_budget, spend_2_limits])
async def test_a_tv_that_a_parent_opened_stays_open_after_more_minutes(house, spend, more):
    """The phone closes again when they are used up. The TV closed with it."""
    child = house.engine._config["family"]["jordan"]
    child["personal_devices"].append({"name": "TV", "mac": TV})
    house.set(2026, 7, 13, 18, 0)
    spend(house)
    await house.at(2026, 7, 13, 18, 1)
    status, _ = await house.ask("handle_screen_unblock", target="test_tv")
    assert status == 200 and house.box.closed(TV) == set() and GAMES in house.box.closed(PHONE)
    if more == "a credit":
        earn(house, 10)
        await house.ask("handle_credit_redeem", target="jordan", minutes=10)
    elif spend is spend_a_budget:
        child["budget"]["daily_minutes"] = 70
    else:
        child["activity_limits"]["gaming"]["hard_stop_at"] = 50
    await house.at(2026, 7, 13, 18, 3)
    assert GAMES not in house.box.closed(PHONE)
    house.set(2026, 7, 13, 18, 20)
    house.used(PHONE, GAMES, 12)
    await house.at(2026, 7, 13, 18, 21)
    assert GAMES in house.box.closed(PHONE) and house.box.closed(TV) == set()
    assert "2/2" in house.texts[-1]


async def test_more_minutes_for_1_child_say_nothing_about_the_other(two_children):
    """The parents would read that the budget of the other child is spent a second time."""
    house = two_children
    family = house.engine._config["family"]
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    family["riley"]["budget"] = {"daily_minutes": 60}
    house.used(RILEYS_PHONE, GAMES, 60)
    await house.at(2026, 7, 13, 18, 1)
    assert len(house.said) == 6
    family["jordan"]["budget"]["daily_minutes"] = 90
    await house.at(2026, 7, 13, 18, 2)
    await house.at(2026, 7, 13, 18, 3)
    assert len(house.said) == 6 and GAMES in house.box.closed(RILEYS_PHONE)


BROKEN_ROWS = [("gaming", 60), ("gaming", "1h"), ("gaming", True), ("gaming", ["60"]),
               ("gaming", {"hard_stop_at": "1h"}), ("gaming", {"hard_stop_at": True}),
               ("gaming", {"nudge_at": 20}), ("gaming", {"nudge_at": ["soon", 20], "daily_minutes": "x"}),
               ("gaming", None), ("divided_attention", False), ("divided_attention", None)]


@pytest.mark.parametrize("group, row", BROKEN_ROWS)
async def test_a_mistake_in_1_limit_leaves_the_other_ones(house, group, row):
    """It stopped the limits of every child, in each round, and no credit worked."""
    st = house.engine
    st._config["activity_caps_enforce"] = True
    st._config["family"]["jordan"]["activity_limits"] = {group: row, "video_streaming": {"hard_stop_at": 30}}
    house.set(2026, 7, 13, 18, 0)
    house.used(PHONE, GAMES, 90)
    house.used(TABLET, VIDEOS, 30)
    await house.at(2026, 7, 13, 18, 1)
    assert VIDEOS in house.box.closed(PHONE) and GAMES not in house.box.closed(PHONE)
    for page, query in (("handle_screen_limits", {"member": "jordan"}), ("handle_screen_flow", {})):
        assert (await getattr(st, page)(Request(query=query))).status == 200, page
    assert (await house.ask("handle_screen_activity_evaluate"))[0] == 200
    earn(house, 30)
    status, _ = await house.ask("handle_credit_redeem", target="jordan", minutes=30)
    assert status == 200 and house.box.closed(PHONE) == set()
    await house.at(2026, 7, 13, 18, 2)
    assert house.box.closed(PHONE) == set()


@pytest.mark.parametrize("limits", [60, "1h", ["gaming"], [{"gaming": 60}]])
async def test_limits_that_are_no_table_leave_the_budget(house, limits):
    st = house.engine
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    st._config["family"]["jordan"]["activity_limits"] = limits
    await house.at(2026, 7, 13, 18, 1)
    assert GAMES in house.box.closed(PHONE)
    for page, query in (("handle_screen_limits", {"member": "jordan"}), ("handle_screen_flow", {}),
                        ("handle_screen_activity_evaluate", {"dry_run": "1"})):
        assert (await getattr(st, page)(Request(query=query))).status == 200, page
    earn(house, 30)
    status, _ = await house.ask("handle_credit_redeem", target="jordan", minutes=30)
    assert status == 200 and house.box.closed(PHONE) == set()


async def test_the_preview_counts_a_credit_like_the_real_look(house):
    """It named a limit that a credit had moved."""
    house.set(2026, 7, 13, 18, 0)
    spend_2_limits(house)

    async def preview():
        resp = await house.engine.handle_screen_activity_evaluate(Request(query={"dry_run": "1"}))
        return {row["group"] for row in json.loads(resp.text)["by_member"]["jordan"] if row["action"] == "hard_stop"}

    assert await preview() == {"gaming", "video_streaming"}
    earn(house, 30)
    await house.ask("handle_credit_redeem", target="jordan", minutes=30, category="gaming")
    assert await preview() == {"video_streaming"}


async def test_a_credit_on_a_limit_with_a_mistake_in_its_second_number(house):
    """The first one counts. With the credit, the limits of every child stopped until midnight."""
    house.set(2026, 7, 13, 18, 0)
    spend_2_limits(house)
    house.engine._config["family"]["jordan"]["activity_limits"]["gaming"]["daily_minutes"] = "1h"
    await house.at(2026, 7, 13, 18, 1)
    assert house.box.closed(PHONE) >= {GAMES, VIDEOS}
    earn(house, 30)
    await house.ask("handle_credit_redeem", target="jordan", minutes=30, category="gaming")
    await house.at(2026, 7, 13, 18, 2)
    assert GAMES not in house.box.closed(PHONE) and VIDEOS in house.box.closed(PHONE)


@pytest.mark.parametrize("limits, told", [
    ({"gaming": 60}, 1), ({"gaming": {"hard_stop_at": "1h"}, "social": {"daily_minutes": "x"}}, 2),
    ({"gaming": {"hard_stop_at": 60}, "social": {"nudge_at": [20]}, "divided_attention": False}, 0),
    (60, 1), ("1h", 1), ([{"gaming": 60}], 1), ([], 0), (None, 0)])
async def test_a_limit_that_closes_nothing_is_told_when_the_settings_are_read(house, caplog, limits, told):
    """And not in each round: the log would be full of it."""
    st = house.engine
    settings = yaml.safe_load(st.DEVICES_PATH.read_text())
    settings["family"]["jordan"]["activity_limits"] = limits
    st.DEVICES_PATH.write_text(yaml.safe_dump(settings))
    st._load_config()
    lines = [r.getMessage() for r in caplog.records if "closes nothing" in r.getMessage()]
    assert len(lines) == told and all("jordan" in line for line in lines)
    caplog.clear()
    await house.at(2026, 7, 13, 18, 1)
    assert not [r for r in caplog.records if "closes nothing" in r.getMessage() or r.levelname == "ERROR"]


async def test_a_limit_of_0_minutes_goes_on_after_midnight(house):
    """A check that somebody asks for can come before the first round of the new day."""
    st = house.engine
    st._config["activity_caps_enforce"] = True
    st._config["family"]["jordan"].update(
        enforce_personal="off", activity_limits={"gaming": {"hard_stop_at": 0, "daily_minutes": 0}})
    await house.at(2026, 7, 13, 23, 59)
    assert house.box.end_of(PHONE, GAMES) == datetime(2026, 7, 14, 0, 0)
    house.set(2026, 7, 14, 0, 0, 5)
    await st._evaluate_and_dispatch_activity(None)
    assert house.box.end_of(PHONE, GAMES) == datetime(2026, 7, 15, 0, 0)


async def test_what_a_parent_opened_yesterday_closes_with_the_limit_of_today(house):
    """The evaluation can come before the round that ends the closures of yesterday."""
    st = house.engine
    st._config["activity_caps_enforce"] = True
    st._config["family"]["jordan"]["activity_limits"] = {"gaming": {"daily_minutes": 0}}
    await house.at(2026, 7, 13, 18, 1)
    await house.ask("handle_screen_unblock", target="jordan")
    await house.at(2026, 7, 13, 23, 50)
    assert house.box.closed(PHONE) == set()
    house.set(2026, 7, 14, 0, 0, 10)
    await house.ask("handle_screen_activity_evaluate")
    assert GAMES in house.box.closed(PHONE)


async def test_a_budget_that_is_over_is_not_put_back(house):
    """A parent ends a pause a few seconds after noon. The round of that minute comes later."""
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    await house.at(2026, 7, 14, 11, 50)
    await house.ask("handle_screen_pause", who=["jordan"], duration_minutes=30)
    house.box.asked.clear()
    house.set(2026, 7, 14, 12, 0, 10)
    assert house.engine._limits_that_close("jordan") == []
    status, _ = await house.ask("handle_screen_resume", who=["jordan"])
    assert status == 200 and ("rules", PHONE) not in house.box.asked


async def test_a_limit_inside_a_spent_budget_does_not_shorten_it(house):
    """After a release both go back, and the later end is the one that counts."""
    st = house.engine
    st._config["family"]["jordan"]["enforce_personal"] = "off"
    st._config["family"]["jordan"]["activity_limits"] = {"gaming": {"hard_stop_at": 90}}
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house, minutes=60)
    await house.at(2026, 7, 13, 18, 1)
    house.set(2026, 7, 13, 19, 0)
    house.used(PHONE, GAMES, 40)
    await house.at(2026, 7, 13, 19, 1)
    assert {("budget", "jordan", "gaming"), ("day", "jordan", "gaming")} <= set(st._service_closures)
    assert "for the rest of the day" in house.texts[-1]
    await st._unblock_services(None, PHONE, [], "a release")
    await house.at(2026, 7, 13, 19, 2)
    assert house.box.end_of(PHONE, GAMES) == datetime(2026, 7, 14, 12, 0)


async def test_a_limit_ends_at_midnight_and_the_budget_goes_on_until_noon(house):
    """The rule of the limit is there first, so the firewall keeps its end: midnight."""
    st = house.engine
    st._config["family"]["jordan"]["enforce_personal"] = "off"
    st._config["family"]["jordan"]["activity_limits"] = {"gaming": {"hard_stop_at": 30}}
    house.set(2026, 7, 13, 19, 0)
    spend_a_budget(house, minutes=60)
    await house.at(2026, 7, 13, 19, 1)
    assert house.box.end_of(PHONE, GAMES) == datetime(2026, 7, 14, 0, 0)
    await house.at(2026, 7, 14, 0, 1)
    assert GAMES in house.box.closed(PHONE)
    assert house.box.end_of(PHONE, GAMES) == datetime(2026, 7, 14, 12, 0)


async def test_a_device_that_refused_the_budget_is_asked_again(house):
    house.box.silent.add(TABLET)
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    assert GAMES in house.box.closed(PHONE) and house.box.closed(TABLET) == set()
    house.box.silent.clear()
    await house.at(2026, 7, 13, 18, 5)
    assert GAMES in house.box.closed(TABLET)


async def test_a_dead_firewall_is_told_1_time_for_each_category(house):
    """Every minute it said again that it could not block the games."""
    house.box.silent.update({PHONE, TABLET})
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    for minute in range(1, 11):
        await house.at(2026, 7, 13, 18, minute)
    assert len(house.said) == 3 and all("FAILED" in title for title in house.said)
    house.box.silent.clear()
    await house.at(2026, 7, 13, 18, 30)
    assert GAMES in house.box.closed(PHONE)
    assert len(house.said) == 6 and not any("FAILED" in title for title in house.said[3:])


async def test_a_dead_firewall_is_told_again_for_the_next_limit(house):
    """A parent opened the TV and gave more minutes. When these are used up, it is a new limit."""
    child = house.engine._config["family"]["jordan"]
    child["personal_devices"].append({"name": "TV", "mac": TV})
    house.box.silent.update({PHONE, TABLET, TV})
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    house.box.silent.discard(TV)
    await house.ask("handle_screen_unblock", target="test_tv")
    child["budget"]["daily_minutes"] = 90
    await house.at(2026, 7, 13, 18, 2)
    assert len(house.said) == 3
    house.set(2026, 7, 13, 18, 40)
    house.used(PHONE, GAMES, 35)
    await house.at(2026, 7, 13, 18, 41)
    assert len(house.said) == 6 and all("FAILED" in title for title in house.said)


# ── credits ─────────────────────────────────────────────────────────────────

async def limits_page(house, child="jordan"):
    return json.loads((await house.engine.handle_screen_limits(Request(query={"member": child}))).text)


def earn(house, minutes, by="morgan", child="jordan"):
    st = house.engine
    db = sqlite3.connect(str(st.DB_PATH))
    db.execute("INSERT INTO credits (timestamp, member, reason, minutes, granted_by) VALUES (?,?,?,?,?)",
               (house.now.isoformat(), child, "chores", minutes, by))
    db.commit()
    db.close()
    st._credit_balances[child] = minutes


async def test_credits_count_for_a_budget_too(house):
    """The minutes were spent, and 1 minute later the budget closed everything again."""
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    house.set(2026, 7, 13, 18, 15)
    house.used(PHONE, GAMES, 10)   # a game that was still running
    earn(house, 30)
    status, _ = await house.ask("handle_credit_redeem", target="jordan", minutes=30)
    assert status == 200 and house.box.closed(PHONE) == set()
    await house.at(2026, 7, 13, 18, 20)
    assert house.box.closed(PHONE) == set()
    assert house.engine._member_budget_payload("jordan", house.engine._config["family"]["jordan"])[
        "remaining_minutes"] == 30
    house.set(2026, 7, 13, 18, 51)
    house.used(PHONE, GAMES, 30)
    await house.at(2026, 7, 13, 18, 52)
    assert GAMES in house.box.closed(PHONE)


async def test_credits_do_not_close_what_a_parent_opened(house):
    """They open the shared devices. The budget stays lifted until noon."""
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    await house.ask("handle_screen_unblock", target="jordan")
    earn(house, 30)
    status, _ = await house.ask("handle_credit_redeem", target="jordan", minutes=30)
    house.set(2026, 7, 13, 18, 50)
    house.used(PHONE, GAMES, 40)
    await house.at(2026, 7, 13, 18, 51)
    assert status == 200 and house.box.closed(PHONE) == set()


async def test_credits_for_the_games_leave_the_videos_closed(house):
    house.set(2026, 7, 13, 18, 0)
    spend_2_limits(house)
    await house.at(2026, 7, 13, 18, 1)
    assert {GAMES, VIDEOS} <= house.box.closed(PHONE)
    earn(house, 30)
    status, _ = await house.ask("handle_credit_redeem", target="jordan", minutes=30, category="gaming")
    assert status == 200
    assert GAMES not in house.box.closed(PHONE) and VIDEOS in house.box.closed(PHONE)


async def test_a_credit_for_1_group_fills_the_whole_budget(house):
    """It is 1 pot: with minutes in it, nothing stays closed."""
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    earn(house, 30)
    await house.ask("handle_credit_redeem", target="jordan", minutes=30, category="gaming")
    assert house.box.closed(PHONE) == set()


@pytest.mark.parametrize("firewall", ["silent", "not asked yet"])
@pytest.mark.parametrize("spend", [spend_a_budget, spend_2_limits])
async def test_a_credit_counts_for_a_limit_that_did_not_close_yet(house, spend, firewall):
    """The minutes were spent, and the next round closed the games."""
    house.set(2026, 7, 13, 18, 0)
    spend(house)
    if firewall == "silent":
        house.box.silent.update({PHONE, TABLET})
        await house.at(2026, 7, 13, 18, 1)
    earn(house, 30)
    status, _ = await house.ask("handle_credit_redeem", target="jordan", minutes=30)
    house.box.silent.clear()
    await house.at(2026, 7, 13, 18, 3)
    assert status == 200 and house.box.closed(PHONE) == house.box.closed(TABLET) == set()
    house.set(2026, 7, 13, 18, 40)
    house.used(PHONE, GAMES, 30)
    await house.at(2026, 7, 13, 18, 41)
    assert GAMES in house.box.closed(PHONE)
    earn(house, 30)
    await house.ask("handle_credit_redeem", target="jordan", minutes=30)   # the second one today
    await house.at(2026, 7, 13, 18, 43)
    assert house.box.closed(PHONE) == set()


@pytest.mark.parametrize("spend", [spend_a_budget, spend_2_limits])
async def test_a_credit_asks_nothing_of_the_firewall_when_the_limits_only_count(house, spend):
    """Nothing is closed, so no device can refuse to open."""
    house.set(2026, 7, 13, 18, 0)
    spend(house)
    house.engine._config.update(budget_enforce=False, activity_caps_enforce=False)
    await house.at(2026, 7, 13, 18, 1)
    earn(house, 30)
    house.box.asked.clear()
    house.box.silent.update({PHONE, TABLET, CONSOLE})
    status, reply = await house.ask("handle_credit_redeem", target="jordan", minutes=30)
    assert status == 200 and "failures" not in reply and house.box.asked == []


async def test_a_credit_for_a_limit_gives_all_of_its_minutes(house):
    """The child was 10 minutes over the limit, so a credit of 5 minutes gave nothing."""
    house.set(2026, 7, 13, 18, 0)
    spend_2_limits(house)
    await house.at(2026, 7, 13, 18, 1)
    earn(house, 30)
    await house.ask("handle_credit_redeem", target="jordan", minutes=5, category="gaming")
    await house.at(2026, 7, 13, 18, 2)
    assert GAMES not in house.box.closed(PHONE)
    house.set(2026, 7, 13, 18, 10)
    house.used(PHONE, GAMES, 5)
    await house.at(2026, 7, 13, 18, 11)
    assert GAMES in house.box.closed(PHONE)


@pytest.mark.parametrize("wait", [0, 10])
@pytest.mark.parametrize("spend", [spend_a_budget, spend_2_limits])
async def test_2_credits_add_up(house, spend, wait):
    """The child used the second one before the first one was over, and it gave nothing."""
    house.set(2026, 7, 13, 18, 0)
    spend(house)
    await house.at(2026, 7, 13, 18, 1)
    earn(house, 30)
    await house.ask("handle_credit_redeem", target="jordan", minutes=15)
    house.set(2026, 7, 13, 18, 1 + wait)
    house.used(PHONE, GAMES, wait)
    status, reply = await house.ask("handle_credit_redeem", target="jordan", minutes=15)
    assert (status, reply["balance"]) == (200, 0)
    assert reply["override_until"].startswith("2026-07-13T18:31")   # the shared devices too
    house.set(2026, 7, 13, 18, 45)
    house.used(PHONE, GAMES, 29 - wait)
    await house.at(2026, 7, 13, 18, 46)
    assert house.box.closed(PHONE) == set()
    house.set(2026, 7, 13, 18, 48)
    house.used(PHONE, GAMES, 1)
    await house.at(2026, 7, 13, 18, 49)
    assert GAMES in house.box.closed(PHONE)


def closed_on_the_phone(house):
    """1 service of each category of the budget is enough to see it."""
    return house.box.closed(PHONE) & {GAMES, VIDEOS, "tiktok"}


@pytest.mark.parametrize("first, second", [("gaming", "social"), ("social", "gaming")])
async def test_2_credits_for_2_categories_add_up(house, first, second):
    """The budget grew by 1 of them only, so the child got the time of 1."""
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house, minutes=60)
    house.used(TABLET, "tiktok", 30)
    child = house.engine._config["family"]["jordan"]
    child["budget"]["daily_minutes"] = 90
    child["activity_limits"] = {"gaming": {"hard_stop_at": 60}, "social": {"hard_stop_at": 30}}
    await house.at(2026, 7, 13, 18, 1)
    assert closed_on_the_phone(house) == {GAMES, VIDEOS, "tiktok"}
    earn(house, 60)
    for category in (first, second):
        await house.ask("handle_credit_redeem", target="jordan", minutes=30, category=category)
    assert (await limits_page(house))["budget"]["remaining_minutes"] == 60
    house.set(2026, 7, 13, 18, 40)
    house.used(PHONE, GAMES, 30)
    await house.at(2026, 7, 13, 18, 41)
    assert closed_on_the_phone(house) == {GAMES}   # the 30 minutes of the other one are still there
    house.set(2026, 7, 13, 19, 20)
    house.used(TABLET, "tiktok", 30)
    await house.at(2026, 7, 13, 19, 21)
    assert closed_on_the_phone(house) == {GAMES, VIDEOS, "tiktok"}


async def test_a_credit_leaves_what_the_budget_still_had(house):
    """The games were spent, and 30 minutes were left for the videos. The credit used them up."""
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house, minutes=60)
    child = house.engine._config["family"]["jordan"]
    child["budget"]["daily_minutes"], child["activity_limits"] = 90, {"gaming": {"hard_stop_at": 60}}
    await house.at(2026, 7, 13, 18, 1)
    assert closed_on_the_phone(house) == {GAMES}
    earn(house, 30)
    await house.ask("handle_credit_redeem", target="jordan", minutes=30)
    house.set(2026, 7, 13, 18, 40)
    house.used(PHONE, GAMES, 30)
    await house.at(2026, 7, 13, 18, 41)
    assert closed_on_the_phone(house) == {GAMES}
    assert (await limits_page(house))["budget"]["remaining_minutes"] == 30


async def test_a_restart_does_not_cut_a_credit_short(house):
    """More time until 1:00, and 15 minutes on top of it. After a restart, 2 hours were left."""
    st = house.engine
    house.set(2026, 7, 13, 21, 0)
    await house.ask("handle_screen_override", target="shared", until="01:00")
    earn(house, 15)
    await house.ask("handle_credit_redeem", target="jordan", minutes=15)
    house.set(2026, 7, 13, 21, 30)
    st._overrides.clear()
    st._restore_overrides()
    assert st._overrides["shared"] == datetime(2026, 7, 14, 1, 15)


async def test_a_credit_does_not_cut_more_time_short(house):
    """A parent gave the console 2 hours, and a credit of 15 minutes ended them."""
    house.set(2026, 7, 13, 21, 0)
    await house.ask("handle_screen_override", target="shared", minutes=120)
    earn(house, 15)
    _, reply = await house.ask("handle_credit_redeem", target="jordan", minutes=15)
    assert reply["override_until"].startswith("2026-07-13T23:15")
    assert house.engine._overrides["shared"] == datetime(2026, 7, 13, 23, 15)


@pytest.mark.parametrize("limit, budget", [(70, 60), (60, 70), (60, 60), (40, 200), (200, 40)])
async def test_a_credit_gives_its_minutes_with_a_limit_and_a_budget(house, limit, budget):
    """1 of them was spent and the other one nearly, so 30 minutes ended after 10."""
    house.engine._config["family"]["jordan"]["activity_limits"] = {"gaming": {"hard_stop_at": limit}}
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house, minutes=60)
    house.engine._config["family"]["jordan"]["budget"]["daily_minutes"] = budget
    await house.at(2026, 7, 13, 18, 1)
    assert GAMES in house.box.closed(PHONE)
    earn(house, 30)
    await house.ask("handle_credit_redeem", target="jordan", minutes=30)
    house.set(2026, 7, 13, 18, 40)
    house.used(PHONE, GAMES, 29)
    await house.at(2026, 7, 13, 18, 41)
    assert house.box.closed(PHONE) == set()
    house.set(2026, 7, 13, 18, 43)
    house.used(PHONE, GAMES, 1)
    await house.at(2026, 7, 13, 18, 44)
    assert GAMES in house.box.closed(PHONE)
    page = await limits_page(house)   # never less than before
    assert page["groups"]["gaming"]["cap_minutes"] >= limit and page["budget"]["daily_minutes"] >= budget


async def test_a_credit_for_a_category_outside_the_budget_leaves_the_budget(house):
    """The messages have a limit of their own, and they do not count for the time budget."""
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    child = house.engine._config["family"]["jordan"]
    child["budget"]["daily_minutes"], child["activity_limits"] = 70, {"messaging": {"daily_minutes": 0}}
    await house.at(2026, 7, 13, 18, 1)
    earn(house, 30)
    await house.ask("handle_credit_redeem", target="jordan", minutes=30)
    page = await limits_page(house)
    assert page["groups"]["messaging"]["cap_minutes"] == 30 and page["budget"]["daily_minutes"] == 70


async def test_a_credit_raises_no_limit_that_only_the_other_child_reached(two_children):
    house, children = two_children, ("jordan", "riley")
    house.engine._config["activity_caps_enforce"] = True
    for child in children:
        house.engine._config["family"][child]["activity_limits"] = {"gaming": {"hard_stop_at": 30}}
    house.set(2026, 7, 13, 18, 0)
    house.used(PHONE, GAMES, 30)
    await house.at(2026, 7, 13, 18, 1)
    for child in children:
        earn(house, 20, child=child)
        await house.ask("handle_credit_redeem", target=child, minutes=20)
    assert [(await limits_page(house, child))["groups"]["gaming"]["cap_minutes"] for child in children] == [50, 30]


async def test_a_credit_for_an_unknown_category_costs_nothing(house):
    """The minutes were spent, the speakers said «Appareils débloqués», and nothing opened."""
    house.set(2026, 7, 13, 18, 0)
    spend_2_limits(house)
    await house.at(2026, 7, 13, 18, 1)
    earn(house, 30)
    status, reply = await house.ask("handle_credit_redeem", target="jordan", minutes=30, category="games")
    assert status == 400 and "games" in reply["error"] and "gaming" in reply["valid"]
    assert house.engine._credit_balances["jordan"] == 30 and "shared" not in house.engine._overrides


@pytest.mark.parametrize("by", ["morgan", "auto:educational"])
async def test_the_rest_of_a_credit_keeps_its_day(house, by):
    """The child used 15 of 60 old minutes. The other 45 counted as earned today, so a parent
    could give only 45 more."""
    st = house.engine
    house.set(2026, 7, 10, 18, 0)
    earn(house, 60, by=by)
    house.set(2026, 7, 13, 18, 0)
    _, reply = await house.ask("handle_credit_redeem", target="jordan", minutes=15)
    assert reply["balance"] == 45
    status, reply = await house.ask("handle_credit_grant", target="jordan", minutes=90, reason="chores")
    assert (status, reply.get("balance")) == (200, 135)
    db = sqlite3.connect(str(st.DB_PATH))
    house.set(2026, 7, 10, 19, 0)
    assert st._credits_granted_today(db, "jordan", by) == 60   # what the child earned on that day
    db.close()


@pytest.mark.parametrize("closed_by", ["the wind-down", "a parent"])
async def test_a_credit_names_a_late_device_1_time(evening, closed_by):
    """This console stands on the child's list too. The parents read that 2 devices were late."""
    house = evening
    house.engine._config["family"]["jordan"]["personal_devices"].append({"name": "Xbox", "mac": CONSOLE})
    house.set(2026, 7, 13, 21, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 21, 1)
    if closed_by == "a parent":
        await house.ask("handle_screen_block", target="shared", minutes=60)
    earn(house, 30)
    house.box.silent.add(CONSOLE)
    _, reply = await house.ask("handle_credit_redeem", target="jordan", minutes=30)
    assert [f["mac"] for f in reply["failures"]] == [CONSOLE]
    assert house.texts[-1].endswith(" 1 device did not obey yet.")
    house.box.silent.clear()
    await house.at(2026, 7, 13, 21, 3)
    assert house.box.closed(CONSOLE) == set() and CONSOLE not in house.box.paused


async def test_a_credit_names_the_devices_of_the_child_that_did_not_open(house):
    """The speakers said «Appareils débloqués», and the phone was still closed."""
    house.set(2026, 7, 13, 18, 0)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 18, 1)
    earn(house, 60)
    house.box.silent.add(PHONE)
    status, reply = await house.ask("handle_credit_redeem", target="jordan", minutes=30)
    assert (status, reply["status"]) == (200, "redeemed")
    assert [(f["target"], f["mac"], f["error"]) for f in reply["failures"]] == [
        ("jordan", PHONE, "unblock_failed")]
    assert spoken(house)[-1] == "Jordan utilise 30 minutes de crédit."
    assert house.texts[-1].endswith(" 1 device did not obey yet.")
    house.box.silent.clear()
    await house.at(2026, 7, 13, 18, 2)
    assert house.box.closed(PHONE) == set()
    status, reply = await house.ask("handle_credit_redeem", target="jordan", minutes=30)
    assert status == 200 and "failures" not in reply
    assert spoken(house)[-1] == "Jordan utilise 30 minutes de crédit. Appareils débloqués."
    assert house.texts[-1].endswith(" 0 min.")


async def test_a_credit_that_fails_costs_nothing(house, monkeypatch):
    st = house.engine
    spend_2_limits(house)
    earn(house, 30)
    monkeypatch.setattr(st, "_activity_aggregate_minutes", Mock(side_effect=sqlite3.OperationalError("locked")))
    with pytest.raises(sqlite3.OperationalError):
        await house.ask("handle_credit_redeem", target="jordan", minutes=30)
    db = sqlite3.connect(str(st.DB_PATH))
    assert db.execute("SELECT minutes, redeemed FROM credits").fetchall() == [(30, 0)]
    db.close()


# ── homework time ───────────────────────────────────────────────────────────

@pytest.fixture
def two_children(house):
    family = house.engine._config["family"]
    family["riley"] = copy.deepcopy(family["jordan"])
    family["riley"].update(phone_mac=RILEYS_PHONE, personal_devices=[])
    return house


@pytest.mark.parametrize("ending", ["a parent ends it", "its own end"])
async def test_homework_time_of_1_child_ends_and_the_other_works_on(two_children, ending):
    house = two_children
    house.set(2026, 7, 13, 16, 0)
    await house.ask("handle_homework", target="jordan", action="start", minutes=30)
    await house.ask("handle_homework", target="riley", action="start", minutes=120)
    assert GAMES in house.box.closed(TV) and GAMES in house.box.closed(CONSOLE)
    if ending == "a parent ends it":
        status, _ = await house.ask("handle_homework", target="jordan", action="stop")
        assert status == 200
    else:
        await house.at(2026, 7, 13, 16, 31)
    assert set(house.engine._homework_mode) == {"riley"}
    assert GAMES in house.box.closed(TV) and GAMES in house.box.closed(CONSOLE)
    await house.at(2026, 7, 13, 18, 1)
    assert house.engine._homework_mode == {}
    assert house.box.closed(TV) == set() and house.box.closed(CONSOLE) == set()


@pytest.mark.parametrize("ending", ["resume", "its own end"])
async def test_homework_time_outlasts_a_pause(house, ending):
    house.set(2026, 7, 13, 16, 0)
    await house.ask("handle_homework", target="jordan", action="start", minutes=120)
    await house.ask("handle_screen_pause", who=["jordan"], duration_minutes=20)
    assert TV in house.box.paused
    if ending == "resume":
        house.set(2026, 7, 13, 16, 5)
        await house.ask("handle_screen_resume", who=["jordan"])
    else:
        await house.at(2026, 7, 13, 16, 21)
    assert TV not in house.box.paused and CONSOLE not in house.box.paused
    assert GAMES in house.box.closed(TV) and GAMES in house.box.closed(CONSOLE)
    await house.ask("handle_homework", target="jordan", action="stop")
    assert house.box.closed(TV) == set()


async def test_homework_time_goes_on_after_a_parent_opened_the_console(house):
    house.set(2026, 7, 13, 16, 0)
    await house.ask("handle_homework", target="jordan", action="start", minutes=120)
    await house.ask("handle_screen_block", target="shared", minutes=60)
    status, _ = await house.ask("handle_screen_unblock", target="shared")
    assert status == 200 and CONSOLE not in house.box.paused
    assert GAMES in house.box.closed(CONSOLE)


async def test_homework_time_before_the_wake_holds_until_its_own_end(house):
    """Its rules ended on the firewall at the wake, 90 minutes too early."""
    house.set(2026, 7, 14, 6, 30)   # the wake is at 7:00
    await house.ask("handle_homework", target="jordan", action="start", minutes=120)
    assert house.box.end_of(TV, GAMES) >= datetime(2026, 7, 14, 8, 30)


async def test_homework_time_says_which_device_did_not_obey_and_asks_it_again(house):
    house.set(2026, 7, 13, 16, 0)
    house.box.silent.add(CONSOLE)
    status, reply = await house.ask("handle_homework", target="jordan", action="start", minutes=120)
    assert (status, reply["status"]) == (200, "started")
    assert [(f["target"], f["mac"]) for f in reply["failures"]] == [("shared", CONSOLE)]
    assert "jordan" in house.engine._homework_mode and GAMES in house.box.closed(TV)
    assert spoken(house) == ["Mode devoirs activé pour Jordan."]   # not «bloqués»
    assert house.texts == ["Gaming/social blocked for 120 min. 1 device did not obey yet."]
    house.box.silent.clear()
    await house.at(2026, 7, 13, 16, 2)
    assert GAMES in house.box.closed(CONSOLE)
    await house.ask("handle_homework", target="jordan", action="start", minutes=60)
    assert spoken(house)[-1] == "Mode devoirs activé pour Jordan. Jeux et réseaux sociaux bloqués."


async def test_homework_time_that_the_firewall_did_not_end_is_ended_later(house):
    """The games stayed closed until the next morning."""
    await house.at(2026, 7, 13, 15, 59)   # the first round of a day opens every device once
    await house.ask("handle_homework", target="jordan", action="start", minutes=120)
    house.box.silent.add(TV)
    status, reply = await house.ask("handle_homework", target="jordan", action="stop")
    assert (status, reply["status"]) == (200, "stopped")
    assert [(f["target"], f["mac"]) for f in reply["failures"]] == [("test_tv", TV)]
    assert house.box.closed(TV) and house.box.closed(CONSOLE) == set()
    house.box.silent.clear()
    await house.at(2026, 7, 13, 16, 1)
    assert house.box.closed(TV) == set()


async def test_the_daily_sweep_leaves_homework_time_alone(house):
    """It runs at 13:00, and on a Saturday that can be in the middle of the homework."""
    st = house.engine
    house.set(2026, 7, 18, 12, 30)
    await house.ask("handle_homework", target="jordan", action="start", minutes=120)
    house.said.clear()
    house.set(2026, 7, 18, 13, 0)
    await st._reap_stale_rules(None)
    assert GAMES in house.box.closed(TV) and house.said == []
    # A rule that belongs to nobody still goes.
    st._homework_mode.clear()
    st._reaper_last_run = None
    await st._reap_stale_rules(None)
    assert house.box.closed(TV) == set()


async def test_homework_time_that_ends_on_its_way_leaves_nothing_behind(house):
    """A parent taps 2 times. The end overtakes the rules that are still on their way."""
    house.set(2026, 7, 13, 16, 0)
    straight, held = house.box.post, asyncio.Event()

    async def slow_tv(session, path, data=None, *a, **k):
        if path == f"/host/{TV}/rules":
            await held.wait()
        return await straight(session, path, data)

    house.engine._bridge_post = slow_tv
    start = asyncio.create_task(house.ask("handle_homework", target="jordan", action="start", minutes=120))
    await asyncio.sleep(0.01)
    stop = asyncio.create_task(house.ask("handle_homework", target="jordan", action="stop"))
    await asyncio.sleep(0.01)
    held.set()
    await asyncio.gather(start, stop)
    await house.at(2026, 7, 13, 16, 1)
    assert house.engine._homework_mode == {} and house.said == []   # nobody hears that it began
    assert house.box.closed(TV) == set() and house.box.closed(CONSOLE) == set()


async def test_a_release_that_ends_late_takes_nothing_away(house):
    """The new rules go in after it, not in the middle of it."""
    house.set(2026, 7, 13, 16, 0)
    straight, held = house.box.post, asyncio.Event()

    async def slow_release(session, path, data=None, *a, **k):
        if path == f"/host/{TV}/unpause":
            await held.wait()
        return await straight(session, path, data)

    house.engine._bridge_post = slow_release
    release = asyncio.create_task(house.engine._unblock_mac(None, TV, "a release"))
    await asyncio.sleep(0.01)
    start = asyncio.create_task(house.ask("handle_homework", target="jordan", action="start", minutes=120))
    await asyncio.sleep(0.01)
    held.set()
    await asyncio.gather(release, start)
    assert GAMES in house.box.closed(TV)


async def test_a_release_during_the_way_back_is_not_forgotten(house, monkeypatch):
    """Something else marks the device while its rules go in. The next round looks again."""
    st = house.engine
    house.set(2026, 7, 13, 16, 0)
    await house.ask("handle_homework", target="jordan", action="start", minutes=120)
    straight = house.box.post

    async def marked_on_the_way(session, path, data=None, *a, **k):
        if path == f"/host/{TV}/rules":
            st._ask_for_service_rules(TV, clear=True)
        return await straight(session, path, data)

    monkeypatch.setattr(st, "_bridge_post", marked_on_the_way)
    st._ask_for_service_rules(TV)
    assert await st._put_service_rules(None, TV, "a round")
    assert st._service_rules_due[TV]["clear"] is True


async def test_more_time_that_comes_while_a_round_clears_the_console(evening):
    """The round reads what still holds after the firewall took the rules away, not before."""
    house = evening
    st, straight, busy, held = house.engine, house.box.post, asyncio.Event(), asyncio.Event()
    await house.at(2026, 7, 13, 21, 1)
    st._ask_for_service_rules(CONSOLE, clear=True)

    async def slow(session, path, data=None, *_a, **_k):
        if path == f"/host/{CONSOLE}/unrules" and not busy.is_set():
            busy.set()
            await held.wait()
        return await straight(session, path, data)

    st._bridge_post = slow
    clearing = asyncio.create_task(st._give_back_service_rules(None))
    await busy.wait()
    tapped = asyncio.create_task(house.ask("handle_screen_override", target="shared", minutes=30))
    await asyncio.sleep(0.01)
    held.set()
    await asyncio.gather(clearing, tapped)
    assert house.box.closed(CONSOLE) == set()


async def test_the_rule_with_the_latest_end_goes_in_first(house, monkeypatch):
    """2 services can share an address, and the firewall keeps the first end of a rule."""
    st, order = house.engine, []

    async def note(_session, _mac, services, _reason, expire_at=None):
        order.append(services)
        return {"success": True}

    monkeypatch.setattr(st, "_block_services", note)
    house.set(2026, 7, 13, 18, 0)
    for group, service, until in (("social", "tiktok", datetime(2026, 7, 14)), ("gaming", GAMES, datetime(2026, 7, 14, 12))):
        st._service_closures["day", "jordan", group] = {
            "macs": {PHONE}, "services": [service], "until": until, "expire_at": until.timestamp()}
    assert await st._put_service_rules(None, PHONE, "a release")
    assert order == [[GAMES], ["tiktok"]]


# ── the wind-down ───────────────────────────────────────────────────────────

@pytest.fixture
def evening(house):
    """Social networks close at 21:00, games at 21:15, and the curfew is 21:30."""
    house.engine._config["family"]["jordan"]["winddown"] = {"phases": [
        {"offset_minutes": -30, "block_categories": ["social"]},
        {"offset_minutes": -15, "block_categories": ["gaming"]}]}
    return house


def wind_down_that_speaks(house):
    for phase in house.engine._config["family"]["jordan"]["winddown"]["phases"]:
        phase["sonos_message"] = phase["block_categories"][0]


def wind_down_said(house):
    return [said for said in spoken(house) if said in ("social", "gaming")]


async def wind_down_phase(house):
    """The part of it that the page with the flow of the evening shows."""
    reply = await house.engine.handle_screen_flow(Request())
    return next(row for row in json.loads(reply.text)["members"] if row["key"] == "jordan")["curfew"]["winddown_phase"]


async def test_the_wind_down_outlasts_a_pause(evening):
    house = evening
    await house.at(2026, 7, 13, 21, 1)
    await house.ask("handle_screen_pause", who=["jordan"], duration_minutes=10)
    await house.at(2026, 7, 13, 21, 12)
    assert CONSOLE not in house.box.paused and house.box.closed(CONSOLE) == {"tiktok"}
    await house.at(2026, 7, 13, 21, 16)
    assert house.box.closed(CONSOLE) == {"tiktok", GAMES}


async def test_the_wind_down_does_not_come_back_after_its_evening(evening):
    house = evening
    for moment in ((13, 21, 1), (13, 21, 16), (13, 21, 31)):
        await house.at(2026, 7, *moment)
    assert CONSOLE in house.box.paused
    status, _ = await house.ask("handle_screen_override", target="shared", minutes=30)
    assert status == 200 and house.box.closed(CONSOLE) == set()   # a parent opened it
    await house.at(2026, 7, 13, 21, 40)
    assert house.box.closed(CONSOLE) == set()
    for minute in (2, 3):
        await house.at(2026, 7, 13, 22, minute)
    assert CONSOLE in house.box.paused and house.box.closed(CONSOLE) == set()   # only the curfew
    await house.at(2026, 7, 14, 7, 1)
    assert CONSOLE not in house.box.paused and house.box.closed(CONSOLE) == set()


async def test_the_wind_down_is_over_in_the_morning(evening):
    house = evening
    for moment in ((13, 21, 1), (13, 21, 16), (13, 21, 31), (14, 7, 1)):
        await house.at(2026, 7, *moment)
    assert CONSOLE not in house.box.paused and house.box.closed(CONSOLE) == set()
    await house.ask("handle_screen_pause", who=["jordan"], duration_minutes=30)
    await house.ask("handle_screen_resume", who=["jordan"])
    assert house.box.closed(CONSOLE) == set()


@pytest.mark.parametrize("target, mac", [("test_tv", TV), ("shared", CONSOLE)])
async def test_the_wind_down_waits_for_more_time_and_then_holds_again(evening, target, mac):
    house = evening
    house.engine._config["screens"]["test_tv"].update(curfew="21:30", wake="07:00")
    await house.at(2026, 7, 13, 21, 1)
    assert house.box.closed(mac) == {"tiktok"}
    status, _ = await house.ask("handle_screen_override", target=target, minutes=20)
    assert status == 200 and house.box.closed(mac) == set()
    await house.at(2026, 7, 13, 21, 16)   # the games close now, but not here
    assert house.box.closed(mac) == set()
    await house.at(2026, 7, 13, 21, 22)
    assert house.box.closed(mac) == {"tiktok", GAMES}
    await house.at(2026, 7, 13, 21, 31)
    assert mac in house.box.paused
    await house.at(2026, 7, 14, 7, 1)
    assert mac not in house.box.paused and house.box.closed(mac) == set()


async def test_a_parent_who_unblocks_the_child_leaves_the_wind_down_on_the_tv(evening):
    """The TV stands on the child's list. The evening ends there for everybody."""
    house = evening
    house.engine._config["family"]["jordan"]["personal_devices"].append({"name": "TV", "mac": TV})
    house.engine._config["screens"]["test_tv"].update(curfew="21:30", wake="07:00")
    await house.at(2026, 7, 13, 21, 1)
    spend_a_budget(house)
    await house.at(2026, 7, 13, 21, 2)
    assert {"tiktok", GAMES} <= house.box.closed(TV)
    status, _ = await house.ask("handle_screen_unblock", target="jordan")
    await house.at(2026, 7, 13, 21, 3)
    assert status == 200 and house.box.closed(PHONE) == set()
    assert house.box.closed(TV) == house.box.closed(CONSOLE) == {"tiktok"}


@pytest.mark.parametrize("change, back", [
    ("22:00", (21, 31)), ("23:00", (22, 31)), (None, None), ("no wind-down", None)])
async def test_a_bedtime_that_a_parent_moves_opens_what_the_wind_down_closed(evening, change, back):
    """The curfew came later, and TikTok and the games stayed closed all evening."""
    house = evening
    child = house.engine._config["family"]["jordan"]
    wind_down_that_speaks(house)
    await house.at(2026, 7, 13, 21, 1)
    await house.at(2026, 7, 13, 21, 16)
    assert house.box.closed(CONSOLE) == {"tiktok", GAMES} and await wind_down_phase(house) == 1
    if change == "no wind-down":
        child["winddown"]["enabled"] = False
    else:
        child["schedule"]["weekday"]["curfew"] = change
    await house.at(2026, 7, 13, 21, 17)
    assert house.box.closed(CONSOLE) == set() and await wind_down_phase(house) is None
    if back:
        await house.at(2026, 7, 13, back[0], back[1] - 2)
        assert house.box.closed(CONSOLE) == set()
        await house.at(2026, 7, 13, *back)
        assert house.box.closed(CONSOLE) == {"tiktok"} and await wind_down_phase(house) == 0
        assert wind_down_said(house) == ["social", "gaming", "social"]
    if change == "no wind-down":
        child["winddown"]["enabled"] = True   # on again
        await house.at(2026, 7, 13, 21, 19)
        assert house.box.closed(CONSOLE) == {"tiktok", GAMES}
        assert wind_down_said(house) == ["social", "gaming"] * 2


async def test_what_a_parent_opened_in_the_wind_down_outlasts_the_old_bedtime(evening):
    """The bedtime moved by 10 minutes, and TikTok closed again at the old one."""
    house = evening
    await house.at(2026, 7, 13, 21, 16)
    await house.ask("handle_screen_unblock", target="shared")
    house.engine._config["family"]["jordan"]["schedule"]["weekday"]["curfew"] = "21:40"
    await house.at(2026, 7, 13, 21, 18)
    assert house.box.closed(CONSOLE) == set()
    await house.at(2026, 7, 13, 21, 26)   # the games close again, 15 minutes before the new one
    for minute in (31, 32):
        await house.at(2026, 7, 13, 21, minute)
        assert house.box.closed(CONSOLE) == {GAMES}


async def test_the_wind_down_lasts_until_the_new_bedtime(evening):
    """The social networks close 1 hour before it, so they stay closed when it moves by 20 minutes."""
    house = evening
    child = house.engine._config["family"]["jordan"]
    child["winddown"]["phases"][0]["offset_minutes"] = -60
    await house.at(2026, 7, 13, 20, 31)
    child["schedule"]["weekday"]["curfew"] = "21:50"
    await house.at(2026, 7, 13, 21, 0)
    assert house.box.closed(CONSOLE) == {"tiktok"} and len(spoken(house)) == 0
    await house.at(2026, 7, 13, 21, 34)
    await house.ask("handle_screen_pause", who=["jordan"], duration_minutes=30)
    await house.ask("handle_screen_resume", who=["jordan"])
    await house.at(2026, 7, 13, 21, 34, 30)
    assert "tiktok" in house.box.closed(CONSOLE)


async def test_the_wind_down_asks_the_firewall_only_when_something_changes(evening):
    house = evening
    for minute in (1, 2):
        await house.at(2026, 7, 13, 21, minute)
    house.box.asked.clear()
    for minute in range(3, 15):
        await house.at(2026, 7, 13, 21, minute)
    assert house.box.closed(CONSOLE) == {"tiktok"}
    assert not [what for what, mac in house.box.asked if mac == CONSOLE]


@pytest.mark.parametrize("bedtime, closed", [
    ("21:50", {36: {"tiktok", GAMES}, 49: {"tiktok", GAMES}}),
    ("22:05", {34: set(), 36: {"tiktok"}, 51: {"tiktok", GAMES}})])
async def test_the_wind_down_comes_again_when_the_bedtime_had_begun(evening, bedtime, closed):
    """Everything opened, and TikTok and the games stayed open until the new bedtime."""
    house = evening
    child = house.engine._config["family"]["jordan"]
    wind_down_that_speaks(house)
    for minute in (1, 16, 31):
        await house.at(2026, 7, 13, 21, minute)
    assert CONSOLE in house.box.paused and wind_down_said(house) == ["social", "gaming"]
    child["schedule"]["weekday"]["curfew"] = bedtime
    assert await wind_down_phase(house) is None   # until the next round
    for minute, services in closed.items():
        await house.at(2026, 7, 13, 21, minute)
        assert CONSOLE not in house.box.paused and house.box.closed(CONSOLE) == services, minute
    assert wind_down_said(house) == ["social", "gaming"] * 2


async def test_a_bedtime_that_moves_past_midnight_starts_no_second_wind_down(evening):
    """The speakers said it again, and the console that a parent had opened closed again."""
    house = evening
    child = house.engine._config["family"]["jordan"]
    child["schedule"]["weekday"]["curfew"] = "23:30"
    child["winddown"]["phases"][0].update(offset_minutes=-60, sonos_message="Bientôt le dodo.")
    await house.at(2026, 7, 13, 22, 31)
    assert house.box.closed(CONSOLE) == {"tiktok"}
    await house.ask("handle_screen_unblock", target="shared")
    child["schedule"]["weekday"]["curfew"] = "00:00"
    await house.at(2026, 7, 13, 23, 10)
    assert house.box.closed(CONSOLE) == set() and spoken(house) == ["Bientôt le dodo."]


SOCIAL, GAMING = ({"offset_minutes": -30, "block_categories": ["social"]},
                  {"offset_minutes": -15, "block_categories": ["gaming"]})


@pytest.mark.parametrize("phases, closed", [
    ([], set()), ([SOCIAL], {"tiktok"}), ([SOCIAL, {**GAMING, "block_categories": ["streaming"]}], {"tiktok", VIDEOS}),
    ([{**SOCIAL, "block_categories": []}, GAMING], {GAMES}),
    ([SOCIAL, {**GAMING, "block_categories": ["all", "gaming"]}], {"tiktok"})])   # "all" is the curfew itself
async def test_the_wind_down_follows_its_settings(evening, phases, closed):
    """A parent took the games out of it, and they stayed closed until the next morning."""
    house = evening
    for minute in (1, 16):
        await house.at(2026, 7, 13, 21, minute)
    assert house.box.closed(CONSOLE) == {"tiktok", GAMES}
    house.engine._config["family"]["jordan"]["winddown"]["phases"] = phases
    await house.at(2026, 7, 13, 21, 18)
    assert house.box.closed(CONSOLE) == closed


async def test_a_part_of_the_wind_down_that_waits_again_leaves_the_other_part(evening):
    """The bedtime moves by 20 minutes. TikTok closes 1 hour before it, so it stays closed."""
    house = evening
    child = house.engine._config["family"]["jordan"]
    child["winddown"]["phases"][0]["offset_minutes"] = -60
    await house.at(2026, 7, 13, 20, 31)
    await house.at(2026, 7, 13, 21, 16)
    assert house.box.closed(CONSOLE) == {"tiktok", GAMES}
    child["schedule"]["weekday"]["curfew"] = "21:50"
    await house.at(2026, 7, 13, 21, 17)
    assert house.box.closed(CONSOLE) == {"tiktok"}


@pytest.mark.parametrize("change", ["a later bedtime", "no wind-down"])
async def test_the_wind_down_of_the_other_child_stays(evening, change):
    house = evening
    family = house.engine._config["family"]
    family["riley"] = copy.deepcopy(family["jordan"])
    family["riley"].update(phone_mac=RILEYS_PHONE, personal_devices=[])
    await house.at(2026, 7, 13, 21, 1)
    if change == "a later bedtime":
        family["jordan"]["schedule"]["weekday"]["curfew"] = "23:00"
    else:
        family["jordan"]["winddown"]["enabled"] = False
    for minute in (3, 5):
        await house.at(2026, 7, 13, 21, minute)
        assert house.box.closed(CONSOLE) == {"tiktok"}, minute


async def test_the_wind_down_leaves_a_screen_that_got_its_own_bedtime(evening):
    """This TV followed the child's curfew. Now it closes at 23:00."""
    house = evening
    tv = house.engine._config["screens"]["test_tv"]
    tv.update(curfew="21:30", wake="07:00")
    await house.at(2026, 7, 13, 21, 1)
    assert house.box.closed(TV) == house.box.closed(CONSOLE) == {"tiktok"}
    tv["curfew"] = "23:00"
    await house.at(2026, 7, 13, 21, 5)
    assert house.box.closed(TV) == set() and house.box.closed(CONSOLE) == {"tiktok"}


async def test_a_credit_opens_the_console_in_the_wind_down(evening):
    """The minutes were spent, and TikTok stayed closed on it."""
    house = evening
    await house.at(2026, 7, 13, 21, 1)
    earn(house, 10)
    house.box.silent.add(CONSOLE)
    status, reply = await house.ask("handle_credit_redeem", target="jordan", minutes=5)
    assert status == 200 and [f["mac"] for f in reply["failures"]] == [CONSOLE]
    house.box.silent.clear()
    status, reply = await house.ask("handle_credit_redeem", target="jordan", minutes=5)
    assert status == 200 and "failures" not in reply and house.box.closed(CONSOLE) == set()
    await house.at(2026, 7, 13, 21, 10)
    assert house.box.closed(CONSOLE) == set()
    await house.at(2026, 7, 13, 21, 12)   # 2 credits of 5 minutes, from 21:01 on
    assert house.box.closed(CONSOLE) == {"tiktok"}


async def test_the_wind_down_on_a_screen_with_services_is_no_block_left_behind(evening, monkeypatch):
    """The check of the screens took its rules away 30 seconds later, and warned the parents."""
    house = evening
    st, apple = house.engine, APPLE_TV[0]
    st._config["screens"]["test_appletv"].update(
        schedule={"weekday": {"curfew": "21:30", "wake": "07:00"}}, blocked_services=["tiktok"])
    monkeypatch.setattr(st, "_firewalla_conf_present",
                        lambda mac, services: bool(house.box.closed(mac) & set(services)))
    for minute in (1, 2, 5, 12):
        await house.at(2026, 7, 13, 21, minute)
        await st._reconcile_screens(None)
        assert house.box.closed(apple) == {"tiktok"}, minute
    assert house.said == []


async def test_what_the_curfew_closes_on_a_screen_with_services_stays(evening):
    """A rule of the wind-down is over and still there. To take it away would open the TV."""
    house = evening
    st, apple = house.engine, APPLE_TV[0]
    st._config["screens"]["test_appletv"].update(
        schedule={"weekday": {"curfew": "21:30", "wake": "07:00"}}, blocked_services=["netflix"])
    await house.at(2026, 7, 13, 21, 1)
    await house.at(2026, 7, 13, 21, 31)
    assert "netflix" in house.box.closed(apple)
    st._ask_for_service_rules(apple, clear=True)
    await house.at(2026, 7, 13, 21, 32)
    assert "netflix" in house.box.closed(apple)


async def test_more_time_says_when_a_screen_with_services_stays_closed(house):
    """The release says yes, and its rules are still there."""
    st, apple = house.engine, APPLE_TV[0]
    st._config["screens"]["test_appletv"].update(
        schedule={"weekday": {"curfew": "21:30", "wake": "07:00"}}, blocked_services=["netflix"])
    await house.at(2026, 7, 13, 21, 31)
    assert "netflix" in house.box.closed(apple)
    house.box.stuck.add(apple)
    status, reply = await house.ask("handle_screen_override", target="test_appletv", minutes=60)
    assert status == 200 and apple in [f["mac"] for f in reply["failures"]]


async def test_a_parent_who_opens_the_console_ends_its_wind_down(evening):
    house = evening
    await house.at(2026, 7, 13, 21, 1)
    await house.ask("handle_screen_block", target="shared", minutes=60)
    status, _ = await house.ask("handle_screen_unblock", target="shared")
    assert status == 200
    await house.at(2026, 7, 13, 21, 5)
    assert house.box.closed(CONSOLE) == set()


# ── a firewall that refuses ─────────────────────────────────────────────────

async def test_a_block_of_services_that_failed_in_part_is_a_failure(house):
    """This Apple TV is closed by its services. The firewall says that a part of them failed."""
    house.set(2026, 7, 13, 16, 0)
    house.box.half.add(APPLE_TV[0])
    status, reply = await house.ask("handle_screen_block", target="test_appletv", minutes=30)
    assert (status, reply["status"]) == (502, "blocked_partial")
    assert [f["mac"] for f in reply["failures"]] == [APPLE_TV[0]]
    status, reply = await house.ask("handle_screen_pause", who=["jordan"], duration_minutes=30)
    assert (status, reply["status"]) == (207, "paused_partial")
    assert [(f["target"], f["mac"]) for f in reply["failures"]] == [("test_appletv", APPLE_TV[0])]
    assert "test_appletv" not in reply["paused"] and "test_tv" in reply["paused"]


async def test_the_status_says_what_a_spent_limit_closes(house):
    """The app offers «Unblock» only while a limit closes something."""
    async def closed():
        _, reply = await house.ask("handle_screen_status")
        return next(c for c in reply["children"] if c["name"] == "jordan")["limits_closed"]

    house.set(2026, 7, 13, 21, 0)
    assert await closed() == []
    spend_a_budget(house)
    await house.at(2026, 7, 13, 21, 1)
    assert await closed() == ["gaming", "social", "video_streaming"]
    await house.at(2026, 7, 14, 8, 0)
    assert await closed() == ["gaming", "social", "video_streaming"]
    status, _ = await house.ask("handle_screen_unblock", target="jordan")
    assert (status, await closed()) == (200, [])


async def test_the_wind_down_is_no_limit(evening):
    await evening.at(2026, 7, 13, 21, 16)
    assert evening.box.closed(CONSOLE) == {"tiktok", GAMES}
    assert evening.engine._limits_that_close("jordan") == []


async def test_a_failure_names_the_device(house):
    """A parent knows «Jordan's iPad», and not its address."""
    house.engine._config["family"]["jordan"]["personal_devices"][0]["name"] = "Jordan's iPad"
    house.box.silent.update({PHONE, TABLET, CONSOLE})
    status, reply = await house.ask("handle_screen_block", target="jordan", minutes=30)
    assert status == 502
    named = {f["mac"]: f.get("name") for f in reply["failures"]}
    assert "Jordan's iPad" in named.values() and set(named) == {PHONE, TABLET}
    status, reply = await house.ask("handle_screen_pause", who=["jordan"], duration_minutes=30)
    console = next(f for f in reply["failures"] if f["mac"] == CONSOLE)
    assert (console["target"], console["name"]) == ("shared", house.engine._config["shared_devices"]["test_console"]["name"])


async def test_what_does_not_come_back_is_asked_for_with_longer_pauses(house):
    """Each try is a rule for every service, so a weak firewall is not asked every round."""
    house.set(2026, 7, 13, 16, 0)
    await house.ask("handle_homework", target="jordan", action="start", minutes=240)
    await house.ask("handle_screen_pause", who=["jordan"], duration_minutes=5)
    house.box.half.add(TV)
    start = datetime(2026, 7, 13, 16, 6)
    house.box.asked.clear()
    for i in range(120):
        await house.at(*(start + i * timedelta(seconds=30)).timetuple()[:6])
    tries = house.box.asked.count(("rules", TV))
    assert 4 <= tries <= 8
    house.box.half.clear()
    await house.at(2026, 7, 13, 17, 30)
    assert GAMES in house.box.closed(TV)


async def test_the_check_of_the_devices_keeps_a_pause_during_more_time(house):
    """More time for a child does not end a pause. A phone that slipped out goes back in."""
    house.set(2026, 7, 13, 16, 0)
    await house.ask("handle_screen_pause", who=["jordan"], duration_minutes=60)
    await house.ask("handle_screen_override", target="jordan", minutes=30)
    house.box.paused.discard(PHONE)
    house.set(2026, 7, 13, 16, 2)
    await house.engine._reconcile_non_screens(None)
    assert PHONE in house.box.paused


@pytest.mark.parametrize("target, mac", [("test_tv", TV), ("shared", CONSOLE)])
async def test_more_time_that_the_firewall_refused_is_asked_for_again(house, target, mac):
    """The reply named no device, and the TV stayed closed until the more time was over."""
    await house.at(2026, 7, 13, 22, 1)
    assert mac in house.box.paused
    house.box.silent.add(mac)
    status, reply = await house.ask("handle_screen_override", target=target, minutes=60)
    assert (status, reply["status"]) == (200, "ok")
    assert [(f["target"], f["mac"]) for f in reply["failures"]] == [(target, mac)]
    assert house.texts[-1].endswith(" 1 device did not obey yet.")
    await house.at(2026, 7, 13, 22, 2)
    assert mac in house.box.paused   # refused again
    house.box.silent.clear()
    await house.at(2026, 7, 13, 22, 3)
    assert mac not in house.box.paused
    await house.at(2026, 7, 13, 23, 2)
    assert mac in house.box.paused


@pytest.mark.parametrize("target, mac, check", [
    ("test_tv", TV, "_reconcile_screens"), ("shared", CONSOLE, "_reconcile_non_screens")])
async def test_the_checks_do_not_close_a_device_during_more_time(house, target, mac, check):
    """The firewall opened it and could not say so. The engine still shows it as blocked."""
    await house.at(2026, 7, 13, 22, 1)
    house.box.silent.add(mac)
    await house.ask("handle_screen_override", target=target, minutes=60)
    house.box.silent.clear()
    house.box.paused.discard(mac)
    for minute in (2, 3, 6, 12):
        house.set(2026, 7, 13, 22, minute)
        await getattr(house.engine, check)(None)
        assert mac not in house.box.paused


# ── the makers' locks ───────────────────────────────────────────────────────

@pytest.mark.parametrize("ending", ["unblock", "resume", "its own end"])
async def test_a_childs_release_leaves_the_lock_of_a_console_that_is_closed_itself(house, monkeypatch, ending):
    """The maker opened this Xbox in the middle of its own curfew."""
    grants, released = house.engine.console_grant, []

    async def release(*what):
        released.extend(grants._all_console_keys(*what))
        return []

    monkeypatch.setattr(grants, "apply_stop", AsyncMock(return_value=[]))
    monkeypatch.setattr(grants, "apply_release", release)
    house.engine._config["screens"].update(
        xbox={"name": "Xbox", "macs": ["DD:EE:FF:00:0A:77"], "curfew": "15:00", "wake": "07:00"},
        nintendo_switch_1={"name": "Nintendo Switch 1", "macs": [], "curfew": "23:00", "wake": "07:00"})
    await house.at(2026, 7, 13, 16, 0)
    assert "xbox" in house.engine._blocked_screens
    released.clear()
    if ending == "unblock":
        await house.ask("handle_screen_block", target="jordan", minutes=30)
        await house.ask("handle_screen_unblock", target="jordan")
    else:
        await house.ask("handle_screen_pause", who=["jordan"], duration_minutes=30)
        if ending == "resume":
            await house.ask("handle_screen_resume", who=["jordan"])
        else:
            await house.at(2026, 7, 13, 16, 31)
    assert set(released) == {"nintendo_switch_1"}
    await house.ask("handle_screen_unblock", target="xbox")
    assert "xbox" in released


# ── 1 broken row in the settings ────────────────────────────────────────────

@pytest.mark.parametrize("row", [None, "nonsense", {"role": "child", "schedule": "late"},
                                 {"role": "child", "schedule": {"weekday": {"curfew": [], "wake": 7}}}])
async def test_1_broken_row_leaves_the_other_children_their_hours(house, row):
    house.engine._config["family"] = {"broken": row, **house.engine._config["family"]}
    house.set(2026, 7, 13, 22, 0)
    assert house.engine._is_any_child_curfew_active() is True
    resp = await house.engine.handle_screen_schedule(Request())
    assert resp.status == 200 and json.loads(resp.text)["schedules"]["jordan"]["effective_curfew"] == "21:30"
