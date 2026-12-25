"""Phones, tablets and computers that are on nobody's list.

Their name alone takes them out of the stranger rule, so a parent gets one silent
message when such a device is on the Wi-Fi during the curfew. The pause is a
setting, because a parent's own new phone also says only "iPhone".

Every test goes through _check_new_devices, the call that the engine makes on
each tick. All device addresses below are invented.
"""
from __future__ import annotations

import pytest

PHONE = "02:AA:00:00:00:11"
TABLET = "02:AA:00:00:00:22"
WAIT = 900  # seconds a device has before a parent is told


class House:
    """The engine with a fake clock, a fake Firewalla and a fake phone."""

    def __init__(self, st, monkeypatch):
        self.st = st
        self.now = 1_800_000_000.0
        self.curfew = True
        self.blocked, self.unblocked, self.messages = [], [], []
        self.phone_works = True  # False: it did not leave. None: it left, and no phone got it.
        self.tries = 0
        self.box_works = True
        st._config = {
            "family": {
                "jordan": {"role": "child", "personal_devices": []},
                "morgan": {"role": "parent", "personal_devices": [
                    {"name": "Morgan's MacBook", "also_known_as": ["Studio laptop"],
                     "mac": "02:BB:00:00:00:01"}]},
            },
            "screens": {},
            "shared_devices": {},
            "infrastructure_prefixes": ["02:CC:00"],
            "guest_rules": {"enabled": True, "auto_apply_curfew": True},
        }
        st._known_macs = {"02:BB:00:00:00:01"}
        st._guest_devices = {}
        st._discovered_devices = {}
        st._stranger_alert_cache = {}
        st._fw_tags_cache = {"ts": self.now, "last_attempt": self.now, "id_to_name": {
            "18": "Quarantine", "28": "Kids", "29": "Parents", "30": "Guests"}}
        monkeypatch.setattr(st, "_unowned_seen", {}, raising=False)
        monkeypatch.setattr(st.time, "time", lambda: self.now)
        monkeypatch.setattr(st, "_is_any_child_curfew_active", lambda: self.curfew)
        monkeypatch.setattr(st, "_phonebook_load", lambda: {"_screens": {}})
        monkeypatch.setattr(st, "_save_config", lambda: None)
        monkeypatch.setattr(st, "_nudge_columbo", lambda reason: True)
        monkeypatch.setattr(st, "_block_mac", self._block)
        monkeypatch.setattr(st, "_unblock_mac", self._unblock)
        monkeypatch.setattr(st, "_notify_parents", self._notify)

    async def _block(self, session, mac, reason="curfew", target=None):
        self.blocked.append(mac)
        return {"ok": True} if self.box_works else None

    async def _unblock(self, session, mac, reason="wake"):
        self.unblocked.append(mac)
        return {"ok": True}

    async def _notify(self, session, title, message, severity="warn", force_channels=None, need_phone=False):
        # Only this rule waits 7 days after its message, so only it must know that a phone got it.
        assert need_phone == ("nobody's list" in title), title
        self.tries += 1
        if self.phone_works:
            self.messages.append({"title": title, "message": message,
                                  "severity": severity, "channels": force_channels})
        return self.phone_works

    async def tick(self, *hosts, after=30):
        """One engine tick `after` seconds later, with these hosts on the box."""
        self.now += after
        await self.st._check_new_devices(None, list(hosts))


def host(mac=PHONE, name="iPhone", online=True, group=None):
    h = {"mac": mac, "name": name, "ip": "192.0.2.50", "online": online, "macVendor": "Unknown"}
    if group:
        h["policy"] = {"tags": [group]}
    return h


@pytest.fixture
def house(patched_module, monkeypatch):
    return House(patched_module, monkeypatch)


# ── one message ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["iPhone", "iPad", "MacBook Pro", "Galaxy-S10", "Pixel-8",
                                  "DESKTOP-1A2B3C", "school-laptop"])
