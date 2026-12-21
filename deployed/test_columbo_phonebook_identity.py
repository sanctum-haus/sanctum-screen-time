#!/usr/bin/env python3
"""Columbo member-identity pinning contracts (2026-08-09).

Scars pinned here:

1. Phone pinning never worked. The mDNS-only pass required iOS to be awake
   and advertising _companion-link during a 14s browse; a live probe saw 28
   instances and not one iPhone/iPad, and the log read "NEVER SEEN" for every
   phone key across 9,722 lines. sanctum-screen-time unions these pins into a
   child's enforce set, so an empty book meant a rotated Private Wi-Fi Address
   silently escaped curfew. fw_identity_pass pins from Firewalla's always-on
   Bonjour/DHCP view instead.

2. Bonjour names contaminate across devices here: the Basement Apple TV
   broadcasts dhcpName AND bonjourName "Jordans-iPhone". Pinning it as
   jordan_iphone would MAC-pause the HomeKit hub at curfew.

3. `name`/`bname` are display labels, not identity — both read "Jordan's
   iPhone" on the Lutron bridge and on a kitchen ESP sensor. Only dhcpName
   and bonjourName may pin.

4. The old dan_iphone regex `\\bdan.s.*iphone` could not match the
   DHCP-sanitized "Dans-iPhone" the device actually broadcasts.

Runs standalone: python3 test_phonebook_identity.py
"""
import importlib.util
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
# Canonical lives at ~/.sanctum/bin/columbo/phonebook.py; the byte-identical
# mirror inside sanctum-screen-time is named deployed/columbo-phonebook.py.
# Resolve either so this one test file is valid in both trees.
_CANDIDATES = [os.path.join(_HERE, n)
               for n in ("phonebook.py", "columbo-phonebook.py")]
_TARGET = next((p for p in _CANDIDATES if os.path.exists(p)), None)
if _TARGET is None:
    raise SystemExit(f"phonebook module not found beside {__file__}")
_spec = importlib.util.spec_from_file_location("columbo_phonebook", _TARGET)
pb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pb)
# Never shell out to live Force Flow /notify even when run standalone outside pytest.
_ORIG_NOTIFY_SCREEN = pb.notify_screen
pb.notify_screen = lambda *args, **kwargs: None


def _host(mac, dhcp="", bonjour="", name="", bname="", ip="192.0.2.9", age_d=0):
    import time
    return {"mac": mac.lower(), "ip": ip, "bname": bname, "name": name,
            "dhcp": dhcp, "bonjour": bonjour,
            "last": time.time() - age_d * 86400}


def _no_protection(monkey_value=frozenset()):
    """Neutralize the devices.yaml-backed guard so a test can aim at one rule."""
    pb.member_protected_macs = lambda: set(monkey_value)


_ORIG_PROT = pb.member_protected_macs


def test_bare_rotation_pins_jordan_iphone():
    """The core fix: a rotated private MAC broadcasting Jordans-iPhone pins."""
    _no_protection()
    book = {}
    changed = pb.fw_identity_pass(book, [
        _host("12:2f:e8:00:0a:10", dhcp="iPhone", bonjour="Jordans-iPhone"),
    ])
    assert book.get("jordan_iphone", {}).get("mac") == "12:2f:e8:00:0a:10", book
    assert ("jordan_iphone", "12:2f:e8:00:0a:10", "Jordans-iPhone", "pin") in changed


def test_apple_tv_broadcasting_jordans_iphone_is_refused():
    """Contamination guard: the Basement Apple TV must never become a phone."""
    pb.member_protected_macs = lambda: {"aa:bb:cc:dd:ee:02"}
    book = {}
    pb.fw_identity_pass(book, [
        _host("aa:bb:cc:dd:ee:02", dhcp="Jordans-iPhone", bonjour="Jordans-iPhone"),
    ])
    assert "jordan_iphone" not in book, (
        f"Apple TV was pinned as a phone — it would be MAC-paused at curfew: {book}")


def test_display_label_alone_never_pins():
    """`name`/`bname` are untrusted — the Lutron bridge reads 'Jordan's iPhone'."""
    _no_protection()
    book = {}
    pb.fw_identity_pass(book, [
        _host("ec:24:b8:00:0a:10", dhcp="Lutron-016672a4",
              bonjour="Lutron Status", name="Jordan's iPhone",
              bname="Jordan’s iPhone"),
    ])
    assert book == {}, f"pinned off an untrusted display label: {book}"


