"""Columbo screen-identity pinning: enforcement survives MAC rotation.

The phonebook's `_screens` section (DHCP-hostname pins written by columbo)
must extend every screen's enforce-set: static devices.yaml MACs are the
floor, the current pin plus recent prev-MACs are the rotation-following
ceiling (2026-07-18: consoles' enrolled MACs were absent from the box's
entire post-April history — static-only console enforcement was a no-op).
"""
from __future__ import annotations

import json
import time

import pytest

import screen_time as st


XBOX_STATIC = "2C:54:91:00:0A:12"
XBOX_ROTATED = "AA:BB:CC:00:0A:E0"
XBOX_OLD = "DD:EE:FF:00:0A:50"


@pytest.fixture
def phonebook(patched_module, tmp_path, monkeypatch):
    """Point the engine at a writable phonebook and reset its cache."""
    st = patched_module
    pb = tmp_path / "phonebook.json"
    monkeypatch.setattr(st, "PHONEBOOK_PATH", pb)
    st._phonebook_cache["ts"] = 0.0
    st._phonebook_cache["book"] = {}

    def write(book):
        pb.write_text(json.dumps(book))
        st._phonebook_cache["ts"] = 0.0  # bust the 60s TTL
    return write


def _screens_book(mac=XBOX_ROTATED, prev=None):
    return {"_screens": {"xbox_one": {
        "mac": mac, "ip": "192.0.2.147", "hostname": "XboxOne",
        "last_confirmed": time.time(),
        "prev": prev or [],
    }}}


def test_screen_macs_current_pin(phonebook, patched_module):
    st = patched_module
    phonebook(_screens_book())
    assert st._phonebook_screen_macs("xbox_one") == {XBOX_ROTATED}


def test_screen_macs_includes_fresh_prev(phonebook, patched_module):
    st = patched_module
    phonebook(_screens_book(prev=[{"mac": XBOX_OLD, "last_seen": time.time() - 3600}]))
    assert st._phonebook_screen_macs("xbox_one") == {XBOX_ROTATED, XBOX_OLD}


def test_screen_macs_drops_aged_prev(phonebook, patched_module):
    st = patched_module
    stale = time.time() - (st._SCREEN_PIN_PREV_DAYS + 1) * 86400
    phonebook(_screens_book(prev=[{"mac": XBOX_OLD, "last_seen": stale}]))
    assert st._phonebook_screen_macs("xbox_one") == {XBOX_ROTATED}


def test_screen_macs_fail_open_no_book(phonebook, patched_module, monkeypatch, tmp_path):
    st = patched_module
    monkeypatch.setattr(st, "PHONEBOOK_PATH", tmp_path / "missing.json")
    st._phonebook_cache["ts"] = 0.0
    assert st._phonebook_screen_macs("xbox_one") == set()


def test_enforce_macs_is_union_with_static(phonebook, patched_module):
    st = patched_module
    phonebook(_screens_book())
    screen = {"macs": [XBOX_STATIC.lower()]}
    assert st._screen_enforce_macs("xbox_one", screen) == sorted({XBOX_STATIC, XBOX_ROTATED})


def test_enforce_macs_static_only_without_pins(phonebook, patched_module):
    st = patched_module
    phonebook({})
    screen = {"macs": [XBOX_STATIC]}
    assert st._screen_enforce_macs("xbox_one", screen) == [XBOX_STATIC]


def test_target_hold_macs_uses_union(phonebook, patched_module, monkeypatch):
    st = patched_module
    phonebook(_screens_book())
    monkeypatch.setattr(st, "_cfg", lambda k, d=None: (
        {"xbox_one": {"macs": [XBOX_STATIC]}} if k == "screens" else {}))
    assert set(st._target_hold_macs("xbox_one")) == {XBOX_STATIC, XBOX_ROTATED}


def test_is_known_mac_sees_screen_pins_live(phonebook, patched_module):
    st = patched_module
    phonebook(_screens_book(prev=[{"mac": XBOX_OLD, "last_seen": time.time()}]))
    assert st._is_known_mac(XBOX_ROTATED), "current pin must be known (no false 'stranger')"
    assert st._is_known_mac(XBOX_OLD), "recent prev MAC must be known"
    assert not st._is_known_mac("00:00:00:00:00:01")


