"""Bridge-resilience tests for screen_time.

Covers the fixes for the 2026-05-30 401 storm:
  - canonical bridge token read from the secret file (env override),
  - self-refresh + one retry on a 401/403 (poisoned-cache recovery),
  - a bridge circuit breaker that bounds logging/alerts and lets the
    reconciler quietly no-op while the bridge is down,
  - the reconciler skipping enforcement entirely when the breaker is open,
  - an honest empty-token path when no source has a token.

Runs standalone (`python3 test_bridge_resilience.py`) AND under pytest. No
pytest-asyncio required: each test drives a REAL local aiohttp stub bridge via
asyncio.run — per the "Contracts at the Boundary" doctrine, the cheap HTTP
boundary the bug lives in is exercised for real, not mocked.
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
_ORIG_GET_TOKEN = st._get_bridge_token


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _make_stub(good_token):
    """Stub Firewalla bridge. state["mode"]:
      'auth' -> 200 iff Bearer==good_token, else 401
      'down' -> always 401 (wrong-bridge shadow / auth down)
    state["hits"]/["writes"] count requests actually served.
    """
    state = {"mode": "auth", "hits": 0, "writes": 0, "host_code": 200,
             "hosts_code": 200}

    def _ok_auth(request):
        return request.headers.get("Authorization") == f"Bearer {good_token}"

    async def _hosts(request):
        state["hits"] += 1
        if state["mode"] == "down" or not _ok_auth(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        code = state.get("hosts_code", 200)
        if code != 200:
            return web.json_response({"error": "no"}, status=code)
        return web.json_response([{"mac": "AA:BB:CC:DD:EE:FF"}])

    async def _host(request):
        state["hits"] += 1
        if state["mode"] == "down" or not _ok_auth(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        code = state.get("host_code", 200)
        if code != 200:
            return web.json_response({"error": "no"}, status=code)
        return web.json_response({"mac": request.match_info.get("mac", ""),
                                  "policy": {"acl": None}})

    async def _write(request):
        state["hits"] += 1
        state["writes"] += 1
        if state["mode"] == "down" or not _ok_auth(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        code = state.get("host_code", 200)
        if code != 200:
            return web.json_response({"error": "no"}, status=code)
        return web.json_response({"success": True, "policy": {"acl": False}})

    app = web.Application()
    app.router.add_get("/hosts", _hosts)
    app.router.add_get("/host/{mac}", _host)
    app.router.add_post("/host/{mac}/pause", _write)
    app.router.add_post("/host/{mac}/rules", _write)
    return app, state


async def _serve(app):
    port = _free_port()
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return runner, f"http://127.0.0.1:{port}"


def _write_token(tok):
    fd, path = tempfile.mkstemp(prefix="ff-bridge-token-")
    # trailing newline on purpose — real secret files have one; impl must strip.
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
    st._get_bridge_token = _ORIG_GET_TOKEN
    if hasattr(st, "_bridge_cb"):
        st._bridge_cb.update({
            "consecutive_failures": 0, "open_until": 0.0,
            "opened_at": 0.0, "alerted": False,
            "last_critical_ts": 0.0, "suppressed_criticals": 0,
            "boot_suppressed": False, "paged_severity": None,
            "last_cause": None,
        })
    if hasattr(st, "_CB_OPEN_SECONDS_DEFAULT"):
        st.CB_OPEN_SECONDS = st._CB_OPEN_SECONDS_DEFAULT
    # Tests assert steady-state paging; disable boot-grace (default 300s would
    # swallow the critical "enforcement DOWN" every test process expects).
    if hasattr(st, "BOOT_GRACE_SECONDS"):
        st.BOOT_GRACE_SECONDS = 0
    os.environ.pop("FIREWALLA_BRIDGE_TOKEN", None)
    if token_file is not None:
        st.BRIDGE_TOKEN_FILE = token_file
    if url is not None:
        st.BRIDGE_URL = url


# ── Tests ─────────────────────────────────────────────────────

def test_token_read_from_canonical_file():
    async def scenario():
        app, _ = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            tok = st._get_bridge_token(allow_scrape=False)
            assert tok == GOOD, f"expected file token (stripped), got {tok!r}"
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


def test_bridge_get_uses_file_token_returns_200():
    async def scenario():
        app, _ = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            async with ClientSession() as s:
                res = await st._bridge_get(s, "/hosts")
            assert res is not None, "expected /hosts json using file token, got None"
            assert isinstance(res, list) and res[0]["mac"]
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


def test_stale_token_refreshes_on_401_and_retries():
    async def scenario():
        app, _ = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            st._bridge_token = "STALE-WRONG"   # the 18:49 poisoned-cache bug
            async with ClientSession() as s:
                res = await st._bridge_get(s, "/hosts")
            assert res is not None, "should self-recover by refreshing token from file on 401"
            assert st._bridge_token == GOOD, f"token must refresh to file value, got {st._bridge_token!r}"
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


def test_circuit_opens_after_threshold_and_stops_calling():
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            fake, _ = _capture_notify()
            st._notify_parents = fake
            state["mode"] = "down"
            async with ClientSession() as s:
                for _ in range(8):
                    await st._bridge_get(s, "/hosts")
            assert st._bridge_circuit_open() is True, "breaker should be open after sustained failures"
            hits_when_open = state["hits"]
            async with ClientSession() as s:
                for _ in range(5):
                    await st._bridge_get(s, "/hosts")
            assert state["hits"] == hits_when_open, \
                f"open breaker must NOT hit the bridge ({state['hits']} != {hits_when_open})"
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


def test_circuit_open_fires_single_critical_alert():
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            fake, calls = _capture_notify()
            st._notify_parents = fake
            state["mode"] = "down"
            async with ClientSession() as s:
                for _ in range(10):
                    await st._bridge_get(s, "/hosts")
            crit = [c for c in calls if c["severity"] == "critical"]
            assert len(crit) == 1, f"exactly one critical 'enforcement DOWN' alert; got {len(crit)}: {calls}"
            assert "down" in crit[0]["title"].lower()
            assert "rejecting auth" in crit[0]["message"].lower(), crit[0]
            assert "unreachable" not in crit[0]["message"].lower(), crit[0]
            assert "HTTP 401" in crit[0]["message"], crit[0]
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


def test_circuit_recovers_after_cooldown():
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            st.CB_OPEN_SECONDS = 0.05
            fake, calls = _capture_notify()
            st._notify_parents = fake
            state["mode"] = "down"
            async with ClientSession() as s:
                for _ in range(8):
                    await st._bridge_get(s, "/hosts")
            assert st._bridge_circuit_open() is True
            state["mode"] = "auth"
            await asyncio.sleep(0.08)   # cooldown elapses -> half-open
            async with ClientSession() as s:
                res = await st._bridge_get(s, "/hosts")
            assert res is not None, "half-open probe should succeed against a healthy bridge"
            assert st._bridge_circuit_open() is False, "breaker should close after a good probe"
            rec = [c for c in calls if "restored" in c["title"].lower()]
            assert len(rec) == 1, f"exactly one recovery alert; got {len(rec)}: {calls}"
            # CRITICAL self-heal must force Signal (Sanctum main channel).
            assert rec[0]["severity"] == "info", rec[0]
            assert rec[0]["force_channels"] is not None
            assert "signal" in rec[0]["force_channels"], rec[0]
            assert "dashboard" in rec[0]["force_channels"], rec[0]
            assert "back to normal" in rec[0]["message"].lower(), rec[0]
            assert "reachable again" not in rec[0]["message"].lower(), rec[0]
            assert "auth is working again" in rec[0]["message"].lower(), rec[0]
        finally:
            await runner.cleanup()
            _reset_module()
    asyncio.run(scenario())


def test_flap_warn_restore_stays_ambient():
    """Re-open inside critical-cooldown pages warn; restore must NOT force Signal."""
    async def scenario():
        _reset_module()
        fake, calls = _capture_notify()
        st._notify_parents = fake
        async with ClientSession() as s:
            for _ in range(st.CB_FAIL_THRESHOLD):
                await st._bridge_note_failure(s)
            await st._bridge_note_success(s)
            calls.clear()
            # Second open inside cooldown → warn DOWN, ambient restore.
            for _ in range(st.CB_FAIL_THRESHOLD):
                await st._bridge_note_failure(s)
            assert st._bridge_cb.get("paged_severity") == "warn"
            await st._bridge_note_success(s)
        rec = [c for c in calls if "restored" in c["title"].lower()]
        assert len(rec) == 1, calls
        assert rec[0]["severity"] == "warn", rec[0]
        assert rec[0]["force_channels"] is None, rec[0]
    asyncio.run(scenario())


def test_boot_grace_opens_breaker_without_parent_page():
    """Reboot settle: circuit opens, but parents are not paged as critical."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            st.BOOT_GRACE_SECONDS = 600
            st._PROCESS_START_MONO = time.monotonic()  # still inside grace
            st.CB_OPEN_SECONDS = 0.05  # short open so recovery can half-open
            fake, calls = _capture_notify()
            st._notify_parents = fake
            state["mode"] = "down"
            async with ClientSession() as s:
                for _ in range(8):
                    await st._bridge_get(s, "/hosts")
            assert st._bridge_circuit_open() is True
            assert st._bridge_cb.get("boot_suppressed") is True
            assert calls == [], f"boot grace must suppress parent pages; got {calls}"
            # Recovery after a boot-suppressed open is also silent.
            state["mode"] = "auth"
            await asyncio.sleep(0.08)
            async with ClientSession() as s:
                res = await st._bridge_get(s, "/hosts")
            assert res is not None
            assert calls == [], f"boot-suppressed recovery must not page; got {calls}"
        finally:
            await runner.cleanup()
            _reset_module()
    asyncio.run(scenario())


