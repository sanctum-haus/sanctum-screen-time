"""Consoles must stay identified, and stay under ONE curfew, on BOTH NICs.

Every console ships two network cards with adjacent factory MACs. Only the one
carrying traffic takes a DHCP lease, so the idle card has no hostname for
`hostname_patterns` to match and no lease for columbo to pin. Before the
sibling rule that card was auto-filed into shared_devices — a different target
with a different schedule — so flipping the console from Wi-Fi to Ethernet
changed which curfew governed it (2026-07-25, Xbox …B9:C9 vs enrolled …B9:CB).

Covers:
  * sibling detection (and the cases that must NOT be treated as siblings)
  * load-time self-heal of state discovery already got wrong
  * the shared/screen duplicate that silently disabled columbo's PS5 pin
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

import screen_time as st


XBOX_WIFI = "2C:54:91:00:0A:12"     # enrolled in the xbox_one screen
XBOX_ETH = "2C:54:91:00:0A:10"      # its silent twin, two below
PS5 = "2C:9E:00:00:0A:10"
UNRELATED = "F4:CF:A2:00:0A:30"     # different OUI entirely


# ── sibling detection ────────────────────────────────────────────────────────

def test_adjacent_macs_same_oui_are_siblings():
    assert st._are_nic_siblings(XBOX_ETH, XBOX_WIFI)
    assert st._are_nic_siblings(XBOX_WIFI, XBOX_ETH), "must be symmetric"


def test_different_oui_is_never_a_sibling():
    assert not st._are_nic_siblings(XBOX_WIFI, UNRELATED)


def test_same_mac_is_not_its_own_sibling():
    assert not st._are_nic_siblings(XBOX_WIFI, XBOX_WIFI)


def test_distant_mac_in_same_oui_is_not_a_sibling():
    """Two different Xboxes in one house share an OUI. Adjacency is the whole
    signal — without the delta bound, one console's curfew would swallow the
    other's."""
    far = "2C:54:91:00:0A:46"
    assert not st._are_nic_siblings(XBOX_WIFI, far)


def test_private_macs_are_never_siblings():
    """Randomized addresses are drawn from noise; two that happen to land near
    each other are not one device, and treating them as one would hand a
    stranger's phone a console's enrollment."""
    a, b = "F6:2A:B9:00:0A:10", "F6:2A:B9:00:0A:11"
    assert st._is_private_mac(a) and st._is_private_mac(b)
    assert not st._are_nic_siblings(a, b)


def test_malformed_mac_does_not_raise():
    assert not st._are_nic_siblings("not-a-mac", XBOX_WIFI)
    assert not st._are_nic_siblings("", XBOX_WIFI)
    assert not st._are_nic_siblings(None, XBOX_WIFI)


# ── screen lookup ────────────────────────────────────────────────────────────

@pytest.fixture
def cfg(monkeypatch):
    conf = {
        "screens": {
            "xbox_one": {"name": "Xbox One", "macs": [XBOX_WIFI],
                         "hostname_patterns": ["xboxone"]},
            "ps5": {"name": "PS5", "macs": [PS5], "hostname_patterns": ["ps5-*"]},
        },
        "shared_devices": {},
        "family": {},
    }
    monkeypatch.setattr(st, "_config", conf)
    return conf


def test_screen_for_nic_sibling_finds_the_twins_screen(cfg):
    assert st._screen_for_nic_sibling(XBOX_ETH) == "xbox_one"


def test_screen_for_nic_sibling_none_for_a_stranger(cfg):
    assert st._screen_for_nic_sibling(UNRELATED) is None


# ── load-time reconciliation ─────────────────────────────────────────────────

