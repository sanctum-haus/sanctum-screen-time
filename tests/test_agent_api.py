"""v4 Agent API: pairing, register, policy, beat.

The device-agent surface the Rust agent consumes EXACTLY:
  POST /screen/agent/pairing  (parent)      {device} -> {pairing_code, expires_in: 600}
  POST /screen/agent/register (pairing code) {pairing_code, device, platform} -> {agent_token}
  GET  /screen/agent/policy   (agent token)  -> {device, mode, curfew_at, wake_at,
                                                 warn_minutes, budget_remaining_minutes,
                                                 gated_processes, server_time}
  POST /screen/agent/beat     (agent token)  {active_minutes?, foreground_app?} -> 200

Token scoping is structural: an agent token authorizes ONLY policy + beat
(403 anywhere else — a valid credential outside its scope is a misbehaving
agent, not a brute-force guess, so it never feeds the rate limiter). Pairing
codes are single-use with a 10-minute TTL, and only a sha256 of the agent
token is ever stored (agent_devices table).
"""
import json as _json
import sqlite3
import time
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from aiohttp import web


LAN_IP = "192.168.2.77"


class FakeReq:
    """Middleware/handler-level fake request (test_auth_ratelimit.py pattern)."""

    def __init__(self, path="/screen/agent/policy", remote=LAN_IP, token=None,
                 method="GET", payload=None, query=None, match_info=None):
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


def _body(resp):
    return _json.loads(resp.text)


def _agent_row(st, device):
    db = sqlite3.connect(str(st.DB_PATH))
    row = db.execute(
        "SELECT device, platform, token_sha256, created_at, last_seen "
        "FROM agent_devices WHERE device=?", (device,)).fetchone()
    db.close()
    return row


def _agent_activity_rows(st):
    db = sqlite3.connect(str(st.DB_PATH))
    rows = db.execute(
        "SELECT minute_bucket, mac, category, seconds, source "
        "FROM category_activity WHERE source='agent'").fetchall()
    db.close()
    return rows


