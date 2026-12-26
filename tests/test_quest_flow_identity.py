"""Meta Quest identity via flow_host_patterns (private MAC, no hostname)."""
from __future__ import annotations

import asyncio

import pytest


def test_flow_host_matches_oculus_needles(patched_module):
    st = patched_module
    pats = ["oculus.com", "oculuscdn.com"]
    assert st._flow_host_matches("graph.oculus.com", pats)
    assert st._flow_host_matches("cdn-cloudflare.oculuscdn.com", pats)
    assert st._flow_host_matches("securecdn.oculus.com", pats)
    assert not st._flow_host_matches("graph.facebook.com", pats)
    assert not st._flow_host_matches("example.com", pats)
    assert not st._flow_host_matches("", pats)


def test_adopt_mac_to_screen_from_flow(patched_module, monkeypatch, tmp_path):
    st = patched_module
    st._config = {
        "family": {"jordan": {"role": "child"}, "morgan": {"role": "parent"}},
        "screens": {
            "meta_quest": {
                "name": "Meta Quest (Jordan)",
                "macs": ["02:00:00:00:0A:17"],
                "flow_host_patterns": ["oculus.com", "oculuscdn.com"],
                "schedule": {"holiday": {"curfew": "22:00", "wake": "08:30"}},
            }
        },
        "shared_devices": {},
    }
    st._known_macs = {"02:00:00:00:0A:17"}
    st._discovered_devices = {}
    st._guest_devices = {}
    st._blocked_screens = set()

    # New rotated private MAC talking to oculus
    new_mac = "AA:BB:CC:DD:EE:01"
    flows = {
        "flows": [
            {
                "device": new_mac,
                "host": "graph.oculus.com",
                "deviceIP": "192.0.2.99",
            }
        ]
    }

    async def _fake_flows(mac=None):
        return flows

    renamed = []
    saved = []

    async def _fake_rename(session, mac, name):
        renamed.append((mac, name))
        return True

    def _fake_save():
        saved.append(list(st._config["screens"]["meta_quest"]["macs"]))

    monkeypatch.setattr(st, "_activity_fetch_flows", _fake_flows)
    monkeypatch.setattr(st, "_bridge_rename_host", _fake_rename)
    monkeypatch.setattr(st, "_save_config", _fake_save)
    monkeypatch.setattr(st, "_set_columbo_override", lambda m, n: None)
    monkeypatch.setattr(st, "_remember_alias", lambda *a, **k: None)
    monkeypatch.setattr(st, "_notify_parents", lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(st, "_target_curfew_active", lambda k: False)
    monkeypatch.setattr(st, "_persist_remove_guest", lambda m: None)
    monkeypatch.setattr(st, "_all_known_macs", lambda cfg: {
        "02:00:00:00:0A:17": "screens.meta_quest"
    })

    n = asyncio.run(st._scan_flow_screen_identity(session=None))
    assert n == 1
    assert new_mac in [m.upper() for m in st._config["screens"]["meta_quest"]["macs"]]
    assert renamed and renamed[0][0] == new_mac
    assert saved


@pytest.mark.parametrize("shown, renames", [("Meta Quest (Jordan)", 0), ("Quest-3", 2), (None, 2)])
def test_a_screen_that_has_its_name_is_not_renamed_again(patched_module, monkeypatch, shown, renames):
    """Each rename makes the firewall read its whole list of devices, and both looks
    come back with every round of the program."""
    st = patched_module
    mac = "02:00:00:00:0A:17"
    st._config = {
        "family": {}, "shared_devices": {},
        "screens": {"meta_quest": {"name": "Meta Quest (Jordan)", "macs": [mac], "oui_prefixes": ["02:00:00"],
                                   "flow_host_patterns": ["oculus.com"]}}}
    renamed = []

    async def rename(_session, *what):
        renamed.append(what)
        return True

    async def flows(_mac=None):
        return {"flows": [{"device": mac, "host": "graph.oculus.com"}]}

    monkeypatch.setattr(st, "_bridge_rename_host", rename)
    monkeypatch.setattr(st, "_activity_fetch_flows", flows)
    st._all_hosts_cache = [{"mac": "02:00:00:00:0A:18", "name": "TV"}]
    if shown is not None:
        st._all_hosts_cache.append({"mac": mac.lower(), "name": shown})

    async def look():
        await st._scan_host_screen_identity(None, [{"mac": mac, "name": shown or ""}])
        await st._scan_flow_screen_identity(None)
    asyncio.run(look())
    assert renamed == [(mac, "Meta Quest (Jordan)")] * renames


def test_resolve_second_nintendo_fills_switch_2(patched_module):
    st = patched_module
    st._config = {
        "screens": {
            "nintendo_switch_1": {
                "name": "Nintendo Switch 1",
                "macs": ["48:F1:EB:00:0A:10"],
                "oui_prefixes": ["48:F1:EB", "04:03:D6"],
                "flow_host_patterns": ["nintendo.net"],
                "hostname_patterns": ["nintendo*", "*switch*"],
            },
            "nintendo_switch_2": {
                "name": "Nintendo Switch 2",
                "macs": [],
                "oui_prefixes": ["48:F1:EB", "04:03:D6"],
                "flow_host_patterns": ["nintendo.net"],
                "hostname_patterns": ["nintendo*", "*switch*"],
            },
            "steam_deck": {
                "name": "Steam Deck (Jordan)",
                "macs": [],
                "oui_prefixes": ["2C:A1:F2"],
                "flow_host_patterns": ["steampowered.com"],
                "hostname_patterns": ["*steamdeck*"],
            },
        },
        "family": {},
        "shared_devices": {},
    }
    new_mac = "04:03:D6:00:0A:10"
    matches = st._screens_matching_identity(mac=new_mac, flow_host="sun.hac.lp1.d4c.nintendo.net")
    assert any(m[1].startswith("nintendo_switch") for m in matches)
    picked = st._resolve_identity_screen(matches, new_mac)
    assert picked == "nintendo_switch_2", picked

    # Valve OUI → steam deck sole target
    deck_mac = "2C:A1:F2:00:0A:50"
    m2 = st._screens_matching_identity(mac=deck_mac)
    assert st._resolve_identity_screen(m2, deck_mac) == "steam_deck"

    # Already on switch_1 stays there
    m3 = st._screens_matching_identity(mac="48:F1:EB:00:0A:10", flow_host="nintendo.net")
    assert st._resolve_identity_screen(m3, "48:F1:EB:00:0A:10") == "nintendo_switch_1"


def test_flow_host_matches_steam_and_nintendo(patched_module):
    st = patched_module
    assert st._flow_host_matches("store.steampowered.com", ["steampowered.com"])
    assert st._flow_host_matches("sun.hac.lp1.d4c.nintendo.net", ["nintendo.net"])
    assert not st._flow_host_matches("graph.facebook.com", ["nintendo.net", "steampowered.com"])


# The Mac that runs the curfew can open oculus.com too. It must never be adopted
# as a screen, or the curfew would pause it.
MINI_EN1 = "00:00:00:00:0A:12"


def _quest_cfg_with_infra(st):
    st._config = {
        "family": {"jordan": {"role": "child"}},
        "screens": {
            "meta_quest": {
                "name": "Meta Quest (Jordan)",
                "macs": ["02:00:00:00:0A:17"],
                "flow_host_patterns": ["oculus.com", "oculuscdn.com"],
                "schedule": {"holiday": {"curfew": "22:00", "wake": "08:30"}},
            }
        },
        "shared_devices": {},
        "infrastructure_prefixes": [MINI_EN1, "48:3F:DA"],
    }
    st._known_macs = {"02:00:00:00:0A:17"}
    st._discovered_devices = {}
    st._guest_devices = {}
    st._blocked_screens = set()


def test_adopt_refuses_infrastructure_mac(patched_module, monkeypatch):
    st = patched_module
    _quest_cfg_with_infra(st)
    monkeypatch.setattr(st, "_fwblock_fallback_block", lambda *a, **k: None)
    monkeypatch.setattr(st, "_block_mac", lambda *a, **k: None)
    added = asyncio.run(st._adopt_mac_to_screen(
        None, "meta_quest", MINI_EN1, evidence="graph.oculus.com",
        reason="flow_host graph.oculus.com",
    ))
    assert added is False
    assert MINI_EN1 not in [m.upper() for m in st._config["screens"]["meta_quest"]["macs"]]


def test_adopt_refuses_enforcement_host_mac(patched_module, monkeypatch):
    st = patched_module
    _quest_cfg_with_infra(st)
    monkeypatch.setattr(st, "_fwblock_fallback_block", lambda *a, **k: None)
    monkeypatch.setattr(st, "_block_mac", lambda *a, **k: None)
    monkeypatch.setattr(st, "_SELF_MACS", frozenset({MINI_EN1}))
    # Even without the infra list, the box running enforcement is untouchable.
    st._config["infrastructure_prefixes"] = []
    added = asyncio.run(st._adopt_mac_to_screen(
        None, "meta_quest", MINI_EN1, evidence="graph.oculus.com",
        reason="flow_host graph.oculus.com",
    ))
    assert added is False
    assert MINI_EN1 not in [m.upper() for m in st._config["screens"]["meta_quest"]["macs"]]


def test_flow_scan_does_not_adopt_mini_on_oculus_host(patched_module, monkeypatch):
    st = patched_module
    _quest_cfg_with_infra(st)

    async def _fake_flows(mac=None):
        return {"flows": [{"device": MINI_EN1, "host": "graph.oculus.com"}]}

    async def _fake_rename(session, mac, name):
        raise AssertionError(f"must not rename infra MAC {mac} to {name}")

    monkeypatch.setattr(st, "_activity_fetch_flows", _fake_flows)
    monkeypatch.setattr(st, "_bridge_rename_host", _fake_rename)
    monkeypatch.setattr(st, "_save_config", lambda: None)
    monkeypatch.setattr(st, "_set_columbo_override", lambda m, n: (_ for _ in ()).throw(
        AssertionError(f"columbo override must not fire for infra MAC {m}")))
    monkeypatch.setattr(st, "_remember_alias", lambda *a, **k: None)
    monkeypatch.setattr(st, "_notify_parents", lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(st, "_target_curfew_active", lambda k: False)
    monkeypatch.setattr(st, "_all_known_macs", lambda cfg: {
        "02:00:00:00:0A:17": "screens.meta_quest"
    })

    n = asyncio.run(st._scan_flow_screen_identity(session=None))
    assert n == 0
    assert MINI_EN1 not in [m.upper() for m in st._config["screens"]["meta_quest"]["macs"]]
