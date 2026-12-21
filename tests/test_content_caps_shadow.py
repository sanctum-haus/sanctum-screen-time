"""Pillar (a): per-category content caps drive evaluate_thresholds on the
flow-fed category_activity, and the whole decision is SHADOW-logged — never
actuated — until activity_caps_enforce is armed.

These run the REAL _evaluate_and_dispatch_activity (real thresholds, real
sqlite). The ONLY mocks are the actuation/notify boundaries (_block_services,
_send_imessage_to, _sonos_warning, _notify_parents) — the assertion targets for
"did anything actuate?".
"""
from __future__ import annotations

import logging
import sqlite3
import time
from datetime import datetime
from unittest.mock import AsyncMock

import aiohttp
import pytest

JORDAN_PHONE = "AA:BB:CC:DD:EE:01"


def _seed_flow_minutes(st, category, minutes, mac=JORDAN_PHONE):
    """Seed `minutes` of flow-fed activity (source=firewalla-flow) for jordan."""
    db = sqlite3.connect(str(st.DB_PATH))
    try:
        # Anchor inside TODAY and seed FORWARD. Seeding backwards from "now"
        # put most buckets in YESTERDAY during the first hour of a new day, so
        # the daily aggregation (activity/aggregator.py: minute_bucket >= local
        # midnight, no upper bound) saw almost nothing and this suite went red
        # every night between 00:00 and ~01:00 — which blocks the deploy gate
        # that runs it. Found 2026-09-13 00:05 by exactly that refusal.
        base = int(datetime.now().replace(hour=0, minute=0, second=0,
                                          microsecond=0).timestamp() // 60)
        rows = [(base + i, mac, category, 60, 0, 0, "firewalla-flow")
                for i in range(minutes)]
        db.executemany(
            "INSERT INTO category_activity "
            "(minute_bucket, mac, category, seconds, bytes_in, bytes_out, source) "
            "VALUES (?,?,?,?,?,?,?)", rows)
        db.commit()
    finally:
        db.close()


def _spies(st, monkeypatch):
    block = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(st, "_block_services", block)
    monkeypatch.setattr(st, "_send_imessage_to", AsyncMock())
    monkeypatch.setattr(st, "_sonos_warning", AsyncMock())
    monkeypatch.setattr(st, "_notify_parents", AsyncMock())
    return block


async def test_content_cap_hardstop_is_shadow_logged_not_actuated(patched_module, monkeypatch, caplog):
    st = patched_module
    st._config["family"]["jordan"]["activity_limits"] = {
        "social": {"daily_minutes": 60, "nudge_at": [30, 45], "hard_stop_at": 60},
    }
    assert st._activity_caps_enforce() is False  # SHADOW default
    block = _spies(st, monkeypatch)

    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)
    _seed_flow_minutes(st, "tiktok", 65)  # flow-fed social, over the 60 cap

    with caplog.at_level(logging.INFO, logger="force-flow.screen-time"):
        async with aiohttp.ClientSession() as session:
            summary = await st._evaluate_and_dispatch_activity(session)

    fired = [d for d in summary.get("jordan", []) if d["action"] == "hard_stop"]
    assert fired, f"expected a hard_stop decision on flow-fed data, got {summary}"
    block.assert_not_called()  # SHADOW: nothing actuated
    assert ("jordan", "social") in st._activity_shadow_stopped[today]
    assert ("jordan", "social") not in st._activity_hard_stopped.get(today, set())
    assert any("ACTIVITY HARD_STOP [SHADOW" in r.getMessage() for r in caplog.records)


async def test_content_cap_nudge_is_shadow_logged_not_actuated(patched_module, monkeypatch, caplog):
    st = patched_module
    st._config["family"]["jordan"]["activity_limits"] = {
        "social": {"daily_minutes": 60, "nudge_at": [30, 45], "hard_stop_at": 60},
    }
    block = _spies(st, monkeypatch)
    imsg = st._send_imessage_to
    sonos = st._sonos_warning

    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)
    _seed_flow_minutes(st, "tiktok", 47)  # crosses the 45 nudge, under the 60 cap

    with caplog.at_level(logging.INFO, logger="force-flow.screen-time"):
        async with aiohttp.ClientSession() as session:
            summary = await st._evaluate_and_dispatch_activity(session)

    nudges = [d for d in summary.get("jordan", []) if d["action"] == "nudge"]
    assert nudges and nudges[0]["mark"] == 45, summary
    block.assert_not_called()
    imsg.assert_not_called()   # shadow: no private nudge sent
    sonos.assert_not_called()  # shadow: no house mention
    assert any("ACTIVITY NUDGE [SHADOW" in r.getMessage() for r in caplog.records)
