"""Per-child cross-device budgets (SHADOW), budgets.py + engine hook.

The budget is v4's differentiator: ONE daily entertainment allowance per kid,
metered across every device they own (iPhone + iPad + console + …) from the
same `category_activity` rows the content-aware caps read.

Contract under test:
  * budgets.compute_budget is PURE — injected conn + now + macs, no globals.
  * used = sum of category_activity minutes for the member's MACs in the
    entertainment groups (gaming, video_streaming, social), LOGICAL day —
    the noon-boundary convention screen_time already uses for nights
    (03:00 belongs to the prior day; the budget does not reset at midnight
    while the kid is still up).
  * Config `family.<kid>.budget: {daily_minutes, warn_at_pct}` is OPTIONAL —
    absent (or malformed) means feature off: no budget key in any payload.
  * Enforcement is SHADOW by default (`budget_enforce` falsy): an exhausted
    budget logs a once-per-logical-day marker and never touches a block path.
    Armed, it routes through the EXISTING activity hard-stop dispatcher.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest

import budgets
from activity import SCHEMA_SQL as ACTIVITY_SCHEMA_SQL
from activity.thresholds import ThresholdAction


# ── helpers ────────────────────────────────────────────────────────────────

JORDAN_PHONE = "AA:BB:CC:DD:EE:01"
JORDAN_IPAD = "AA:BB:CC:DD:EE:02"
OTHER_MAC = "FF:FF:FF:FF:FF:99"


def _mem_db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(ACTIVITY_SCHEMA_SQL)
    return conn


def _seed(conn, mac, category, start_dt, minutes, seconds=60):
    """Insert `minutes` consecutive minute-buckets starting at start_dt."""
    base = int(start_dt.timestamp() // 60)
    rows = [(base + i, mac.upper(), category, seconds, 0, 0, "test")
            for i in range(minutes)]
    conn.executemany(
        "INSERT INTO category_activity "
        "(minute_bucket, mac, category, seconds, bytes_in, bytes_out, source) "
        "VALUES (?,?,?,?,?,?,?)", rows)
    conn.commit()


def _seed_engine(stt, mac, category, start_dt, minutes):
    db = sqlite3.connect(str(stt.DB_PATH))
    try:
        _seed(db, mac, category, start_dt, minutes)
    finally:
        db.close()


# ── logical day (noon boundary, reused convention) ─────────────────────────

def test_logical_day_start_noon_rule():
    # 03:00 belongs to the PRIOR day's logical night -> day started prior noon.
    assert budgets.logical_day_start(datetime(2026, 7, 15, 3, 0)) == \
        datetime(2026, 7, 14, 12, 0)
    # Afternoon belongs to today -> day started today at noon.
    assert budgets.logical_day_start(datetime(2026, 7, 15, 13, 45)) == \
        datetime(2026, 7, 15, 12, 0)
    # Exactly noon opens the new logical day (matches `dt.hour >= 12`).
    assert budgets.logical_day_start(datetime(2026, 7, 15, 12, 0)) == \
        datetime(2026, 7, 15, 12, 0)


# ── metering math ──────────────────────────────────────────────────────────

def test_compute_budget_metering_math():
    conn = _mem_db()
    now = datetime(2026, 7, 15, 18, 0)
    start = datetime(2026, 7, 15, 14, 0)  # inside the logical day (noon+)
    _seed(conn, JORDAN_PHONE, "roblox", start, 30)                 # gaming
    _seed(conn, JORDAN_IPAD, "youtube", start, 20)                 # video_streaming
    _seed(conn, JORDAN_PHONE, "tiktok", start + timedelta(hours=1), 10)  # social
    _seed(conn, JORDAN_PHONE, "khan_academy", start, 15)           # educational: NOT counted
    _seed(conn, JORDAN_PHONE, "discord", start, 15)                # messaging: NOT counted
    _seed(conn, OTHER_MAC, "roblox", start, 40)                    # not his MAC: NOT counted

    b = budgets.compute_budget(
        conn, "jordan", {"daily_minutes": 120}, now,
        macs=[JORDAN_PHONE, JORDAN_IPAD])
    assert b == {
        "daily_minutes": 120,
        "used_minutes": 60,
        "remaining_minutes": 60,
        "warn_at_pct": 80,   # default
        "armed": False,      # default
    }


def test_compute_budget_partial_minutes_floor():
    conn = _mem_db()
    now = datetime(2026, 7, 15, 18, 0)
    # 3 buckets x 30s = 90s = 1.5 min -> floors to 1.
    _seed(conn, JORDAN_PHONE, "netflix", datetime(2026, 7, 15, 14, 0), 3,
          seconds=30)
    b = budgets.compute_budget(
        conn, "jordan", {"daily_minutes": 60}, now, macs=[JORDAN_PHONE])
    assert b["used_minutes"] == 1
    assert b["remaining_minutes"] == 59


def test_compute_budget_logical_day_boundary_0300_counts_to_prior_day():
    conn = _mem_db()
    # Evening gaming on the 14th + a 02:30 session on the 15th.
    _seed(conn, JORDAN_PHONE, "roblox", datetime(2026, 7, 14, 22, 0), 40)
    _seed(conn, JORDAN_PHONE, "roblox", datetime(2026, 7, 15, 2, 30), 20)

    # At 03:00 the logical day is still the 14th -> BOTH sessions count.
    b_night = budgets.compute_budget(
        conn, "jordan", {"daily_minutes": 120}, datetime(2026, 7, 15, 3, 0),
        macs=[JORDAN_PHONE])
    assert b_night["used_minutes"] == 60
    assert b_night["remaining_minutes"] == 60

    # After noon on the 15th a fresh logical day opened -> neither counts.
    b_next = budgets.compute_budget(
        conn, "jordan", {"daily_minutes": 120}, datetime(2026, 7, 15, 13, 0),
        macs=[JORDAN_PHONE])
    assert b_next["used_minutes"] == 0
    assert b_next["remaining_minutes"] == 120


def test_compute_budget_remaining_clamped_and_flags_echo():
    conn = _mem_db()
    now = datetime(2026, 7, 15, 18, 0)
    _seed(conn, JORDAN_PHONE, "roblox", datetime(2026, 7, 15, 13, 0), 90)
    b = budgets.compute_budget(
        conn, "jordan", {"daily_minutes": 60, "warn_at_pct": 50}, now,
        macs=[JORDAN_PHONE], armed=True)
    assert b["used_minutes"] == 90
    assert b["remaining_minutes"] == 0   # clamped, never negative
    assert b["warn_at_pct"] == 50
    assert b["armed"] is True


def test_compute_budget_absent_or_malformed_cfg_is_off():
    conn = _mem_db()
    now = datetime(2026, 7, 15, 18, 0)
    for cfg in (None, {}, {"warn_at_pct": 80}, {"daily_minutes": "plenty"},
                {"daily_minutes": -5}, {"daily_minutes": float("inf")}, "120"):
        assert budgets.compute_budget(
            conn, "jordan", cfg, now, macs=[JORDAN_PHONE]) is None
    # An error here would stop the budgets of the children after this one, in each round.
    b = budgets.compute_budget(
        conn, "jordan", {"daily_minutes": 60, "warn_at_pct": float("inf")}, now, macs=[JORDAN_PHONE])
    assert b["warn_at_pct"] == budgets.DEFAULT_WARN_AT_PCT


def test_compute_budget_no_macs_uses_zero():
    conn = _mem_db()
    b = budgets.compute_budget(
        conn, "jordan", {"daily_minutes": 45}, datetime(2026, 7, 15, 18, 0),
        macs=[])
    assert b["used_minutes"] == 0
    assert b["remaining_minutes"] == 45


# ── payload exposure: /screen/status + /screen/limits ──────────────────────

class _Req:
    def __init__(self, headers=None, query=None, remote="127.0.0.1",
                 method="GET", path="/screen/limits"):
        self.headers = headers or {}
        self.query = query or {}
        self.remote = remote
        self.method = method
        self.path = path


async def test_status_and_limits_have_no_budget_key_when_unconfigured(patched_module):
    stt = patched_module
    assert "budget" not in stt._config["family"]["jordan"]

    resp = await stt.handle_screen_status(object())
    jordan = [c for c in json.loads(resp.text)["children"]
              if c["name"] == "jordan"][0]
    assert "budget" not in jordan

    resp = await stt.handle_screen_limits(_Req(query={"member": "jordan"}))
    assert "budget" not in json.loads(resp.text)


async def test_status_and_limits_expose_budget_when_configured(patched_module):
    stt = patched_module
    stt._config["family"]["jordan"]["budget"] = {"daily_minutes": 120}
    # Seed 10 min of gaming from the CURRENT logical day start so the count is
    # deterministic no matter what wall-clock hour the suite runs at.
    day_start = budgets.logical_day_start(datetime.now())
    _seed_engine(stt, JORDAN_PHONE, "roblox", day_start, 10)

    resp = await stt.handle_screen_status(object())
    jordan = [c for c in json.loads(resp.text)["children"]
              if c["name"] == "jordan"][0]
    assert jordan["budget"] == {
        "daily_minutes": 120,
        "used_minutes": 10,
        "remaining_minutes": 110,
        "warn_at_pct": 80,
        "armed": False,
    }

    resp = await stt.handle_screen_limits(_Req(query={"member": "jordan"}))
    body = json.loads(resp.text)
    assert body["budget"]["used_minutes"] == 10
    assert body["budget"]["remaining_minutes"] == 110
    # Privacy: the budget payload leaks no device MACs.
    assert "mac" not in resp.text.lower()


# ── cadence hook: SHADOW default vs armed ──────────────────────────────────

async def test_budget_shadow_exhausted_logs_only_no_block(patched_module, monkeypatch, caplog):
    stt = patched_module
    assert stt._budget_enforce() is False  # default: SHADOW
    stt._config["family"]["jordan"]["budget"] = {"daily_minutes": 5}
    now = datetime.now()
    day_start = budgets.logical_day_start(now)
    _seed_engine(stt, JORDAN_PHONE, "roblox", day_start, 10)  # 10 > 5: exhausted

    block_spy = AsyncMock()
    dispatch_spy = AsyncMock(return_value=[])
    monkeypatch.setattr(stt, "_block_services", block_spy)
    monkeypatch.setattr(stt, "_activity_dispatch_decisions", dispatch_spy)

    with caplog.at_level(logging.INFO, logger="force-flow.screen-time"):
        await stt._evaluate_budgets(None, now=now)
        await stt._evaluate_budgets(None, now=now)  # second tick: no re-log

    block_spy.assert_not_called()
    dispatch_spy.assert_not_called()
    markers = [r for r in caplog.records
               if "BUDGET EXHAUSTED [SHADOW" in r.getMessage()]
    assert len(markers) == 1  # once per logical day, not once per tick
    assert "jordan" in markers[0].getMessage()


async def test_budget_under_limit_no_marker(patched_module, caplog):
    stt = patched_module
    stt._config["family"]["jordan"]["budget"] = {"daily_minutes": 500}
    now = datetime.now()
    _seed_engine(stt, JORDAN_PHONE, "roblox", budgets.logical_day_start(now), 10)
    with caplog.at_level(logging.INFO, logger="force-flow.screen-time"):
        await stt._evaluate_budgets(None, now=now)
    assert not [r for r in caplog.records
                if "BUDGET EXHAUSTED" in r.getMessage()]


async def test_budget_armed_routes_through_dispatcher(patched_module, monkeypatch):
    stt = patched_module
    stt._config["budget_enforce"] = True
    stt._config["family"]["jordan"]["budget"] = {"daily_minutes": 5}
    now = datetime.now()
    _seed_engine(stt, JORDAN_PHONE, "roblox", budgets.logical_day_start(now), 10)

    hard_stop_spy = AsyncMock()
    monkeypatch.setattr(stt, "_activity_on_hard_stop", hard_stop_spy)

    await stt._evaluate_budgets(None, now=now)

    # The REAL dispatcher routed one HARD_STOP decision per budget group into
    # the existing hard-stop path (which owns actuation, retries, and its own
    # deeper activity_caps_enforce shadow gate).
    assert hard_stop_spy.await_count == len(budgets.BUDGET_GROUPS)
    decisions = [call.args[1] for call in hard_stop_spy.await_args_list]
    assert {d.group for d in decisions} == set(budgets.BUDGET_GROUPS)
    for d in decisions:
        assert d.action == ThresholdAction.HARD_STOP
        assert d.member == "jordan"
        assert d.current_minutes == 10
        assert d.limit_minutes == 5


async def test_budget_unconfigured_member_never_evaluated(patched_module, monkeypatch, caplog):
    stt = patched_module
    stt._config["budget_enforce"] = True  # armed, but nobody has a budget
    hard_stop_spy = AsyncMock()
    monkeypatch.setattr(stt, "_activity_on_hard_stop", hard_stop_spy)
    with caplog.at_level(logging.INFO, logger="force-flow.screen-time"):
        await stt._evaluate_budgets(None)
    hard_stop_spy.assert_not_called()