def test_duplicate_mac_is_dropped_from_shared(cfg):
    """The PS5 sat in screens.ps5 AND shared_devices.ps5_fe3a2a. Two targets,
    two schedules, and columbo refused to pin the console at all because the
    shared entry made its MAC 'protected'."""
    cfg["shared_devices"]["ps5_fe3a2a"] = {"name": "PS5-FE3A2A", "mac": PS5}
    dropped = st._dedupe_shared_against_screens(save=False)
    assert "ps5_fe3a2a" not in cfg["shared_devices"]
    assert [(m, k, why) for _, m, k, why in dropped] == [(PS5, "ps5", "duplicate")]


def test_orphaned_second_nic_is_migrated_into_its_screen(cfg):
    """The already-broken state: the Xbox's second card filed as its own shared
    device. Discovery only fires on first sight, so nothing but a load-time
    sweep can ever rescue it."""
    cfg["shared_devices"]["microsoft_corporation"] = {
        "name": "Microsoft Corporation", "mac": XBOX_ETH}
    dropped = st._dedupe_shared_against_screens(save=False)
    assert "microsoft_corporation" not in cfg["shared_devices"]
    assert XBOX_ETH in cfg["screens"]["xbox_one"]["macs"], \
        "the second NIC must end up enforceable under its twin's schedule"
    assert dropped[0][3] == "nic-sibling"


def test_unrelated_shared_device_is_left_alone(cfg):
    """A real shared device (a family TV) is not a console NIC and must survive
    the sweep untouched."""
    cfg["shared_devices"]["living_room_tv"] = {"name": "TV", "mac": UNRELATED}
    st._dedupe_shared_against_screens(save=False)
    assert "living_room_tv" in cfg["shared_devices"]


def test_reconcile_is_idempotent(cfg):
    cfg["shared_devices"]["microsoft_corporation"] = {
        "name": "Microsoft Corporation", "mac": XBOX_ETH}
    st._dedupe_shared_against_screens(save=False)
    before = list(cfg["screens"]["xbox_one"]["macs"])
    assert st._dedupe_shared_against_screens(save=False) == []
    assert cfg["screens"]["xbox_one"]["macs"] == before, "no duplicate MACs on re-run"


def test_empty_config_is_a_noop(monkeypatch):
    monkeypatch.setattr(st, "_config", {"screens": {}, "shared_devices": {}})
    assert st._dedupe_shared_against_screens(save=False) == []


# ── columbo: console identity without a hostname ─────────────────────────────

SPEC = importlib.util.spec_from_file_location(
    "columbo_groups", Path(__file__).parent.parent / "deployed" / "columbo-groups.py")
cg = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cg)


def test_console_identified_by_self_advertised_name():
    """A PS5 broadcasting its own name resolved to Review/unidentified because
    'ps5' was missing from the token list — only 'playstation' was there."""
    d = {"mac": PS5.lower(), "dhcpName": "PS5-FE3A2A", "macVendor": ""}
    assert cg.console_class(d) == ("Console", "Console")


def test_silent_nic_identified_by_oui_alone():
    """The whole point: no hostname, no bonjour, nothing but an OUI."""
    d = {"mac": XBOX_ETH.lower(), "dhcpName": "", "bonjourName": "",
         "bname": "Microsoft Corporation", "macVendor": "Microsoft Corporation"}
    assert cg.console_class(d) == ("Console", "Console")


def test_console_identified_by_vendor_string():
    d = {"mac": "aa:bb:cc:dd:ee:ff", "macVendor": "Sony Interactive Entertainment Inc."}
    assert cg.console_class(d) == ("Console", "Console")


def test_non_console_is_not_swept_in():
    d = {"mac": UNRELATED.lower(), "dhcpName": "Kitchen-1", "macVendor": "Tuya Smart"}
    assert cg.console_class(d) == (None, None)


def test_console_beats_a_person_name_scan():
    """'Jordan's PS5' is a console, not an Jordan phone — grouping it as a
    person would put a shared living-room box under one kid's personal
    enforcement set."""
    d = {"mac": PS5.lower(), "dhcpName": "Jordans-PS5", "macVendor": "",
         "bonjourName": "", "bname": "", "name": "",
         "dnsmasq.dhcp.leaseName": "", "lastActiveTimestamp": "0"}
    grp, ident, owner, src = cg.resolve_one(d, {})
    assert grp == "Console", f"got {grp}/{ident} via {src}"


