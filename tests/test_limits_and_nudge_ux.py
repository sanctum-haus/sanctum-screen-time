"""Pillar (e): kid-facing UX.

  * _activity_on_nudge nudges the kid PRIVATELY (iMessage) BEFORE the house-wide
    Sonos mention, and is SHADOW-gated (sends nothing while caps run in shadow).
  * GET /screen/limits is a READ-ONLY view a scoped kid token can reach; the kid
    token is honoured only for that route, scopes to its own member, and cannot
    read a sibling or mutate anything.
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

import screen_time as st
from activity.thresholds import ThresholdAction, ThresholdDecision


def _nudge_decision():
    return ThresholdDecision(
        action=ThresholdAction.NUDGE, member="jordan", group="social",
        current_minutes=45, limit_minutes=60, nudge_mark_crossed=45)


# -- nudge UX ----------------------------------------------------------------

async def test_nudge_imessage_before_sonos(patched_module, monkeypatch):
    stt = patched_module
    stt._config["activity_caps_enforce"] = True  # armed so the nudge actuates
    stt._config["family"]["jordan"]["notify_imessage"] = "+15555550101"

    order = []
    async def fake_imsg(to, msg):
        order.append(("imessage", to))
        return True
    async def fake_sonos(session, msg, rooms=None):
        order.append(("sonos", None))
        return True
    monkeypatch.setattr(stt, "_send_imessage_to", fake_imsg)
    monkeypatch.setattr(stt, "_sonos_warning", fake_sonos)

    await stt._activity_on_nudge(None, _nudge_decision())

    assert [k for k, _ in order] == ["imessage", "sonos"], order
    assert order[0][1] == "+15555550101"


async def test_nudge_shadow_sends_nothing(patched_module, monkeypatch, caplog):
    import logging
    stt = patched_module
    assert stt._activity_caps_enforce() is False  # default shadow
    stt._config["family"]["jordan"]["notify_imessage"] = "+15555550101"
    imsg = AsyncMock()
    sonos = AsyncMock()
    monkeypatch.setattr(stt, "_send_imessage_to", imsg)
    monkeypatch.setattr(stt, "_sonos_warning", sonos)

    with caplog.at_level(logging.INFO, logger="force-flow.screen-time"):
        await stt._activity_on_nudge(None, _nudge_decision())

    imsg.assert_not_called()
    sonos.assert_not_called()
    assert any("ACTIVITY NUDGE [SHADOW" in r.getMessage() for r in caplog.records)


# -- kid token ---------------------------------------------------------------

class _Req:
    def __init__(self, headers=None, query=None, remote="192.168.2.5", method="GET",
                 path="/screen/limits"):
        self.headers = headers or {}
        self.query = query or {}
        self.remote = remote
        self.method = method
        self.path = path


def test_resolve_kid_token_member(patched_module):
    stt = patched_module
    stt._config["family"]["jordan"]["limits_token"] = "kid-secret-tok"
    assert stt._resolve_kid_token_member(
        _Req(headers={"Authorization": "Bearer kid-secret-tok"})) == "jordan"
    assert stt._resolve_kid_token_member(
        _Req(headers={"Authorization": "Bearer wrong"})) is None
    assert stt._resolve_kid_token_member(_Req(headers={})) is None


async def test_auth_guard_allows_limits_with_kid_token(patched_module, monkeypatch):
    stt = patched_module
    monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
    monkeypatch.setattr(stt, "SCREEN_CONTROL_TOKEN_FILE", stt.Path("/nonexistent-xyz"))
    stt._config["family"]["jordan"]["limits_token"] = "kid-secret-tok"

    handler = AsyncMock(return_value="OK")
    # Valid kid token from a LAN device -> allowed for /screen/limits only.
    req = _Req(headers={"Authorization": "Bearer kid-secret-tok"})
    assert await stt.screen_auth_guard(req, handler) == "OK"
    handler.assert_awaited_once()


async def test_auth_guard_blocks_limits_without_token(patched_module, monkeypatch):
    stt = patched_module
    monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
    monkeypatch.setattr(stt, "SCREEN_CONTROL_TOKEN_FILE", stt.Path("/nonexistent-xyz"))
    handler = AsyncMock(return_value="OK")
    res = await stt.screen_auth_guard(_Req(headers={}), handler)
    assert res.status == 401
    handler.assert_not_awaited()


async def test_kid_token_cannot_reach_mutation_route(patched_module, monkeypatch):
    stt = patched_module
    monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
    monkeypatch.setattr(stt, "SCREEN_CONTROL_TOKEN_FILE", stt.Path("/nonexistent-xyz"))
    stt._config["family"]["jordan"]["limits_token"] = "kid-secret-tok"
    handler = AsyncMock(return_value="OK")
    # Same valid kid token, but against an unblock route -> still 401.
    req = _Req(headers={"Authorization": "Bearer kid-secret-tok"},
               method="POST", path="/screen/unblock")
    res = await stt.screen_auth_guard(req, handler)
    assert res.status == 401
    handler.assert_not_awaited()


# -- limits endpoint ---------------------------------------------------------

def _seed(stt, category, minutes, mac="AA:BB:CC:DD:EE:01"):
    db = sqlite3.connect(str(stt.DB_PATH))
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


async def test_limits_reports_usage_and_remaining(patched_module):
    stt = patched_module
    stt._config["family"]["jordan"]["activity_limits"] = {
        "social": {"daily_minutes": 60, "hard_stop_at": 60},
    }
    _seed(stt, "tiktok", 25)  # 25 of 60 used
    resp = await stt.handle_screen_limits(_Req(query={"member": "jordan"},
                                               remote="127.0.0.1"))
    body = json.loads(resp.text)
    assert body["member"] == "jordan"
    assert body["groups"]["social"]["used_minutes"] == 25
    assert body["groups"]["social"]["remaining_minutes"] == 35
    assert "mac" not in resp.text.lower()  # privacy: no device MACs leaked


async def test_limits_kid_token_scopes_to_own_member(patched_module):
    stt = patched_module
    stt._config["family"]["jordan"]["limits_token"] = "kid-secret-tok"
    stt._config["family"]["jordan"]["activity_limits"] = {
        "social": {"daily_minutes": 60, "hard_stop_at": 60}}
    # A kid token that tries to spoof ?member=dan must still resolve to jordan.
    req = _Req(headers={"Authorization": "Bearer kid-secret-tok"},
               query={"member": "dan"})
    resp = await stt.handle_screen_limits(req)
    body = json.loads(resp.text)
    assert body["member"] == "jordan"  # spoofed query ignored


async def test_limits_surfaces_credit_balance_and_earned(patched_module):
    stt = patched_module
    db = sqlite3.connect(str(stt.DB_PATH))
    try:
        from datetime import datetime
        ts = datetime.now().isoformat()
        db.execute("INSERT INTO credits (timestamp, member, reason, minutes, granted_by) "
                   "VALUES (?,?,?,?,?)", (ts, "jordan", "educational 40min", 20, "auto:educational"))
        db.commit()
    finally:
        db.close()
    resp = await stt.handle_screen_limits(_Req(query={"member": "jordan"}, remote="127.0.0.1"))
    body = json.loads(resp.text)
    assert body["credit_balance_minutes"] == 20
    assert body["earned_today"]["educational"] == 20
