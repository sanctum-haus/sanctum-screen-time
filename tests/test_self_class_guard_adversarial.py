"""Adversarial review of the self-class guard (2026-09-27), kept as regressions.

An independent reviewer wrote these against the first cut (7b7c616), where 11 of
14 FAILED: a Deck renamed "iPad" on a fresh MAC walked out of curfew silently;
the KNOWN SCREEN ROTATION branch pinned a Sonos without asking the guard; a
non-object oracle raised every tick; a future `_generated` kept a dead writer
"fresh"; a failed first page was never retried. Each test asserts the SAFE
property. Every production boundary is stubbed:
notify, block/unblock, bridge, columbo override (live file!), columbo nudge (live Popen!),
phonebook (live file), guest persistence, config save."""
from __future__ import annotations

import asyncio
import json
import os
import time

import pytest

DECK_NEW = "2E:5A:11:00:0A:10"      # Deck on a fresh private MAC (NM random MAC / USB-C dock)
SONOS_NEW = "48:A6:B8:00:0A:10"     # Sonos OUI, not in oui_categories (true in live devices.yaml)
DEN_ATV = "A8:51:AB:00:0A:10"
DECK_OK = "2C:A1:F2:00:0A:1C"


@pytest.fixture
def env(patched_module, monkeypatch):
    st = patched_module
    st._config = {
        "family": {
            "jordan": {"role": "child", "curfew": "00:00", "wake": "23:59"},
            "dan": {"role": "parent"},
        },
        "screens": {
            "steam_deck": {
                "name": "Steam Deck (Jordan)", "macs": [],
                "flow_host_patterns": ["steampowered.com", "steamstatic.com"],
                "hostname_patterns": ["steamdeck*", "*steamdeck*"],
            },
            "first_floor_appletv": {
                "name": "Den Room Apple TV", "macs": [DEN_ATV],
                "also_known_as": ["Living Room Apple TV", "Living Room", "Den Room"],
            },
        },
        "shared_devices": {},
        "oui_categories": {"valve": ["2C:A1:F2"]},
        "infrastructure_prefixes": [],
        "guest_rules": {"enabled": True, "auto_apply_curfew": True},
    }
    st._known_macs = {DEN_ATV}
    st._discovered_devices, st._guest_devices, st._blocked_screens = {}, {}, set()
    st._curfew_edge["was_active"] = False
    rec = {"blocked": [], "notified": [], "saved": 0, "notify_ok": True}

    async def _notify(session, title, message, severity="warn", **kw):
        rec["notified"].append((title, message))
        return rec["notify_ok"]

    async def _block(session, mac, reason="curfew", target=None):
        rec["blocked"].append((mac.upper(), reason))
        return {"ok": True}

    async def _unblock(session, mac, reason="wake"):
        return {"ok": True}

    async def _rename(session, mac, name):
        return True

    def _save():
        rec["saved"] += 1

    monkeypatch.setattr(st, "_notify_parents", _notify)
    monkeypatch.setattr(st, "_block_mac", _block)
    monkeypatch.setattr(st, "_unblock_mac", _unblock)
    monkeypatch.setattr(st, "_bridge_rename_host", _rename)
    monkeypatch.setattr(st, "_set_columbo_override", lambda m, n: None)
    monkeypatch.setattr(st, "_nudge_columbo", lambda reason: False)
    monkeypatch.setattr(st, "_phonebook_load", lambda: {})
    monkeypatch.setattr(st, "_persist_guest", lambda m, i: None)
    monkeypatch.setattr(st, "_persist_remove_guest", lambda m: None)
    monkeypatch.setattr(st, "_save_config", _save)
    monkeypatch.setattr(st, "_is_any_child_curfew_active", lambda: True)
    monkeypatch.setattr(st, "_target_curfew_active", lambda k: k == "steam_deck")
    return st, rec


def _oracle(st, hosts, gen=None):
    doc = {"_generated": time.time() if gen is None else gen,
           "hosts": {m.lower(): v for m, v in hosts.items()}}
    st.FW_IDENTITY_PATH.write_text(json.dumps(doc))
    st._fw_identity_cache = {"mtime": None, "doc": None}


def _one_tick(st, monkeypatch, hosts, flows):
    """The live order: _poll_presence (check_new → host scan → audit), guest sweep, flow scan."""
    async def _flows(mac_=None):
        return {"flows": flows}
    monkeypatch.setattr(st, "_activity_fetch_flows", _flows)

    async def run():
        await st._check_new_devices(None, hosts)
        await st._scan_host_screen_identity(None, hosts)
        await st._alert_screen_self_class(None)
        await st._curfew_start_guest_sweep(None)
        await st._scan_flow_screen_identity(None)
    asyncio.run(run())


# ── Lens 1: kid bypass ────────────────────────────────────────────────────────
DECK_HOST = [{"mac": DECK_NEW, "name": "iPad", "ip": "192.0.2.77", "online": True}]
DECK_FLOWS = [{"device": DECK_NEW, "host": "store.steampowered.com"}]


def test_control_blind_guard_curfews_renamed_deck(env, monkeypatch):
    """Control: pre-guard behaviour (no oracle). The Steam flow adopts it and it is paused."""
    st, rec = env
    _one_tick(st, monkeypatch, DECK_HOST, DECK_FLOWS)
    assert DECK_NEW in st._config["screens"]["steam_deck"]["macs"]
    assert any(m == DECK_NEW for m, _ in rec["blocked"])


