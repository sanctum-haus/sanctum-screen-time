"""The engine never counts, purges or deletes a rule screen-time did not make (2026-12-09).

Until 2026-12-09 every release path treated every DNS block on a device as
screen-time's: the bridge's /unrules deleted them all, the engine's fallback
deleted them one by one, the residue purge called any survivor "a possible bridge
issue", and the nightly reaper swept "manual mobile-app changes" on purpose. A rule
made by hand in the Firewalla app, or one made from an alarm, disappeared at the
next release.

The bridge (sanctum-firewalla) now releases only screen-time's own rules and marks
each candidate in GET /policies?mac= with `bridge_owned`. The engine applies the
same test (_screen_time_owned) in its four paths. A bridge without the field
(older or legacy Node bridge) keeps the old behaviour.
"""
from __future__ import annotations

import logging
from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest

MAC = "DD:EE:FF:00:0A:31"      # test_appletv (services mode: netflix, youtube)
TV = "DD:EE:FF:00:0A:30"       # test_tv


def _dns(pid, target, owned=None, mac=MAC, **kw):
    p = {"pid": pid, "type": "dns", "action": "block", "target": target, "scope": [mac]}
    if owned is not None:
        p["bridge_owned"] = owned
    p.update(kw)
    return p


@pytest.mark.parametrize("p,want", [
    ({"bridge_owned": True}, True),
    ({"bridge_owned": False}, False),
    ({}, True),                       # an older bridge: the behaviour before the stamp
    ({"bridge_owned": None}, True),
    ({"bridge_owned": 0}, True),      # only an explicit false means "not ours"
    ("not a dict", False),
    (None, False),
])
def test_screen_time_owned(patched_module, p, want):
    assert patched_module._screen_time_owned(p) is want


# ── the drift check ─────────────────────────────────────────────────────────


def test_conf_present_ignores_a_hand_made_rule(patched_module):
    """A released Apple TV still carrying a hand-made youtube block reads as NOT
    blocked by screen-time: otherwise the reconciler sees drift and pages forever."""
    st = patched_module
    res = {"policies": [_dns(1, "youtube.com", owned=False)]}
    with patch.object(st, "_bridge_get_sync", return_value=res):
        assert st._firewalla_conf_present(MAC, ["youtube"]) is False


def test_conf_present_counts_screen_times_own_and_unmarked_rules(patched_module):
    st = patched_module
    for owned in (True, None):
        res = {"policies": [_dns(1, "youtube.com", owned=False), _dns(2, "netflix.com", owned=owned)]}
        with patch.object(st, "_bridge_get_sync", return_value=res):
            assert st._firewalla_conf_present(MAC, ["netflix", "youtube"]) is True


# ── the residue purge ───────────────────────────────────────────────────────


def test_purge_leaves_a_hand_made_rule_and_does_not_call_it_a_bridge_issue(patched_module, caplog):
    st = patched_module
    res = {"policies": [_dns(1, "youtube.com", owned=False), _dns(2, "x.com", owned=False)]}
    with patch.object(st, "_bridge_get_sync", return_value=res), \
         patch.object(st, "_bridge_post_sync") as post, \
         caplog.at_level(logging.ERROR):
        assert st._purge_dnsmasq_residual(MAC, "wake") == 0
    post.assert_not_called()
    assert "survived the bridge unrules" not in caplog.text


def test_purge_still_clears_screen_times_own_residue(patched_module, caplog):
    st = patched_module
    res = {"policies": [_dns(1, "youtube.com", owned=False), _dns(2, "netflix.com", owned=True)]}
    with patch.object(st, "_bridge_get_sync", return_value=res), \
         patch.object(st, "_bridge_post_sync", return_value={"success": True, "cleaned": 1}) as post:
        assert st._purge_dnsmasq_residual(MAC, "wake") == 1
    post.assert_called_once()
    assert post.call_args[0][0].endswith("/unrules")


def test_purge_reports_own_residue_the_bridge_could_not_clear(patched_module, caplog):
    st = patched_module
    res = {"policies": [_dns(2, "netflix.com", owned=True)]}
    with patch.object(st, "_bridge_get_sync", return_value=res), \
         patch.object(st, "_bridge_post_sync", return_value={"success": True, "cleaned": 0}), \
         caplog.at_level(logging.ERROR):
        assert st._purge_dnsmasq_residual(MAC, "wake") == 0
    assert "1 residual dns block(s)" in caplog.text


# ── the fallback when /unrules fails ────────────────────────────────────────


@pytest.mark.asyncio
async def test_unblock_fallback_deletes_only_screen_times_rules(patched_module):
    st = patched_module
    deleted = []

    async def post_fail(session, path, data=None):
        return None

    async def get_policies(session, path):
        return {"policies": [
            _dns(100, "netflix.com", owned=True),
            _dns(101, "youtube.com", owned=False),     # hand-made: stays
            _dns(102, "hulu.com"),                     # unmarked (older bridge): screen-time's
        ]}

    async def delete(session, path):
        deleted.append(int(path.rsplit("/", 1)[1]))
        return {"success": True}

    with patch.object(st, "_bridge_post", new=post_fail), \
         patch.object(st, "_bridge_get", new=get_policies), \
         patch.object(st, "_bridge_delete", new=delete), \
         patch.object(st, "_purge_dnsmasq_residual", return_value=0):
        async with __import__("aiohttp").ClientSession() as session:
            result = await st._unblock_services(session, MAC, [], "test")
    assert sorted(deleted) == [100, 102]
    assert result == {"ok": True, "cleaned": 2, "failures": []}


# ── the nightly reaper ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_reaper_leaves_a_device_with_only_hand_made_rules(patched_module):
    st = patched_module
    st._reaper_last_run = None

    async def get_policies(session, path):
        return {"policies": [_dns(1, "youtube.com", owned=False, mac=TV)]}

    with patch("screen_time.datetime") as mock_dt:
        mock_dt.now.return_value = datetime(2026, 12, 10, st.REAPER_HOUR, 5)
        mock_dt.strptime = datetime.strptime
        with patch.object(st, "_bridge_get", new=get_policies), \
             patch.object(st, "_unblock_services", new=AsyncMock()) as unblock, \
             patch.object(st, "_notify_parents", new=AsyncMock()) as notify:
            async with __import__("aiohttp").ClientSession() as session:
                await st._reap_stale_rules(session)
    unblock.assert_not_called()
    notify.assert_not_called()


@pytest.mark.asyncio
async def test_reaper_still_sweeps_screen_times_leftovers(patched_module):
    st = patched_module
    st._reaper_last_run = None

    async def get_policies(session, path):
        return {"policies": [_dns(1, "youtube.com", owned=False, mac=TV),
                             _dns(2, "netflix.com", owned=True, mac=TV)]}

    with patch("screen_time.datetime") as mock_dt:
        mock_dt.now.return_value = datetime(2026, 12, 10, st.REAPER_HOUR, 5)
        mock_dt.strptime = datetime.strptime
        with patch.object(st, "_bridge_get", new=get_policies), \
             patch.object(st, "_unblock_services",
                          new=AsyncMock(return_value={"ok": True, "cleaned": 1, "failures": []})) as unblock, \
             patch.object(st, "_notify_parents", new=AsyncMock()):
            async with __import__("aiohttp").ClientSession() as session:
                await st._reap_stale_rules(session)
    assert unblock.await_count >= 1
    assert any(c.args[1] == TV for c in unblock.await_args_list)
