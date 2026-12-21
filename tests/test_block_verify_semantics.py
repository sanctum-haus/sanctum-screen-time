"""Block-verify truth semantics — fixes for the 2026-06-09 escalation storm.

Root cause (live, confirmed on the box): the kids' devices SLEEP during curfew,
so Firewalla's host inventory drops them and the bridge's GET /host/:mac
returned 404 — which `_host_blocked` read as "not blocked". Meanwhile the
mac-block policy WAS active on the box (the pause POST's own closed-loop verify
said `verified:true`). Result: false BLOCK DRIFT → re-create ("Policy already
exists") → dead-SSH fallback noise → BLOCK ESCALATION, every tick, all night.

The contract this file pins down:
  1. `_block_mac`/`_unblock_mac` TRUST the POST's closed-loop `verified:true`
     (the bridge already re-read the box policy list) and skip the GET re-verify.
  2. `_host_blocked` is tri-state: True / False / None(=unknown). A missing
     host or an unknown box policy state is INCONCLUSIVE — never "not blocked".
  3. An inconclusive verify after a successful ACK logs a warning and trusts
     the ACK — it must NOT drift-retry or escalate (the reconciler owns
     ongoing convergence).
  4. "Screen-time enforcement DOWN" criticals get a re-alert cooldown: a
     flapping bridge fires ONE critical, then demotes to warn until the
     cooldown lapses (the 2026-06-08 storm paged 39 criticals in a day).

Runs standalone (`python3 test_block_verify_semantics.py`) AND under pytest.
Per the "Contracts at the Boundary" doctrine the stub bridge reproduces the
REAL bridge's observed responses (404 body shape, verified field) — not a
convenient fiction.
"""
import asyncio
import os
import socket
import tempfile
import time

from aiohttp import web, ClientSession

import screen_time as st

