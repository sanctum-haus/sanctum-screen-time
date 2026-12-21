"""Tests for Columbo + Firewalla + screen-time rotating/private MAC adaptation."""
from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
COLUMBO_BIN = REPO / "deployed"  # hermetic: never read live host ~/.sanctum/bin / "columbo"


def _load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_phonebook_write_identity_adds_ua_lead_without_polluting_cls(tmp_path):
    pb = _load_mod("pb_adapt", REPO / "deployed" / "columbo-phonebook.py")
    out = tmp_path / "fw-identity.json"
    detect_ios = json.dumps({"ua": {"brand": "Apple", "os": "iOS"}, "brand": "Apple", "os": "iOS"})
    hosts = [
        {
            "mac": "fa:8c:d9:00:0a:10", "ip": "192.0.2.151", "bname": "", "name": "",
            "dhcp": "", "bonjour": "", "last": 1796405701.0, "vendor": "Unknown",
            "detect": detect_ios,
        },
        {
            "mac": "e8:c1:d7:00:0a:10", "ip": "192.0.2.250", "bname": "", "name": "Somneo",
            "dhcp": "Somneo", "bonjour": "", "last": 1796405701.0, "vendor": "Philips",
            "detect": "",
        },
    ]
    assert pb.write_identity(hosts, path=str(out), now=1796405710.0) is True
    doc = json.loads(out.read_text())
    priv = doc["hosts"]["fa:8c:d9:00:0a:10"]
    assert priv["cls"] == "", "detect UA must NEVER populate self-advertised cls"
    assert priv["ua_lead"] == "Apple iOS (user-agent)"
    assert priv["private"] is True
    somneo = doc["hosts"]["e8:c1:d7:00:0a:10"]
    assert somneo["private"] is False
    assert somneo["ua_lead"] == ""


def test_phonebook_fw_hosts_parses_8_fields_and_legacy_7_fields(monkeypatch):
    pb = _load_mod("pb_adapt2", REPO / "deployed" / "columbo-phonebook.py")
    detect_json = json.dumps({"brand": "Apple", "os": "iOS"})
    fake_stdout = (
        f"FA:8C:D9:00:0A:10|192.0.2.151^^^^^1796405701^Unknown^{detect_json}^\n"
        f"E8:C1:D7:00:0A:10|192.0.2.250^^Somneo^Somneo^^1796405701^Philips^\n"
    )

    class _R:
        returncode = 0
        stdout = fake_stdout
        stderr = ""

    monkeypatch.setattr(pb, "sh", lambda *a, **k: _R())
    hosts = pb.fw_hosts()
    assert len(hosts) == 2
    by_mac = {h["mac"]: h for h in hosts}
    assert by_mac["fa:8c:d9:00:0a:10"]["detect"] == detect_json
    assert by_mac["e8:c1:d7:00:0a:10"]["detect"] == ""


