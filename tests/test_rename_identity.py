"""Rename resilience: a Firewalla/device display-name change must not
drop a MAC from curfew enforcement or from rotation matching.

Identity for enforcement is the MAC. Aliases (also_known_as + remembered
names) keep hostname-based rotation/discovery attached after a rename.
"""
from __future__ import annotations

import pytest

import screen_time as st


DEN_MAC = "A8:51:AB:00:0A:10"


@pytest.fixture
def den_screen(patched_module):
    st = patched_module
    st._init_db()
    st._config = {
        "family": {},
        "shared_devices": {},
        "screens": {
            "first_floor_appletv": {
                "name": "Living Room Apple TV",
                "also_known_as": ["First Floor Apple TV"],
                "macs": [DEN_MAC],
                "schedule": {
                    "weekday": {"curfew": "23:00", "wake": "10:00"},
                    "weekend": {"curfew": "23:00", "wake": "10:00"},
                    "holiday": {"curfew": "23:00", "wake": "10:00"},
                },
                "mode": "services",
            },
        },
    }
    st._known_macs = {DEN_MAC}
    st._mac_live_names = {}
    return st


def test_rename_keeps_mac_known_and_enforced(den_screen):
    st = den_screen
    hosts = [{"mac": DEN_MAC, "name": "Den Room", "online": True, "ip": "192.0.2.202"}]
    # Seed prior name as if we had seen Living Room before
    st._mac_live_names[DEN_MAC] = "Living Room Apple TV"
    st._remember_alias(DEN_MAC, "Living Room Apple TV")

    st._reconcile_known_identity_names(hosts)

    assert DEN_MAC in st._known_macs
    assert DEN_MAC in st._screen_enforce_macs(
        "first_floor_appletv", st._config["screens"]["first_floor_appletv"]
    )
    # Display name soft-updated; former name kept as alias
    scr = st._config["screens"]["first_floor_appletv"]
    assert scr["name"] == "Den Room"
    assert "Living Room Apple TV" in (scr.get("also_known_as") or [])
    aliases = {_fold for _fold in (a.lower() for a in st._aliases_for_mac(DEN_MAC))}
    assert "den room" in aliases
    assert "living room apple tv" in aliases


def test_hostname_match_survives_rename_via_also_known_as(den_screen):
    st = den_screen
    # After rename, config name is Den Room but AirPlay/DHCP may still say Living Room
    st._config["screens"]["first_floor_appletv"]["name"] = "Den Room Apple TV"
    st._config["screens"]["first_floor_appletv"]["also_known_as"] = [
        "Living Room Apple TV",
        "First Floor Apple TV",
    ]
    assert st._hostname_matches_screen("Living Room Apple TV") == "first_floor_appletv"
    assert st._hostname_matches_screen("Den Room") == "first_floor_appletv"
    assert st._hostname_matches_screen("First Floor Apple TV") == "first_floor_appletv"


def test_hostname_match_via_remembered_alias(den_screen):
    st = den_screen
    st._config["screens"]["first_floor_appletv"]["name"] = "Den Room"
    st._config["screens"]["first_floor_appletv"]["also_known_as"] = []
    st._remember_alias(DEN_MAC, "Living Room (2)")
    assert st._hostname_matches_screen("Living Room (2)") == "first_floor_appletv"


def test_owner_match_uses_also_known_as_on_rename(patched_module):
    st = patched_module
    st._init_db()
    st._config = {
        "family": {
            "jordan": {
                "role": "child",
                "personal_devices": [
                    {
                        "name": "Jordan's iPhone",
                        "also_known_as": ["Jordan Phone", "Al's iPhone"],
                        "mac": "AA:BB:CC:DD:EE:01",
                    }
                ],
            }
        },
        "screens": {},
        "shared_devices": {},
    }
    owner, mac = st._find_owner_by_hostname("Al's iPhone")
    assert owner == "jordan"
    assert (mac or "").upper() == "AA:BB:CC:DD:EE:01"


def test_rename_does_not_create_unknown_device(den_screen):
    """Known MAC with a new name must not re-enter discovery as 'new'."""
    st = den_screen
    before = set(st._discovered_devices)
    hosts = [{"mac": DEN_MAC, "name": "Totally New Fake Name", "online": True}]
    st._reconcile_known_identity_names(hosts)
    assert st._is_known_mac(DEN_MAC)
    # Known MAC must stay out of the stranger discovery path
    assert DEN_MAC not in st._discovered_devices or DEN_MAC in before
    assert DEN_MAC in st._screen_enforce_macs(
        "first_floor_appletv", st._config["screens"]["first_floor_appletv"]
    )


def test_unknown_oui_matching_screen_hostname_is_not_guest(patched_module):
    """Private-MAC / unknown-OUI of an enrolled screen must not quarantine."""
    st = patched_module
    st._init_db()
    st._config = {
        "family": {},
        "shared_devices": {},
        "screens": {
            "appletv_living_room": {
                "name": "AppleTV Living Room",
                "also_known_as": ["Apple TV"],
                "hostname_patterns": ["appletv*"],
                "macs": ["50:DE:06:00:0A:10"],
            }
        },
    }
    st._known_macs = {"50:DE:06:00:0A:10"}
    # New private-looking MAC advertising the enrolled hostname
    assert st._hostname_matches_screen("AppleTV-Living-Room") == "appletv_living_room"
    assert st._hostname_matches_screen("Apple TV") == "appletv_living_room"
