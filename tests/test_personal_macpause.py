"""Network MAC-pause for personal devices (phones/iPads).

Doctrine (2026-08-05): for children, network Wi-Fi curfew is the **floor**;
Apple Screen Time is an **extra** layer (cellular + offline apps). Default
for ``role: child`` is macpause ON. Opt out with ``enforce_personal: off``.

These tests pin the contract:
  * default ON for children — every personal device (+ phone_mac) is enforced,
  * explicit ``enforce_personal: off`` returns nothing,
  * per-device `enforce: macpause` enforces just that one when child is off,
  * per-device `enforce: off` excludes one when child is on,
  * screen MACs are never returned (mis-set phone_mac guard),
  * blocked at curfew via `_apply_block_macs`, unblocked at wake,
  * fail-closed: a partial block failure does NOT mark the child blocked.
"""
import aiohttp
import pytest
from unittest.mock import AsyncMock, patch

JORDAN_MACS = {"AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"}


def _enable_child(st, member="jordan"):
    st._config["family"][member]["enforce_personal"] = "macpause"


def _blocked_macs(mock):
    """Union of the `macs` (2nd positional) arg across all awaited calls."""
    macs = set()
    for call in mock.await_args_list:
        macs.update(call.args[1])
    return macs


# ── Pure helper: which MACs are opted in ──────────────────────────────


class TestPersonalEnforceMacs:
    def test_default_on_for_child_enforces_every_device(self, patched_module):
        st = patched_module
        info = st._cfg("family")["jordan"]
        # fixture has no enforce_personal — child default is macpause
        assert set(st._personal_enforce_macs(info, member="jordan")) == JORDAN_MACS

    def test_explicit_off_returns_nothing(self, patched_module):
        st = patched_module
        info = st._cfg("family")["jordan"]
        info["enforce_personal"] = "off"
        assert st._personal_enforce_macs(info, member="jordan") == []

    def test_child_level_on_enforces_every_device(self, patched_module):
        st = patched_module
        _enable_child(st)
        info = st._cfg("family")["jordan"]
        assert set(st._personal_enforce_macs(info, member="jordan")) == JORDAN_MACS

    def test_per_device_optin_when_child_off(self, patched_module):
        st = patched_module
        info = st._cfg("family")["jordan"]
        info["enforce_personal"] = "off"
        info["personal_devices"][0]["enforce"] = "macpause"
        assert st._personal_enforce_macs(info, member="jordan") == ["AA:BB:CC:DD:EE:01"]

    def test_per_device_off_excludes_when_child_on(self, patched_module):
        st = patched_module
        _enable_child(st)
        info = st._cfg("family")["jordan"]
        info["personal_devices"][1]["enforce"] = "off"
        assert st._personal_enforce_macs(info, member="jordan") == ["AA:BB:CC:DD:EE:01"]

    def test_parent_default_off(self, patched_module):
        st = patched_module
        # dan may have personal_devices empty in fixture
        assert st._personal_enforce_macs(st._cfg("family")["dan"], member="dan") == []

    def test_screen_mac_excluded_from_personal(self, patched_module):
        st = patched_module
        info = st._cfg("family")["jordan"]
        # Point phone_mac at a screen MAC — must not enforce (ghost guard)
        scr_mac = "11:22:33:00:0A:10"
        st._config.setdefault("screens", {})["some_tv"] = {
            "name": "Some TV", "macs": [scr_mac],
        }
        info["phone_mac"] = scr_mac
        info["personal_devices"] = [{"name": "Phone", "mac": "AA:BB:CC:DD:EE:01"}]
        out = st._personal_enforce_macs(info, member="jordan")
        assert scr_mac not in out
        assert "AA:BB:CC:DD:EE:01" in out


# ── Integration: the curfew tick ──────────────────────────────────────