async def test_a_device_on_nobodys_list_gives_one_message_and_no_pause(house, name):
    await house.tick(host(name=name))
    assert house.messages == [], "it first gets the time to be recognised"
    await house.tick(host(name=name), after=WAIT)
    assert len(house.messages) == 1
    for _ in range(5):
        await house.tick(host(name=name), after=WAIT)
    assert len(house.messages) == 1, "one message, not one per tick"
    sent = house.messages[0]
    assert name in sent["message"] and "not paused by Sanctum" in sent["message"]
    assert "00:11" in sent["message"], "the end of the address tells two iPhones apart"
    assert PHONE not in sent["message"]
    assert house.blocked == [], "a pause is a setting, never the default"


@pytest.mark.asyncio
async def test_the_message_is_silent_and_leaves_during_quiet_hours(house):
    await house.tick(host())
    await house.tick(host(), after=WAIT)
    assert house.messages[0]["severity"] == "warn"
    assert house.messages[0]["channels"] == ["iphone_silent", "dashboard"]


@pytest.mark.asyncio
async def test_a_known_device_that_comes_back_during_curfew_is_told(house):
    house.curfew = False
    await house.tick(host())
    await house.tick(host(online=False))
    house.curfew = True
    await house.tick(host(online=False))
    await house.tick(host(online=True))
    await house.tick(host(online=True), after=WAIT)
    assert len(house.messages) == 1


@pytest.mark.asyncio
async def test_a_device_that_was_there_before_the_curfew_is_told(house):
    house.curfew = False
    await house.tick(host())
    await house.tick(host(), after=2 * WAIT)
    assert house.messages == [], "nothing by day"
    house.curfew = True
    await house.tick(host())
    await house.tick(host(), after=WAIT)
    assert len(house.messages) == 1


@pytest.mark.asyncio
async def test_switching_the_wifi_off_and_on_does_not_restart_the_wait(house):
    await house.tick(host())
    await house.tick(host(online=False), after=WAIT / 2)
    await house.tick(after=WAIT / 2)  # gone from the list altogether
    assert house.messages == []
    await house.tick(host())
    assert len(house.messages) == 1


@pytest.mark.asyncio
async def test_two_devices_that_arrive_together_share_one_message(house):
    await house.tick(host())
    await house.tick(host(), host(TABLET, "iPad"), after=35)
    await house.tick(host(), host(TABLET, "iPad"), after=WAIT - 35)
    await house.tick(host(), host(TABLET, "iPad"), after=WAIT)
    assert len(house.messages) == 1
    assert house.messages[0]["title"].startswith("2 devices")
    assert "iPhone" in house.messages[0]["message"] and "iPad" in house.messages[0]["message"]


@pytest.mark.asyncio
async def test_a_message_that_did_not_leave_is_tried_again(house):
    house.phone_works = False
    await house.tick(host())
    await house.tick(host(), after=WAIT)
    assert house.messages == []
    house.phone_works = True
    await house.tick(host())
    await house.tick(host())
    assert len(house.messages) == 1


@pytest.mark.asyncio
async def test_a_message_that_no_phone_got_is_sent_again_after_an_hour(house):
    """Force Flow answers 200 also when the push failed or its hourly limit stopped it."""
    house.phone_works = None
    await house.tick(host())
    await house.tick(host(), after=WAIT)
    assert (house.tries, house.messages) == (1, [])
    for _ in range(10):
        await house.tick(host())
    assert house.tries == 1, "each try can add a card, so not on every tick"
    house.phone_works = True
    await house.tick(host(), after=3600)
    assert (house.tries, len(house.messages)) == (2, 1)
    await house.tick(host(), after=2 * 3600)
    assert house.tries == 2, "now it is told"


@pytest.mark.asyncio
async def test_the_wait_starts_again_with_the_next_curfew(house):
    await house.tick(host())
    house.curfew = False
    await house.tick(host(), after=WAIT)
    house.curfew = True
    await house.tick(host(), after=WAIT)
    assert house.messages == [], "seen for the first time in this curfew"
    await house.tick(host(), after=WAIT)
    assert len(house.messages) == 1