# ── the same discipline, every class of shared hardware ──────────────────────
# Grounded in what this haus actually runs: each case below is a device that
# was misclassified or invisible before, with the vendor/name string exactly as
# the Firewalla reports it.

GENERIC = "AA:BB:CC:DD:EE:FF"   # an OUI the config knows nothing about


@pytest.fixture
def oui_cfg(monkeypatch):
    """Pin the OUI table these cases depend on. Without it `_config` is
    whatever the previously-run test left behind, and the Xbox case passes or
    fails on test ORDER rather than on the classifier."""
    cats = {"gaming": ["2C:54:91", "2C:9E:00"], "valve": ["2C:A1:F2"],
            "streaming": ["44:0F:B4"], "tv": ["90:48:6C"]}
    monkeypatch.setattr(st, "_cfg", lambda k, d=None: (
        cats if k == "oui_categories" else ({} if d is None else d)))
    monkeypatch.setattr(st, "_config", {"infrastructure_prefixes": []})
    return st


@pytest.mark.parametrize("mac,name,vendor,expect_cat", [
    # consoles — vendor and OUI carry it when the name is absent or lying
    (GENERIC,   "PS5-FE3A2A",           "Sony Interactive Entertainment Inc.", "gaming"),
    (GENERIC,   "",                     "Sony Interactive Entertainment Inc.", "gaming"),
    # The contaminated-name case is only realistic on the real Xbox OUI, which
    # oui_categories already covers — that is what has to beat the "iphone"
    # hostname hint. On an unknown OUI, "…'s iPhone" really is the best signal
    # available and apple_device is the honest answer.
    (XBOX_WIFI, "Alex Parker's iPhone", "Microsoft Corporation",               "gaming"),
    # AV receiver — vendor is the only signal ("Marantz NR1609" has no token)
    (GENERIC,   "Marantz NR1609",       "D&M Holdings Inc.",                   "tv"),
    # Apple TV — Apple's vendor is ambiguous by design, so the NAME carries it
    (GENERIC,   "Playroom TV",          "Apple, Inc.",                         "tv"),
    (GENERIC,   "Den Room TV",          "",                                    "tv"),
    # streaming sticks
    (GENERIC,   "amazon-8e4059421",     "Amazon Technologies Inc.",            "streaming"),
    (GENERIC,   "",                     "Roku, Inc.",                          "streaming"),
    # speaker
    (GENERIC,   "Living Room (2)",      "Sonos, Inc.",                         "speaker"),
    # printer — vendor is the WIFI MODULE maker, so the name has to carry it
    (GENERIC,   "Brother MFC-L8900CDW", "CLOUD NETWORK TECHNOLOGY",            "printer"),
    (GENERIC,   "",                     "Seiko Epson Corporation",             "printer"),
])
def test_shared_hardware_is_classified_not_unknown(oui_cfg, mac, name, vendor, expect_cat):
    """Every class of shared hardware must resolve to something. 'unknown' is
    not a neutral verdict: an unknown device seen during curfew is auto-paused
    as a presumed friend's phone, so a nameless family TV got MAC-blocked at
    21:35 and woke a parent with a critical alert."""
    cat, _ = st._classify_mac(mac, name, vendor)
    assert cat == expect_cat, f"{name!r}/{vendor!r} -> {cat}"


@pytest.mark.parametrize("name,vendor", [
    ("Jordans-iPhone",   "Apple, Inc."),
    ("Dan's MacBook",   "Apple, Inc."),
    ("Pixel-9-Pro-XL",   "Google, Inc."),
    ("Taylors-iPad",  "Apple, Inc."),
])
def test_personal_devices_are_never_swept_into_a_screen_class(oui_cfg, name, vendor):
    """The widened vendor map must not turn a pocket device into a shared
    screen. 'Google' is a streaming vendor (Chromecast) AND a phone vendor —
    the hostname hint has to win first."""
    cat, _ = st._classify_mac("AA:BB:CC:DD:EE:FF", name, vendor)
    assert cat not in ("gaming", "valve", "streaming", "tv", "speaker", "printer"), \
        f"{name!r} was classified {cat}"