def test_columbo_correlate_containment_identifies_intermittent_device(tmp_path):
    corr_path = COLUMBO_BIN / "columbo-correlate.py"
    if not corr_path.exists():
        pytest.skip("columbo-correlate.py not installed on this host")
    cc = _load_mod("cc_adapt", corr_path)
    now = 1_800_000_000.0
    snaps = []
    for i in range(100):
        macs = set()
        if i < 80:
            macs.add("7a:87:ac:00:0a:10")
        if i < 60:
            macs.add("c4:c1:7d:00:0a:10")
        if i < 40:
            macs.add("f8:10:93:00:0a:10")
        if 68 <= i < 80:
            macs.add("fa:8c:d9:00:0a:10")
        snaps.append((now - (100 - i) * 600, macs))

    phones = {
        "taylor": {"7a:87:ac:00:0a:10"},
        "dan": {"c4:c1:7d:00:0a:10"},
        "jordan": {"f8:10:93:00:0a:10"},
    }
    doc = cc.compute_correlations(snaps, phones, min_snaps=6, now=now)
    rec = doc["hosts"]["fa:8c:d9:00:0a:10"]
    assert rec["snaps"] == 12
    assert rec["top_owner"] == "taylor"
    assert rec["top_rate"] == 1.0
    assert rec["jordan_rate"] == 0.0
    assert "AC 100%" in rec["summary"]
    assert "Jordan 0%" in rec["summary"]

    pres = tmp_path / "pres.jsonl"
    pres.write_text("".join(json.dumps({"ts": ts, "online": sorted(m)}) + "\n" for ts, m in snaps))
    pb_file = tmp_path / "phonebook.json"
    pb_file.write_text(json.dumps({
        "taylor_iphone": {"mac": "7a:87:ac:00:0a:10"},
        "dan_iphone": {"mac": "c4:c1:7d:00:0a:10"},
        "jordan_iphone": {"mac": "f8:10:93:00:0a:10"},
    }))
    out = tmp_path / "columbo-correlations.json"
    cc.write_correlations(
        path=str(out), pres_path=str(pres), phonebook_path=str(pb_file),
        devices_yaml=str(tmp_path / "missing.yaml"), now=now,
    )
    assert out.exists()
    assert (os.stat(out).st_mode & 0o777) == 0o664


def test_columbo_groups_quarantine_promotion_rules():
    cg = _load_mod("cg_adapt", REPO / "deployed" / "columbo-groups.py")

    somneo = {"mac": "e8:c1:d7:00:0a:10", "dhcpName": "Somneo", "macVendor": "Philips", "detect": ""}
    grp, _ident, _owner, src = cg.resolve_one(somneo, {"e8:c1:d7:00:0a:10": "Somneo"})
    assert grp == "IoT"
    assert cg.can_promote_from_quarantine(somneo, grp, src) is True

    sonos = {"mac": "74:ca:60:00:0a:10", "dhcpName": "", "bonjourName": "Dining Room Sonos", "macVendor": "Sonos, Inc.", "detect": ""}
    grp, _ident, _owner, src = cg.resolve_one(sonos, {})
    assert grp == "IoT"
    assert cg.can_promote_from_quarantine(sonos, grp, src) is True

    watch = {
        "mac": "02:7e:54:00:0a:10", "dhcpName": "Watch", "macVendor": "Unknown",
        "detect": json.dumps({"brand": "Apple", "os": "iOS", "type": "wearable"}),
    }
    grp, _ident, _owner, src = cg.resolve_one(watch, {})
    assert grp == "Wearables"
    assert cg.can_promote_from_quarantine(watch, grp, src) is True

    spoof_watch = {
        "mac": "f6:2a:b9:00:0a:10", "dhcpName": "Watch", "macVendor": "Unknown",
        "detect": json.dumps({"brand": "Meta", "os": "Android"}),
    }
    assert cg.can_promote_from_quarantine(spoof_watch, "Wearables", "class") is False

    silent = {
        "mac": "fa:8c:d9:00:0a:10", "dhcpName": "", "bonjourName": "", "macVendor": "Unknown",
        "detect": json.dumps({"brand": "Apple", "os": "iOS"}),
    }
    grp, _ident, _owner, src = cg.resolve_one(silent, {})
    assert grp == "Review"
    assert cg.can_promote_from_quarantine(silent, grp, src) is False