GOOD = "good-token-abc123"
_ORIG_NOTIFY = st._notify_parents


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _make_stub(good_token):
    """Stub bridge mirroring the LIVE bridge's contract.

    state knobs:
      host_response: "asleep-404"  → 404 {"error":"Device not found"} (real shape)
                     "blocked"     → 200 {... blocked: true}
                     "allowed"     → 200 {... blocked: false}
      pause_payload / unpause_payload: dict returned by the POST handlers
    counters: state["host_gets"], state["pauses"], state["unpauses"]
    """
    state = {
        "host_response": "asleep-404",
        "pause_payload": {"success": True, "verified": True, "blocked": True,
                          "action": "paused"},
        "unpause_payload": {"success": True, "verified": True, "blocked": False,
                            "action": "unpaused"},
        "host_gets": 0, "pauses": 0, "unpauses": 0,
    }

    def _ok_auth(request):
        return request.headers.get("Authorization") == f"Bearer {good_token}"

    async def _host(request):
        state["host_gets"] += 1
        if not _ok_auth(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        mac = request.match_info["mac"]
        if state["host_response"] == "asleep-404":
            # Exact live-bridge shape for a device absent from the box inventory.
            return web.json_response({"error": "Device not found", "mac": mac},
                                     status=404)
        blocked = state["host_response"] == "blocked"
        return web.json_response({"mac": mac, "name": "stub", "online": True,
                                  "policy": {}, "blocked": blocked})

    async def _pause(request):
        state["pauses"] += 1
        if not _ok_auth(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        return web.json_response(dict(state["pause_payload"]))

    async def _unpause(request):
        state["unpauses"] += 1
        if not _ok_auth(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        return web.json_response(dict(state["unpause_payload"]))

    app = web.Application()
    app.router.add_get("/host/{mac}", _host)
    app.router.add_post("/host/{mac}/pause", _pause)
    app.router.add_post("/host/{mac}/unpause", _unpause)
    return app, state


async def _serve(app):
    port = _free_port()
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return runner, f"http://127.0.0.1:{port}"


def _write_token(tok):
    fd, path = tempfile.mkstemp(prefix="ff-bridge-token-")
    with os.fdopen(fd, "w") as f:
        f.write(tok + "\n")
    return path


def _capture_notify():
    calls = []

    async def fake(session, title, message, severity="warn", force_channels=None):
        calls.append({
            "title": title,
            "message": message,
            "severity": severity,
            "force_channels": list(force_channels) if force_channels else None,
        })
        return True

    return fake, calls


def _reset_module(token_file=None, url=None):
    st._bridge_token = ""
    st._notify_parents = _ORIG_NOTIFY
    st._bridge_cb.update({
        "consecutive_failures": 0, "open_until": 0.0,
        "opened_at": 0.0, "alerted": False,
        "last_critical_ts": 0.0, "suppressed_criticals": 0,
        "boot_suppressed": False, "paged_severity": None,
        "last_cause": None,
    })
    if hasattr(st, "BOOT_GRACE_SECONDS"):
        st.BOOT_GRACE_SECONDS = 0
    os.environ.pop("FIREWALLA_BRIDGE_TOKEN", None)
    if token_file is not None:
        st.BRIDGE_TOKEN_FILE = token_file
    if url is not None:
        st.BRIDGE_URL = url


# ── 1. POST verified:true is trusted — no GET re-verify, no retry ────────────

def test_block_trusts_post_verified_and_skips_get_reverify():
    """The live storm: device asleep (GET /host 404) but pause POST verified
    the mac-block against the box policy list. _block_mac must succeed on the
    POST alone — one POST, zero GET re-verifies, no drift retry."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            async with ClientSession() as s:
                res = await st._block_mac(s, "48:F1:EB:00:0A:10", reason="test")
            assert res is not None, (
                "verified:true POST must be a terminal success — got None "
                "(the 2026-06-09 every-tick escalation storm)")
            assert state["pauses"] == 1, (
                f"expected exactly 1 pause POST (no drift retry), got {state['pauses']}")
            assert state["host_gets"] == 0, (
                f"verified:true must skip the GET re-verify, got {state['host_gets']} GETs")
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


def test_unblock_trusts_post_verified_and_skips_get_reverify():
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            async with ClientSession() as s:
                res = await st._unblock_mac(s, "48:F1:EB:00:0A:10", reason="test")
            assert res is not None
            assert state["unpauses"] == 1
            assert state["host_gets"] == 0
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


# ── 2. Legacy bridge (no verified field) falls back to GET verify ───────────

def test_block_legacy_bridge_uses_get_verify():
    """Older bridge: POST returns bare success. The GET re-verify (blocked:true)
    must still confirm. Regression guard for the fallback path."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            state["pause_payload"] = {"success": True}      # legacy shape
            state["host_response"] = "blocked"
            async with ClientSession() as s:
                res = await st._block_mac(s, "48:F1:EB:00:0A:10", reason="test")
            assert res is not None
            assert state["host_gets"] >= 1, "legacy path must GET-verify"
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


def test_block_legacy_bridge_real_drift_still_escalates():
    """Honesty guard: when the bridge VERIFIABLY reports not-blocked after a
    bare-success POST, the drift retry + escalation must still happen."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            state["pause_payload"] = {"success": True}      # legacy shape
            state["host_response"] = "allowed"              # box says NOT blocked
            async with ClientSession() as s:
                res = await st._block_mac(s, "48:F1:EB:00:0A:10", reason="test")
            assert res is None, "verifiable not-blocked must still escalate"
            assert state["pauses"] == 2, "drift must retry exactly once"
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


# ── 3. Inconclusive verify ≠ drift ───────────────────────────────────────────

def test_block_inconclusive_verify_trusts_ack_no_retry_storm():
    """Legacy POST (bare success) + device asleep (GET 404): the verify is
    INCONCLUSIVE, not a drift. Trust the ACK, log, return success, no retry."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            state["pause_payload"] = {"success": True}      # legacy shape
            state["host_response"] = "asleep-404"
            async with ClientSession() as s:
                res = await st._block_mac(s, "48:F1:EB:00:0A:10", reason="test")
            assert res is not None, (
                "inconclusive verify after a successful ACK must not read as drift")
            assert state["pauses"] == 1, (
                f"no drift retry on inconclusive verify, got {state['pauses']} POSTs")
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


def test_host_blocked_is_tristate():
    assert st._host_blocked({"blocked": True}) is True
    assert st._host_blocked({"blocked": False}) is False
    # Missing host (bridge None / 404'd) → UNKNOWN, never "not blocked".
    assert st._host_blocked(None) is None
    # New bridge shape: host absent from inventory, box policy list unreadable.
    assert st._host_blocked({"present": False, "blocked": None}) is None
    # New bridge shape: host absent but policy list says blocked.
    assert st._host_blocked({"present": False, "blocked": True}) is True
    # Legacy fallback reading still works.
    assert st._host_blocked({"policy": {"acl": False}}) is True
    assert st._host_blocked({"policy": {"acl": True}}) is False


def test_observed_screen_state_offline_pause_mode_is_unknown_not_allowed():
    """Reconciler observe: a pause-mode screen whose device is asleep must
    report None (skip), not 'allowed' (which would re-pause forever)."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            state["host_response"] = "asleep-404"
            orig_cfg = st._config
            st._config = dict(st._config or {})
            st._config["screens"] = {
                "stub_screen": {"macs": ["AA:BB:CC:DD:EE:01"], "watch": "any"},
            }
            try:
                async with ClientSession() as s:
                    observed = await st._observed_screen_state(s, "stub_screen")
            finally:
                st._config = orig_cfg
            assert observed["AA:BB:CC:DD:EE:01"] is None, (
                f"asleep device must observe as UNKNOWN, got {observed}")
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


# ── 4. DOWN-critical re-alert cooldown ───────────────────────────────────────

def _open_breaker_with_failures(state_url_session):
    """Drive CB_FAIL_THRESHOLD failures through _bridge_note_failure."""
    async def drive(s):
        for _ in range(st.CB_FAIL_THRESHOLD):
            await st._bridge_note_failure(s)
    return drive


def test_down_critical_fires_once_then_cooldown_demotes():
    """Flapping bridge: first breaker-open pages critical; a re-open inside
    CB_CRITICAL_REALERT_S must NOT page critical again (demoted severity)."""
    async def scenario():
        _reset_module()
        fake, calls = _capture_notify()
        st._notify_parents = fake
        async with ClientSession() as s:
            # First storm: threshold failures → ONE critical.
            for _ in range(st.CB_FAIL_THRESHOLD):
                await st._bridge_note_failure(s)
            crits = [c for c in calls if c["severity"] == "critical"]
            assert len(crits) == 1, f"expected 1 critical on first open, got {calls}"
            # Recovery closes the breaker.
            await st._bridge_note_success(s)
            # Second storm INSIDE the cooldown → no second critical.
            for _ in range(st.CB_FAIL_THRESHOLD):
                await st._bridge_note_failure(s)
            crits = [c for c in calls if c["severity"] == "critical"]
            assert len(crits) == 1, (
                f"re-open inside cooldown must not page critical again: {calls}")
            # It must still be VISIBLE (a demoted non-critical alert or none is
            # acceptable only if counted) — we require a demoted alert.
            downs = [c for c in calls if "DOWN" in c["title"]]
            assert len(downs) == 2 and downs[1]["severity"] != "critical", (
                f"second DOWN must fire demoted (non-critical): {calls}")
        finally_ = None  # noqa: F841 (symmetry with other tests)
    asyncio.run(scenario())


def test_down_critical_fires_again_after_cooldown_expiry():
    async def scenario():
        _reset_module()
        fake, calls = _capture_notify()
        st._notify_parents = fake
        async with ClientSession() as s:
            for _ in range(st.CB_FAIL_THRESHOLD):
                await st._bridge_note_failure(s)
            await st._bridge_note_success(s)
            # Simulate the cooldown having lapsed.
            st._bridge_cb["last_critical_ts"] = (
                time.time() - st.CB_CRITICAL_REALERT_S - 1)
            for _ in range(st.CB_FAIL_THRESHOLD):
                await st._bridge_note_failure(s)
            crits = [c for c in calls if c["severity"] == "critical"]
            assert len(crits) == 2, (
                f"critical must re-arm after the cooldown lapses: {calls}")
    asyncio.run(scenario())


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"{len(fns)} tests passed")
