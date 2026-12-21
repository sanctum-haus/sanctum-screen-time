"""End-to-end: a shared device joins the network and ends up correctly governed.

The unit tests prove each rule in isolation. This file drives the whole path a
real device takes — `_check_new_devices` (join + classify + enrol) followed by
`_enforce_curfews` (the tick that actually blocks) — because every bug this work
fixed lived in the SEAM between those two, not inside either:

  * the classifier said "gaming", and enrolment still filed the MAC under a
    target with a different schedule
  * the reconciler removed a duplicate, and the curfew tick still enforced the
    stale MAC set it had cached
  * a device was correctly identified, and the guest-quarantine branch paused
    it anyway because it ran before the identity branch

Each test therefore asserts on what reached the BOX (the block mocks), never on
an intermediate verdict.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import aiohttp
import pytest


CONSOLE_WIFI = "2C:54:91:00:0A:12"
CONSOLE_ETH = "2C:54:91:00:0A:10"     # silent twin, no hostname, two below
TV_MAC = "90:48:6C:00:0A:10"
PRINTER_MAC = "AA:BB:CC:00:0B:00"
STRANGER = "F6:2A:B9:00:0A:10"        # private MAC, genuinely unknown


def _host(mac, name="", vendor="", online=True, ip="192.0.2.50"):
    return {"mac": mac, "name": name, "macVendor": vendor,
            "online": online, "ip": ip}


@pytest.fixture
def haus(patched_module, monkeypatch):
    """A haus with one curfewed console screen and one child."""
    st = patched_module
    st._config["screens"] = {
        "xbox_one": {
            "name": "Xbox One (shared)",
            "macs": [CONSOLE_WIFI],
            "hostname_patterns": ["xboxone"],
            "schedule": {
                "weekday": {"curfew": "21:30", "wake": "10:00"},
                "weekend": {"curfew": "22:30", "wake": "10:00"},
                "holiday": {"curfew": "23:00", "wake": "10:00"},
            },
        },
    }
    st._config["shared_devices"] = {}
    st._config["oui_categories"] = {"gaming": ["2C:54:91"], "tv": ["90:48:6C"]}
    st._config["infrastructure_prefixes"] = []
    st._known_macs = {CONSOLE_WIFI}
    st._discovered_devices = {}
    st._guest_devices = {}
    st._blocked_screens = {}
    st._blocked_shared = {}
    monkeypatch.setattr(st, "_nudge_columbo", lambda *a, **k: None)
    monkeypatch.setattr(st, "_save_config", lambda: None)
    monkeypatch.setattr(st, "_remember_alias", lambda *a, **k: None)
    return st


def _mocks(st):
    """Patch every outbound primitive; return the ones we assert on."""
    block_mac = AsyncMock(return_value={"ok": True})
    apply_block = AsyncMock(side_effect=lambda s, macs, *a, **k:
                            [{"mac": m, "ok": True, "error": None} for m in macs])
    ctx = [
        patch.object(st, "_block_mac", new=block_mac),
        patch.object(st, "_unblock_mac", new=AsyncMock(return_value={"ok": True})),
        patch.object(st, "_apply_block_macs", new=apply_block),
        patch.object(st, "_apply_unblock_macs", new=apply_block),
        patch.object(st, "_block_services", new=AsyncMock(return_value={"ok": True})),
        patch.object(st, "_unblock_services", new=AsyncMock(return_value={"ok": True})),
        patch.object(st, "_notify_parents", new=AsyncMock()),
        patch.object(st, "_sonos_warning", new=AsyncMock()),
    ]
    return block_mac, apply_block, ctx


async def _join(st, ctx, hosts):
    for c in ctx:
        c.start()
    try:
        async with aiohttp.ClientSession() as session:
            await st._check_new_devices(session, hosts)
    finally:
        for c in ctx:
            c.stop()


async def _tick(st, ctx):
    for c in ctx:
        c.start()
    try:
        async with aiohttp.ClientSession() as session:
            await st._enforce_curfews(session)
    finally:
        for c in ctx:
            c.stop()


def _all_blocked(*mocks):
    """Every MAC that reached the box across the given mocks."""
    macs = set()
    for m in mocks:
        for call in m.await_args_list:
            for arg in call.args:
                if isinstance(arg, str) and arg.count(":") == 5:
                    macs.add(arg.upper())
                elif isinstance(arg, (list, set, tuple)):
                    macs.update(str(x).upper() for x in arg
                                if isinstance(x, str) and x.count(":") == 5)
    return macs


@pytest.mark.asyncio
class TestSharedDeviceLifecycle:

    async def test_console_second_nic_joins_and_is_governed_by_its_twins_screen(self, haus):
        """The headline case. The silent NIC must land in the SCREEN, so it
        inherits that screen's schedule — not in shared_devices, which follows
        a different one. Asserted on config AND on what the curfew tick blocks."""
        st = haus
        _bm, _ab, ctx = _mocks(st)
        await _join(st, ctx, [_host(CONSOLE_ETH, "", "Microsoft Corporation")])

        assert CONSOLE_ETH in {m.upper() for m in st._config["screens"]["xbox_one"]["macs"]}
        assert st._config["shared_devices"] == {}, \
            "the second NIC must not become its own shared device"

        # And it is actually enforced: force the screen into curfew and tick.
        block_mac, apply_block, ctx = _mocks(st)
        with patch.object(st, "_is_curfew_active", return_value=True):
            await _tick(st, ctx)
        blocked = _all_blocked(block_mac, apply_block)
        assert {CONSOLE_WIFI, CONSOLE_ETH} <= blocked, \
            f"both cards must be blocked at curfew; got {blocked}"

    async def test_console_second_nic_joining_mid_curfew_is_shut_immediately(self, haus):
        """Joining after the screen is already blocked must not wait for the
        next onset — that window is exactly when a kid switches cable."""
        st = haus
        st._blocked_screens["xbox_one"] = True
        block_mac, _ab, ctx = _mocks(st)
        with patch.object(st, "_target_curfew_active", return_value=True):
            await _join(st, ctx, [_host(CONSOLE_ETH, "", "Microsoft Corporation")])
        assert CONSOLE_ETH in _all_blocked(block_mac)

    async def test_nameless_family_tv_is_not_guest_quarantined_during_curfew(self, haus):
        """An unrecognised device seen during curfew is MAC-paused as a
        presumed friend's phone. A family TV that advertises no name used to
        land there — blocked, with a critical alert to a parent, every night."""
        st = haus
        block_mac, _ab, ctx = _mocks(st)
        with patch.object(st, "_is_any_child_curfew_active", return_value=True):
            await _join(st, ctx, [_host(TV_MAC, "", "TCL")])
        assert TV_MAC not in _all_blocked(block_mac), "family TV was quarantined"
        assert TV_MAC not in st._guest_devices

    async def test_printer_is_identified_not_quarantined(self, haus):
        """Its vendor is the Wi-Fi module maker, so only the NAME identifies it."""
        st = haus
        block_mac, _ab, ctx = _mocks(st)
        with patch.object(st, "_is_any_child_curfew_active", return_value=True):
            await _join(st, ctx,
                        [_host(PRINTER_MAC, "Brother MFC-L8900CDW",
                               "CLOUD NETWORK TECHNOLOGY")])
        assert PRINTER_MAC not in _all_blocked(block_mac)
        assert PRINTER_MAC not in st._guest_devices

    async def test_a_real_stranger_is_still_quarantined_during_curfew(self, haus):
        """The counterweight. Widening identity must not blunt the backstop —
        if this stops firing, the whole guest-pause protection is gone and the
        other tests here would still pass."""
        st = haus
        block_mac, _ab, ctx = _mocks(st)
        with patch.object(st, "_is_any_child_curfew_active", return_value=True):
            await _join(st, ctx, [_host(STRANGER, "", "")])
        assert STRANGER in _all_blocked(block_mac), \
            "an unidentifiable device during curfew must still be paused"

    async def test_duplicate_shared_entry_is_reconciled_before_enforcement(self, haus):
        """A MAC in both targets made columbo refuse to pin the console at all.
        The reconciler must resolve it in favour of the screen, and the tick
        must then enforce from the deduped tree."""
        st = haus
        st._config["shared_devices"] = {
            "xbox_dup": {"name": "Xbox One", "mac": CONSOLE_WIFI}}
        dropped = st._dedupe_shared_against_screens(save=False)
        assert dropped and dropped[0][3] == "duplicate"
        assert st._config["shared_devices"] == {}

        block_mac, apply_block, ctx = _mocks(st)
        with patch.object(st, "_is_curfew_active", return_value=True):
            await _tick(st, ctx)
        assert CONSOLE_WIFI in _all_blocked(block_mac, apply_block)
