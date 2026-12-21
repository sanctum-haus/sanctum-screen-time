"""Tests for the content-aware activity SHADOW gate + multi-connector poll loop.

Two contracts proven here:
  1. _poll_activity_once iterates a LIST of connectors (byte-delta catch-all +
     content-aware /flows), unions their observations, and isolates a single
     connector's failure.
  2. The SHADOW gate (_activity_caps_enforce, default false) lets the feed RECORD
     and the evaluator LOG, but NEVER actuates _block_services — and flipping
     enforcement on does actuate, while a prior shadow log does not satisfy the
     real once-per-day block guard.

These run the REAL _poll_activity_once / _activity_on_hard_stop through the real
sqlite + real connector (Contracts sub-rule 3: don't mock cheap boundaries). The
ONLY mock is _block_services itself — it is the assertion target ("was actuation
called?"), and it is the one boundary that would hit the live Firewalla.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(_ROOT))

from activity.thresholds import ThresholdAction, ThresholdDecision  # noqa: E402

FIXTURE_PATH = _ROOT / "activity" / "fixtures" / "flows_sample.json"


def _load_fixture() -> dict:
    return json.loads(FIXTURE_PATH.read_text())


# ── connector-list wiring ─────────────────────────────────────────────────────

def test_ensure_activity_connectors_returns_both(patched_module):
    st = patched_module
    conns = st._ensure_activity_connectors()
    assert isinstance(conns, list) and len(conns) == 2
    assert {c.connector_id for c in conns} == {"firewalla-bytedelta", "firewalla-flow"}
    # Idempotent: same objects on re-call (filters refreshed, not rebuilt).
    again = st._ensure_activity_connectors()
    assert again is conns


def test_poll_activity_once_records_flow_rows(patched_module, monkeypatch):
    st = patched_module

    async def fake_flows(mac=None):
        return _load_fixture()

    async def fake_hosts():
        return {"hosts": []}

    # Patch BEFORE the first _ensure builds the connectors (conftest reset the
    # connector list to None), so the connectors capture these fakes.
    monkeypatch.setattr(st, "_activity_fetch_flows", fake_flows)
    monkeypatch.setattr(st, "_activity_fetch_hosts", fake_hosts)

    asyncio.run(st._poll_activity_once())

    db = sqlite3.connect(str(st.DB_PATH))
    try:
        rows = db.execute(
            "SELECT category, source, SUM(seconds) FROM category_activity "
            "GROUP BY category, source"
        ).fetchall()
    finally:
        db.close()
    assert rows, "expected the flow connector to record rows"
    sources = {r[1] for r in rows}
    assert "firewalla-flow" in sources
    cats = {r[0] for r in rows}
    assert {"youtube", "netflix", "tiktok", "spotify", "twitch"} <= cats


def test_poll_activity_once_isolates_one_connector_failure(patched_module, monkeypatch):
    st = patched_module

    class _BadConnector:
        connector_id = "boom"

        def set_mac_filter(self, macs):
            pass

        async def observe(self):
            raise RuntimeError("connector exploded")

    async def fake_flows(mac=None):
        return _load_fixture()

    good = st.FirewallaFlowConnector(
        fetch_flows=fake_flows, mac_filter=st._all_tracked_macs(),
    )
    # Inject a bad connector ahead of a good one; the poll must not let the bad
    # one starve the good one.
    st._activity_connectors = [_BadConnector(), good]

    asyncio.run(st._poll_activity_once())

    db = sqlite3.connect(str(st.DB_PATH))
    try:
        n = db.execute("SELECT COUNT(*) FROM category_activity").fetchone()[0]
    finally:
        db.close()
    assert n > 0, "good connector should still have recorded despite the bad one"


# ── shadow gate ───────────────────────────────────────────────────────────────

def _hard_stop_decision():
    return ThresholdDecision(
        action=ThresholdAction.HARD_STOP,
        member="jordan",
        group="social",
        current_minutes=65,
        limit_minutes=60,
    )


def test_shadow_default_does_not_actuate_block(patched_module, monkeypatch):
    st = patched_module
    # sample_config has no `activity_caps_enforce` -> default shadow.
    assert st._activity_caps_enforce() is False

    block = AsyncMock()
    monkeypatch.setattr(st, "_block_services", block)
    monkeypatch.setattr(st, "_notify_parents", AsyncMock())

    today = datetime.now().strftime("%Y-%m-%d")
    asyncio.run(st._activity_on_hard_stop(None, _hard_stop_decision()))

    block.assert_not_called()
    # Shadow bookkeeping recorded; the REAL once-per-day guard is untouched.
    assert ("jordan", "social") in st._activity_shadow_stopped[today]
    assert ("jordan", "social") not in st._activity_hard_stopped.get(today, set())


def test_shadow_logs_once_per_day(patched_module, monkeypatch, caplog):
    st = patched_module
    monkeypatch.setattr(st, "_block_services", AsyncMock())
    monkeypatch.setattr(st, "_notify_parents", AsyncMock())

    import logging
    with caplog.at_level(logging.INFO, logger="force-flow.screen-time"):
        asyncio.run(st._activity_on_hard_stop(None, _hard_stop_decision()))
        asyncio.run(st._activity_on_hard_stop(None, _hard_stop_decision()))

    shadow_logs = [r for r in caplog.records if "SHADOW" in r.getMessage()]
    assert len(shadow_logs) == 1


def test_enforce_actuates_block_when_enabled(patched_module, monkeypatch):
    st = patched_module
    st._config["activity_caps_enforce"] = True
    assert st._activity_caps_enforce() is True

    block = AsyncMock()
    monkeypatch.setattr(st, "_block_services", block)
    monkeypatch.setattr(st, "_notify_parents", AsyncMock())

    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)
    asyncio.run(st._activity_on_hard_stop(None, _hard_stop_decision()))

    expected_macs = st._activity_member_macs("jordan")
    assert block.call_count == len(expected_macs) >= 1
    assert ("jordan", "social") in st._activity_hard_stopped[today]


def test_shadow_then_enforce_same_day_still_blocks(patched_module, monkeypatch):
    st = patched_module
    block = AsyncMock()
    monkeypatch.setattr(st, "_block_services", block)
    monkeypatch.setattr(st, "_notify_parents", AsyncMock())

    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)

    # 1) Shadow hit (enforcement off) — logs, no actuation.
    asyncio.run(st._activity_on_hard_stop(None, _hard_stop_decision()))
    assert block.call_count == 0

    # 2) Enforcement flipped on later the SAME day — the prior shadow mark must
    #    NOT satisfy the real once-per-day guard; the block fires.
    st._config["activity_caps_enforce"] = True
    asyncio.run(st._activity_on_hard_stop(None, _hard_stop_decision()))
    assert block.call_count == len(st._activity_member_macs("jordan"))
