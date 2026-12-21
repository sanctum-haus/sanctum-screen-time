"""Screen auto-adopt never swallows a phone, Mac, watch or speaker (2026-09-27).

Every scenario is a real adoption from the 2026-09-27 audit:
  * F2:98:75:00:0A:10 — Dan's MBP USB-Ethernet (dhcpName "Mac") → steam_deck,
    via ONE flow to store.fastly.steamstatic.com. Curfewed 22:30->10:00; the
    04:31 backup heartbeat got "connection refused".
  * 06:BA:5C:00:0A:10 — an iPhone (dhcpName "iPhone") → basement_appletv, via
    the label substring "iphone" ⊂ the Apple TV's "Jordans-iPhone" alias.
  * 48:A6:B8:00:0A:30 — a Sonos (dhcpName "SonosZP") → first_floor_appletv,
    via its Firewalla name "Living Room" = the screen's also_known_as.
The guard reads Columbo's fw-identity.json (what each device says about itself).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import pytest

MBP = "F2:98:75:00:0A:10"
IPHONE = "06:BA:5C:00:0A:10"
SONOS = "48:A6:B8:00:0A:30"
DECK = "AA:BB:CC:DD:EE:0D"


def _identity(st, hosts, age_s=0):
    doc = {"_generated": time.time() - age_s, "_source": "test",
           "hosts": {m.lower(): {"cls": c, "evidence": f"dhcpName {c!r}"} for m, c in hosts.items()}}
    st.FW_IDENTITY_PATH.write_text(json.dumps(doc))
    st._fw_identity_cache = {"mtime": None, "doc": None}


@pytest.fixture
def adopt_env(patched_module, monkeypatch):
    st = patched_module
    st._config = {
        "family": {"jordan": {"role": "child"}, "dan": {"role": "parent"}},
        "screens": {
            "steam_deck": {
                "name": "Steam Deck (Jordan)", "macs": [],
                "flow_host_patterns": ["steampowered.com", "steamstatic.com"],
                "hostname_patterns": ["*steamdeck*"],
            },
            "basement_appletv": {"name": "Basement Apple TV", "macs": ["F8:10:93:00:0A:10"]},
            "first_floor_appletv": {
                "name": "Den Room Apple TV", "macs": ["A8:51:AB:00:0A:10"],
                "also_known_as": ["Living Room Apple TV", "Living Room", "Den Room"],
            },
        },
        "shared_devices": {},
    }
    st._known_macs = {"F8:10:93:00:0A:10", "A8:51:AB:00:0A:10"}
    st._discovered_devices, st._guest_devices, st._blocked_screens = {}, {}, set()
    rec = {"renamed": [], "saved": 0, "notified": []}

    async def _rename(session, mac, name):
        rec["renamed"].append((mac, name))
        return True

    def _save():
        rec["saved"] += 1

    async def _notify(session, title, message, severity="warn", **kw):
        rec["notified"].append((title, message))

    monkeypatch.setattr(st, "_bridge_rename_host", _rename)
    monkeypatch.setattr(st, "_save_config", _save)
    monkeypatch.setattr(st, "_set_columbo_override", lambda m, n: None)
    monkeypatch.setattr(st, "_remember_alias", lambda *a, **k: None)
    monkeypatch.setattr(st, "_notify_parents", _notify)
    monkeypatch.setattr(st, "_target_curfew_active", lambda k: False)
    monkeypatch.setattr(st, "_persist_remove_guest", lambda m: None)
    monkeypatch.setattr(st, "_all_known_macs", lambda cfg: {
        "F8:10:93:00:0A:10": "screens.basement_appletv",
        "A8:51:AB:00:0A:10": "screens.first_floor_appletv"})
    # The Apple TV's remembered alias — the substring that swallowed an iPhone.
    monkeypatch.setattr(st, "_aliases_for_mac",
                        lambda m: ["Jordans-iPhone"] if m.upper() == "F8:10:93:00:0A:10" else [])
    return st, rec


def _flow_scan(st, monkeypatch, mac, host):
    async def _flows(mac_=None):
        return {"flows": [{"device": mac, "host": host}]}
    monkeypatch.setattr(st, "_activity_fetch_flows", _flows)
    return asyncio.run(st._scan_flow_screen_identity(session=None))


def _macs(st, skey):
    return [m.upper() for m in st._config["screens"][skey]["macs"]]


def test_mbp_on_steam_store_is_not_adopted_as_steam_deck(adopt_env, monkeypatch, caplog):
    st, rec = adopt_env
    _identity(st, {MBP: "mac"})
    with caplog.at_level(logging.WARNING):
        n = _flow_scan(st, monkeypatch, MBP, "store.fastly.steamstatic.com")
    assert n == 0
    assert MBP not in _macs(st, "steam_deck")
    assert rec["saved"] == 0 and rec["renamed"] == [], "a refused MAC must not be relabelled"
    assert "ADOPT REFUSED" in caplog.text and "self-advertises as mac" in caplog.text


def test_real_steam_deck_still_adopts(adopt_env, monkeypatch):
    st, rec = adopt_env
    _identity(st, {DECK: "", MBP: "mac"})
    assert _flow_scan(st, monkeypatch, DECK, "store.fastly.steamstatic.com") == 1
    assert DECK in _macs(st, "steam_deck")


def test_same_scan_without_the_oracle_reproduces_the_bug(adopt_env, monkeypatch, caplog):
    """Proves the scenario is live: blind (no fw-identity.json), the MBP IS adopted —
    and the guard says it is blind instead of staying silent."""
    st, rec = adopt_env
    with caplog.at_level(logging.ERROR):
        assert _flow_scan(st, monkeypatch, MBP, "store.fastly.steamstatic.com") == 1
    assert MBP in _macs(st, "steam_deck")
    assert "GUARD BLIND" in caplog.text


def test_stale_oracle_is_blind_not_trusted(adopt_env, monkeypatch, caplog):
    st, rec = adopt_env
    _identity(st, {MBP: "mac"}, age_s=2 * 3600)
    with caplog.at_level(logging.ERROR):
        assert _flow_scan(st, monkeypatch, MBP, "cdn.steamstatic.com") == 1
    assert "min old" in caplog.text


def test_generic_iphone_is_not_adopted_as_basement_appletv(adopt_env):
    st, rec = adopt_env
    _identity(st, {IPHONE: "iphone"})
    assert st._hostname_matches_screen("iPhone") == "basement_appletv", "precondition: the substring trap"
    n = asyncio.run(st._scan_host_screen_identity(None, [{"mac": IPHONE, "name": "iPhone"}]))
    assert n == 0
    assert IPHONE not in _macs(st, "basement_appletv")


def test_sonos_named_living_room_is_not_adopted_as_den_room_appletv(adopt_env):
    st, rec = adopt_env
    _identity(st, {SONOS: "sonos"})
    assert st._hostname_matches_screen("Living Room") == "first_floor_appletv"
    n = asyncio.run(st._scan_host_screen_identity(None, [{"mac": SONOS, "name": "Living Room"}]))
    assert n == 0
    assert SONOS not in _macs(st, "first_floor_appletv")


def test_screen_can_opt_in_with_accepts_classes(adopt_env, monkeypatch):
    st, rec = adopt_env
    st._config["screens"]["steam_deck"]["accepts_classes"] = ["mac"]
    _identity(st, {MBP: "mac"})
    assert _flow_scan(st, monkeypatch, MBP, "store.fastly.steamstatic.com") == 1


def test_refusal_log_is_throttled(adopt_env, monkeypatch, caplog):
    """The flow scanner re-matches every tick; one warning per 6 h, not 7,451 lines."""
    st, rec = adopt_env
    _identity(st, {MBP: "mac"})
    with caplog.at_level(logging.WARNING):
        for _ in range(5):
            _flow_scan(st, monkeypatch, MBP, "store.fastly.steamstatic.com")
    assert caplog.text.count("ADOPT REFUSED") == 1


def test_audit_flags_enrolled_conflicts_once_a_day_and_never_unenrolls(adopt_env):
    st, rec = adopt_env
    st._config["screens"]["steam_deck"]["macs"] = [MBP]
    _identity(st, {MBP: "mac", "F8:10:93:00:0A:10": ""})
    assert st._audit_screen_self_class() == [("steam_deck", MBP, "mac", "dhcpName 'mac'")]
    asyncio.run(st._alert_screen_self_class(None))
    asyncio.run(st._alert_screen_self_class(None))
    assert len(rec["notified"]) == 1 and MBP in rec["notified"][0][1]
    assert MBP in _macs(st, "steam_deck"), "a bell, not a gavel: enforcement stays until a parent acts"


def test_label_match_alone_never_pauses_or_pages(adopt_env, monkeypatch):
    """Live 2026-09-28 00:12: stale labels ('Den Room Apple TV' on a Sonos) matched
    their old screen mid-curfew and the backstop paused them. A label is not
    behaviour — only a flow earns a stranger pause."""
    st, rec = adopt_env
    paused = []

    async def _pause(session, mac, name, ip, reason):
        paused.append(mac)
        return True
    monkeypatch.setattr(st, "_auto_pause_stranger_curfew", _pause)
    monkeypatch.setattr(st, "_target_curfew_active", lambda k: True)
    monkeypatch.setattr(st, "_is_yaml_or_pin_enrolled", lambda m: False)
    _identity(st, {SONOS: "sonos", MBP: "mac"})
    asyncio.run(st._scan_host_screen_identity(None, [{"mac": SONOS, "name": "Living Room Sonos"}]))
    assert paused == [] and rec["notified"] == [], "label-only refusal must be log-only"
    # …while the SAME refusal with behavioural evidence still pauses (kid-rename backstop)
    _flow_scan(st, monkeypatch, MBP, "store.fastly.steamstatic.com")
    assert paused == [MBP]


def test_fresh_but_empty_oracle_is_blind(adopt_env, monkeypatch, caplog):
    """A failed Firewalla read once produced a fresh file with hosts={} — that
    must read as blind (loud), never as 'nothing refused' (silent)."""
    st, rec = adopt_env
    _identity(st, {})
    assert st._fw_identity() == ({}, None)
    with caplog.at_level(logging.ERROR):
        _flow_scan(st, monkeypatch, MBP, "store.fastly.steamstatic.com")
    assert "GUARD BLIND" in caplog.text


def test_audit_is_silent_when_blind(adopt_env):
    st, rec = adopt_env
    st._config["screens"]["steam_deck"]["macs"] = [MBP]
    assert st._audit_screen_self_class() == []
