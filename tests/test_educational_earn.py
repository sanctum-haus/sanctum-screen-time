"""Pillar (b): EDUCATIONAL minutes EARN entertainment credit.

Shadow-by-default: the earn loop LOGS the reward-minutes it would grant and
writes NOTHING to the credits ledger until `educational_earn_enforce` is armed.
When armed, crediting is idempotent SET-semantics (capped f(edu-minutes today),
last-write-wins, not +=) so re-running the loop never double-credits.

Contracts-at-the-Boundary: the ONLY mocks are the Sonos/parent notifiers that
handle_credit_grant fires on a real grant. The category->group classification,
the sqlite aggregation, the ledger write, and the daily-cap math all run for
real through the production code paths.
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


def _seed_category_minutes(st, category, minutes, mac=JORDAN_PHONE):
    """Write `minutes` of `category` activity for jordan inside the 24h window."""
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
        rows = [(base + i, mac, category, 60, 0, 0, "test") for i in range(minutes)]
        db.executemany(
            "INSERT INTO category_activity "
            "(minute_bucket, mac, category, seconds, bytes_in, bytes_out, source) "
            "VALUES (?,?,?,?,?,?,?)", rows)
        db.commit()
    finally:
        db.close()


def _credit_balance(st, member="jordan"):
    db = sqlite3.connect(str(st.DB_PATH))
    try:
        row = db.execute(
            "SELECT COALESCE(SUM(minutes),0) FROM credits WHERE member=? AND redeemed=0",
            (member,)).fetchone()
        return int(row[0] or 0)
    finally:
        db.close()


def _arm_educational(st, ratio=0.5, cap=30):
    st._config["educational_earn"] = {"ratio": ratio, "daily_cap_minutes": cap}


# -- shadow (default) --------------------------------------------------------

async def test_shadow_logs_would_grant_and_writes_no_credit(patched_module, caplog):
    st = patched_module
    _arm_educational(st)
    assert st._educational_earn_enforce() is False  # default UNARMED
    _seed_category_minutes(st, "khan_academy", 40)  # 40 edu-min

    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)
    with caplog.at_level(logging.INFO, logger="force-flow.screen-time"):
        async with aiohttp.ClientSession() as session:
            summary = await st._activity_educational_earn(session, today)

    # 40 edu-min * 0.5 = 20 would-grant (under the 30 cap).
    assert summary["jordan"]["educational_minutes"] == 40
    assert summary["jordan"]["desired_reward"] == 20
    assert summary["jordan"]["enforced"] is False
    # NOTHING written to the ledger in shadow.
    assert _credit_balance(st) == 0
    shadow_logs = [r for r in caplog.records if "EDUCATIONAL EARN [SHADOW" in r.getMessage()]
    assert len(shadow_logs) == 1


async def test_shadow_logs_once_until_amount_changes(patched_module, caplog):
    st = patched_module
    _arm_educational(st)
    _seed_category_minutes(st, "duolingo", 20)  # -> would grant 10
    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)
    with caplog.at_level(logging.INFO, logger="force-flow.screen-time"):
        async with aiohttp.ClientSession() as session:
            await st._activity_educational_earn(session, today)
            # Re-run with no new edu minutes -> no new shadow log (deduped).
            await st._activity_educational_earn(session, today)
    assert len([r for r in caplog.records
                if "EDUCATIONAL EARN [SHADOW" in r.getMessage()]) == 1


# -- armed -------------------------------------------------------------------

async def test_armed_grants_capped_credit(patched_module, monkeypatch):
    st = patched_module
    _arm_educational(st, ratio=0.5, cap=30)
    st._config["educational_earn_enforce"] = True
    monkeypatch.setattr(st, "_sonos_warning", AsyncMock())
    monkeypatch.setattr(st, "_notify_parents", AsyncMock())

    _seed_category_minutes(st, "wikipedia", 100)  # 100*0.5 = 50, capped to 30
    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)
    async with aiohttp.ClientSession() as session:
        summary = await st._activity_educational_earn(session, today)

    assert summary["jordan"]["desired_reward"] == 30  # sub-cap enforced
    assert _credit_balance(st) == 30


async def test_armed_is_idempotent_no_double_credit(patched_module, monkeypatch):
    st = patched_module
    _arm_educational(st, ratio=0.5, cap=30)
    st._config["educational_earn_enforce"] = True
    monkeypatch.setattr(st, "_sonos_warning", AsyncMock())
    monkeypatch.setattr(st, "_notify_parents", AsyncMock())

    _seed_category_minutes(st, "khan_academy", 40)  # -> 20
    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)
    async with aiohttp.ClientSession() as session:
        await st._activity_educational_earn(session, today)
        assert _credit_balance(st) == 20
        # Re-run: SET semantics -> desired still 20, already 20, delta 0.
        await st._activity_educational_earn(session, today)
    assert _credit_balance(st) == 20, "re-run must not double-credit (set, not +=)"


async def test_armed_grants_only_delta_when_edu_grows(patched_module, monkeypatch):
    st = patched_module
    _arm_educational(st, ratio=0.5, cap=30)
    st._config["educational_earn_enforce"] = True
    monkeypatch.setattr(st, "_sonos_warning", AsyncMock())
    monkeypatch.setattr(st, "_notify_parents", AsyncMock())

    _seed_category_minutes(st, "brilliant", 20)  # -> 10
    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)
    async with aiohttp.ClientSession() as session:
        await st._activity_educational_earn(session, today)
        assert _credit_balance(st) == 10
        _seed_category_minutes(st, "duolingo", 20)  # +20 edu (distinct cat) -> 40 total -> 20
        await st._activity_educational_earn(session, today)
    assert _credit_balance(st) == 20, "second pass grants only the +10 delta"


async def test_non_educational_minutes_earn_nothing(patched_module):
    st = patched_module
    _arm_educational(st)
    _seed_category_minutes(st, "youtube", 120)  # entertainment, not educational
    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)
    async with aiohttp.ClientSession() as session:
        summary = await st._activity_educational_earn(session, today)
    assert summary["jordan"]["educational_minutes"] == 0
    assert summary["jordan"]["desired_reward"] == 0