def _patched_tick(st):
    """Patch every bridge primitive the enforce tick touches, returning the
    block/unblock mocks so a test can assert on them. Mirrors the canonical
    _enforce_curfews test harness in test_screen_time.py."""
    block = AsyncMock(return_value=[{"mac": m, "ok": True, "error": None} for m in JORDAN_MACS])
    unblock = AsyncMock(return_value=[{"mac": m, "ok": True, "error": None} for m in JORDAN_MACS])
    ctx = [
        patch.object(st, "_apply_block_macs", new=block),
        patch.object(st, "_apply_unblock_macs", new=unblock),
        patch.object(st, "_block_mac", new=AsyncMock(return_value={"ok": True})),
        patch.object(st, "_unblock_mac", new=AsyncMock(return_value={"ok": True})),
        patch.object(st, "_block_services", new=AsyncMock(return_value={"ok": True})),
        patch.object(st, "_unblock_services", new=AsyncMock(return_value={"ok": True})),
        patch.object(st, "_notify_parents", new=AsyncMock()),
        patch.object(st, "_sonos_warning", new=AsyncMock()),
    ]
    return block, unblock, ctx


async def _run_tick(st, ctx):
    for c in ctx:
        c.start()
    try:
        async with aiohttp.ClientSession() as session:
            await st._enforce_curfews(session)
    finally:
        for c in ctx:
            c.stop()


@pytest.mark.asyncio
class TestPersonalCurfewEnforcement:
    async def test_blocks_personal_macs_at_curfew(self, patched_module):
        st = patched_module
        _enable_child(st)
        block, _unblock, ctx = _patched_tick(st)
        ctx.append(patch.object(st, "_is_curfew_active", return_value=True))
        await _run_tick(st, ctx)
        block.assert_awaited()
        assert _blocked_macs(block) == JORDAN_MACS
        assert st._blocked_personal.get("jordan") is True

    async def test_default_on_blocks_personal_at_curfew(self, patched_module):
        # Children default to macpause without explicit enforce_personal.
        st = patched_module
        block, _unblock, ctx = _patched_tick(st)
        ctx.append(patch.object(st, "_is_curfew_active", return_value=True))
        await _run_tick(st, ctx)
        block.assert_awaited()
        assert _blocked_macs(block) == JORDAN_MACS
        assert st._blocked_personal.get("jordan") is True

    async def test_explicit_off_never_blocks_personal(self, patched_module):
        st = patched_module
        st._config["family"]["jordan"]["enforce_personal"] = "off"
        block, _unblock, ctx = _patched_tick(st)
        ctx.append(patch.object(st, "_is_curfew_active", return_value=True))
        await _run_tick(st, ctx)
        assert block.await_count == 0
        assert "jordan" not in st._blocked_personal

    async def test_per_device_optin_blocks_only_that_device(self, patched_module):
        st = patched_module
        st._config["family"]["jordan"]["enforce_personal"] = "off"
        st._config["family"]["jordan"]["personal_devices"][0]["enforce"] = "macpause"
        block, _unblock, ctx = _patched_tick(st)
        ctx.append(patch.object(st, "_is_curfew_active", return_value=True))
        await _run_tick(st, ctx)
        assert _blocked_macs(block) == {"AA:BB:CC:DD:EE:01"}

    async def test_unblocks_personal_macs_at_wake(self, patched_module):
        st = patched_module
        _enable_child(st)
        st._blocked_personal["jordan"] = True
        _block, unblock, ctx = _patched_tick(st)
        ctx.append(patch.object(st, "_is_curfew_active", return_value=False))
        await _run_tick(st, ctx)
        unblock.assert_awaited()
        assert _blocked_macs(unblock) == JORDAN_MACS
        assert "jordan" not in st._blocked_personal

    async def test_partial_block_failure_does_not_mark_blocked(self, patched_module):
        # Fail-closed: one MAC fails -> not marked blocked -> retried next tick.
        st = patched_module
        _enable_child(st)
        block, _unblock, ctx = _patched_tick(st)
        block.return_value = [
            {"mac": "AA:BB:CC:DD:EE:01", "ok": True, "error": None},
            {"mac": "AA:BB:CC:DD:EE:02", "ok": False, "error": "block_failed"},
        ]
        ctx.append(patch.object(st, "_is_curfew_active", return_value=True))
        await _run_tick(st, ctx)
        block.assert_awaited()
        assert "jordan" not in st._blocked_personal