def _setup_curfew_env(st, monkeypatch, tags=None):
    st._config = {
        "family": {
            "jordan": {"role": "child", "schedule": {"weekday": {"curfew": "21:30", "wake": "16:00"}}},
            "dan": {"role": "parent", "personal_devices": []},
            "taylor": {"role": "parent", "personal_devices": []},
        },
        "screens": {},
        "shared_devices": {},
        "guest_rules": {"enabled": True, "auto_apply_curfew": True},
    }
    st._known_macs = set()
    st._guest_devices = {}
    st._discovered_devices = {}
    st._blocked_screens = set()
    st._curfew_edge = {"was_active": False}
    st._stranger_alert_cache = {}
    st._fw_tags_cache = {
        "ts": time.time(),
        "last_attempt": time.time(),
        "id_to_name": tags if tags is not None else {
            "17": "TV", "18": "Quarantine", "19": "Console", "20": "Parents",
            "26": "IoT", "28": "Kids", "29": "Parents", "30": "Guests",
            "31": "Infra", "34": "Wearables",
        },
    }
    monkeypatch.setattr(st, "_is_any_child_curfew_active", lambda: True)
    monkeypatch.setattr(st, "_phonebook_load", lambda: {"_screens": {}})
    monkeypatch.setattr(st, "_phonebook_screen_macs", lambda key: set())
    monkeypatch.setattr(st, "_persist_guest", lambda mac, info: None)
    monkeypatch.setattr(st, "_persist_remove_guest", lambda mac: None)
    monkeypatch.setattr(st, "_reconcile_known_identity_names", lambda hosts: None)


@pytest.mark.asyncio
async def test_fw_exempt_group_skips_pause_and_unblocks_existing_guest(patched_module, monkeypatch):
    st = patched_module
    _setup_curfew_env(st, monkeypatch)
    mac = "FA:8C:D9:00:0A:10"
    st._discovered_devices[mac] = {
        "mac": mac, "name": "Unknown (DA:3F:73)", "ip": "192.0.2.151",
        "category": "unknown", "online": False, "auto_assigned": False,
    }
    st._known_macs.add(mac)
    st._guest_devices[mac] = {
        "name": "Unknown (DA:3F:73)", "ip": "192.0.2.151",
        "auto_paused_curfew": True, "parent_approved": False,
    }

    blocked, unblocked, notifies = [], [], []
    async def _blk(sess, m, reason="curfew", target=None):
        blocked.append(m); return {"ok": True}
    async def _unblk(sess, m, reason=""):
        unblocked.append((m, reason)); return {"ok": True}
    async def _not(sess, title, msg, severity="info"):
        notifies.append((title, msg, severity)); return True

    monkeypatch.setattr(st, "_block_mac", _blk)
    monkeypatch.setattr(st, "_unblock_mac", _unblk)
    monkeypatch.setattr(st, "_notify_parents", _not)

    hosts = [{"mac": mac, "name": "", "ip": "192.0.2.151", "online": True, "policy": {"tags": ["20"]}}]
    await st._check_new_devices(session=None, hosts=hosts)

    assert blocked == [], "Firewalla group AC must not be stranger-paused"
    assert len(unblocked) == 1 and unblocked[0][0] == mac
    assert "Parents" in unblocked[0][1]
    assert mac not in st._guest_devices
    assert notifies == []


@pytest.mark.asyncio
@pytest.mark.parametrize("tags", [
    ["18"], ["18", "20"], ["28"], ["20", "28"], ["30"], ["19"], [],
])
async def test_fw_non_exempt_or_quarantined_tags_stay_enforced(patched_module, monkeypatch, tags):
    st = patched_module
    _setup_curfew_env(st, monkeypatch)
    mac = "FA:8C:D9:00:0A:10"
    st._discovered_devices[mac] = {
        "mac": mac, "name": "Unknown (DA:3F:73)", "ip": "192.0.2.151",
        "category": "unknown", "online": False, "auto_assigned": False,
    }
    st._known_macs.add(mac)

    monkeypatch.setattr(st, "_fw_identity", lambda: ({
        mac.lower(): {"cls": "", "ua_lead": "Apple iOS (user-agent)", "private": True}
    }, 5.0))
    monkeypatch.setattr(st, "_columbo_correlations", lambda: ({
        mac.lower(): {"summary": "co-present w/ AC 98% (Jordan 15%, n=120)"}
    }, 5.0))

    blocked, notifies = [], []
    async def _blk(sess, m, reason="curfew", target=None):
        blocked.append(m); return {"ok": True}
    async def _not(sess, title, msg, severity="info"):
        notifies.append((title, msg, severity)); return True

    monkeypatch.setattr(st, "_block_mac", _blk)
    monkeypatch.setattr(st, "_notify_parents", _not)

    hosts = [{"mac": mac, "name": "", "ip": "192.0.2.151", "online": True, "policy": {"tags": tags}}]
    await st._check_new_devices(session=None, hosts=hosts)

    assert blocked == [mac], f"tags={tags} must remain fail-closed and be paused"
    assert len(notifies) == 1
    assert notifies[0][2] == "warn"
    assert "Apple iOS (user-agent)" in notifies[0][1]
    assert "co-present w/ AC 98%" in notifies[0][1]


