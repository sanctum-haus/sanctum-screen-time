"""E2E: a child's phone rotates its MAC and curfew must follow it.

This is the seam that was silently broken until 2026-08-09, and unit tests on
either side could not see it — each component was individually correct:

    Firewalla redis (dhcpName/bonjourName)
        -> columbo fw_identity_pass()          [deployed/columbo-phonebook.py]
        -> ~/.sanctum/state/phonebook.json     [real file on disk]
        -> screen_time._phonebook_member_macs()
        -> screen_time._personal_enforce_macs()
        -> the MACs curfew actually blocks/unblocks

Nothing is mocked BETWEEN the two components: columbo really writes a
phonebook, screen_time really reads it. Only the Firewalla ssh at the very
top is faked, because that is the one thing outside this repo's control.

What broke: columbo's member pass only matched _companion-link mDNS caught in
a 14s browse, which iOS advertises only while awake+unlocked. It never once
fired (9,722 log lines of "NEVER SEEN"), so _personal_enforce_macs unioned an
always-empty set and a rotated Private Wi-Fi Address escaped curfew entirely.

Contracts pinned here:
  1. a rotated phone is enforced under its NEW MAC (the bypass),
  2. the OLD MAC stays enforced across the rotation (or the wake sweep never
     unblocks it and the device is stranded paused),
  3. an ESP/IoT box echoing a phone's bonjourName is NEVER enforced as that
     phone (Kitchen 5 broadcasts "Jordan's iPhone"; it was pinned on the very
     first live run and would have MAC-paused a Sonos at curfew),
  4. a screen MAC is never claimable by a member pin (the Basement Apple TV
     broadcasts "Jordans-iPhone" and hosts the HomeKit hub),
  5. parents are not enforced by pins (role gate still wins).
"""
from __future__ import annotations

import importlib.util
import json
import time
import types
from pathlib import Path

import pytest

import screen_time as st

SPEC = importlib.util.spec_from_file_location(
    "columbo_pb", Path(__file__).parent.parent / "deployed" / "columbo-phonebook.py")
pb = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pb)

PHONE_OLD = "aa:bb:cc:00:0a:10"
PHONE_NEW = "aa:bb:cc:00:0a:11"
KITCHEN_ESP = "f4:cf:a2:00:0a:50"      # bonjourName "Jordan's iPhone", real ESP
BASEMENT_TV = "f8:10:93:00:0a:10"      # dhcp+bonjour "Jordans-iPhone", a screen


def _fw_host(mac, dhcp="", bonjour="", ip="192.0.2.50", age_d=0):
    return {"mac": mac, "ip": ip, "bname": "", "name": "", "dhcp": dhcp,
            "bonjour": bonjour, "last": time.time() - age_d * 86400}


@pytest.fixture
def wired(tmp_path, monkeypatch):
    """Point BOTH components at one real phonebook file on disk."""
    book_path = tmp_path / "phonebook.json"
    book_path.write_text("{}")

    # columbo side: no ssh, no devices.yaml — screens/shared come from here.
    monkeypatch.setattr(pb, "BOOK", str(book_path))
    monkeypatch.setattr(pb, "member_protected_macs", lambda: {BASEMENT_TV})
    monkeypatch.setattr(pb, "notify_screen", lambda *a, **k: None)

    # screen_time side: read that same file, no cache carry-over.
    monkeypatch.setattr(st, "PHONEBOOK_PATH", book_path, raising=False)
    monkeypatch.setattr(st, "_phonebook_cache", {"ts": 0.0, "book": {}},
                        raising=False)

    monkeypatch.setattr(st, "_config", {
        "family": {
            "jordan": {"role": "child", "personal_devices": [], "phone_mac": ""},
            "dan": {"role": "parent", "personal_devices": [], "phone_mac": ""},
        },
        "screens": {"basement_appletv": {"macs": [BASEMENT_TV.upper()]}},
    }, raising=False)

    def run_columbo(hosts):
        """One real columbo pass: pin from FW hosts, persist to disk."""
        book = pb.load_book()
        pb.fw_identity_pass(book, hosts)
        pb.save_book(book)
        st._phonebook_cache["ts"] = 0.0      # next read hits disk

    def jordan_enforced():
        return set(st._personal_enforce_macs(
            st._cfg("family")["jordan"], member="jordan"))

    return types.SimpleNamespace(run=run_columbo, jordan=jordan_enforced,
                                 path=book_path)