def test_is_known_mac_sees_member_pins(phonebook, patched_module):
    st = patched_module
    phonebook({"jordan_iphone": {"mac": "f8:10:93:00:0a:10", "last_confirmed": time.time()}})
    assert st._is_known_mac("F8:10:93:00:0A:10")


# ── Review-hardening regressions (2026-07-18 panel) ─────────────────────

def test_phonebook_load_keeps_last_known_good(phonebook, patched_module, monkeypatch, tmp_path):
    """Finding 0/23: a read failure must serve stale pins, not {}."""
    st = patched_module
    phonebook(_screens_book())
    assert st._phonebook_screen_macs("xbox_one") == {XBOX_ROTATED}
    # Break the file; bust TTL; pins must survive.
    pb_path = st.PHONEBOOK_PATH
    pb_path.write_text("{corrupt json")
    st._phonebook_cache["ts"] = 0.0
    assert st._phonebook_screen_macs("xbox_one") == {XBOX_ROTATED}, \
        "read failure must not clobber last-known-good pins"
    # Recovery: fix the file with a new pin, pins refresh.
    pb_path.write_text(json.dumps(_screens_book(mac=XBOX_OLD)))
    st._phonebook_cache["ts"] = 0.0
    assert st._phonebook_screen_macs("xbox_one") == {XBOX_OLD}


def test_is_known_mac_respects_member_horizon(phonebook, patched_module):
    """Finding 2: an ancient member pin must not whitelist forever."""
    st = patched_module
    phonebook({"jordan_iphone": {"mac": "f8:10:93:00:0a:10",
                                 "last_confirmed": time.time() - 40 * 86400}})
    assert not st._is_known_mac("F8:10:93:00:0A:10")


def test_ledger_records_and_clears(patched_module):
    """Findings 1/9/12: every engine pause lands in the ledger; a verified
    unpause clears it."""
    st = patched_module
    st._init_db()
    st._paused_ledger_record(XBOX_ROTATED, "xbox_one", "curfew")
    assert [r[0] for r in st._paused_ledger_macs()] == [XBOX_ROTATED]
    st._paused_ledger_clear(XBOX_ROTATED)
    assert st._paused_ledger_macs() == []


@pytest.mark.asyncio
async def test_ledger_sweep_releases_orphan(patched_module, monkeypatch):
    """A ledger MAC claimed by no active state gets unpaused by the sweep."""
    st = patched_module
    st._init_db()
    st._paused_ledger_record(XBOX_OLD, "xbox_one", "curfew")
    st._blocked_screens.clear()
    st._blocked_shared.clear()
    st._blocked_personal.clear()
    st._manual_blocks.clear()
    st._discovered_devices.clear()
    released = []
    async def fake_unblock(session, mac, reason=""):
        released.append(mac)
        st._paused_ledger_clear(mac)
        return {"success": True}
    monkeypatch.setattr(st, "_unblock_mac", fake_unblock)
    await st._paused_ledger_sweep(session=None)
    assert released == [XBOX_OLD]
    assert st._paused_ledger_macs() == []


@pytest.mark.asyncio
async def test_ledger_sweep_keeps_claimed_mac(phonebook, patched_module, monkeypatch):
    """A ledger MAC still in a blocked screen's enforce set is NOT released."""
    st = patched_module
    st._init_db()
    phonebook(_screens_book())
    st._paused_ledger_record(XBOX_ROTATED, "xbox_one", "curfew")
    monkeypatch.setattr(st, "_cfg", lambda k, d=None: (
        {"xbox_one": {"macs": [XBOX_STATIC]}} if k == "screens" else
        ({} if d is None else d)))
    st._blocked_screens["xbox_one"] = True
    released = []
    async def fake_unblock(session, mac, reason=""):
        released.append(mac)
        return {"success": True}
    monkeypatch.setattr(st, "_unblock_mac", fake_unblock)
    await st._paused_ledger_sweep(session=None)
    st._blocked_screens.clear()
    assert released == [], "sweep must never release a still-claimed MAC"


def test_hostname_matches_screen(patched_module, monkeypatch):
    """Finding 5: console-pattern hostnames defer to columbo, not shared_devices."""
    st = patched_module
    monkeypatch.setattr(st, "_cfg", lambda k, d=None: (
        {"xbox_one": {"hostname_patterns": ["xboxone"]}} if k == "screens" else
        ({} if d is None else d)))
    assert st._hostname_matches_screen("XboxOne") == "xbox_one"
    assert st._hostname_matches_screen("PS5-FE3A2A") is None
    assert st._hostname_matches_screen("") is None