@pytest.mark.asyncio
async def test_repeat_rejoin_still_pauses_but_mutes_alert_to_info(patched_module, monkeypatch):
    st = patched_module
    _setup_curfew_env(st, monkeypatch)
    mac = "FA:8C:D9:00:0A:10"
    st._discovered_devices[mac] = {
        "mac": mac, "name": "Unknown (DA:3F:73)", "ip": "192.0.2.151",
        "category": "unknown", "online": False, "auto_assigned": False,
    }
    st._known_macs.add(mac)

    blocked, notifies = [], []
    async def _blk(sess, m, reason="curfew", target=None):
        blocked.append(m); return {"ok": True}
    async def _not(sess, title, msg, severity="info"):
        notifies.append((title, msg, severity)); return True

    monkeypatch.setattr(st, "_block_mac", _blk)
    monkeypatch.setattr(st, "_notify_parents", _not)

    host_on = [{"mac": mac, "name": "", "ip": "192.0.2.151", "online": True, "policy": {"tags": ["18"]}}]
    host_off = [{"mac": mac, "name": "", "ip": "192.0.2.151", "online": False, "policy": {"tags": ["18"]}}]

    await st._check_new_devices(session=None, hosts=host_on)
    assert len(blocked) == 1
    assert notifies[0][2] == "warn"

    st._guest_devices.clear()
    await st._check_new_devices(session=None, hosts=host_off)

    await st._check_new_devices(session=None, hosts=host_on)
    assert len(blocked) == 2
    assert notifies[1][2] == "info"


@pytest.mark.asyncio
async def test_pause_failure_always_pages_critical(patched_module, monkeypatch):
    st = patched_module
    _setup_curfew_env(st, monkeypatch)
    mac = "FA:8C:D9:00:0A:10"
    st._discovered_devices[mac] = {
        "mac": mac, "name": "Unknown (DA:3F:73)", "ip": "192.0.2.151",
        "category": "unknown", "online": False, "auto_assigned": False,
    }
    st._known_macs.add(mac)

    notifies = []
    async def _blk_fail(sess, m, reason="curfew", target=None):
        return None
    async def _not(sess, title, msg, severity="info"):
        notifies.append((title, msg, severity)); return True

    monkeypatch.setattr(st, "_block_mac", _blk_fail)
    monkeypatch.setattr(st, "_notify_parents", _not)

    hosts = [{"mac": mac, "name": "", "ip": "192.0.2.151", "online": True, "policy": {"tags": ["18"]}}]
    await st._check_new_devices(session=None, hosts=hosts)
    assert len(notifies) == 1
    assert "FAILED" in notifies[0][0]
    assert notifies[0][2] == "critical"