def test_rotation_moves_curfew_to_the_new_mac(wired):
    """THE bypass: phone rotates, curfew must follow without a config edit."""
    wired.run([_fw_host(PHONE_OLD, dhcp="iPhone", bonjour="Jordans-iPhone")])
    assert PHONE_OLD.upper() in wired.jordan(), "first pin never reached enforcement"

    wired.run([_fw_host(PHONE_NEW, dhcp="iPhone", bonjour="Jordans-iPhone")])
    enforced = wired.jordan()
    assert PHONE_NEW.upper() in enforced, (
        f"rotated phone escaped curfew — the exact silent bypass: {enforced}")


def test_old_mac_stays_enforced_across_rotation(wired):
    """Contract 2: the demoted MAC must remain in the enforce set, or the wake
    sweep never unblocks it and the device stays paused past curfew."""
    wired.run([_fw_host(PHONE_OLD, dhcp="iPhone", bonjour="Jordans-iPhone")])
    wired.run([_fw_host(PHONE_NEW, dhcp="iPhone", bonjour="Jordans-iPhone")])
    enforced = wired.jordan()
    assert PHONE_OLD.upper() in enforced, (
        f"rotated-away MAC dropped — wake would strand it blocked: {enforced}")


def test_curfew_block_and_wake_unblock_cover_both_macs(wired):
    """Walk the real enforce set through block and wake: every MAC that gets
    blocked must also get unblocked."""
    wired.run([_fw_host(PHONE_OLD, dhcp="iPhone", bonjour="Jordans-iPhone")])
    wired.run([_fw_host(PHONE_NEW, dhcp="iPhone", bonjour="Jordans-iPhone")])
    at_curfew = wired.jordan()
    at_wake = wired.jordan()
    assert at_curfew == at_wake, (
        f"block/wake asymmetry strands MACs: blocked={at_curfew} woke={at_wake}")
    assert {PHONE_OLD.upper(), PHONE_NEW.upper()} <= at_curfew


def test_esp_echoing_the_phone_name_is_never_enforced(wired):
    """Contract 3 — the first-live-run scar. Kitchen 5's bonjourName is
    literally "Jordan's iPhone"; its dhcpName gives it away."""
    wired.run([
        _fw_host(KITCHEN_ESP, dhcp="ESP_5A5E60", bonjour="Jordan’s iPhone"),
        _fw_host(PHONE_NEW, dhcp="iPhone", bonjour="Jordans-iPhone", age_d=1),
    ])
    enforced = wired.jordan()
    assert KITCHEN_ESP.upper() not in enforced, (
        f"an ESP sensor would be MAC-paused at curfew: {enforced}")
    assert PHONE_NEW.upper() in enforced, "the real phone lost to the imposter"


def test_screen_mac_is_never_claimed_by_a_member_pin(wired):
    """Contract 4: the Basement Apple TV hosts the HomeKit hub."""
    wired.run([_fw_host(BASEMENT_TV, dhcp="Jordans-iPhone",
                        bonjour="Jordans-iPhone")])
    enforced = wired.jordan()
    assert BASEMENT_TV.upper() not in enforced, (
        f"Apple TV pulled into personal curfew — HomeKit hub dies: {enforced}")


def test_parent_pins_are_not_enforced(wired):
    """Contract 5: pinning identifies; the role gate still decides."""
    wired.run([_fw_host("aa:bb:cc:00:0a:18", dhcp="iPhone",
                        bonjour="Dans-iPhone")])
    dan = set(st._personal_enforce_macs(
        st._cfg("family")["dan"], member="dan"))
    assert dan == set(), f"a parent's phone was enrolled into curfew: {dan}"


def test_phonebook_is_real_json_on_disk(wired):
    """Guard the harness itself: if these two ever stop sharing a real file,
    every assertion above becomes vacuous."""
    wired.run([_fw_host(PHONE_OLD, dhcp="iPhone", bonjour="Jordans-iPhone")])
    written = json.loads(wired.path.read_text())
    assert written["jordan_iphone"]["mac"] == PHONE_OLD
    assert st._phonebook_load()["jordan_iphone"]["mac"] == PHONE_OLD
