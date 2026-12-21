#!/usr/bin/env python3
"""Self-advertised device class contracts (2026-09-27).

Every case below is a real host from the 2026-09-27 audit. The scar: force-flow
auto-adopted Dan's MBP (f2:98:75:00:0a:10, dhcpName "Mac") as Jordan's Steam
Deck after one Steam-store page load, an iPhone as the Basement Apple TV, and
both Living Room Sonos as the Den Room Apple TV — then curfewed them. A device's
own dhcpName/bonjourName says what it IS; this class is what force-flow now
consults before adopting, and what Columbo names by.

Runs standalone: python3 test_self_class.py
"""
import importlib.util
import json
import os
import stat
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
_TARGET = next((p for p in (os.path.join(_HERE, n) for n in ("phonebook.py", "columbo-phonebook.py"))
                if os.path.exists(p)), None)
if _TARGET is None:
    raise SystemExit(f"phonebook module not found beside {__file__}")
_spec = importlib.util.spec_from_file_location("columbo_phonebook", _TARGET)
pb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pb)


def cls(mac, dhcp="", bonjour="", vendor=""):
    return pb.self_advertised_class({"mac": mac, "dhcp": dhcp, "bonjour": bonjour,
                                     "vendor": vendor})[0]


def test_dans_mbp_usb_ethernet_is_a_mac():
    assert cls("f2:98:75:00:0a:10", "Mac", "Dans-MacBook-Pro-M4-Max-128GB") == "mac"


def test_private_mac_without_dhcp_uses_bonjour():
    assert cls("06:0c:0f:00:0a:10", "", "MacBook Pro") == "mac"
    assert cls("76:08:8a:00:0a:10", "", "Alex Parker’s iPhone") == "iphone"


def test_iphone_adopted_as_basement_appletv_is_an_iphone():
    assert cls("06:ba:5c:00:0a:10", "iPhone", "") == "iphone"


def test_watch_ipad():
    assert cls("5e:bb:bf:00:0a:10", "Watch", "") == "watch"
    assert cls("82:d6:86:00:0a:10", "iPad", "Taylor's iPad") == "ipad"


def test_sonos_by_dhcp_and_by_rincon():
    assert cls("48:a6:b8:00:0a:30", "SonosZP", "RINCON01400@Living Room") == "sonos"
    assert cls("48:a6:b8:00:0a:10", "", "RINCON_48A6B8@Kitchen") == "sonos"


def test_homepod_bonjour_counts_with_room_dhcp_when_vendor_is_apple():
    assert cls("14:14:7d:00:0a:30", "Dining-Room", "HomePodSensor 93139 (3)", "Apple, Inc.") == "homepod"


def test_contaminated_speaker_tokens_do_not_count():
    """Review 2026-09-27: live bonjour names cross-attribute speaker tokens."""
    assert cls("00:23:38:00:0a:30", "Nuheat", "RINCON01400@VR Room", "OJ-Electronics A/S") == ""
    assert cls("f4:cf:a2:00:0a:10", "ESP_A1B2C3", "Sonos-F0F6C104BF56", "Espressif Inc.") == ""
    assert cls("14:14:7d:00:0a:10", "Dining-Room", "HomePodSensor 1", "") == "", "no vendor proof"
    # No dhcpName but a contradicting vendor (live NETGEAR AP, PARROT box)
    assert cls("34:98:b5:00:0a:10", "", "RINCON_949F3E69CE07@Basement TV", "NETGEAR") == ""
    assert cls("90:3a:e6:00:0a:10", "", "Sonos-949F3E69CE07", "PARROT SA") == ""


def test_dhcp_overrules_contaminated_bonjour():
    """ESP / Lutron / Nuheat carry person-device bonjour names; dhcpName wins."""
    assert cls("f4:cf:a2:00:0a:50", "ESP_5A5E60", "Jordan’s iPhone") == ""
    assert cls("ec:24:b8:00:0a:10", "Lutron-016672a4", "Lutron Status") == ""
    assert cls("00:23:38:00:0a:10", "Nuheat", "Dans-Mac-Mini-M4-Pro") == ""


def test_vendor_oui_box_echoing_a_phone_name_is_not_a_phone():
    assert cls("00:11:22:00:0A:10", "", "iPhone") == ""


def test_jordan_real_iphone_hw_mac_classifies_as_iphone():
    # 2026-10-29: f8:10:93 is Jordan's real iPhone hardware MAC, no longer a relic
    assert cls("f8:10:93:00:0a:10", "Jordans-iPhone", "Jordans-iPhone") == "iphone"


def test_real_screens_have_no_personal_class():
    assert cls("a8:51:ab:00:0a:10", "Den-Room", "Den Room") == ""
    assert cls("40:cb:c0:00:0a:10", "Playroom-TV", "Playroom-TV") == ""
    assert cls("2c:a1:f2:00:0a:10", "steamdeck", "") == ""
    assert cls("d0:11:e5:00:0a:10", "haus", "haus") == ""


def test_mac_word_boundaries():
    assert cls("00:00:00:00:00:01", "Dans-Mac-mini", "") == "mac"
    assert cls("00:00:00:00:00:02", "iMac", "") == "mac"
    assert cls("00:00:00:00:00:03", "Maclean-PC", "") == ""


def test_write_identity_atomic_and_group_readable():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "fw-identity.json")
        assert pb.write_identity(None, path=p) is False and not os.path.exists(p)
        hosts = [{"mac": "f2:98:75:00:0a:10", "dhcp": "Mac", "bonjour": "Dans-MacBook-Pro", "last": 5},
                 {"mac": "2c:a1:f2:00:0a:10", "dhcp": "steamdeck", "bonjour": "", "last": 6}]
        assert pb.write_identity(hosts, path=p, now=123) is True
        doc = json.load(open(p))
        assert doc["_generated"] == 123
        assert doc["hosts"]["f2:98:75:00:0a:10"]["cls"] == "mac"
        assert doc["hosts"]["2c:a1:f2:00:0a:10"]["cls"] == ""
        assert stat.S_IMODE(os.stat(p).st_mode) == 0o664
        assert [n for n in os.listdir(d) if ".tmp" in n] == []


def test_failed_ssh_is_none_and_never_publishes_an_empty_oracle():
    """Review 2026-09-27: rc=255 returned [], and write_identity([]) published a
    fresh EMPTY file that force-flow read as 'nothing refused' instead of blind."""
    class R:
        returncode, stdout, stderr = 255, "", "nc: missing hostname and port\n"
    orig = pb.sh
    pb.sh = lambda *a, **k: R()
    try:
        assert pb.fw_hosts() is None
    finally:
        pb.sh = orig
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "fw-identity.json")
        assert pb.write_identity([], path=p) is False and not os.path.exists(p)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {e}")
    print(f"{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