@pytest.mark.asyncio
async def test_new_unnamed_private_mac_pauses_immediately_defers_alert_and_cancels_on_columbo_pin(
    patched_module, monkeypatch, tmp_path
):
    st = patched_module
    _setup_curfew_env(st, monkeypatch)
    fake_script = tmp_path / "phonebook.py"
    fake_script.write_text("#!/usr/bin/env python3\n")
    monkeypatch.setattr(st, "COLUMBO_SCRIPT", fake_script)
    monkeypatch.setattr(st, "_nudge_columbo", lambda reason: True)
    monkeypatch.setattr(st, "_save_config", lambda: None)

    mac = "BE:42:E0:00:0A:10"
    blocked, unblocked, notifies = [], [], []
    async def _blk(sess, m, reason="curfew", target=None):
        blocked.append(m); return {"ok": True}
    async def _unblk(sess, m, reason=""):
        unblocked.append(m); return {"ok": True}
    async def _not(sess, title, msg, severity="info"):
        notifies.append((title, msg, severity)); return True

    monkeypatch.setattr(st, "_block_mac", _blk)
    monkeypatch.setattr(st, "_unblock_mac", _unblk)
    monkeypatch.setattr(st, "_notify_parents", _not)

    hosts = [{"mac": mac, "name": "", "ip": "192.0.2.108", "online": True, "policy": {"tags": ["18"]}}]
    await st._check_new_devices(session=None, hosts=hosts)
    assert blocked == [mac], "must fail-closed pause immediately on tick 1"
    assert notifies == [], "parent alert held during Columbo grace window"
    assert "pending_curfew_alert" in st._discovered_devices[mac]

    monkeypatch.setattr(st, "_phonebook_load", lambda: {
        "_screens": {},
        "dan_macbook": {"mac": mac.lower(), "name": "Dans-MacBook-Pro", "last_confirmed": time.time()},
    })
    await st._check_new_devices(session=None, hosts=hosts)
    assert unblocked == [mac]
    assert notifies == [], "resolved family rotation must emit zero stranger alerts"
    assert mac not in st._discovered_devices


@pytest.mark.asyncio
async def test_deferred_alert_flushes_after_columbo_grace_expires(patched_module, monkeypatch, tmp_path):
    st = patched_module
    _setup_curfew_env(st, monkeypatch)
    fake_script = tmp_path / "phonebook.py"
    fake_script.write_text("#!/usr/bin/env python3\n")
    monkeypatch.setattr(st, "COLUMBO_SCRIPT", fake_script)
    monkeypatch.setattr(st, "_nudge_columbo", lambda reason: True)

    mac = "FA:8C:D9:00:0A:10"
    blocked, notifies = [], []
    async def _blk(sess, m, reason="curfew", target=None):
        blocked.append(m); return {"ok": True}
    async def _not(sess, title, msg, severity="info"):
        notifies.append((title, msg, severity)); return True

    monkeypatch.setattr(st, "_block_mac", _blk)
    monkeypatch.setattr(st, "_notify_parents", _not)

    hosts = [{"mac": mac, "name": "", "ip": "192.0.2.151", "online": True, "policy": {"tags": ["18"]}}]
    await st._check_new_devices(session=None, hosts=hosts)
    assert blocked == [mac]
    assert notifies == []

    st._discovered_devices[mac]["pending_curfew_alert"]["until"] = time.time() - 1
    monkeypatch.setattr(st, "_fw_identity", lambda: ({
        mac.lower(): {"cls": "", "ua_lead": "Apple iOS (user-agent)", "private": True}
    }, 2.0))
    await st._check_new_devices(session=None, hosts=hosts)
    assert len(notifies) == 1
    assert notifies[0][2] == "warn"
    assert "Apple iOS (user-agent)" in notifies[0][1]


def test_intended_blocked_macs_includes_guest_auto_paused(patched_module):
    st = patched_module
    st._blocked_screens = set()
    st._blocked_shared = False
    st._blocked_personal = set()
    st._manual_blocks = {}
    st._discovered_devices = {}
    st._guest_devices = {
        "FA:8C:D9:00:0A:10": {"auto_paused_curfew": True},
        "AA:BB:CC:DD:EE:FF": {"auto_paused_curfew": False},
    }
    intended = st._intended_blocked_macs()
    assert "FA:8C:D9:00:0A:10" in intended
    assert "AA:BB:CC:DD:EE:FF" not in intended
