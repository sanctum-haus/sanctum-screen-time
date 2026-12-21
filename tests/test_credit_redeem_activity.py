"""E2E: earn -> redeem must clear the content-aware activity hard-stop AND
unblock the kid's PERSONAL devices.

Bug (council UX): handle_credit_redeem lifted only _overrides['shared'] and
unblocked the SHARED devices — it never touched the per-MAC activity-category
hard-stop that _activity_on_hard_stop placed on the kid's PERSONAL devices when
they hit a content cap (e.g. 60 min social). So a kid who hit a content cap,
earned credit, and redeemed it stayed blocked: redeem unblocked nothing on the
phone/iPad.

The two main tests drive the FULL chain through the REAL evaluator + REAL
threshold logic + REAL sqlite, with content-aware enforcement turned ON:

  insert over-cap social activity
    -> _evaluate_and_dispatch_activity (real)
    -> HARD_STOP decision (real thresholds) -> _activity_on_hard_stop (real)
    -> _block_services (assertion target)
    -> handle_credit_grant (real) -> handle_credit_redeem (real)
    -> assert the hard-stop is CLEARED AND _unblock_services was called on the
       kid's PERSONAL macs
    -> re-run the evaluator: assert NO re-block (the cap EXTENSION holds, so the
       still-over-pre-cap kid is not immediately re-stopped).

Contracts-at-the-Boundary: the ONLY mocks are _block_services / _unblock_services
(the actuation calls that would hit the live Firewalla) and the parent/Sonos
notifiers. Everything between the credit endpoint and those calls — the override,
the bonus/cap-extension, the hard-stop bookkeeping, the threshold evaluation, the
sqlite — runs for real.
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime
from unittest.mock import AsyncMock

import aiohttp
import pytest


# jordan (sample_config): phone_mac + 2 personal devices -> 2 distinct macs.
JORDAN_MACS = {"AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"}


class _FakeJsonReq:
    def __init__(self, payload):
        self._p = payload
        self.remote = "127.0.0.1"
        self.headers = {}

    async def json(self):
        return self._p


def _seed_social_minutes(st, minutes):
    """Write `minutes` of 'social' (tiktok) activity for jordan's phone — one
    60-second bucket per minute inside the current 24h aggregation window."""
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
        rows = [(base + i, "AA:BB:CC:DD:EE:01", "tiktok", 60, 0, 0, "test")
                for i in range(minutes)]
        db.executemany(
            "INSERT INTO category_activity "
            "(minute_bucket, mac, category, seconds, bytes_in, bytes_out, source) "
            "VALUES (?,?,?,?,?,?,?)", rows)
        db.commit()
    finally:
        db.close()


def _arm_enforced_social_cap(st, cap=60):
    """Give jordan a content-aware social cap and flip enforcement on (default
    is SHADOW, which never actuates)."""
    st._config["family"]["jordan"]["activity_limits"] = {
        "social": {"daily_minutes": cap, "nudge_at": [30, 45], "hard_stop_at": cap},
    }
    st._config["activity_caps_enforce"] = True


def _install_actuation_spies(st, monkeypatch):
    """Mock ONLY the live-Firewalla actuation boundary + notifiers; return the
    spies so tests can assert the real call chain reached them."""
    block = AsyncMock(return_value={"ok": True})
    unblock = AsyncMock(return_value={"ok": True, "cleaned": 1, "failures": []})
    monkeypatch.setattr(st, "_block_services", block)
    monkeypatch.setattr(st, "_unblock_services", unblock)
    monkeypatch.setattr(st, "_unblock_mac", AsyncMock(return_value={"ok": True}))
    monkeypatch.setattr(st, "_notify_parents", AsyncMock())
    monkeypatch.setattr(st, "_sonos_warning", AsyncMock())
    return block, unblock


async def _earn_and_redeem(st, minutes, payload_extra=None):
    grant = await st.handle_credit_grant(_FakeJsonReq(
        {"target": "jordan", "reason": "chores", "minutes": minutes, "granted_by": "dan"}))
    assert grant.status == 200, grant.text
    payload = {"target": "jordan", "minutes": minutes}
    if payload_extra:
        payload.update(payload_extra)
    redeem = await st.handle_credit_redeem(_FakeJsonReq(payload))
    return grant, redeem


# ── the full earn -> hard-stop -> redeem chain ────────────────────────────────


async def test_redeem_clears_hardstop_and_unblocks_personal_macs(patched_module, monkeypatch):
    st = patched_module
    _arm_enforced_social_cap(st, cap=60)
    block, unblock = _install_actuation_spies(st, monkeypatch)

    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)

    # 1) Kid blows past the social cap; the REAL evaluator must fire a hard-stop.
    _seed_social_minutes(st, 65)
    async with aiohttp.ClientSession() as session:
        summary = await st._evaluate_and_dispatch_activity(session)

    fired = [d for d in summary.get("jordan", []) if d["action"] == "hard_stop"]
    assert fired, f"expected a real hard_stop, got {summary}"
    assert ("jordan", "social") in st._activity_hard_stopped[today]
    # _block_services actuated once per personal mac.
    assert block.call_count == len(JORDAN_MACS)
    assert {c.args[1] for c in block.call_args_list} == JORDAN_MACS

    # 2) Earn + redeem 30 min.
    grant, redeem = await _earn_and_redeem(st, 30)
    assert redeem.status == 200, redeem.text

    # 3) The hard-stop is CLEARED for the kid/category...
    assert ("jordan", "social") not in st._activity_hard_stopped[today]
    # ...and the kid's PERSONAL macs were unblocked (the real actuation call).
    assert unblock.called, "redeem must call _unblock_services for the kid's devices"
    unblocked_macs = {c.args[1] for c in unblock.call_args_list}
    assert unblocked_macs == JORDAN_MACS, unblocked_macs
    # The bonus was recorded as a per-category cap extension.
    assert st._activity_bonus_minutes[today][("jordan", "social")] == 30


async def test_redeem_prevents_immediate_reblock_via_cap_extension(patched_module, monkeypatch):
    st = patched_module
    _arm_enforced_social_cap(st, cap=60)
    block, unblock = _install_actuation_spies(st, monkeypatch)

    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)
    _seed_social_minutes(st, 65)  # 65 > 60 cap

    async with aiohttp.ClientSession() as session:
        await st._evaluate_and_dispatch_activity(session)
        assert block.call_count == len(JORDAN_MACS)

        # Earn + redeem 30 -> effective social cap becomes 90; kid at 65 < 90.
        await _earn_and_redeem(st, 30)
        block.reset_mock()

        # The very next evaluation tick must NOT re-block (cap extension holds).
        await st._evaluate_and_dispatch_activity(session)
    assert block.call_count == 0, "cap extension must stop the immediate re-block"
    assert ("jordan", "social") not in st._activity_hard_stopped[today]


async def test_redeem_with_explicit_category_lifts_only_that_group(patched_module, monkeypatch):
    st = patched_module
    st._config["family"]["jordan"]["activity_limits"] = {
        "social": {"daily_minutes": 60, "hard_stop_at": 60},
        "gaming": {"daily_minutes": 60, "hard_stop_at": 60},
    }
    st._config["activity_caps_enforce"] = True
    _, unblock = _install_actuation_spies(st, monkeypatch)

    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)
    # Pre-seed BOTH groups as hard-stopped (skip re-driving the evaluator twice).
    st._activity_hard_stopped[today].update({("jordan", "social"), ("jordan", "gaming")})
    st._credit_balances["jordan"] = 30
    # Seed a redeemable credit row so the debit has something to mark.
    db = sqlite3.connect(str(st.DB_PATH))
    try:
        db.execute(
            "INSERT INTO credits (timestamp, member, reason, minutes, granted_by) "
            "VALUES (?,?,?,?,?)",
            (datetime.now().isoformat(), "jordan", "chores", 30, "dan"))
        db.commit()
    finally:
        db.close()

    redeem = await st.handle_credit_redeem(
        _FakeJsonReq({"target": "jordan", "minutes": 30, "category": "gaming"}))
    assert redeem.status == 200, redeem.text

    # Only the named group is lifted; the other stays blocked.
    assert ("jordan", "gaming") not in st._activity_hard_stopped[today]
    assert ("jordan", "social") in st._activity_hard_stopped[today]
    assert st._activity_bonus_minutes[today] == {("jordan", "gaming"): 30}
    assert unblock.called


async def test_redeem_without_active_hardstop_is_noop_for_activity(patched_module, monkeypatch):
    """Redeem when nothing is hard-stopped must not invent unblock calls (it
    still does the shared-override path, which here has no blocked shared)."""
    st = patched_module
    _, unblock = _install_actuation_spies(st, monkeypatch)

    grant, redeem = await _earn_and_redeem(st, 15)
    assert grant.status == 200
    assert redeem.status == 200, redeem.text
    unblock.assert_not_called()