def test_reconcile_skips_when_circuit_open():
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            st._config = {"screens": {"tv": {"mode": "services",
                                             "macs": ["AA:BB:CC:DD:EE:FF"],
                                             "blocked_services": ["netflix"],
                                             "name": "TV"}}}
            st._blocked_screens = {"tv": True}
            st._drift_state = {}
            st._bridge_cb.update({"open_until": time.time() + 999, "alerted": True,
                                  "consecutive_failures": st.CB_FAIL_THRESHOLD})
            async with ClientSession() as s:
                await st._reconcile_screens(s)
            assert state["hits"] == 0, f"reconcile must not touch the bridge when open; got {state['hits']} hits"
            assert state["writes"] == 0, "no pause writes when breaker open"
        finally:
            await runner.cleanup()
            _reset_module()
    asyncio.run(scenario())


def test_missing_token_is_honest_empty_not_crash():
    async def scenario():
        app, _ = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file="/nonexistent/nope-firewalla-token", url=url)
            tok = st._get_bridge_token(allow_scrape=False)
            assert tok == "", f"missing file + no env + no scrape -> empty token, got {tok!r}"
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


def test_404_host_not_found_does_not_open_breaker():
    # A 404 means the bridge is alive and AUTHED (a bad token would 401 first) —
    # the host just isn't known (offline device). It must NOT count toward the
    # breaker, or a few offline devices would falsely declare enforcement DOWN.
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            state["host_code"] = 404
            async with ClientSession() as s:
                for _ in range(6):
                    res = await st._bridge_get(s, "/host/AA:BB:CC:DD:EE:FF")
                    assert res is None, "404 should return None"
            assert st._bridge_circuit_open() is False, "404s must NOT open the breaker"
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