@pytest.mark.asyncio
async def test_a_device_that_just_arrived_is_not_named_yet(house):
    await house.tick(host())
    await house.tick(host(), host(TABLET, "iPad"), after=WAIT)
    assert len(house.messages) == 1
    assert "iPad" not in house.messages[0]["message"], "it still has its time to be recognised"
    await house.tick(host(), host(TABLET, "iPad"), after=WAIT)
    assert len(house.messages) == 2 and "iPad" in house.messages[1]["message"]


@pytest.mark.asyncio
async def test_a_device_that_is_offline_is_not_reported(house):
    await house.tick(host(online=False))
    await house.tick(host(online=False), after=2 * WAIT)
    assert house.tries == 0


class Reply:
    """The answer of a pretend Force Flow, as `session.post` gives it."""

    def __init__(self, status, body):
        self.status, self.body = status, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, content_type=None):
        if self.body is None:
            raise ValueError("not JSON")
        return self.body


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "body", "plain", "phone"), [
    (200, {"status": "sent", "phone_reached": True}, True, True),
    (200, {"status": "sent", "phone_reached": False}, True, None),
    (200, {"status": "rate_limited"}, True, None),
    (200, None, True, None),
    (200, ["sent"], True, None),
    (502, {"phone_reached": True}, False, False),
])
async def test_told_means_that_a_phone_got_it(patched_module, status, body, plain, phone):
    class Session:
        def post(self, *a, **k):
            return Reply(status, body)

    assert await patched_module._notify_parents(Session(), "t", "m") is plain, "the other callers see no change"
    assert await patched_module._notify_parents(Session(), "t", "m", need_phone=True) is phone


@pytest.mark.asyncio
async def test_a_restart_does_not_repeat_the_message_within_a_week(house):
    await house.tick(host())
    await house.tick(host(), after=WAIT)
    house.st._stranger_alert_cache = {}
    house.st._unowned_seen.clear()
    await house.tick(host(), after=86400)
    await house.tick(host(), after=WAIT)
    assert len(house.messages) == 1, "usage.db remembers it"
    await house.tick(host(), after=7 * 86400)
    assert len(house.messages) == 2, "a device that stays unlisted is told again after 7 days"


# ── never a message, never a pause ───────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("pausing", [False, True])
@pytest.mark.parametrize("which", ["watch", "infrastructure", "enrolled", "trusted group",
                                   "approved", "no curfew", "guest rules off"])
async def test_these_are_left_alone(house, which, pausing):
    rules = house.st._config["guest_rules"]
    rules["pause_phones_and_computers"] = pausing
    h = host()
    if which == "watch":
        h = host(name="Watch")
    elif which in ("infrastructure", "enrolled"):
        # Seen first, put on the list later: the registry still says "apple_device".
        h = host(mac="02:CC:00:00:00:01" if which == "infrastructure" else "02:BB:00:00:00:01")
        house.st._discovered_devices[h["mac"]] = {"mac": h["mac"], "name": "iPhone",
                                                  "category": "apple_device", "online": False}
        house.st._known_macs.add(h["mac"])
    elif which == "trusted group":
        h = host(group="29")
    elif which == "approved":
        house.st._guest_devices[PHONE] = {"name": "iPhone", "parent_approved": True}
    elif which == "no curfew":
        house.curfew = False
    else:
        rules["enabled"] = False
    for _ in range(4):
        await house.tick(h, after=WAIT)
    assert (house.messages, house.blocked) == ([], [])


@pytest.mark.asyncio
async def test_a_family_phone_recognised_in_time_gives_no_message(house):
    """A new phone of a parent can say only "iPhone" for its first minutes."""
    await house.tick(host())
    house.st._config["family"]["morgan"]["personal_devices"].append({"name": "Morgan's iPhone", "mac": PHONE})
    for _ in range(4):
        await house.tick(host(), after=WAIT)
    assert (house.messages, house.blocked) == ([], [])


# ── the pause, when devices.yaml asks for it ─────────────────────────────────