def test_esp_sensor_broadcasting_jordans_iphone_is_refused():
    """THE first-live-run scar (2026-08-09): Kitchen 5 is an ESP sensor whose
    bonjourName is literally "Jordan's iPhone" while dhcpName reads
    "ESP_5A5E60". It is NOT a screen/shared device so member_protected_macs
    cannot catch it — dhcpName must overrule bonjourName."""
    _no_protection()
    book = {}
    pb.fw_identity_pass(book, [
        _host("f4:cf:a2:00:0a:50", dhcp="ESP_5A5E60", bonjour="Jordan’s iPhone",
              name="Kitchen 5", bname="Jordan’s iPhone"),
    ])
    assert "jordan_iphone" not in book, (
        f"an ESP sensor was pinned as a phone — MAC-paused at curfew: {book}")


def test_real_phone_wins_over_fresher_contaminated_host():
    """The ESP was also the FRESHEST match, so most-recently-active handed it
    the pin over Jordan's real iPhone. Class filtering must run first."""
    _no_protection()
    book = {}
    pb.fw_identity_pass(book, [
        _host("f4:cf:a2:00:0a:50", dhcp="ESP_5A5E60", bonjour="Jordan’s iPhone",
              age_d=0),
        _host("12:2f:e8:00:0a:10", dhcp="iPhone", bonjour="Jordans-iPhone",
              age_d=1),
    ])
    assert book.get("jordan_iphone", {}).get("mac") == "12:2f:e8:00:0a:10", book


def test_dhcpless_idevice_still_pins_from_private_mac():
    """Real iDevices with no DHCP name (e.g. 'iPad de Alex') must still pin —
    the class fallback requires a randomized MAC, which they all have."""
    _no_protection()
    book = {}
    pb.fw_identity_pass(book, [
        _host("3a:41:70:00:0a:10", dhcp="", bonjour="Jordans-iPad"),
    ])
    assert book.get("jordan_ipad", {}).get("mac") == "3a:41:70:00:0a:10", book


def test_dhcpless_vendor_oui_echo_is_refused():
    """...but a vendor-OUI box with no dhcpName echoing a phone name is not
    a phone (8c:aa:b5 is an ESP advertising "Dan's iPad Pro M4")."""
    _no_protection()
    book = {}
    pb.fw_identity_pass(book, [
        _host("8c:aa:b5:00:0a:10", dhcp="", bonjour="Dan’s iPad Pro M4"),
    ])
    assert "dan_ipad" not in book, f"vendor-OUI echo pinned as an iPad: {book}"


def test_sanitized_possessive_pins_dan_iphone():
    """Regression: '\\bdan.s.*iphone' could not match 'Dans-iPhone'."""
    _no_protection()
    book = {}
    pb.fw_identity_pass(book, [_host("aa:bb:cc:dd:ee:01", bonjour="Dans-iPhone")])
    assert book.get("dan_iphone", {}).get("mac") == "aa:bb:cc:dd:ee:01", book


def test_jordan_name_does_not_pin_dan():
    """`\\b` on the bare-dan patterns: 'Jordans-iPhone' is not Dan's."""
    _no_protection()
    book = {}
    pb.fw_identity_pass(book, [_host("aa:bb:cc:dd:ee:02", bonjour="Jordans-iPhone")])
    assert "dan_iphone" not in book, f"jordan's phone pinned as dan's: {book}"
    assert book.get("jordan_iphone", {}).get("mac") == "aa:bb:cc:dd:ee:02"


def test_rotation_demotes_old_mac_into_prev():
    """A rotated-away MAC stays enforceable so wake still unblocks it."""
    _no_protection()
    book = {}
    pb.fw_identity_pass(book, [_host("aa:bb:cc:dd:ee:10", bonjour="Jordans-iPhone")])
    pb.fw_identity_pass(book, [_host("aa:bb:cc:dd:ee:11", bonjour="Jordans-iPhone")])
    rec = book["jordan_iphone"]
    assert rec["mac"] == "aa:bb:cc:dd:ee:11"
    prevs = [q["mac"] for q in rec.get("prev", [])]
    assert "aa:bb:cc:dd:ee:10" in prevs, f"old MAC dropped, wake would strand it: {rec}"


def test_freshest_mac_wins_when_several_match():
    _no_protection()
    book = {}
    pb.fw_identity_pass(book, [
        _host("aa:bb:cc:dd:ee:20", bonjour="Jordans-iPhone", age_d=5),
        _host("aa:bb:cc:dd:ee:21", bonjour="Jordans-iPhone", age_d=0),
    ])
    assert book["jordan_iphone"]["mac"] == "aa:bb:cc:dd:ee:21"


