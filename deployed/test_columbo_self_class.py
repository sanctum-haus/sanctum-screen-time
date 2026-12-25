#!/usr/bin/env python3
"""Self-advertised device class contracts.

The engine can file a device under the wrong screen: a laptop as a game console
after one page load from a game store, a phone or a speaker as a TV. The curfew
then stops the wrong device. A device's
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


def test_morgans_mbp_usb_ethernet_is_a_mac():
    assert cls("02:00:00:00:0a:11", "Mac", "Morgans-MacBook-Pro") == "mac"


def test_private_mac_without_dhcp_uses_bonjour():
    assert cls("02:00:00:00:0a:1e", "", "MacBook Pro") == "mac"
    assert cls("02:00:00:00:0a:1f", "", "Alex Parker’s iPhone") == "iphone"


def test_iphone_adopted_as_basement_appletv_is_an_iphone():
    assert cls("02:00:00:00:0a:12", "iPhone", "") == "iphone"


def test_watch_ipad():
    assert cls("02:00:00:00:0a:21", "Watch", "") == "watch"
    assert cls("02:00:00:00:0a:22", "iPad", "Taylor's iPad") == "ipad"


def test_sonos_by_dhcp_and_by_rincon():
    assert cls("48:a6:b8:00:0a:30", "SonosZP", "RINCON01400@Living Room") == "sonos"
    assert cls("48:a6:b8:00:0a:10", "", "RINCON_48A6B8@Kitchen") == "sonos"


def test_homepod_bonjour_counts_with_room_dhcp_when_vendor_is_apple():
    assert cls("14:14:7d:00:0a:30", "Dining-Room", "HomePodSensor 12345 (3)", "Apple, Inc.") == "homepod"


def test_contaminated_speaker_tokens_do_not_count():
    """Bonjour names can carry the speaker token of another device."""
    assert cls("00:23:38:00:0a:30", "Nuheat", "RINCON01400@Office", "OJ-Electronics A/S") == ""
    assert cls("f4:cf:a2:00:0a:10", "ESP_A1B2C3", "Sonos-A1B2C3D4E5F6", "Espressif Inc.") == ""
    assert cls("14:14:7d:00:0a:10", "Dining-Room", "HomePodSensor 1", "") == "", "no vendor proof"
    # No dhcpName, but the vendor of the network card says something else
    assert cls("34:98:b5:00:0a:10", "", "RINCON_A1B2C3D4E5F6@Basement TV", "NETGEAR") == ""
    assert cls("90:3a:e6:00:0a:10", "", "Sonos-A1B2C3D4E5F6", "PARROT SA") == ""


def test_dhcp_overrules_contaminated_bonjour():
    """A sensor, a light bridge or a thermostat can carry the bonjour name of a
    person's device; dhcpName wins."""
    assert cls("f4:cf:a2:00:0a:50", "ESP_A1B2C3", "Jordan’s iPhone") == ""
    assert cls("aa:bb:cc:00:0a:11", "Light-bridge-0a1b2c3d", "Bridge Status") == ""
    assert cls("aa:bb:cc:00:0a:12", "Thermostat", "Morgans-Mac-mini") == ""


def test_vendor_oui_box_echoing_a_phone_name_is_not_a_phone():
    assert cls("00:11:22:00:0A:10", "", "iPhone") == ""


def test_iphone_on_its_hardware_mac_classifies_as_iphone():
    # A phone that uses its hardware address, not a private one, counts as a phone too.
    assert cls("00:00:00:00:0a:10", "Jordans-iPhone", "Jordans-iPhone") == "iphone"


def test_real_screens_have_no_personal_class():
    assert cls("a8:51:ab:00:0a:10", "Den-Room", "Den Room") == ""
    assert cls("40:cb:c0:00:0a:10", "Playroom-TV", "Playroom-TV") == ""
    assert cls("2c:a1:f2:00:0a:10", "steamdeck", "") == ""
    assert cls("00:00:00:00:0a:12", "haus", "haus") == ""


def test_mac_word_boundaries():
    assert cls("00:00:00:00:00:01", "Morgans-Mac-mini", "") == "mac"
    assert cls("00:00:00:00:00:02", "iMac", "") == "mac"
    assert cls("00:00:00:00:00:03", "Maclean-PC", "") == ""


def test_write_identity_atomic_and_group_readable():
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "fw-identity.json")
        assert pb.write_identity(None, path=p) is False and not os.path.exists(p)
        hosts = [{"mac": "02:00:00:00:0a:11", "dhcp": "Mac", "bonjour": "Morgans-MacBook-Pro", "last": 5},
                 {"mac": "2c:a1:f2:00:0a:10", "dhcp": "steamdeck", "bonjour": "", "last": 6}]
        assert pb.write_identity(hosts, path=p, now=123) is True
        doc = json.load(open(p))
        assert doc["_generated"] == 123
        assert doc["hosts"]["02:00:00:00:0a:11"]["cls"] == "mac"
        assert doc["hosts"]["2c:a1:f2:00:0a:10"]["cls"] == ""
        assert stat.S_IMODE(os.stat(p).st_mode) == 0o664
        assert [n for n in os.listdir(d) if ".tmp" in n] == []


def test_failed_ssh_is_none_and_never_publishes_an_empty_oracle():
    """With rc=255 the answer must not be []: write_identity([]) would publish a
    fresh EMPTY file that force-flow reads as 'nothing refused' instead of blind."""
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