def test_deck_renamed_ipad_is_still_curfewed_or_parent_told(env, monkeypatch):
    """Kid sets SteamOS hostname 'iPad' (dhcpName is authoritative in phonebook) and joins on a
    fresh MAC mid-curfew. SAFE = paused, or at least a parent notification naming it."""
    st, rec = env
    _oracle(st, {DECK_NEW: {"cls": "ipad", "evidence": "dhcpName 'iPad'"}})
    _one_tick(st, monkeypatch, DECK_HOST, DECK_FLOWS)
    blocked = any(m == DECK_NEW for m, _ in rec["blocked"])
    told = any(DECK_NEW in msg or "iPad" in msg for _t, msg in rec["notified"])
    assert blocked or told, (
        f"BYPASS: renamed Deck neither paused nor reported. category="
        f"{st._discovered_devices.get(DECK_NEW, {}).get('category')!r} "
        f"blocked={rec['blocked']} notified={rec['notified']}")


# ── Lens 2: adoption paths that skip the guard ───────────────────────────────
def test_known_screen_rotation_path_respects_guard(env, monkeypatch):
    """_check_new_devices 'KNOWN SCREEN ROTATION (unknown OUI)' writes screens.<k>.macs via the
    same substring label matcher that swallowed the iPhone, without _self_class_refusal.
    Live /hosts carries no vendor, and Sonos OUIs are not in live oui_categories -> 'unknown'."""
    st, rec = env
    monkeypatch.setattr(st, "_is_any_child_curfew_active", lambda: False)
    _oracle(st, {SONOS_NEW: {"cls": "sonos", "evidence": "dhcpName 'SonosZP'"}})
    asyncio.run(st._check_new_devices(
        None, [{"mac": SONOS_NEW, "name": "Living Room", "ip": "192.0.2.88", "online": True}]))
    assert SONOS_NEW not in st._config["screens"]["first_floor_appletv"]["macs"], \
        "self-advertised Sonos pinned into the Den Room Apple TV screen by an unguarded path"


# ── Lens 2: oracle robustness ────────────────────────────────────────────────
@pytest.mark.parametrize("payload", ["[1]", "\"x\"", "7"])
def test_non_object_json_does_not_raise(env, payload):
    st, rec = env
    st.FW_IDENTITY_PATH.write_text(payload)
    st._fw_identity_cache = {"mtime": None, "doc": None}
    st._self_class_refusal(DECK_OK, {})          # must not raise


def test_non_dict_host_record_does_not_abort_scan(env):
    """One bad record must not abort the host scan (a legit Deck later in the list)."""
    st, rec = env
    st._config["screens"]["first_floor_appletv"]["also_known_as"] = ["Living Room"]
    _oracle(st, {SONOS_NEW: "sonos", DECK_OK: {"cls": ""}})
    hosts = [{"mac": SONOS_NEW, "name": "Living Room"},
             {"mac": DECK_OK, "name": "steamdeck"}]
    try:
        asyncio.run(st._scan_host_screen_identity(None, hosts))
    except Exception as e:  # the caller logs and swallows; the Deck is still skipped
        pytest.fail(f"scan aborted by {type(e).__name__}: {e}; Deck adopted="
                    f"{DECK_OK in st._config['screens']['steam_deck']['macs']}")


def test_future_generated_does_not_mask_a_dead_writer(env):
    """_generated written in ms (or clock skew) + a file untouched for 3 h: must be BLIND."""
    st, rec = env
    _oracle(st, {DECK_OK: {"cls": "mac", "evidence": "x"}}, gen=time.time() * 1000)
    old = time.time() - 3 * 3600
    os.utime(st.FW_IDENTITY_PATH, (old, old))
    st._fw_identity_cache = {"mtime": None, "doc": None}
    hosts, age = st._fw_identity()
    assert age is None or age > st.FW_IDENTITY_MAX_AGE_S, f"stale oracle trusted, age={age}"


# ── Lens 2: throttle vs first alert ──────────────────────────────────────────
def test_failed_first_notify_is_retried(env):
    st, rec = env
    st._config["screens"]["steam_deck"]["macs"] = ["F2:98:75:00:0A:10"]
    _oracle(st, {"F2:98:75:00:0A:10": {"cls": "mac", "evidence": "dhcpName 'Mac'"}})
    rec["notify_ok"] = False                     # Force Flow :4077 down / non-200
    asyncio.run(st._alert_screen_self_class(None))
    rec["notify_ok"] = True
    asyncio.run(st._alert_screen_self_class(None))
    assert len(rec["notified"]) >= 2, "failed page stamped the 24 h throttle; no retry"


@pytest.mark.parametrize("name,cls", [("Mac", "mac"), ("Sonos", "sonos"), ("iPhone", "iphone"),
                                      ("MacBook-Air", "mac"), ("Apple-Watch", "watch")])
def test_backstop_matrix_for_refused_renamed_deck(env, monkeypatch, name, cls):
    """Which kid-chosen names does the stranger backstop still catch mid-curfew?"""
    st, rec = env
    _oracle(st, {DECK_NEW: {"cls": cls, "evidence": f"dhcpName {name!r}"}})
    hosts = [{"mac": DECK_NEW, "name": name, "ip": "192.0.2.77", "online": True}]
    _one_tick(st, monkeypatch, hosts, DECK_FLOWS)
    cat = st._discovered_devices.get(DECK_NEW, {}).get("category")
    assert any(m == DECK_NEW for m, _ in rec["blocked"]), f"{name!r} -> category {cat!r}: NOT paused"