def test_word_boundary_keeps_tv_from_over_matching(oui_cfg):
    """A bare 'tv' substring would sweep in anything; only the whole word counts."""
    assert st._classify_mac("AA:BB:CC:DD:EE:FF", "tvarnish-sensor", "")[0] != "tv"
    assert st._classify_mac("AA:BB:CC:DD:EE:FF", "Kitchen TV", "")[0] == "tv"


def test_apple_vendor_alone_never_classifies():
    """Apple ships the shared screen AND every personal device; vendor alone
    must stay silent or half the family lands in a TV group."""
    assert st._vendor_class("Apple, Inc.") == (None, None)


def test_unknown_vendor_is_not_a_match():
    assert st._vendor_class("") == (None, None)
    assert st._vendor_class("Unknown") == (None, None)


# ── columbo: the same widened identity ───────────────────────────────────────

@pytest.mark.parametrize("dev,expect_group", [
    ({"mac": "00:05:cd:00:0a:10", "bname": "Marantz NR1609",
      "macVendor": "D&M Holdings Inc."}, "TV"),
    ({"mac": "aa:bb:cc:00:0a:10", "bname": "Brother MFC-L8900CDW",
      "macVendor": "Brother Industries"}, "Tools"),
    ({"mac": "aa:bb:cc:00:0a:11", "bname": "", "macVendor": "Sonos, Inc."}, "IoT"),
    ({"mac": "aa:bb:cc:00:0a:12", "bname": "", "macVendor": "Roku, Inc."}, "TV"),
])
def test_columbo_groups_shared_hardware(dev, expect_group):
    ident, grp = cg.hardware_class(dev)
    assert grp == expect_group, f"{dev} -> {ident}/{grp}"


def test_columbo_headset_yields_to_its_owner():
    """A console is furniture and hardware identity always wins. A headset is
    carried: 'Jordans-Quest' must stay in Jordan's group, or it lifts out of
    his curfew with it."""
    d = {"mac": "aa:bb:cc:00:0a:13", "dhcpName": "Jordans-Quest",
         "bonjourName": "", "bname": "", "name": "",
         "dnsmasq.dhcp.leaseName": "", "macVendor": "Oculus VR",
         "lastActiveTimestamp": "0"}
    grp, ident, owner, src = cg.resolve_one(d, {})
    assert grp == "Jordan", f"got {grp}/{ident} via {src}"


def test_columbo_ownerless_headset_falls_back_to_vr():
    d = {"mac": "aa:bb:cc:00:0a:14", "dhcpName": "RealityDevice",
         "bonjourName": "", "bname": "", "name": "",
         "dnsmasq.dhcp.leaseName": "", "macVendor": "Oculus VR",
         "lastActiveTimestamp": "0"}
    grp, ident, owner, src = cg.resolve_one(d, {})
    assert grp == "VR", f"got {grp}/{ident} via {src}"


def test_columbo_console_still_beats_a_contaminated_name():
    """Live 2026-07-26: the Xbox's main NIC reports bname 'Alex Parker's
    iPhone' in the box's redis. Only vendor/OUI keeps it a Console — and if it
    grouped as Alex, a parent's phone group would inherit a console."""
    d = {"mac": "2c:54:91:00:0a:12", "dhcpName": "", "bonjourName": "",
         "bname": "Alex Parker's iPhone", "name": "",
         "dnsmasq.dhcp.leaseName": "", "macVendor": "Microsoft Corporation",
         "lastActiveTimestamp": "0"}
    grp, ident, owner, src = cg.resolve_one(d, {})
    assert grp == "Console", f"got {grp}/{ident} via {src}"
