"""Unknown device rejoin-during-curfew auto-pause (2026-08-04 Quest gap).

A previously-seen unknown that is offline at curfew-start (misses the rising-
edge sweep) and comes online later the same night must still be MAC-paused.
First-discovery only fires once; discovery_log restore puts the MAC in
_known_macs so the join path is skipped without the online-edge guard.
"""
from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_unknown_rejoin_during_curfew_is_paused(patched_module, monkeypatch):
    st = patched_module
    st._config = {
        "family": {
            "jordan": {
                "role": "child",
                "schedule": {
                    "holiday": {"curfew": "23:00", "wake": "09:00"},
                },
            },
            "dan": {"role": "parent", "personal_devices": []},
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

    mac = "F6:2A:B9:00:0A:10"
    # Simulate discovery_log restore: previously seen, currently offline.
    st._discovered_devices[mac] = {
        "mac": mac,
        "name": "Unknown-6a7d",
        "ip": "192.0.2.187",
        "category": "unknown",
        "manufacturer": "Unknown",
        "first_seen": "2026-04-30T22:33:30",
        "last_seen": "2026-08-03T22:34:40",
        "online": False,
        "auto_assigned": False,
    }
    st._known_macs.add(mac)  # restore puts it in _known_macs

    monkeypatch.setattr(st, "_is_any_child_curfew_active", lambda: True)
    monkeypatch.setattr(st, "_phonebook_load", lambda: {"_screens": {}})
    monkeypatch.setattr(st, "_phonebook_screen_macs", lambda key: set())
    monkeypatch.setattr(st, "_persist_guest", lambda mac, info: None)
    monkeypatch.setattr(st, "_reconcile_known_identity_names", lambda hosts: None)

    blocked = []

    async def _fake_block(session, m, reason="curfew", target=None):
        blocked.append((m.upper(), reason))
        return {"ok": True}

    notifies = []

    async def _fake_notify(session, title, msg, severity="info"):
        notifies.append((title, severity))

    monkeypatch.setattr(st, "_block_mac", _fake_block)
    monkeypatch.setattr(st, "_notify_parents", _fake_notify)

    hosts = [{
        "mac": mac,
        "name": "Unknown-6a7d",
        "ip": "192.0.2.187",
        "online": True,
        "macVendor": "Unknown",
    }]

    await st._check_new_devices(session=None, hosts=hosts)

    assert blocked, "expected MAC pause on offline→online during curfew"
    assert blocked[0][0] == mac
    assert "rejoin" in blocked[0][1]
    assert st._guest_devices[mac]["auto_paused_curfew"] is True
    assert st._discovered_devices[mac]["online"] is True
    assert any("PAUSED" in t for t, _ in notifies)


@pytest.mark.asyncio
async def test_unknown_stays_online_no_re_pause_after_parent_unpause(
    patched_module, monkeypatch
):
    """Parent unpaused mid-curfew + device stays online → no re-pause."""
    st = patched_module
    st._config = {
        "family": {"jordan": {"role": "child"}},
        "screens": {},
        "shared_devices": {},
        "guest_rules": {"enabled": True, "auto_apply_curfew": True},
    }
    mac = "F6:2A:B9:00:0A:10"
    st._discovered_devices = {
        mac: {
            "mac": mac,
            "name": "Unknown-6a7d",
            "ip": "192.0.2.187",
            "category": "unknown",
            "online": True,  # already online — no rising edge
            "first_seen": "2026-04-30T22:33:30",
            "last_seen": "2026-08-03T23:30:00",
            "auto_assigned": False,
        }
    }
    st._known_macs = {mac}
    st._guest_devices = {
        mac: {
            "name": "Unknown-6a7d",
            "auto_paused_curfew": False,
            "parent_approved": True,  # parent OK'd it
            "first_seen": "2026-08-03T23:16:00",
            "last_seen": "2026-08-03T23:30:00",
        }
    }

    monkeypatch.setattr(st, "_is_any_child_curfew_active", lambda: True)
    monkeypatch.setattr(st, "_phonebook_load", lambda: {"_screens": {}})
    monkeypatch.setattr(st, "_phonebook_screen_macs", lambda key: set())
    monkeypatch.setattr(st, "_reconcile_known_identity_names", lambda hosts: None)

    blocked = []

    async def _fake_block(session, m, reason="curfew", target=None):
        blocked.append(m)
        return {"ok": True}

    monkeypatch.setattr(st, "_block_mac", _fake_block)
    monkeypatch.setattr(st, "_notify_parents", lambda *a, **k: None)
    monkeypatch.setattr(st, "_persist_guest", lambda *a, **k: None)

    await st._check_new_devices(
        session=None,
        hosts=[{"mac": mac, "name": "Unknown-6a7d", "ip": "192.0.2.187", "online": True}],
    )
    assert blocked == []


def test_realitydevice_classifies_as_apple_vision_pro_not_meta_quest(patched_module):
    st = patched_module
    cat, manu = st._classify_mac("6E:82:47:00:0A:10", "RealityDevice", "")
    assert cat == "apple_device"
    assert "Vision" in manu or "Apple" in manu
    cat2, _ = st._classify_mac("AA:BB:CC:DD:EE:FF", "jordans-quest", "")
    assert cat2 == "vr"


@pytest.mark.asyncio
async def test_columbo_pinned_dan_macbook_not_paused_on_curfew_rejoin(
    patched_module, monkeypatch
):
    """2026-10-22 scar: Dan's MBP (BE:42:E0:00:0A:10) joined with empty name on
    first poll (landed in _discovered_devices as unknown), then Columbo pinned
    dan_macbook in phonebook.json. On curfew rejoin it must be promoted to
    family.dan.personal_devices and NEVER paused as a stranger."""
    import time

    st = patched_module
    mac = "BE:42:E0:00:0A:10"
    st._config = {
        "family": {
            "jordan": {"role": "child", "schedule": {"holiday": {"curfew": "23:00", "wake": "09:00"}}},
            "dan": {
                "role": "parent",
                "personal_devices": [
                    {"name": "Dan's MacBook Pro M4 Max 128GB (private)", "mac": "06:40:F7:00:0A:10"}
                ],
            },
        },
        "screens": {},
        "shared_devices": {},
        "guest_rules": {"enabled": True, "auto_apply_curfew": True},
    }
    st._discovered_devices = {
        mac: {
            "mac": mac,
            "name": "",
            "ip": "192.0.2.108",
            "category": "unknown",
            "online": False,
            "first_seen": "2026-10-05T18:44:06",
            "last_seen": "2026-10-05T18:44:06",
            "auto_assigned": False,
        }
    }
    st._known_macs = {mac, "06:40:F7:00:0A:10"}
    st._guest_devices = {}

    monkeypatch.setattr(st, "_is_any_child_curfew_active", lambda: True)
    monkeypatch.setattr(
        st,
        "_phonebook_load",
        lambda: {
            "_screens": {},
            "dan_macbook": {
                "mac": mac.lower(),
                "name": "Dans-MacBook-Pro-M4-Max-128GB",
                "last_confirmed": time.time(),
            },
        },
    )
    monkeypatch.setattr(st, "_phonebook_screen_macs", lambda key: set())
    monkeypatch.setattr(st, "_save_config", lambda: None)
    monkeypatch.setattr(st, "_reconcile_known_identity_names", lambda hosts: None)

    blocked = []

    async def _fake_block(session, m, reason="curfew", target=None):
        blocked.append(m)
        return {"ok": True}

    monkeypatch.setattr(st, "_block_mac", _fake_block)

    await st._check_new_devices(
        session=None,
        hosts=[{"mac": mac, "name": "Dan's MacBook Pro M4 Max 128GB", "ip": "192.0.2.108", "online": True}],
    )
    assert blocked == [], "Columbo-pinned parent MacBook must never be stranger-paused"
    assert mac not in st._discovered_devices
    assert any(d["mac"] == mac for d in st._config["family"]["dan"]["personal_devices"])


@pytest.mark.asyncio
async def test_columbo_fw_identity_promotes_delayed_bonjour_mbp_and_never_pauses(
    patched_module, monkeypatch
):
    """Delayed Bonjour via fw-identity.json (cls='mac') promotes Dan's MBP out of
    _discovered_devices without pausing, while a spoofed console (cls='') is still paused."""
    st = patched_module
    mbp_mac = "BE:42:E0:00:0A:10"
    spoof_mac = "F6:2A:B9:00:0A:10"
    st._config = {
        "family": {
            "jordan": {"role": "child", "schedule": {"holiday": {"curfew": "23:00", "wake": "09:00"}}},
            "dan": {
                "role": "parent",
                "personal_devices": [
                    {"name": "Dan's MacBook Pro M4 Max 128GB", "mac": "06:40:F7:00:0A:10"}
                ],
            },
        },
        "screens": {},
        "shared_devices": {},
        "guest_rules": {"enabled": True, "auto_apply_curfew": True},
    }
    st._discovered_devices = {
        mbp_mac: {"mac": mbp_mac, "name": "", "ip": "192.0.2.108", "category": "unknown", "online": False},
        spoof_mac: {"mac": spoof_mac, "name": "", "ip": "192.0.2.187", "category": "unknown", "online": False},
    }
    st._known_macs = {mbp_mac, spoof_mac, "06:40:F7:00:0A:10"}
    st._guest_devices = {}

    monkeypatch.setattr(st, "_is_any_child_curfew_active", lambda: True)
    monkeypatch.setattr(st, "_phonebook_load", lambda: {"_screens": {}})
    monkeypatch.setattr(st, "_phonebook_screen_macs", lambda key: set())
    monkeypatch.setattr(
        st,
        "_fw_identity",
        lambda: (
            {
                mbp_mac.lower(): {
                    "cls": "mac",
                    "bonjour": "Dans-MacBook-Pro-M4-Max-128GB",
                    "dhcp": "Mac",
                },
                spoof_mac.lower(): {
                    "cls": "",
                    "bonjour": "",
                    "dhcp": "Quest",
                },
            },
            10.0,
        ),
    )
    monkeypatch.setattr(st, "_save_config", lambda: None)
    monkeypatch.setattr(st, "_persist_guest", lambda *a: None)
    monkeypatch.setattr(st, "_reconcile_known_identity_names", lambda hosts: None)

    blocked = []

    async def _fake_block(session, m, reason="curfew", target=None):
        blocked.append(m.upper())
        return {"ok": True}

    async def _fake_notify(*a, **k):
        return True

    monkeypatch.setattr(st, "_block_mac", _fake_block)
    monkeypatch.setattr(st, "_notify_parents", _fake_notify)

    await st._check_new_devices(
        session=None,
        hosts=[
            {"mac": mbp_mac, "name": "Dan's MacBook Pro M4 Max 128GB", "ip": "192.0.2.108", "online": True},
            {"mac": spoof_mac, "name": "Dan's MacBook Pro M4 Max 128GB", "ip": "192.0.2.187", "online": True},
        ],
    )
    assert blocked == [spoof_mac], "real MBP must be promoted; spoofed Quest without cls='mac' must be paused"
    assert mbp_mac not in st._discovered_devices
    assert any(d["mac"] == mbp_mac for d in st._config["family"]["dan"]["personal_devices"])