def test_stale_host_is_ignored():
    """Beyond FW_PIN_MAX_AGE_D a host is a ghost, not an identity."""
    _no_protection()
    book = {}
    pb.fw_identity_pass(book, [
        _host("aa:bb:cc:dd:ee:30", bonjour="Jordans-iPhone",
              age_d=pb.FW_PIN_MAX_AGE_D + 1),
    ])
    assert "jordan_iphone" not in book, book


def test_fresh_mdns_pin_outranks_redis_inference():
    """mDNS is a direct resolve; the redis pass must not fight a fresh one."""
    import time
    _no_protection()
    book = {}
    pb.pin_member(book, "jordan_iphone", "aa:bb:cc:dd:ee:40", "192.0.2.5",
                  "Jordan's iPhone", "mdns", when=time.time())
    pb.fw_identity_pass(book, [_host("aa:bb:cc:dd:ee:41", bonjour="Jordans-iPhone")])
    assert book["jordan_iphone"]["mac"] == "aa:bb:cc:dd:ee:40", (
        f"redis inference clobbered a fresh mDNS pin: {book}")


def test_fw_unreachable_changes_nothing():
    """hosts=None (ssh failed) must not erase or invent pins."""
    _no_protection()
    book = {"jordan_iphone": {"mac": "aa:bb:cc:dd:ee:50"}}
    assert pb.fw_identity_pass(book, None) == []
    assert book == {"jordan_iphone": {"mac": "aa:bb:cc:dd:ee:50"}}
    assert pb.fw_pool(book, {}, None) is None, "pool must keep previous state"


def test_rotated_macbook_pro_pins_dan_macbook():
    """2026-10-22 scar: Dan's MBP rotated to private MAC be:42:e0:00:0a:10
    (dhcpName 'Mac', bonjourName 'Dans-MacBook-Pro-M4-Max-128GB') and was
    auto-paused during curfew because phonebook only tracked iPhone/iPad."""
    _no_protection()
    book = {}
    pb.fw_identity_pass(book, [
        _host("be:42:e0:00:0a:10", dhcp="Mac",
              bonjour="Dans-MacBook-Pro-M4-Max-128GB"),
    ])
    assert book.get("dan_macbook", {}).get("mac") == "be:42:e0:00:0a:10", book


def test_esp_sensor_broadcasting_dans_macbook_is_refused():
    """ESP_307EA0 echoing a MacBook bonjourName must never pin as a MacBook."""
    _no_protection()
    book = {}
    pb.fw_identity_pass(book, [
        _host("40:f5:20:00:0a:10", dhcp="ESP_307EA0",
              bonjour="Dans-MacBook-Pro-M4-Max-128GB"),
    ])
    assert "dan_macbook" not in book, book


def test_jordans_macbook_air_pins_jordan_not_dan():
    """Jordans-Macbook-Air pins jordan_macbook and never dan_macbook."""
    _no_protection()
    book = {}
    pb.fw_identity_pass(book, [
        _host("0a:47:4c:00:0a:10", dhcp="Mac", bonjour="Jordans-Macbook-Air"),
    ])
    assert book.get("jordan_macbook", {}).get("mac") == "0a:47:4c:00:0a:10", book
    assert "dan_macbook" not in book, book


def test_env_with_sbin_guarantees_arp_and_route_reachability():
    """2026-11-13 scar: stripped launchd PATH crashed a secondary node on 'arp' and broke route."""
    env = pb._env_with_sbin({"PATH": "/opt/homebrew/bin:/usr/bin:/bin"})
    parts = env["PATH"].split(":")
    assert "/usr/sbin" in parts and "/sbin" in parts, env["PATH"]


