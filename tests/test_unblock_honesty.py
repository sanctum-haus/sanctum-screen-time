"""An unblock that never reached the box must never be reported as a lift.

The 2026-08-09 incident in one sentence: force-flow lost its bridge token on
restart, every wake unblock silently became a no-op, and the system wrote 13
successes to enforcement_log while 13 devices stayed blocked for ~14 hours.

Three separate defects had to line up, and each gets a test here:

  1. `_bridge_sdk_ready` cannot tell "the vendor SDK is down" from "I have no
     token to ask with" — an unauthenticated /health answers 200 with no
     sdkReady field. Missing credentials took the outage branch.
  2. That branch returned {"success": True, "verified": True} for a MAC that
     never had a sovereign block, i.e. claimed to have lifted something it
     never placed while the real vendor policy was untouched and invisible.
  3. The screens wake discarded the result entirely and cleared the blocked
     flag, the hold and the log unconditionally — so the next tick saw
     "not blocked, curfew off" and did nothing, forever.

The personal-devices path already got (3) right ("N MAC(s) still paused —
keeping blocked flag"). These tests pin both paths to the same verdict.
"""
from __future__ import annotations

import pytest

import screen_time as st


# ── the shared predicate: one definition of "lifted" ──────────────────────────

class TestUnblockLanded:
    def test_none_is_not_a_lift(self):
        assert st._unblock_landed(None) is False

    def test_verified_false_is_not_a_lift(self):
        """The Parachute saying 'I could not see the vendor policy'."""
        assert st._unblock_landed(
            {"success": True, "verified": False, "parachute": True}) is False

    def test_verified_true_is_a_lift(self):
        assert st._unblock_landed({"success": True, "verified": True}) is True

    def test_success_without_verified_key_is_trusted(self):
        """Bridge ACKs that carry no `verified` field keep their existing
        meaning — this fix must not turn every ordinary unblock into a
        failure."""
        assert st._unblock_landed({"success": True}) is True


# ── defect 1+2: no credentials is not an outage ───────────────────────────────

class TestNoTokenIsNotAnOutage:
    @pytest.fixture
    def env(self, monkeypatch):
        async def _post_fails(session, path, payload=None):
            return None          # bridge unreachable / unauthenticated

        async def _fallback(mac, reason, bridge_ok=False):
            return None

        async def _sdk_down(session):
            return False          # what a token-less /health probe produces

        monkeypatch.setattr(st, "_bridge_post", _post_fails)
        monkeypatch.setattr(st, "_fwblock_fallback_unblock", _fallback)
        monkeypatch.setattr(st, "_bridge_sdk_ready", _sdk_down)
        monkeypatch.setattr(st, "_PARACHUTE_MACS", set(), raising=False)
        return st

    @pytest.mark.asyncio
    async def test_missing_token_refuses_to_claim_success(self, env, monkeypatch):
        """THE scar. With no token we never asked the box anything, so we know
        nothing about its state and must not claim to have changed it."""
        monkeypatch.setattr(st, "_bridge_token", "", raising=False)
        result = await st._unblock_mac_inner(None, "AA:BB:CC:DD:EE:01", "wake 10:00")
        assert result is None, (
            "a token-less unblock reported success — this is the exact false "
            "success that hid a 14-hour outage")

    @pytest.mark.asyncio
    async def test_real_outage_reports_unverified_not_success(self, env, monkeypatch):
        """With a token but the SDK genuinely down, we still cannot see or
        remove the vendor policy — report it unverified, never as a lift."""
        monkeypatch.setattr(st, "_bridge_token", "a-real-token", raising=False)
        result = await st._unblock_mac_inner(None, "AA:BB:CC:DD:EE:02", "wake 10:00")
        assert result is not None
        assert result.get("verified") is False
        assert st._unblock_landed(result) is False


# ── defect 3: neither path may clear state on an unlanded wake ────────────────

class TestApplyUnblockMacsSurfacesDrift:
    @pytest.mark.asyncio
    async def test_unverified_is_reported_as_a_failure(self, monkeypatch):
        async def _unverified(session, mac, reason):
            return {"success": True, "verified": False, "parachute": True,
                    "unverified_reason": "bridge SDK down, vendor state unknown"}
        monkeypatch.setattr(st, "_unblock_mac", _unverified)
        out = await st._apply_unblock_macs(None, ["AA:BB:CC:DD:EE:03"], "wake",
                                           drop_services=False)
        assert out[0]["ok"] is False
        assert "unverified" in out[0]["error"]
        assert "vendor state unknown" in out[0]["error"]

    @pytest.mark.asyncio
    async def test_hard_failure_still_reads_unblock_failed(self, monkeypatch):
        async def _fails(session, mac, reason):
            return None
        monkeypatch.setattr(st, "_unblock_mac", _fails)
        out = await st._apply_unblock_macs(None, ["AA:BB:CC:DD:EE:04"], "wake",
                                           drop_services=False)
        assert out[0]["ok"] is False and out[0]["error"] == "unblock_failed"

    @pytest.mark.asyncio
    async def test_clean_lift_is_still_a_clean_lift(self, monkeypatch):
        async def _ok(session, mac, reason):
            return {"success": True, "verified": True}
        monkeypatch.setattr(st, "_unblock_mac", _ok)
        out = await st._apply_unblock_macs(None, ["AA:BB:CC:DD:EE:05"], "wake",
                                           drop_services=False)
        assert out[0]["ok"] is True and out[0]["error"] is None
