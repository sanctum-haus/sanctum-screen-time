"""v4 auth hardening (Task 7): failed-auth rate limit + audit trail.

Rate limit: per-peer-IP sliding window of failed auths on /screen/* — more
than AUTH_FAIL_MAX (5) failures inside AUTH_FAIL_WINDOW_SECONDS (60) trips a
AUTH_LOCKOUT_SECONDS (300) lockout for that IP. The lockout is TRUE: a valid
token presented during it is still 429 (a brute-forcer who finally guesses
right gains nothing until the window ends). Loopback/self IPs are NEVER
rate-limited — the engine, Holocron, and HA can't lock themselves out.

Audit trail: every mutating (POST/DELETE) /screen/* request writes an
audit_log row (ts, actor, method, path, target, summary, status) with the
actor resolved from token identity (parent/kid:<member>/loopback/unknown).
GET /screen/audit?days=N returns the rows (parent/loopback gated by the
same auth guard as every other /screen route).
"""
import json as _json
import sqlite3
import time
from collections import deque
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from aiohttp import web


LAN_IP = "192.168.2.5"


class FakeReq:
    """Middleware/handler-level fake request (test_screen_auth.py pattern,
    extended with match_info/query/json for the v4 audit path)."""

    def __init__(self, path="/screen/block", remote=LAN_IP, token=None,
                 method="POST", payload=None, query=None, match_info=None):
        self.path = path
        self.remote = remote
        self.method = method
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.match_info = match_info or {}
        self.query = query or {}
        self._payload = payload

    async def json(self):
        if self._payload is None:
            raise ValueError("no body")
        return self._payload


def _ok_handler():
    return AsyncMock(return_value=web.json_response({"ok": True}))


def _audit_rows(st):
    db = sqlite3.connect(str(st.DB_PATH))
    rows = db.execute(
        "SELECT ts, actor, method, path, target, summary, status "
        "FROM audit_log ORDER BY id").fetchall()
    db.close()
    return rows


def _seed_audit_row(st, ts, actor="parent", method="POST", path="/screen/block",
                    target="test_tv", status=200):
    db = sqlite3.connect(str(st.DB_PATH))
    db.execute(
        "INSERT INTO audit_log (ts, actor, method, path, target, summary, status) "
        "VALUES (?,?,?,?,?,?,?)", (ts, actor, method, path, target, None, status))
    db.commit()
    db.close()


# ── Failed-auth rate limit ────────────────────────────────────────────


