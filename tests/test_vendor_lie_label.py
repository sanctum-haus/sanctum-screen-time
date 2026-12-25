"""A vendor-proven Apple-word label is not painted back, and a screen's name
does not auto-enroll a private MAC. A private MAC (vendor unknown) whose name
is not a screen name still rotates onto its owner. Curfew enrollment stays."""
import asyncio
import json
import time


def _family(st):
    st._config = {
        "family": {"jordan": {"role": "child", "personal_devices": [
            {"name": "Jordan's iPhone", "mac": "00:00:00:00:0A:10"}]}},
        "screens": {"basement_appletv": {
            "name": "Basement Apple TV", "macs": ["02:00:00:00:0A:14"]}},
        "shared_devices": {},
    }


def test_vendor_lie_predicate(patched_module):
    st = patched_module
    assert st._vendor_label_lie("Den Room Apple TV", "Sonos, Inc.")
    assert not st._vendor_label_lie("Den Room Apple TV", "Apple, Inc.")
    assert not st._vendor_label_lie("Den Room Apple TV", "Unknown")
    assert not st._vendor_label_lie("Den Room Apple TV", "")
    assert not st._vendor_label_lie("Living Room Sonos", "Sonos, Inc.")


def test_reconcile_skips_a_vendor_lie_and_still_fixes_an_apple_nic(patched_module, monkeypatch):
    st = patched_module
    _family(st)
    renamed, canon = [], []

    async def _rename(_session, mac, name):
        renamed.append((mac, name))
        return True

    monkeypatch.setattr(st, "_bridge_rename_host", _rename)
    monkeypatch.setattr(st, "_set_columbo_override", lambda mac, name: canon.append((mac, name)))

    async def run():
        st._config["screens"]["basement_appletv"]["macs"] = ["F0:F6:C1:00:0A:10"]
        skipped = await st._reconcile_enrolled_labels(None, [{
            "mac": "F0:F6:C1:00:0A:10", "name": "Living Room Sonos",
            "macVendor": "Sonos, Inc.",
        }])
        # Unknown vendor is not a lie: the enrollment name is still forced.
        st._config["screens"]["basement_appletv"]["macs"].append("02:00:00:00:0A:13")
        forced = await st._reconcile_enrolled_labels(None, [{
            "mac": "02:00:00:00:0A:13", "name": "iPhone 0a13",
            "macVendor": "Unknown",
        }])
        return skipped, forced

    skipped, forced = asyncio.run(run())
    assert skipped == 0 and forced == 1
    assert renamed == [("02:00:00:00:0A:13", "Basement Apple TV")]
    assert canon == [("02:00:00:00:0A:13", "Basement Apple TV")]


def test_screen_name_does_not_promote_a_private_mac(patched_module, monkeypatch):
    st = patched_module
    _family(st)
    monkeypatch.setattr(st, "_phonebook_load", lambda: {})
    monkeypatch.setattr(st, "_aliases_for_mac", lambda _mac: ["Basement Apple TV"])
    saved = []
    monkeypatch.setattr(st, "_save_config", lambda: saved.append(1))
    st.FW_IDENTITY_PATH.write_text(json.dumps({
        "_generated": time.time(),
        "hosts": {"02:00:00:00:0a:13": {
            "cls": "iphone", "dhcp": "iPhone", "bonjour": "", "evidence": "dhcpName 'iPhone'"}},
    }))
    st._fw_identity_cache = {"mtime": None, "doc": None}

    promoted = asyncio.run(st._try_promote_columbo_personal_mac(
        None, "02:00:00:00:0A:13", "Basement Apple TV", vendor="Unknown"))
    devices = st._config["family"]["jordan"]["personal_devices"]
    assert promoted is False and saved == []
    assert [d["mac"] for d in devices] == ["00:00:00:00:0A:10"]


def test_real_rotated_phone_still_promotes(patched_module, monkeypatch):
    st = patched_module
    _family(st)
    monkeypatch.setattr(st, "_phonebook_load", lambda: {})
    monkeypatch.setattr(st, "_aliases_for_mac", lambda _mac: [])
    monkeypatch.setattr(st, "_save_config", lambda: None)
    st.FW_IDENTITY_PATH.write_text(json.dumps({
        "_generated": time.time(),
        "hosts": {"02:00:00:00:0a:10": {
            "cls": "iphone", "dhcp": "Jordans-iPhone", "bonjour": "Jordans-iPhone",
            "evidence": "dhcpName 'Jordans-iPhone'"}},
    }))
    st._fw_identity_cache = {"mtime": None, "doc": None}
    # 02:00 is private (0x02 & 0x02). A second private MAC advertising the same name.
    promoted = asyncio.run(st._try_promote_columbo_personal_mac(
        None, "02:00:00:00:0A:10", "Jordan's iPhone", vendor="Unknown"))
    macs = [d["mac"] for d in st._config["family"]["jordan"]["personal_devices"]]
    assert promoted is True and "02:00:00:00:0A:10" in macs