def _seed_activity(st, mac, category, minutes):
    """Seed `minutes` full activity buckets from the current minute FORWARD —
    every bucket lands inside the current logical day at any wall time."""
    db = sqlite3.connect(str(st.DB_PATH))
    bucket = int(datetime.now().timestamp() // 60)
    for i in range(minutes):
        db.execute(
            "INSERT OR REPLACE INTO category_activity "
            "(minute_bucket, mac, category, seconds, source) VALUES (?,?,?,?,?)",
            (bucket + i, mac.upper(), category, 60, "test"))
    db.commit()
    db.close()


def _active_curfew(st, member="jordan"):
    """Flip a member to a legacy flat schedule that is active right now."""
    now = datetime.now()
    info = st._config["family"][member]
    info.pop("schedule", None)
    info["curfew"] = (now - timedelta(hours=1)).strftime("%H:%M")
    info["wake"] = (now + timedelta(hours=1)).strftime("%H:%M")
    return info["curfew"], info["wake"]


def _inactive_curfew(st, member="jordan", minutes_to_curfew=60):
    """Legacy flat schedule that is NOT active; curfew starts in the future."""
    now = datetime.now()
    info = st._config["family"][member]
    info.pop("schedule", None)
    info["curfew"] = (now + timedelta(minutes=minutes_to_curfew)).strftime("%H:%M")
    info["wake"] = (now - timedelta(hours=1)).strftime("%H:%M")
    return info["curfew"], info["wake"]


async def _pair_and_register(st, device, platform="windows"):
    """Full happy-path pairing (loopback parent) + register; returns the token."""
    resp = await st.handle_screen_agent_pairing(
        FakeReq(path="/screen/agent/pairing", method="POST",
                remote="127.0.0.1", payload={"device": device}))
    assert resp.status == 200, resp.text
    code = _body(resp)["pairing_code"]
    resp = await st.handle_screen_agent_register(
        FakeReq(path="/screen/agent/register", method="POST",
                payload={"pairing_code": code, "device": device,
                         "platform": platform}))
    assert resp.status == 200, resp.text
    return _body(resp)["agent_token"]


# ── Pairing ───────────────────────────────────────────────────────────


async def test_pairing_mints_single_use_code(patched_module):
    st = patched_module
    resp = await st.handle_screen_agent_pairing(
        FakeReq(path="/screen/agent/pairing", method="POST",
                remote="127.0.0.1", payload={"device": "jordan"}))
    assert resp.status == 200
    body = _body(resp)
    assert body["expires_in"] == 600
    code = body["pairing_code"]
    assert isinstance(code, str) and len(code) >= 8
    assert code in st._agent_pairing_codes
    assert st._agent_pairing_codes[code]["device"] == "jordan"


async def test_pairing_unknown_device_400(patched_module):
    st = patched_module
    resp = await st.handle_screen_agent_pairing(
        FakeReq(method="POST", remote="127.0.0.1",
                payload={"device": "not_a_real_device"}))
    assert resp.status == 400
    assert st._agent_pairing_codes == {}


async def test_pairing_missing_device_400(patched_module):
    st = patched_module
    resp = await st.handle_screen_agent_pairing(
        FakeReq(method="POST", remote="127.0.0.1", payload={}))
    assert resp.status == 400


async def test_pairing_requires_parent_auth_offbox(patched_module, monkeypatch):
    """/screen/agent/pairing is a normal parent-token route: a LAN caller
    with no token is 401'd by the guard before the handler runs."""
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    resp = await st.screen_auth_guard(
        FakeReq(path="/screen/agent/pairing", method="POST",
                payload={"device": "jordan"}), handler)
    assert resp.status == 401
    handler.assert_not_awaited()


# ── Register ──────────────────────────────────────────────────────────


async def test_register_returns_token_and_stores_only_sha256(patched_module):
    st = patched_module
    token = await _pair_and_register(st, "jordan", platform="windows")
    assert isinstance(token, str) and len(token) >= 32
    row = _agent_row(st, "jordan")
    assert row is not None
    device, platform, token_sha256, created_at, last_seen = row
    assert platform == "windows"
    assert token_sha256 != token          # never the raw token
    assert token not in (token_sha256 or "")
    assert len(token_sha256) == 64        # sha256 hexdigest
    datetime.fromisoformat(created_at)
    assert last_seen is None


async def test_pairing_code_is_single_use(patched_module):
    st = patched_module
    resp = await st.handle_screen_agent_pairing(
        FakeReq(method="POST", remote="127.0.0.1", payload={"device": "jordan"}))
    code = _body(resp)["pairing_code"]
    first = await st.handle_screen_agent_register(
        FakeReq(method="POST", payload={
            "pairing_code": code, "device": "jordan", "platform": "windows"}))
    assert first.status == 200
    second = await st.handle_screen_agent_register(
        FakeReq(method="POST", payload={
            "pairing_code": code, "device": "jordan", "platform": "windows"}))
    assert second.status == 403


async def test_pairing_code_expires(patched_module):
    st = patched_module
    resp = await st.handle_screen_agent_pairing(
        FakeReq(method="POST", remote="127.0.0.1", payload={"device": "jordan"}))
    code = _body(resp)["pairing_code"]
    st._agent_pairing_codes[code]["expires"] = time.time() - 1
    resp = await st.handle_screen_agent_register(
        FakeReq(method="POST", payload={
            "pairing_code": code, "device": "jordan", "platform": "windows"}))
    assert resp.status == 403
    assert code not in st._agent_pairing_codes  # expired entry purged


async def test_register_bad_code_403_and_counts_as_auth_failure(patched_module):
    st = patched_module
    resp = await st.handle_screen_agent_register(
        FakeReq(method="POST", remote=LAN_IP, payload={
            "pairing_code": "nope", "device": "jordan", "platform": "windows"}))
    assert resp.status == 403
    assert _agent_row(st, "jordan") is None
    # Code brute-force feeds the same limiter as token brute-force.
    assert len(st._auth_fail_log.get(LAN_IP, [])) == 1


async def test_register_device_mismatch_403_burns_code(patched_module):
    st = patched_module
    resp = await st.handle_screen_agent_pairing(
        FakeReq(method="POST", remote="127.0.0.1", payload={"device": "jordan"}))
    code = _body(resp)["pairing_code"]
    resp = await st.handle_screen_agent_register(
        FakeReq(method="POST", payload={
            "pairing_code": code, "device": "test_tv", "platform": "windows"}))
    assert resp.status == 403
    # Single-use on presentation: the mismatched attempt consumed the code.
    assert code not in st._agent_pairing_codes


async def test_register_reachable_without_parent_token(patched_module, monkeypatch):
    """The guard lets /screen/agent/register through (the pairing code is the
    credential, checked in-handler) — a bad code is the handler's 403, never
    the guard's 401."""
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    resp = await st.screen_auth_guard(
        FakeReq(path="/screen/agent/register", method="POST", payload={
            "pairing_code": "nope", "device": "jordan", "platform": "windows"}),
        st.handle_screen_agent_register)
    assert resp.status == 403


async def test_reregister_rotates_token(patched_module):
    st = patched_module
    tok1 = await _pair_and_register(st, "jordan")
    tok2 = await _pair_and_register(st, "jordan")
    assert tok1 != tok2
    # Old token no longer resolves; new one does.
    assert st._resolve_agent_token_device(
        FakeReq(token=tok1)) is None
    assert st._resolve_agent_token_device(
        FakeReq(token=tok2)) == "jordan"


# ── Token scoping ─────────────────────────────────────────────────────


async def test_agent_token_scoped_403_on_parent_route(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    token = await _pair_and_register(st, "jordan")
    handler = _ok_handler()
    resp = await st.screen_auth_guard(
        FakeReq(path="/screen/block", method="POST", token=token,
                payload={"target": "jordan"}), handler)
    assert resp.status == 403
    handler.assert_not_awaited()
    # Valid credential, wrong scope — NOT brute force, so no failure recorded.
    assert LAN_IP not in st._auth_fail_log
    # ...and the audit trail says WHICH agent tried.
    db = sqlite3.connect(str(st.DB_PATH))
    rows = db.execute(
        "SELECT actor, status FROM audit_log WHERE path='/screen/block'").fetchall()
    db.close()
    assert rows == [("agent:jordan", 403)]


async def test_agent_token_authorizes_policy_and_beat_paths(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    token = await _pair_and_register(st, "jordan")
    for path, method in (("/screen/agent/policy", "GET"),
                         ("/screen/agent/beat", "POST")):
        handler = _ok_handler()
        resp = await st.screen_auth_guard(
            FakeReq(path=path, method=method, token=token, payload={}), handler)
        assert resp.status == 200, path
        handler.assert_awaited_once()


async def test_bad_token_on_agent_path_401_and_recorded(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    handler = _ok_handler()
    resp = await st.screen_auth_guard(
        FakeReq(path="/screen/agent/policy", method="GET", token="garbage"),
        handler)
    assert resp.status == 401
    handler.assert_not_awaited()
    assert len(st._auth_fail_log.get(LAN_IP, [])) == 1


# ── GET /screen/agent/policy ──────────────────────────────────────────


async def test_full_flow_pairing_register_policy(patched_module, monkeypatch):
    """The whole contract end-to-end through the guard: pair → register →
    policy read with the minted agent token."""
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    curfew, wake = _inactive_curfew(st)
    token = await _pair_and_register(st, "jordan")
    resp = await st.screen_auth_guard(
        FakeReq(path="/screen/agent/policy", method="GET", token=token),
        st.handle_screen_agent_policy)
    assert resp.status == 200
    body = _body(resp)
    assert body["device"] == "jordan"
    assert body["mode"] == "allow"
    assert body["curfew_at"] == curfew
    assert body["wake_at"] == wake
    assert body["gated_processes"] == []
    assert body["budget_remaining_minutes"] is None  # no budget configured
    # server_time = authoritative clock (competitive-scan lesson: clock tricks)
    server_time = datetime.fromisoformat(body["server_time"])
    assert abs((server_time - datetime.now()).total_seconds()) < 10


async def test_policy_sends_clocks_only(patched_module):
    """YAML 1.1 reads 21:30 without quotes as 1290. The agent knows only clocks."""
    st = patched_module
    info = st._config["family"]["jordan"]
    info.pop("schedule", None)
    info["curfew"], info["wake"] = 1290, 420
    body = st._compute_agent_policy("jordan", now=datetime(2026, 7, 16, 15, 0))
    assert (body["curfew_at"], body["wake_at"]) == ("21:30", "07:00")
    assert 1290 not in body.values() and 420 not in body.values()


async def test_the_agent_warns_of_no_curfew_that_never_closes(patched_module):
    """A curfew without a wake closes nothing."""
    st = patched_module
    info = st._config["family"]["jordan"]
    info.pop("schedule", None)
    info.update(curfew="21:00", wake=None, wind_down_minutes=30)
    assert st._compute_agent_policy("jordan", now=datetime(2026, 7, 16, 20, 45))["mode"] == "allow"
    info["wake"] = "07:00"
    assert st._compute_agent_policy("jordan", now=datetime(2026, 7, 16, 20, 45))["mode"] == "warn"


async def test_policy_mode_lock_during_curfew(patched_module):
    st = patched_module
    _active_curfew(st)
    token = await _pair_and_register(st, "jordan")
    resp = await st.handle_screen_agent_policy(FakeReq(token=token))
    body = _body(resp)
    assert body["mode"] == "lock"


async def test_policy_mode_warn_inside_winddown_window(patched_module):
    st = patched_module
    _inactive_curfew(st, minutes_to_curfew=10)
    st._config["family"]["jordan"]["wind_down_minutes"] = 30
    token = await _pair_and_register(st, "jordan")
    resp = await st.handle_screen_agent_policy(FakeReq(token=token))
    body = _body(resp)
    assert body["mode"] == "warn"
    assert body["warn_minutes"] == 30


async def test_policy_mode_allow_outside_winddown_window(patched_module):
    st = patched_module
    _inactive_curfew(st, minutes_to_curfew=120)
    st._config["family"]["jordan"]["wind_down_minutes"] = 30
    token = await _pair_and_register(st, "jordan")
    resp = await st.handle_screen_agent_policy(FakeReq(token=token))
    assert _body(resp)["mode"] == "allow"


async def test_policy_mode_lock_while_pause_hold_active(patched_module):
    """The Pause Button reaches the agent rung: an active manual/pause hold
    locks the device even outside curfew."""
    st = patched_module
    _inactive_curfew(st, minutes_to_curfew=120)
    st._hold_set("jordan", "pause", "dinner", "parent", minutes=30)
    token = await _pair_and_register(st, "jordan")
    resp = await st.handle_screen_agent_policy(FakeReq(token=token))
    assert _body(resp)["mode"] == "lock"


async def test_policy_budget_remaining(patched_module):
    st = patched_module
    _inactive_curfew(st)
    st._config["family"]["jordan"]["budget"] = {"daily_minutes": 60}
    _seed_activity(st, "AA:BB:CC:DD:EE:01", "steam", 25)  # gaming group
    token = await _pair_and_register(st, "jordan")
    resp = await st.handle_screen_agent_policy(FakeReq(token=token))
    assert _body(resp)["budget_remaining_minutes"] == 35


async def test_policy_gated_processes_from_device_entry(patched_module):
    st = patched_module
    _inactive_curfew(st)
    st._config["family"]["jordan"]["personal_devices"].append(
        {"name": "Jordan's PC", "mac": "AA:BB:CC:DD:EE:03",
         "gated_processes": ["steam.exe", "RobloxPlayerBeta.exe"]})
    token = await _pair_and_register(st, "jordans-pc")
    resp = await st.handle_screen_agent_policy(FakeReq(token=token))
    body = _body(resp)
    assert body["device"] == "jordans-pc"
    assert body["gated_processes"] == ["steam.exe", "RobloxPlayerBeta.exe"]
    # A personal device inherits its OWNER's schedule.
    assert body["mode"] == "allow"


async def test_policy_for_screen_device(patched_module):
    st = patched_module
    now = datetime.now()
    scr = st._config["screens"]["test_tv"]
    scr["curfew"] = (now - timedelta(hours=1)).strftime("%H:%M")
    scr["wake"] = (now + timedelta(hours=1)).strftime("%H:%M")
    token = await _pair_and_register(st, "test_tv")
    resp = await st.handle_screen_agent_policy(FakeReq(token=token))
    body = _body(resp)
    assert body["mode"] == "lock"
    assert body["budget_remaining_minutes"] is None  # screens have no budget


async def test_policy_parent_query_fallback(patched_module):
    """Parent/loopback callers (no agent token) may name the device by query
    param — handy for debugging what an agent would see."""
    st = patched_module
    _inactive_curfew(st)
    resp = await st.handle_screen_agent_policy(
        FakeReq(remote="127.0.0.1", query={"device": "jordan"}))
    assert resp.status == 200
    assert _body(resp)["device"] == "jordan"


async def test_policy_no_device_400(patched_module):
    st = patched_module
    resp = await st.handle_screen_agent_policy(FakeReq(remote="127.0.0.1"))
    assert resp.status == 400


# ── POST /screen/agent/beat ───────────────────────────────────────────


async def test_beat_updates_last_seen_and_records_activity(patched_module, monkeypatch):
    st = patched_module
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
    token = await _pair_and_register(st, "jordan")
    resp = await st.screen_auth_guard(
        FakeReq(path="/screen/agent/beat", method="POST", token=token,
                payload={"active_minutes": 2, "foreground_app": "steam.exe"}),
        st.handle_screen_agent_beat)
    assert resp.status == 200
    body = _body(resp)
    assert "server_time" in body
    row = _agent_row(st, "jordan")
    assert row[4] is not None
    datetime.fromisoformat(row[4])  # last_seen is a valid ISO timestamp
    rows = _agent_activity_rows(st)
    assert rows, "beat with active_minutes must land category_activity rows"
    assert sum(r[3] for r in rows) == 120           # 2 minutes = 120s
    assert all(r[4] == "agent" for r in rows)       # source='agent'
    # Member-device beats meter against the member's MACs (budget-countable).
    assert all(r[1] == "AA:BB:CC:DD:EE:01" for r in rows)


async def test_beat_without_minutes_only_touches_last_seen(patched_module):
    st = patched_module
    token = await _pair_and_register(st, "jordan")
    resp = await st.handle_screen_agent_beat(
        FakeReq(path="/screen/agent/beat", method="POST", token=token,
                payload={}))
    assert resp.status == 200
    assert _agent_row(st, "jordan")[4] is not None
    assert _agent_activity_rows(st) == []


async def test_beat_bad_active_minutes_400(patched_module):
    st = patched_module
    token = await _pair_and_register(st, "jordan")
    resp = await st.handle_screen_agent_beat(
        FakeReq(method="POST", token=token,
                payload={"active_minutes": "lots"}))
    assert resp.status == 400


async def test_beat_no_device_400(patched_module):
    st = patched_module
    resp = await st.handle_screen_agent_beat(
        FakeReq(method="POST", remote="127.0.0.1", payload={}))
    assert resp.status == 400


# ── Route registration ────────────────────────────────────────────────


def test_agent_routes_registered():
    import screen_time as st
    app = web.Application()
    st.register_screen_routes(app)
    paths = {r.resource.canonical for r in app.router.routes()}
    for p in ("/screen/agent/pairing", "/screen/agent/register",
              "/screen/agent/policy", "/screen/agent/beat",
              "/screen/apple", "/screen/apple/push"):
        assert p in paths, p