def test_global_5xx_does_not_open_breaker_or_page():
    # GET /hosts HTTP 5xx is the box behind :1984 blipping (Initializing /
    # encipher timeout / ENETUNREACH). The local Node process answered.
    # 2026-08-20 09:23: this used to open the breaker and page CRITICAL
    # "unreachable or rejecting auth" while curfew writes were paused 300s.
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            fake, calls = _capture_notify()
            st._notify_parents = fake
            state["hosts_code"] = 503
            async with ClientSession() as s:
                for _ in range(6):
                    await st._bridge_get(s, "/hosts")
            assert st._bridge_circuit_open() is False, \
                "box-side 5xx must not open the enforcement breaker"
            assert calls == [], f"box-side 5xx must not page parents; got {calls}"
        finally:
            await runner.cleanup()
            _reset_module()
    asyncio.run(scenario())


def test_per_host_5xx_does_not_open_breaker_or_page():
    """Winddown 500 storm (2026-08-19): POST /host/{mac}/rules HTTP 500 is
    that host's write failing. Must not claim the bridge is down."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            fake, calls = _capture_notify()
            st._notify_parents = fake
            state["host_code"] = 500
            async with ClientSession() as s:
                for _ in range(8):
                    await st._bridge_post(
                        s, "/host/AA:BB:CC:DD:EE:FF/rules", {"services": ["tiktok"]})
            assert st._bridge_circuit_open() is False, \
                "per-host 5xx must not open the enforcement breaker"
            assert calls == [], f"per-host 5xx must not page parents; got {calls}"
        finally:
            await runner.cleanup()
            _reset_module()
    asyncio.run(scenario())


def test_per_host_get_5xx_does_not_open_breaker():
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            fake, calls = _capture_notify()
            st._notify_parents = fake
            state["host_code"] = 503
            async with ClientSession() as s:
                for _ in range(6):
                    await st._bridge_get(s, "/host/AA:BB:CC:DD:EE:FF")
            assert st._bridge_circuit_open() is False
            assert calls == []
        finally:
            await runner.cleanup()
            _reset_module()
    asyncio.run(scenario())


def test_no_token_page_is_config_fault_not_outage():
    async def scenario():
        _reset_module(token_file="/nonexistent/nope-firewalla-token")
        fake, calls = _capture_notify()
        st._notify_parents = fake
        # _bridge_request may otherwise scrape a LIVE process env and 401
        # against the stub — that is an auth failure, not a missing token.
        st._get_bridge_token = lambda force_refresh=False, allow_scrape=False: ""
        async with ClientSession() as s:
            for _ in range(6):
                await st._bridge_get(s, "/hosts")
        assert st._bridge_circuit_open() is True
        crit = [c for c in calls if c["severity"] == "critical"]
        assert len(crit) == 1, calls
        assert "DISABLED" in crit[0]["title"], crit[0]
        assert "token" in crit[0]["message"].lower(), crit[0]
        assert "config fault" in crit[0]["message"].lower(), crit[0]
        assert "unreachable" not in crit[0]["message"].lower(), crit[0]
        _reset_module()
    asyncio.run(scenario())


def test_global_5xx_then_200_never_pages_restore():
    """Box-side 5xx never opens the breaker, so there is no restore page
    that could lie about unreachability."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset_module(token_file=_write_token(GOOD), url=url)
            fake, calls = _capture_notify()
            st._notify_parents = fake
            state["hosts_code"] = 503
            async with ClientSession() as s:
                for _ in range(3):
                    await st._bridge_get(s, "/hosts")
            state["hosts_code"] = 200
            async with ClientSession() as s:
                res = await st._bridge_get(s, "/hosts")
            assert res is not None
            assert st._bridge_circuit_open() is False
            assert calls == [], calls
        finally:
            await runner.cleanup()
            _reset_module()
    asyncio.run(scenario())