@pytest.fixture
def pausing(house):
    house.st._config["guest_rules"]["pause_phones_and_computers"] = True
    return house


@pytest.mark.asyncio
async def test_with_the_setting_the_device_is_paused_and_the_message_says_how_to_let_it_in(pausing):
    await pausing.tick(host())
    await pausing.tick(host(), after=WAIT)
    assert pausing.blocked == [PHONE]
    assert len(pausing.messages) == 1
    text = pausing.messages[0]["message"]
    assert ": paused." in text and "To let it in now" in text and "Firewalla app" in text
    assert pausing.st._guest_devices[PHONE]["auto_paused_curfew"] is True, "so it is released at wake"
    assert PHONE in pausing.st._intended_blocked_macs()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [False, None, "true", "no", 1, 0])
async def test_only_a_plain_true_turns_the_pause_on(house, value):
    house.st._config["guest_rules"]["pause_phones_and_computers"] = value
    await house.tick(host())
    await house.tick(host(), after=WAIT)
    assert house.blocked == [] and len(house.messages) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Morgan's MacBook", "Studio laptop"])
async def test_a_family_name_or_a_known_alias_is_reported_and_not_paused(pausing, name):
    wired = "00:AA:00:00:00:33"  # a hardware address, so it is not enrolled by name alone
    await pausing.tick(host(mac=wired, name=name))
    assert pausing.blocked == []
    assert len(pausing.messages) == 1 and "not paused by Sanctum" in pausing.messages[0]["message"]


@pytest.mark.asyncio
async def test_a_trusted_firewalla_group_lets_it_in_and_it_stays_in(pausing):
    await pausing.tick(host())
    assert pausing.blocked == [PHONE]
    for _ in range(3):
        await pausing.tick(host(group="29"))
    assert pausing.unblocked == [PHONE] and pausing.blocked == [PHONE]
    assert PHONE not in pausing.st._intended_blocked_macs()


@pytest.mark.asyncio
async def test_a_parent_who_lifts_the_pause_is_not_overruled_that_night(pausing):
    await pausing.tick(host())
    pausing.st._guest_devices.pop(PHONE)  # what /screen/guest/remove does after it unblocks
    await pausing.tick(host(online=False))
    await pausing.tick(host(online=True))
    assert pausing.blocked == [PHONE]


@pytest.mark.asyncio
async def test_a_pause_that_failed_is_said_and_tried_again(pausing):
    pausing.box_works = False
    await pausing.tick(host())
    assert "the pause failed" in pausing.messages[0]["message"]
    pausing.box_works = True
    await pausing.tick(host())
    await pausing.tick(host())
    assert pausing.blocked == [PHONE, PHONE], "tried again once, then it held"
    assert len(pausing.messages) == 1


# ── the rule cannot weaken what was there ────────────────────────────────────

@pytest.mark.asyncio
async def test_an_error_in_the_rule_leaves_the_stranger_pause_alone(house, monkeypatch):
    def broken(*a):
        raise RuntimeError("broken")
    monkeypatch.setattr(house.st, "_is_unowned_personal_device", broken, raising=False)
    await house.tick(host(), host(mac=TABLET, name=""))
    assert house.blocked == [TABLET], "a device without a name is still paused at once"


@pytest.mark.asyncio
async def test_a_device_without_a_name_is_still_paused_and_not_told_twice(house):
    await house.tick(host(name="gadget"))
    assert house.blocked == [PHONE] and len(house.messages) == 1
    for _ in range(3):
        await house.tick(host(name="gadget"), after=WAIT)
    assert house.blocked == [PHONE] and len(house.messages) == 1


@pytest.mark.asyncio
async def test_a_phone_that_another_rule_paused_is_not_told_twice(house):
    """A phone that talks to a console's servers is paused, and told, by that rule."""
    house.st._guest_devices[PHONE] = {"name": "iPhone", "auto_paused_curfew": True}
    for _ in range(3):
        await house.tick(host(), after=WAIT)
    assert (house.messages, house.blocked) == ([], [])
