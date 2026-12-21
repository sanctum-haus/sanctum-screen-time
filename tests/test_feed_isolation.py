"""Content-feed isolation tests for screen_time (council fix 2026-06-27).

CRITICAL invariant under test: the content-aware activity feed must NOT share
the curfew/enforcement circuit breaker (_bridge_cb) or _bridge_request. If it
did, a feed-only outage (slow/5xx /hosts polls) would increment the enforcement
failure count, OPEN the enforcement breaker, and SILENTLY no-op real curfew /
wind-down / hard-stop blocks. The feed therefore gets its own breaker (_feed_cb)
and its own GET choke point (_feed_bridge_get) used ONLY by the activity feed,
plus a staleness floor: when feed data is stale/absent the system degrades to
the raw curfew/daily-cap enforcement that runs on the independent enforcement
path — never to "unlimited".

Runs standalone (`python3 test_feed_isolation.py`) AND under pytest. Per the
"Contracts at the Boundary" doctrine, the cheap HTTP boundary the bug lives in
is exercised against a REAL local aiohttp stub bridge, not mocked.
"""
import asyncio
import os
import socket
import tempfile
import time

from aiohttp import web, ClientSession

import screen_time as st

GOOD = "good-token-feed-xyz"
_ORIG_NOTIFY = st._notify_parents


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _make_stub(good_token):
    """Stub bridge with INDEPENDENT failure knobs for the feed vs enforcement
    endpoints, so we can fail one without touching the other.

    state knobs:
      hosts_code -> HTTP status for GET /hosts            (the FEED endpoint)
      host_code  -> HTTP status for GET /host/{mac}       (an enforcement read)
      mode       -> 'auth' (200 iff token ok) | 'down' (always 401)
    counters: hosts_hits, enf_hits, writes
    """
    state = {"mode": "auth", "hosts_code": 200, "host_code": 200,
             "hosts_hits": 0, "enf_hits": 0, "writes": 0}

    def _ok_auth(request):
        return request.headers.get("Authorization") == f"Bearer {good_token}"

    async def _hosts(request):
        state["hosts_hits"] += 1
        if state["mode"] == "down" or not _ok_auth(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if state["hosts_code"] != 200:
            return web.json_response({"error": "no"}, status=state["hosts_code"])
        return web.json_response([
            {"mac": "AA:BB:CC:DD:EE:FF",
             "flowsummary": {"inbytes": 10_000_000, "outbytes": 5_000_000}},
        ])

    async def _host(request):
        state["enf_hits"] += 1
        if state["mode"] == "down" or not _ok_auth(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        if state["host_code"] != 200:
            return web.json_response({"error": "no"}, status=state["host_code"])
        return web.json_response({"mac": request.match_info.get("mac", ""),
                                  "policy": {"acl": None}})

    async def _pause(request):
        state["enf_hits"] += 1
        state["writes"] += 1
        if state["mode"] == "down" or not _ok_auth(request):
            return web.json_response({"error": "Unauthorized"}, status=401)
        return web.json_response({"success": True, "policy": {"acl": False}})

    app = web.Application()
    app.router.add_get("/hosts", _hosts)
    app.router.add_get("/host/{mac}", _host)
    app.router.add_post("/host/{mac}/pause", _pause)
    return app, state


async def _serve(app):
    port = _free_port()
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return runner, f"http://127.0.0.1:{port}"


def _write_token(tok):
    fd, path = tempfile.mkstemp(prefix="ff-feed-token-")
    with os.fdopen(fd, "w") as f:
        f.write(tok + "\n")  # trailing newline on purpose; impl must strip
    return path


def _capture_notify():
    calls = []

    async def fake(session, title, message, severity="warn"):
        calls.append({"title": title, "message": message, "severity": severity})
        return True

    return fake, calls


def _reset(token_file=None, url=None):
    st._bridge_token = ""
    st._notify_parents = _ORIG_NOTIFY
    st._bridge_cb.update({"consecutive_failures": 0, "open_until": 0.0,
                          "opened_at": 0.0, "alerted": False,
                          "last_critical_ts": 0.0, "suppressed_criticals": 0,
                          "boot_suppressed": False, "paged_severity": None,
                          "last_cause": None})
    st._feed_cb.update({"consecutive_failures": 0, "open_until": 0.0,
                        "opened_at": 0.0, "alerted": False})
    st._feed_last_success_ts = 0.0
    st.CB_OPEN_SECONDS = st._CB_OPEN_SECONDS_DEFAULT
    st.FEED_CB_OPEN_SECONDS = st._FEED_CB_OPEN_SECONDS_DEFAULT
    if hasattr(st, "BOOT_GRACE_SECONDS"):
        st.BOOT_GRACE_SECONDS = 0
    os.environ.pop("FIREWALLA_BRIDGE_TOKEN", None)
    if token_file is not None:
        st.BRIDGE_TOKEN_FILE = token_file
    if url is not None:
        st.BRIDGE_URL = url


# ── Staleness floor (pure unit) ───────────────────────────────

def test_feed_is_stale_when_never_seen():
    _reset()
    st._feed_last_success_ts = 0.0
    assert st._feed_is_stale() is True, "a feed that never delivered is STALE (fail-closed)"


def test_feed_is_fresh_right_after_success():
    _reset()
    st._feed_last_success_ts = time.time()
    assert st._feed_is_stale() is False


def test_feed_is_stale_past_floor():
    _reset()
    st._feed_last_success_ts = time.time() - (st.FEED_STALE_SECONDS + 10)
    assert st._feed_is_stale() is True


# ── Feed breaker bounds + freshness stamp ─────────────────────

def test_feed_success_stamps_freshness_and_resets_breaker():
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset(token_file=_write_token(GOOD), url=url)
            async with ClientSession() as s:
                res = await st._feed_bridge_get(s, "/hosts")
            assert res is not None and isinstance(res, list) and res[0]["mac"]
            assert st._feed_is_stale() is False, "a good poll must mark the feed fresh"
            assert st._feed_cb["consecutive_failures"] == 0
            assert state["hosts_hits"] == 1
        finally:
            await runner.cleanup()
            _reset()
    asyncio.run(scenario())


def test_feed_breaker_opens_then_short_circuits():
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset(token_file=_write_token(GOOD), url=url)
            state["hosts_code"] = 503
            async with ClientSession() as s:
                for _ in range(8):
                    await st._feed_bridge_get(s, "/hosts")
            assert st._feed_circuit_open() is True, "sustained feed 5xx should open the FEED breaker"
            hits_when_open = state["hosts_hits"]
            async with ClientSession() as s:
                for _ in range(5):
                    await st._feed_bridge_get(s, "/hosts")
            assert state["hosts_hits"] == hits_when_open, \
                f"open feed breaker must NOT hit the bridge ({state['hosts_hits']} != {hits_when_open})"
        finally:
            await runner.cleanup()
            _reset()
    asyncio.run(scenario())


# ── THE CORE ISOLATION INVARIANT (both directions) ────────────

def test_feed_breaker_open_does_not_trip_enforcement_breaker():
    """A dead content feed must leave curfew enforcement fully operational."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset(token_file=_write_token(GOOD), url=url)
            state["hosts_code"] = 503          # ONLY the feed endpoint fails
            async with ClientSession() as s:
                for _ in range(8):
                    await st._feed_bridge_get(s, "/hosts")
            assert st._feed_circuit_open() is True, "feed breaker should be open"
            # The whole point: enforcement breaker untouched.
            assert st._bridge_circuit_open() is False, \
                "enforcement breaker MUST stay closed when only the feed fails"
            assert st._bridge_cb["consecutive_failures"] == 0, \
                "feed failures must not increment the enforcement failure count"
            # And an enforcement bridge call still reaches the live bridge.
            async with ClientSession() as s:
                res = await st._bridge_get(s, "/host/AA:BB:CC:DD:EE:FF")
            assert res is not None, "enforcement read must still work while feed is dead"
            assert state["enf_hits"] >= 1
        finally:
            await runner.cleanup()
            _reset()
    asyncio.run(scenario())


def test_enforcement_breaker_open_does_not_trip_feed_breaker():
    """Reverse independence: an enforcement outage must not silence the feed."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset(token_file=_write_token(GOOD), url=url)
            fake, _ = _capture_notify()
            st._notify_parents = fake          # enforcement path WILL try to page
            state["host_code"] = 401           # ONLY the enforcement read fails (auth)
            async with ClientSession() as s:
                for _ in range(8):
                    await st._bridge_get(s, "/host/AA:BB:CC:DD:EE:FF")
            assert st._bridge_circuit_open() is True, "enforcement breaker should open"
            assert st._feed_circuit_open() is False, \
                "feed breaker MUST stay closed when only enforcement fails"
            assert st._feed_cb["consecutive_failures"] == 0
            async with ClientSession() as s:
                res = await st._feed_bridge_get(s, "/hosts")
            assert res is not None, "feed must still poll while enforcement breaker is open"
            assert st._feed_is_stale() is False
        finally:
            await runner.cleanup()
            _reset()
    asyncio.run(scenario())


# ── Staleness floor ⇒ raw enforcement still applies ───────────

def test_stale_feed_enforcement_still_applies():
    """With the feed stale + its breaker open, an enforcement WRITE still lands."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset(token_file=_write_token(GOOD), url=url)
            state["hosts_code"] = 503
            async with ClientSession() as s:
                for _ in range(8):
                    await st._feed_bridge_get(s, "/hosts")
            assert st._feed_circuit_open() is True
            assert st._feed_is_stale() is True, "no 200 ever ⇒ feed is stale"
            # Enforcement WRITE (the actual block) still reaches the bridge.
            async with ClientSession() as s:
                res = await st._bridge_post(s, "/host/AA:BB:CC:DD:EE:FF/pause", {})
            assert res is not None and res.get("success") is True, \
                "stale feed must NOT block real enforcement writes"
            assert state["writes"] == 1
        finally:
            await runner.cleanup()
            _reset()
    asyncio.run(scenario())


def test_activity_fetch_hosts_uses_feed_path_not_enforcement():
    """Wiring proof: the connector's fetch goes through the isolated feed path."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset(token_file=_write_token(GOOD), url=url)
            # Pre-open the FEED breaker; _activity_fetch_hosts must short-circuit
            # to {} WITHOUT touching the bridge or the enforcement breaker.
            st._feed_cb.update({"open_until": time.time() + 999, "alerted": True,
                                "consecutive_failures": st.FEED_CB_FAIL_THRESHOLD})
            data = await st._activity_fetch_hosts()
            assert data == {}, "feed fetch must fail-closed to empty when its breaker is open"
            assert state["hosts_hits"] == 0, "open feed breaker ⇒ no bridge hit"
            assert st._bridge_cb["consecutive_failures"] == 0, "enforcement untouched"
            assert st._bridge_circuit_open() is False
        finally:
            await runner.cleanup()
            _reset()
    asyncio.run(scenario())


def test_connector_degrades_to_no_observations_on_dead_feed():
    """Fail-closed semantics: a dead feed yields NO observations (never 'unlimited')."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset(token_file=_write_token(GOOD), url=url)
            state["hosts_code"] = 503
            conn = st.FirewallaBridgeConnector(
                fetch_hosts=st._activity_fetch_hosts,
                mac_filter={"AA:BB:CC:DD:EE:FF"},
            )
            obs = await conn.observe()
            assert list(obs) == [], "dead feed must produce zero observations, not phantom credit"
        finally:
            await runner.cleanup()
            _reset()
    asyncio.run(scenario())


def test_feed_path_never_pages_parents():
    """The feed going down is NOT 'enforcement DOWN' — it must never page."""
    async def scenario():
        app, state = _make_stub(GOOD)
        runner, url = await _serve(app)
        try:
            _reset(token_file=_write_token(GOOD), url=url)
            fake, calls = _capture_notify()
            st._notify_parents = fake
            state["hosts_code"] = 503
            async with ClientSession() as s:
                for _ in range(10):
                    await st._feed_bridge_get(s, "/hosts")
            assert st._feed_circuit_open() is True
            assert calls == [], f"feed breaker must NOT page parents; got {calls}"
        finally:
            await runner.cleanup()
            _reset()
    asyncio.run(scenario())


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