def test_nudge_columbo_cooldown_and_cache_bust(patched_module, monkeypatch, tmp_path):
    """A screen-pattern discovery triggers ONE immediate columbo pass
    (cooldown swallows bursts) and busts the phonebook TTL."""
    st = patched_module
    script = tmp_path / "phonebook.py"
    script.write_text("print('noop')")
    monkeypatch.setattr(st, "COLUMBO_SCRIPT", script)
    st._columbo_nudge["ts"] = 0.0
    st._phonebook_cache["ts"] = 999.0
    spawned = []
    monkeypatch.setattr(st.subprocess, "Popen", lambda *a, **k: spawned.append(a) or None)
    assert st._nudge_columbo("test") is True
    assert st._phonebook_cache["ts"] == 0.0, "TTL must be busted so pins land fast"
    assert len(spawned) == 1
    assert st._nudge_columbo("burst") is False, "cooldown must swallow bursts"
    assert len(spawned) == 1


def test_nudge_columbo_noop_without_script(patched_module, monkeypatch, tmp_path):
    st = patched_module
    monkeypatch.setattr(st, "COLUMBO_SCRIPT", tmp_path / "missing.py")
    st._columbo_nudge["ts"] = 0.0
    assert st._nudge_columbo("test") is False


# ── Curfew-start guest sweep (pre-parked evasion hole, 2026-07-18) ──────

@pytest.fixture
def sweep_env(patched_module, monkeypatch):
    st = patched_module
    st._curfew_edge["was_active"] = False
    st._discovered_devices.clear()
    st._guest_devices.clear()
    blocked = []
    async def fake_block(session, mac, reason=""):
        blocked.append(mac)
        return {"success": True}
    monkeypatch.setattr(st, "_block_mac", fake_block)
    monkeypatch.setattr(st, "_persist_guest", lambda *a: None)
    async def fake_notify(*a, **k): pass
    monkeypatch.setattr(st, "_notify_parents", fake_notify)
    monkeypatch.setattr(st, "_all_known_macs", lambda cfg: {})
    monkeypatch.setattr(st, "_is_any_child_curfew_active", lambda: True)
    return st, blocked


@pytest.mark.asyncio
async def test_sweep_pauses_preparked_unknown(sweep_env):
    st, blocked = sweep_env
    st._discovered_devices["F6:00:00:00:0A:30"] = {
        "category": "unknown", "online": True, "name": "Toaster", "ip": "192.0.2.99"}
    await st._curfew_start_guest_sweep(session=None)
    assert blocked == ["F6:00:00:00:0A:30"]
    assert st._guest_devices["F6:00:00:00:0A:30"]["auto_paused_curfew"] is True


@pytest.mark.asyncio
async def test_sweep_edge_triggered_not_repeating(sweep_env):
    st, blocked = sweep_env
    st._discovered_devices["F6:00:00:00:0A:30"] = {
        "category": "unknown", "online": True, "name": "Toaster"}
    await st._curfew_start_guest_sweep(session=None)
    st._guest_devices.clear()          # parent manually unpaused + cleared
    await st._curfew_start_guest_sweep(session=None)
    assert blocked == ["F6:00:00:00:0A:30"], "no re-pause without a new edge"


@pytest.mark.asyncio
async def test_sweep_skips_enrolled_approved_offline_and_pinned(sweep_env, monkeypatch, phonebook):
    st, blocked = sweep_env
    st._discovered_devices.update({
        "AA:00:00:00:0A:10": {"category": "unknown", "online": True},   # enrolled
        "AA:00:00:00:0A:11": {"category": "unknown", "online": False},  # offline
        "AA:00:00:00:0A:12": {"category": "gaming", "online": True},    # classified
        "AA:00:00:00:0A:13": {"category": "unknown", "online": True},   # approved guest
        XBOX_ROTATED:        {"category": "unknown", "online": True},   # columbo-pinned
    })
    monkeypatch.setattr(st, "_all_known_macs", lambda cfg: {"AA:00:00:00:0A:10": "x"})
    st._guest_devices["AA:00:00:00:0A:13"] = {"parent_approved": True}
    phonebook(_screens_book())
    await st._curfew_start_guest_sweep(session=None)
    assert blocked == []
