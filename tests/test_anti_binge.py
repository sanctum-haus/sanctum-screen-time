"""Pillar (c): anti-binge CONTINUOUS-session tracker (shadow-logged).

Two layers proven:
  1. The pure _session_run_minutes walk — short gaps bridged (the airplane-mode /
     feed-quiet hardening: a gap must NOT silently reset the session), long gaps
     end the session.
  2. The real _activity_binge_evaluate over real sqlite: nudge at ~45 min
     unbroken, would-hard-stop at ~60, both SHADOW-logged, never actuated.
"""
from __future__ import annotations

import logging
import sqlite3
import time

import aiohttp

from activity.aggregator import _session_run_minutes, current_session_minutes

JORDAN_PHONE = "AA:BB:CC:DD:EE:01"


# -- pure session walk -------------------------------------------------------

def test_contiguous_run_counts_all_minutes():
    buckets = set(range(100, 160))  # 60 contiguous buckets ending at 159
    assert _session_run_minutes(buckets, now_bucket=159, gap_grace=5) == 60


def test_short_gap_is_bridged_not_reset():
    # 0..44 active, 45/46/47 quiet (3-min feed gap), 48..50 active. now=50.
    buckets = set(range(0, 45)) | {48, 49, 50}
    # grace 5 bridges the 3-min gap -> one 51-min session (crosses a 45 nudge).
    assert _session_run_minutes(buckets, now_bucket=50, gap_grace=5) == 51


def test_long_gap_ends_session():
    # 0..44 active, then a 6-min gap, then 51..53. now=53, grace 5.
    buckets = set(range(0, 45)) | {51, 52, 53}
    # The long gap is NOT bridged: current session is only the last run (3 min).
    assert _session_run_minutes(buckets, now_bucket=53, gap_grace=5) == 3


def test_stale_activity_is_not_a_current_session():
    # Last activity ended 30 buckets ago -> older than grace -> no current binge.
    buckets = set(range(0, 45))
    assert _session_run_minutes(buckets, now_bucket=75, gap_grace=5) == 0


def test_feed_quiet_at_grace_boundary_still_current():
    # Last active bucket exactly `grace` ago is still "current".
    buckets = set(range(0, 46))  # last active = 45
    assert _session_run_minutes(buckets, now_bucket=50, gap_grace=5) == 46


# -- DB-backed session rollup ------------------------------------------------

def _seed(db, category, buckets, mac=JORDAN_PHONE):
    rows = [(b, mac, category, 60, 0, 0, "test") for b in buckets]
    db.executemany(
        "INSERT INTO category_activity "
        "(minute_bucket, mac, category, seconds, bytes_in, bytes_out, source) "
        "VALUES (?,?,?,?,?,?,?)", rows)
    db.commit()


def test_current_session_minutes_rolls_up_to_group(patched_module):
    st = patched_module
    now = time.time()
    nb = int(now // 60)
    db = sqlite3.connect(str(st.DB_PATH))
    try:
        # netflix then youtube, both video_streaming, contiguous for 50 min.
        _seed(db, "netflix", range(nb - 49, nb - 24))
        _seed(db, "youtube", range(nb - 24, nb + 1))
        sessions = current_session_minutes(db, [JORDAN_PHONE], now_ts=now, by="group")
    finally:
        db.close()
    assert sessions.get("video_streaming") == 50


# -- shadow evaluate ---------------------------------------------------------

def _seed_session(st, category, minutes):
    db = sqlite3.connect(str(st.DB_PATH))
    try:
        nb = int(time.time() // 60)
        _seed(db, category, range(nb - minutes + 1, nb + 1))
    finally:
        db.close()


async def test_binge_nudge_is_shadow_logged(patched_module, caplog):
    st = patched_module
    st._config["family"]["jordan"]["activity_limits"] = {
        "social": {"daily_minutes": 999, "session_nudge_at": 45,
                   "session_hard_stop_at": 60},
    }
    _seed_session(st, "tiktok", 47)  # 47 min unbroken social -> nudge, not stop
    with caplog.at_level(logging.INFO, logger="force-flow.screen-time"):
        async with aiohttp.ClientSession() as session:
            summary = await st._activity_binge_evaluate(session)
    assert summary["jordan"]["social"]["session_minutes"] == 47
    assert summary["jordan"]["social"]["level"] == "nudge"
    msgs = [r.getMessage() for r in caplog.records]
    assert any("ANTI-BINGE NUDGE [SHADOW" in m for m in msgs)
    assert not any("ANTI-BINGE HARD_STOP" in m for m in msgs)


async def test_binge_hardstop_is_shadow_logged_never_actuates(patched_module, caplog, monkeypatch):
    st = patched_module
    # Even with content-cap enforcement ON, binge stays shadow-only this slice.
    st._config["activity_caps_enforce"] = True
    from unittest.mock import AsyncMock
    block = AsyncMock()
    monkeypatch.setattr(st, "_block_services", block)
    st._config["family"]["jordan"]["activity_limits"] = {
        "gaming": {"daily_minutes": 999, "session_nudge_at": 45,
                   "session_hard_stop_at": 60},
    }
    _seed_session(st, "roblox", 65)  # 65 min unbroken gaming -> would-hard-stop
    with caplog.at_level(logging.INFO, logger="force-flow.screen-time"):
        async with aiohttp.ClientSession() as session:
            summary = await st._activity_binge_evaluate(session)
    assert summary["jordan"]["gaming"]["level"] == "stop"
    assert any("ANTI-BINGE HARD_STOP [SHADOW" in r.getMessage() for r in caplog.records)
    block.assert_not_called()  # SHADOW: no actuation


async def test_binge_logs_once_per_level(patched_module, caplog):
    st = patched_module
    st._config["family"]["jordan"]["activity_limits"] = {
        "social": {"session_nudge_at": 45, "session_hard_stop_at": 60},
    }
    _seed_session(st, "tiktok", 50)
    with caplog.at_level(logging.INFO, logger="force-flow.screen-time"):
        async with aiohttp.ClientSession() as session:
            await st._activity_binge_evaluate(session)
            await st._activity_binge_evaluate(session)  # same level -> no re-log
    assert len([r for r in caplog.records
                if "ANTI-BINGE NUDGE [SHADOW" in r.getMessage()]) == 1
