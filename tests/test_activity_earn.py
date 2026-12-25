"""Pillar (d): physical-activity (steps) -> entertainment credit.

Two layers proven:
  1. activity.earn pure filtering — provenance (drop manual / 3rd-party Health
     samples, keep iPhone motion coprocessor) + plausibility (steps must
     reconcile with walking distance; reject non-physiological) + intra-batch
     dedupe.
  2. The /screen/activity/steps endpoint over real sqlite: SHADOW + UNARMED by
     default (no ledger write), capped sub-cap, and idempotent SET crediting
     when armed (re-posting the same cumulative steps never double-credits).
"""
from __future__ import annotations

import sqlite3
from unittest.mock import AsyncMock

import pytest

from activity.earn import (
    StepSample,
    accepted_steps,
    steps_to_minutes,
    parse_step_samples,
)

JORDAN = "jordan"


# -- pure provenance + plausibility -----------------------------------------

def test_manual_and_third_party_samples_dropped():
    samples = [
        StepSample(steps=4000, distance_m=3000, source="iPhone", device="Jordan iPhone"),
        StepSample(steps=9000, distance_m=7000, manual=True, source="iPhone"),   # hand-typed
        StepSample(steps=8000, distance_m=6000, source="FitBuddy 3rd-party app"),  # 3rd-party
        StepSample(steps=5000, distance_m=4000, source="unknown"),               # no hint
    ]
    # Only the first (iPhone motion, no manual flag) counts.
    assert accepted_steps(samples) == 4000


def test_non_physiological_distance_rejected():
    samples = [
        # 100000 steps in 50 m -> stride 0.0005 m -> impossible.
        StepSample(steps=100000, distance_m=50, source="iPhone"),
        # 100 steps over 5000 m -> stride 50 m -> impossible.
        StepSample(steps=100, distance_m=5000, source="iPhone"),
        # plausible: 5000 steps over 3500 m -> stride 0.7 m.
        StepSample(steps=5000, distance_m=3500, source="iPhone"),
    ]
    assert accepted_steps(samples) == 5000


def test_duplicate_samples_not_double_counted():
    s = StepSample(steps=3000, distance_m=2200, source="iPhone", device="A")
    assert accepted_steps([s, s, s]) == 3000  # intra-batch dedupe


def test_steps_to_minutes_capped_and_monotonic():
    assert steps_to_minutes(0) == 0
    assert steps_to_minutes(3500, steps_per_minute=1000, cap_minutes=20) == 3
    assert steps_to_minutes(50000, steps_per_minute=1000, cap_minutes=20) == 20  # sub-cap


def test_parse_step_samples_tolerates_single_dict():
    parsed = parse_step_samples({"steps": "4000", "distance": 3000, "source": "iPhone"})
    assert len(parsed) == 1 and parsed[0].steps == 4000 and parsed[0].distance_m == 3000.0


# -- endpoint --------------------------------------------------------------

class _Req:
    def __init__(self, payload):
        self._p = payload
        self.remote = "127.0.0.1"
        self.headers = {}

    async def json(self):
        return self._p


def _balance(st, member=JORDAN):
    db = sqlite3.connect(str(st.DB_PATH))
    try:
        row = db.execute(
            "SELECT COALESCE(SUM(minutes),0) FROM credits WHERE member=? AND redeemed=0",
            (member,)).fetchone()
        return int(row[0] or 0)
    finally:
        db.close()


async def test_steps_endpoint_shadow_writes_no_credit(patched_module):
    st = patched_module
    st._config["activity_earn"] = {"steps_per_minute": 1000, "daily_cap_minutes": 20}
    assert st._activity_earn_enforce() is False  # UNARMED default
    req = _Req({"target": JORDAN, "samples": [
        {"steps": 8000, "distance_m": 6000, "source": "iPhone", "device": "Jordan iPhone"},
        {"steps": 5000, "distance_m": 99, "source": "iPhone"},   # impossible -> dropped
        {"steps": 4000, "distance_m": 3000, "manual": True, "source": "iPhone"},  # dropped
    ]})
    resp = await st.handle_screen_activity_steps(req)
    import json
    body = json.loads(resp.text)
    assert body["accepted_steps"] == 8000
    assert body["desired_reward_minutes"] == 8  # 8000/1000
    assert body["enforced"] is False
    assert body["granted"] == 0
    assert _balance(st) == 0  # SHADOW: nothing written


async def test_steps_endpoint_armed_grants_capped(patched_module, monkeypatch):
    st = patched_module
    st._config["activity_earn"] = {"steps_per_minute": 1000, "daily_cap_minutes": 20}
    st._config["activity_earn_enforce"] = True
    monkeypatch.setattr(st, "_sonos_warning", AsyncMock())
    monkeypatch.setattr(st, "_notify_parents", AsyncMock())

    req = _Req({"target": JORDAN, "steps": 50000, "distance_m": 35000, "source": "iPhone"})
    resp = await st.handle_screen_activity_steps(req)
    import json
    body = json.loads(resp.text)
    assert body["desired_reward_minutes"] == 20  # sub-cap
    assert body["granted"] == 20
    assert _balance(st) == 20


async def test_steps_endpoint_armed_idempotent(patched_module, monkeypatch):
    st = patched_module
    st._config["activity_earn"] = {"steps_per_minute": 1000, "daily_cap_minutes": 20}
    st._config["activity_earn_enforce"] = True
    monkeypatch.setattr(st, "_sonos_warning", AsyncMock())
    monkeypatch.setattr(st, "_notify_parents", AsyncMock())

    payload = {"target": JORDAN, "steps": 8000, "distance_m": 6000, "source": "iPhone"}
    await st.handle_screen_activity_steps(_Req(payload))
    assert _balance(st) == 8
    # Re-post the SAME cumulative steps_today: SET semantics -> no new credit.
    await st.handle_screen_activity_steps(_Req(payload))
    assert _balance(st) == 8, "re-posting same steps must not double-credit"

    # More steps later in the day -> only the delta is granted.
    await st.handle_screen_activity_steps(_Req(
        {"target": JORDAN, "steps": 12000, "distance_m": 9000, "source": "iPhone"}))
    assert _balance(st) == 12  # 12000/1000 = 12 total, +4 delta


async def test_steps_endpoint_rejects_non_child(patched_module):
    st = patched_module
    resp = await st.handle_screen_activity_steps(_Req({"target": "morgan", "steps": 9000}))
    assert resp.status == 400