def test_local_connect_refused_opens_breaker_as_unreachable():
    """The only transport that pages CRITICAL: Node on :1984 is gone."""
    async def scenario():
        _reset_module(token_file=_write_token(GOOD),
                      url="http://127.0.0.1:1")
        st.CB_OPEN_SECONDS = 0.05
        fake, calls = _capture_notify()
        st._notify_parents = fake
        async with ClientSession() as s:
            for _ in range(6):
                await st._bridge_get(s, "/hosts")
        assert st._bridge_circuit_open() is True
        crit = [c for c in calls if c["severity"] == "critical"]
        assert len(crit) == 1, calls
        assert "down" in crit[0]["title"].lower(), crit[0]
        assert "unreachable" in crit[0]["message"].lower(), crit[0]
        assert "rejecting auth" not in crit[0]["message"].lower(), crit[0]
        _reset_module()
    asyncio.run(scenario())


def test_copy_helpers_never_say_unreachable_for_non_transport():
    """Pure honesty lock: the page renderer must not mix kinds."""
    for kind, status in (("no_token", None), ("auth", 401),
                         ("http_5xx", 503), ("unknown", None)):
        cause = st._bridge_make_cause(kind, "GET", "/hosts", status=status)
        title, message, _sev = st._bridge_down_page(cause)
        blob = f"{title} {message}".lower()
        assert "unreachable" not in blob, (kind, blob)
        title, message, _sev, _force = st._bridge_restore_page(cause, "warn")
        blob = f"{title} {message}".lower()
        assert "reachable again" not in blob, (kind, blob)
    cause = st._bridge_make_cause("unreachable", "GET", "/hosts",
                                  exc=TimeoutError("timed out"))
    title, message, sev = st._bridge_down_page(cause)
    assert sev == "critical"
    assert "unreachable" in message.lower()
    assert "TimeoutError" in message
    _t, restore, _s, force = st._bridge_restore_page(cause, "critical")
    assert "reachable again" in restore.lower()
    assert force == ["signal", "dashboard"]


if __name__ == "__main__":
    import inspect
    import sys
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and inspect.isfunction(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception as e:
            failed += 1
            print(f"FAIL {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