async def test_first_five_bad_tokens_401_sixth_is_429(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    for i in range(5):
        resp = await st.screen_auth_guard(FakeReq(token="wrong"), handler)
        assert resp.status == 401, f"attempt {i + 1} should still be 401"
    resp = await st.screen_auth_guard(FakeReq(token="wrong"), handler)
    assert resp.status == 429
    handler.assert_not_awaited()
    # Lockout is now armed for this peer.
    assert st._auth_lockouts.get(LAN_IP, 0.0) > time.time()


async def test_valid_token_during_lockout_is_now_ALLOWED(patched_module, monkeypatch):
    """CONTRACT CHANGED 2026-09-13 (policy invariant).

    This test used to assert the opposite — "True lockout: the correct token is
    refused until the window ends" — on the theory that a brute-forcer who
    finally guesses right should gain nothing. The cost of that theory was paid
    by the parent, not the attacker: a client bug that sent no token (nine such
    call sites existed in the PWA) locked the parent's own phone out of
    enforcement control for 300 s, on the one device that must work under
    pressure. Counting and refusing are two knobs; the guessing defence is the
    per-IP rate limit plus a 48-char token, not the extra 300 s.

    A lockout now throttles WRONG credentials only. The test below
    (test_wrong_token_during_lockout_still_429) holds that line."""
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    for _ in range(6):
        await st.screen_auth_guard(FakeReq(token="wrong"), handler)
    assert st._auth_lockouts, "precondition: wrong tokens did trip the lockout"
    resp = await st.screen_auth_guard(FakeReq(token="secret"), handler)
    assert resp.status == 200
    handler.assert_awaited_once()


async def test_wrong_token_during_lockout_still_429(patched_module, monkeypatch):
    """The half that must NOT weaken: guessing stays locked out."""
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    for _ in range(6):
        await st.screen_auth_guard(FakeReq(token="wrong"), handler)
    resp = await st.screen_auth_guard(FakeReq(token="still-wrong"), handler)
    assert resp.status == 429
    handler.assert_not_awaited()


async def test_lockout_expiry_restores_access(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    for _ in range(6):
        await st.screen_auth_guard(FakeReq(token="wrong"), handler)
    # Rewind the lockout to the past — the guard must let a valid token in.
    st._auth_lockouts[LAN_IP] = time.time() - 1
    resp = await st.screen_auth_guard(FakeReq(token="secret"), handler)
    assert resp.status == 200
    handler.assert_awaited_once()
    assert LAN_IP not in st._auth_lockouts  # expired entry cleaned up


async def test_failure_window_slides_stale_failures_dont_trip(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    # 5 failures older than the 60s window + 1 fresh one: no trip (401 not 429).
    st._auth_fail_log[LAN_IP] = deque([time.time() - 61] * 5)
    resp = await st.screen_auth_guard(FakeReq(token="wrong"), handler)
    assert resp.status == 401
    assert LAN_IP not in st._auth_lockouts


async def test_loopback_never_rate_limited(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    for _ in range(10):
        resp = await st.screen_auth_guard(
            FakeReq(remote="127.0.0.1", token="wrong"), handler)
        assert resp.status == 200  # loopback is authorized regardless of token
    assert "127.0.0.1" not in st._auth_lockouts
    assert "127.0.0.1" not in st._auth_fail_log


async def test_self_ip_never_rate_limited(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    monkeypatch.setattr(st, "_SELF_IPS", frozenset({"192.0.2.10"}))
    handler = _ok_handler()
    for _ in range(10):
        resp = await st.screen_auth_guard(
            FakeReq(remote="192.0.2.10", token="wrong"), handler)
        assert resp.status == 200
    assert "192.0.2.10" not in st._auth_lockouts
    assert "192.0.2.10" not in st._auth_fail_log


async def test_lockout_is_per_ip(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    for _ in range(6):
        await st.screen_auth_guard(FakeReq(remote=LAN_IP, token="wrong"), handler)
    # A different peer with the valid token is unaffected.
    resp = await st.screen_auth_guard(
        FakeReq(remote="192.168.2.6", token="secret"), handler)
    assert resp.status == 200


async def test_bad_token_get_requests_also_count_as_failures(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    for _ in range(6):
        resp = await st.screen_auth_guard(
            FakeReq(path="/screen/status", method="GET", token="wrong"), handler)
    assert resp.status == 429  # brute force via GET locks out too


async def test_liveness_reachable_even_during_lockout(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    for _ in range(6):
        await st.screen_auth_guard(FakeReq(token="wrong"), handler)
    resp = await st.screen_auth_guard(
        FakeReq(path="/screen/liveness", method="GET"), handler)
    assert resp.status == 200  # the token-less off-box pager must always get through


# ── Audit trail: rows written by the guard ────────────────────────────


async def test_audit_row_written_on_authorized_post(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    resp = await st.screen_auth_guard(
        FakeReq(path="/screen/block", token="secret",
                payload={"target": "test_tv", "minutes": 30}), handler)
    assert resp.status == 200
    rows = _audit_rows(st)
    assert len(rows) == 1
    ts, actor, method, path, target, summary, status = rows[0]
    assert actor == "parent"
    assert method == "POST"
    assert path == "/screen/block"
    assert target == "test_tv"
    assert status == 200
    assert "test_tv" in summary
    datetime.fromisoformat(ts)  # ts is a valid ISO timestamp


async def test_audit_actor_loopback_when_no_token(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
    monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE", st.Path("/nonexistent-xyz"))
    handler = _ok_handler()
    await st.screen_auth_guard(
        FakeReq(path="/screen/unblock", remote="127.0.0.1",
                payload={"target": "test_tv"}), handler)
    rows = _audit_rows(st)
    assert len(rows) == 1
    assert rows[0][1] == "loopback"
    assert rows[0][6] == 200


async def test_audit_row_written_on_unauthorized_post(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    resp = await st.screen_auth_guard(
        FakeReq(path="/screen/block", token="wrong",
                payload={"target": "test_tv"}), handler)
    assert resp.status == 401
    rows = _audit_rows(st)
    assert len(rows) == 1
    assert rows[0][1] == "unknown"   # failed auth carries no identity
    assert rows[0][6] == 401
    handler.assert_not_awaited()


async def test_audit_actor_kid_on_rejected_mutation(patched_module, monkeypatch):
    """A kid token attempting a mutation is rejected (kid tokens are only
    honoured for GET /screen/limits) — and the audit trail says WHO tried."""
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    st._config["family"]["jordan"]["limits_token"] = "kidtok"
    handler = _ok_handler()
    resp = await st.screen_auth_guard(
        FakeReq(path="/screen/override", token="kidtok",
                payload={"target": "jordan"}), handler)
    assert resp.status == 401
    rows = _audit_rows(st)
    assert len(rows) == 1
    assert rows[0][1] == "kid:jordan"
    handler.assert_not_awaited()


async def test_audit_target_from_match_info(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    await st.screen_auth_guard(
        FakeReq(path="/screen/schedule/test_tv", token="secret",
                payload={"weekday": {"curfew": "21:00", "wake": "07:00"}},
                match_info={"target": "test_tv"}), handler)
    rows = _audit_rows(st)
    assert rows[0][4] == "test_tv"


async def test_get_requests_are_not_audited(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    resp = await st.screen_auth_guard(
        FakeReq(path="/screen/status", method="GET", token="secret"), handler)
    assert resp.status == 200
    assert _audit_rows(st) == []


async def test_audit_row_on_rate_limited_request(patched_module, monkeypatch):
    """The 429 lockout refusals land in the audit trail too (forensics: you
    can see the brute-force window, then the lockout doing its job)."""
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    st._auth_lockouts[LAN_IP] = time.time() + 300
    # A WRONG token, because a valid one is no longer refused during a lockout
    # (council 2026-09-13, Decision 2). The point of this test is the audit row
    # for a 429, which is unchanged.
    resp = await st.screen_auth_guard(
        FakeReq(path="/screen/block", token="wrong",
                payload={"target": "test_tv"}), handler)
    assert resp.status == 429
    rows = _audit_rows(st)
    assert len(rows) == 1
    assert rows[0][6] == 429


async def test_audit_write_failure_never_breaks_the_request(patched_module, monkeypatch):
    """Fail-soft: if the audit DB write blows up, the mutation still succeeds
    (an audit outage must never take enforcement control down with it)."""
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    monkeypatch.setattr(st, "DB_PATH", st.Path("/nonexistent-dir-xyz/usage.db"))
    handler = _ok_handler()
    resp = await st.screen_auth_guard(
        FakeReq(path="/screen/block", token="secret",
                payload={"target": "test_tv"}), handler)
    assert resp.status == 200
    handler.assert_awaited_once()


# ── GET /screen/audit ─────────────────────────────────────────────────


async def test_audit_endpoint_filters_days(patched_module):
    st = patched_module
    _seed_audit_row(st, (datetime.now() - timedelta(days=30)).isoformat(),
                    target="old_row")
    _seed_audit_row(st, (datetime.now() - timedelta(days=1)).isoformat(),
                    target="recent_row")
    resp = await st.handle_screen_audit(
        FakeReq(path="/screen/audit", method="GET", query={"days": "7"}))
    assert resp.status == 200
    body = _json.loads(resp.text)
    assert body["period_days"] == 7
    assert body["count"] == 1
    assert body["entries"][0]["target"] == "recent_row"


async def test_audit_endpoint_default_seven_days_and_bad_days_param(patched_module):
    st = patched_module
    _seed_audit_row(st, (datetime.now() - timedelta(days=1)).isoformat(),
                    target="recent_row")
    resp = await st.handle_screen_audit(
        FakeReq(path="/screen/audit", method="GET"))
    body = _json.loads(resp.text)
    assert body["period_days"] == 7
    assert body["count"] == 1
    # Garbage days param falls back to the default instead of 500ing.
    resp = await st.handle_screen_audit(
        FakeReq(path="/screen/audit", method="GET", query={"days": "nope"}))
    assert resp.status == 200
    assert _json.loads(resp.text)["period_days"] == 7


async def test_audit_endpoint_widens_window(patched_module):
    st = patched_module
    _seed_audit_row(st, (datetime.now() - timedelta(days=30)).isoformat(),
                    target="old_row")
    resp = await st.handle_screen_audit(
        FakeReq(path="/screen/audit", method="GET", query={"days": "60"}))
    body = _json.loads(resp.text)
    assert body["count"] == 1
    assert body["entries"][0]["target"] == "old_row"


def test_audit_route_registered():
    import screen_time as st
    app = web.Application()
    st.register_screen_routes(app)
    paths = {r.resource.canonical for r in app.router.routes()}
    assert "/screen/audit" in paths