def test_reexec_venv_is_loop_safe_and_selects_executable_venv():
    """2026-11-13 scar: /opt/homebrew/bin/python3 lost zeroconf on bump to 3.15.2."""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        fake_py = os.path.join(d, "python")
        open(fake_py, "w").write("#!/bin/sh\nexit 0\n")
        os.chmod(fake_py, 0o755)
        called = []
        orig_spec = pb.importlib.util.find_spec
        orig_execv = pb.os.execv
        saved_guard = os.environ.pop("_SANCTUM_PHONEBOOK_REEXEC", None)
        try:
            pb.importlib.util.find_spec = lambda name: None if name == "zeroconf" else True
            pb.os.execv = lambda path, args: called.append((path, args))
            pb._maybe_reexec_venv(argv=["report"], candidates=(fake_py,))
            assert len(called) == 1 and called[0][0] == fake_py, called
            assert called[0][1][-1] == "report", called
            # Guard env var is now set -> second call must be a no-op (no loop)
            pb._maybe_reexec_venv(argv=["report"], candidates=(fake_py,))
            assert len(called) == 1, called
        finally:
            pb.importlib.util.find_spec = orig_spec
            pb.os.execv = orig_execv
            if saved_guard is None:
                os.environ.pop("_SANCTUM_PHONEBOOK_REEXEC", None)
            else:
                os.environ["_SANCTUM_PHONEBOOK_REEXEC"] = saved_guard


def test_persist_mdns_seen_atomic_and_prunes_stale():
    """All LAN Bonjour adverts (including guests) persist atomically with 0664 perms."""
    import json, stat, tempfile, time
    now = time.time()
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "mdns-seen.json")
        json.dump({"hosts": {
            "aa:bb:cc:00:0a:a8": {"instance": "Old Guest", "ip": "192.0.2.99",
                                  "last_seen": now - 20 * 86400}
        }}, open(p, "w"))
        orig_mac = pb.mac_for_ip
        pb.mac_for_ip = lambda ip: "e6:38:46:00:0a:10" if ip == "192.0.2.101" else None
        pb._LAST_MDNS_META = {"Lucas's iPhone": "iPhone17,1"}
        try:
            res = pb.persist_mdns_seen({"Lucas's iPhone": "192.0.2.101"}, path=p, now=now)
        finally:
            pb.mac_for_ip = orig_mac
            pb._LAST_MDNS_META = {}
        assert res == {"192.0.2.101": "e6:38:46:00:0a:10"}, res
        doc = json.load(open(p))
        assert "aa:bb:cc:00:0a:a8" not in doc["hosts"], doc
        assert doc["hosts"]["e6:38:46:00:0a:10"]["instance"] == "Lucas's iPhone"
        assert doc["hosts"]["e6:38:46:00:0a:10"]["model"] == "iPhone17,1"
        assert stat.S_IMODE(os.stat(p).st_mode) == 0o664


def test_trim_log_bounds_in_place():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "columbo-phonebook.log")
        with open(p, "w") as f:
            for i in range(600):
                f.write(f"line-{i}\n")
        ino = os.stat(p).st_ino
        pb.trim_log(path=p, keep=50)
        lines = open(p).read().splitlines()
        assert len(lines) == 50 and lines[0] == "line-550" and lines[-1] == "line-599"
        assert os.stat(p).st_ino == ino, "trim_log replaced inode instead of truncating in place"


def test_ifscope_arp_an_and_home_subnet_preference():
    """2026-11-13 scar: dual-NIC haus stores ARP as `ifscope` (`arp -n <ip>`
    says `-- no entry`, breaking every mDNS pin since 2026-08), and multi-homed
    MBP advertises WireGuard 10.0.5.2 ahead of LAN 192.0.2.126."""
    assert pb._pick_best_lan_v4(["0.0.0.0", "127.0.0.1", "169.254.1.2"]) is None
    old_sub = os.environ.get("SANCTUM_LAN_SUBNET"); os.environ["SANCTUM_LAN_SUBNET"] = "192.0.2.0/24"
    try:
        assert pb._pick_best_lan_v4(["10.0.5.2", "192.0.2.126"]) == "192.0.2.126"
    finally:
        if old_sub is None: os.environ.pop("SANCTUM_LAN_SUBNET", None)
        else: os.environ["SANCTUM_LAN_SUBNET"] = old_sub
    arp_an = (
        "? (192.0.2.202) at a8:51:ab:00:0a:10 on en1 ifscope [ethernet]\n"
        "? (192.0.2.114) at a:47:4c:0:a:10 on en1 ifscope [ethernet]\n"
    )
    class R:
        def __init__(self, out):
            self.returncode, self.stdout, self.stderr = 0, out, ""
    orig = pb.sh
    pb.sh = lambda cmd, **_k: R(arp_an) if cmd == ["arp", "-an"] else R("192.0.2.114 -- no entry\n")
    try:
        assert pb.mac_for_ip("192.0.2.114") == "0a:47:4c:00:0a:10"
    finally:
        pb.sh = orig



if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        pb.member_protected_macs = _ORIG_PROT
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {e}")
    print(f"{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
