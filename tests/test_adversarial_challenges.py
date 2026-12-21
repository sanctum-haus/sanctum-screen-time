"""Adversarial and robustness tests checking for edge cases, overflow, and startup crashes."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
import pytest
from aiohttp import web

import screen_time as st


class _FakeJsonReq:
    def __init__(self, payload):
        self._p = payload
        self.remote = "127.0.0.1"
        self.headers = {}

    async def json(self):
        return self._p


# ── Challenge 1: Overflow on Credit Redemption ──────────────────────────
@pytest.mark.asyncio
async def test_credit_redeem_timedelta_overflow(patched_module, monkeypatch):
    st = patched_module
    st._init_db()

    # Seed the DB with a huge amount of credits (larger than max timedelta)
    # The maximum value for timedelta minutes is around 10**9. Let's use 10**12.
    huge_minutes = 10**12

    db = sqlite3.connect(str(st.DB_PATH))
    db.execute(
        "INSERT INTO credits (timestamp, member, reason, minutes, granted_by, redeemed) "
        "VALUES (?, ?, ?, ?, ?, 0)",
        (datetime.now().isoformat(), "jordan", "chores", huge_minutes, "parent")
    )
    db.commit()
    db.close()

    # Rehydrate balances
    st._restore_credit_balances()
    assert st._credit_balances.get("jordan") == huge_minutes

    # Mock unblocks to avoid hitting actual endpoints/exceptions
    async def _mock_unblock(session, mac, reason):
        return {"ok": True}
    monkeypatch.setattr(st, "_unblock_mac", _mock_unblock)

    # Attempt to redeem the huge amount. It should return a 400 Bad Request instead of committing to database and raising OverflowError.
    resp = await st.handle_credit_redeem(_FakeJsonReq({"target": "jordan", "minutes": huge_minutes}))
    assert resp.status == 400

    # Verify that the credits were NOT marked as redeemed/split in the database,
    db = sqlite3.connect(str(st.DB_PATH))
    redeemed = db.execute("SELECT minutes FROM credits WHERE member='jordan' AND redeemed=1").fetchall()
    unredeemed = db.execute("SELECT minutes FROM credits WHERE member='jordan' AND redeemed=0").fetchall()
    db.close()

    assert sum(r[0] for r in redeemed) == 0
    assert sum(u[0] for u in unredeemed) == huge_minutes


# ── Challenge 2: Malformed Override Row Halts Restoration ──────────────────
def test_malformed_override_halts_restoration_for_valid_rows(patched_module):
    st = patched_module
    st._init_db()

    # 1. Insert a malformed row (invalid isoformat date) and a valid row
    db = sqlite3.connect(str(st.DB_PATH))
    db.execute("INSERT INTO overrides (target, expires_at) VALUES (?, ?)", ("shared", "invalid-date-string"))
    valid_expiry = (datetime.now() + timedelta(hours=1)).isoformat()
    db.execute("INSERT INTO overrides (target, expires_at) VALUES (?, ?)", ("test_tv", valid_expiry))
    db.commit()
    db.close()

    # Clear memory cache
    st._overrides.clear()

    # 2. Call restore_overrides
    st._restore_overrides()

    # 3. Assert that the valid override for "test_tv" WAS restored because the
    # ValueError on "shared" was caught and didn't abort the entire restore function.
    assert "test_tv" in st._overrides


# ── Challenge 3: Malformed holidays.yaml (Non-Dictionary) ────────────────
def test_malformed_holidays_yaml_crashes_startup(patched_module):
    st = patched_module

    # Write a malformed (non-dictionary) yaml to HOLIDAYS_PATH
    st.HOLIDAYS_PATH.write_text("- not-a-dict\n- list-instead")

    # Call _load_holidays, which should NOT raise AttributeError anymore.
    st._load_holidays()
    assert isinstance(st._holidays, dict)


# ── Challenge 4: Missing screens Key in Config Raises TypeError ──────────
def test_missing_screens_key_fails_blocked_state_restoration(patched_module):
    st = patched_module
    st._init_db()

    # 1. Remove screens key from config
    if "screens" in st._config:
        del st._config["screens"]

    # 2. Insert a manual block for a screen in the DB
    db = sqlite3.connect(str(st.DB_PATH))
    db.execute("INSERT INTO blocked_state (target, category, blocked_at) VALUES (?, ?, ?)", ("basement_tv", "manual", datetime.now().isoformat()))
    db.commit()
    db.close()

    # Clear memory cache
    st._manual_blocks.clear()

    # 3. Call _restore_blocked_state
    # v4 (spec 2026-07-17): with the screens key gone, basement_tv is not a
    # known target — the first-boot migration reaps the orphan row (log line,
    # no hold, no flags) instead of the v3 fallback that mis-filed it under
    # _blocked_personal and held it invisibly forever. Still must not raise.
    st._restore_blocked_state()

    assert "basement_tv" not in st._blocked_personal
    assert "basement_tv" not in st._blocked_screens
    assert "basement_tv" not in st._manual_blocks
    db = sqlite3.connect(str(st.DB_PATH))
    left = db.execute("SELECT COUNT(*) FROM blocked_state WHERE target='basement_tv'").fetchone()[0]
    db.close()
    assert left == 0  # orphan row reaped at migration


# ── Challenge 5: Digest Days Query Param Non-Integer Input Crash ──────────
@pytest.mark.asyncio
async def test_digest_days_invalid_input_crash(patched_module):
    st = patched_module
    
    class FakeRequest:
        def __init__(self, query):
            self.query = query

    # Passing a non-integer "days" parameter should return a 400 Bad Request.
    resp = await st.handle_digest(FakeRequest({"days": "abc"}))
    assert resp.status == 400

