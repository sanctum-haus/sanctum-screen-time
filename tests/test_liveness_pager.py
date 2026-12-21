"""Off-box liveness pager — staleness/alert decision + the on-box probe contract.

The pager (tools/liveness-pager/screen_liveness_pager.py) is the dead-man's-
switch reader half: a powered-off / wedged Mac stops the curfew silently, and
this pager is the only thing that notices. Two surfaces are pinned here:

  1. decide()                — the pure staleness logic (fresh vs stale vs down
                               vs unknown, plus the re-alert cooldown).
  2. screen_time liveness    — the REAL boundary the pager consumes: the
                               unauthenticated GET /screen/liveness probe and
                               its auth-gate exemption. Tested against a temp
                               heartbeat file (no mock of the file read).

Run:  ~/Projects/sanctum-screen-time/.venv-test/bin/python -m pytest -q \
          tests/test_liveness_pager.py
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

# Import the stdlib pager module by path (its dir name has a hyphen). Register
# it in sys.modules BEFORE exec so dataclass string-annotation resolution
# (`from __future__ import annotations`) can find the module under 3.11.
_PAGER_PATH = (Path(__file__).resolve().parent.parent
               / "tools" / "liveness-pager" / "screen_liveness_pager.py")
_spec = importlib.util.spec_from_file_location("screen_liveness_pager", _PAGER_PATH)
pager = importlib.util.module_from_spec(_spec)
sys.modules["screen_liveness_pager"] = pager
_spec.loader.exec_module(pager)

NOW = 1_000_000.0
STALE_AFTER = 600.0
COOLDOWN = 1800.0


def _decide(probe, last_alert_ts=None):
    return pager.decide(probe, stale_after_s=STALE_AFTER, now_ts=NOW,
                        last_alert_ts=last_alert_ts, realert_cooldown_s=COOLDOWN)


class TestDecide:
    def test_fresh_heartbeat_is_ok_no_alert(self):
        d = _decide(pager.Probe(True, True, age_seconds=42.0, detail="ok"))
        assert d.state == "OK"
        assert d.alert is False

    def test_stale_heartbeat_alerts(self):
        d = _decide(pager.Probe(True, True, age_seconds=900.0, detail="ok"))
        assert d.state == "STALE"
        assert d.alert is True

    def test_fresh_heartbeat_but_disarmed_alerts(self):
        """THE 2026-08-09 scar: the loop ticked perfectly for 10.5 hours while
        every block and unblock was a no-op (unreadable bridge token). Two wake
        sweeps failed, 13 devices stayed blocked ~14h, that night's curfew
        would not have fired — and this probe said OK the whole time."""
        d = _decide(pager.Probe(True, True, age_seconds=12.0, detail="ok",
                                enforcement_ready=False))
        assert d.state == "DISARMED", "a fresh heartbeat is not proof of enforcement"
        assert d.alert is True

    def test_disarmed_beats_freshness_but_not_staleness(self):
        """Ordering: a stale heartbeat is still reported STALE, not DISARMED —
        the older, broader signal wins so the reason stays the actionable one."""
        d = _decide(pager.Probe(True, True, age_seconds=900.0, detail="ok",
                                enforcement_ready=False))
        assert d.state == "STALE"
        assert d.alert is True

    def test_enforcement_ready_true_is_ok(self):
        d = _decide(pager.Probe(True, True, age_seconds=12.0, detail="ok",
                                enforcement_ready=True))
        assert d.state == "OK"
        assert d.alert is False

    def test_missing_enforcement_ready_is_ok_not_a_page_storm(self):
        """A body from a build predating the field (or a rollback) must not
        page forever. None == unknown == don't alert on this axis; the enforcer
        side is what defaults it to False."""
        d = _decide(pager.Probe(True, True, age_seconds=12.0, detail="ok",
                                enforcement_ready=None))
        assert d.state == "OK"
        assert d.alert is False

    def test_disarmed_respects_cooldown(self):
        d = _decide(pager.Probe(True, True, age_seconds=12.0, detail="ok",
                                enforcement_ready=False),
                    last_alert_ts=NOW - 60)
        assert d.state == "DISARMED"
        assert d.alert is False and d.suppressed_by_cooldown is True

    def test_probe_parses_enforcement_ready_from_body(self):
        """The wire contract between the enforcer and the off-box pager."""
        import json as _json
        import urllib.request

        class _Resp:
            def __init__(self, raw): self._raw = raw
            def read(self): return self._raw.encode()
            def __enter__(self): return self
            def __exit__(self, *a): return False

        for wire, expected in ((False, False), (True, True), (None, None)):
            body = {"last_tick": "2026-08-09T13:00:00", "age_seconds": 5.0}
            if wire is not None:
                body["enforcement_ready"] = wire
            orig = urllib.request.urlopen
            urllib.request.urlopen = lambda *a, **k: _Resp(_json.dumps(body))
            try:
                p = pager.probe_liveness("http://x/screen/liveness", 5)
            finally:
                urllib.request.urlopen = orig
            assert p.enforcement_ready is expected, f"wire {wire!r} -> {p.enforcement_ready!r}"

    def test_age_exactly_at_threshold_is_ok(self):
        # boundary: stale is age > threshold, so == threshold is still OK.
        d = _decide(pager.Probe(True, True, age_seconds=STALE_AFTER, detail="ok"))
        assert d.state == "OK"
        assert d.alert is False

    def test_just_over_threshold_is_stale(self):
        d = _decide(pager.Probe(True, True, age_seconds=STALE_AFTER + 0.1, detail="ok"))
        assert d.state == "STALE"
        assert d.alert is True

    def test_no_last_tick_is_stale(self):
        d = _decide(pager.Probe(True, True, age_seconds=None, detail="ok"))
        assert d.state == "STALE"
        assert d.alert is True

    def test_unreachable_is_down_and_alerts(self):
        # The powered-off-Mac case: silence is the alarm.
        d = _decide(pager.Probe(False, False, age_seconds=None, detail="Connection refused"))
        assert d.state == "DOWN"
        assert d.alert is True

    def test_reachable_but_unparseable_is_unknown_and_alerts(self):
        d = _decide(pager.Probe(True, False, age_seconds=None, detail="bad json"))
        assert d.state == "UNKNOWN"
        assert d.alert is True

    def test_cooldown_suppresses_repeat_page_while_down(self):
        d = _decide(pager.Probe(False, False, None, "refused"), last_alert_ts=NOW - 60)
        assert d.state == "DOWN"
        assert d.alert is False
        assert d.suppressed_by_cooldown is True

    def test_cooldown_expired_re_pages(self):
        d = _decide(pager.Probe(False, False, None, "refused"),
                    last_alert_ts=NOW - (COOLDOWN + 1))
        assert d.alert is True
        assert d.suppressed_by_cooldown is False

    def test_ok_never_suppressed_flag(self):
        d = _decide(pager.Probe(True, True, age_seconds=5.0, detail="ok"),
                    last_alert_ts=NOW - 10)
        assert d.alert is False
        assert d.suppressed_by_cooldown is False


# ── Real boundary: the on-box /screen/liveness probe the pager reads ──────────
class _FakeReq:
    """Minimal request stand-in: handle_screen_liveness only reads .query;
    screen_auth_guard only reads .path / .remote / .headers / .method."""
    def __init__(self, path="/screen/liveness", remote="192.168.2.5",
                 token=None, method="GET", query=None):
        self.path = path
        self.remote = remote
        self.method = method
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.query = query or {}


@pytest.fixture
def st_with_heartbeat(tmp_path, monkeypatch):
    import screen_time as st
    monkeypatch.setattr(st, "HEARTBEAT_PATH", tmp_path / "heartbeat.json")
    return st


class TestHeartbeatReader:
    def test_fresh_heartbeat_not_stale(self, st_with_heartbeat):
        st = st_with_heartbeat
        from datetime import datetime
        st.HEARTBEAT_PATH.write_text(json.dumps(
            {"last_tick": datetime.now().isoformat(), "active_curfews": 2, "pid": 1}))
        view = st._read_heartbeat()
        assert view["stale"] is False
        assert view["active_curfews"] == 2
        assert view["age_seconds"] is not None and view["age_seconds"] >= 0

    def test_enforcement_ready_surfaces_from_heartbeat(self, st_with_heartbeat):
        st = st_with_heartbeat
        from datetime import datetime
        st.HEARTBEAT_PATH.write_text(json.dumps(
            {"last_tick": datetime.now().isoformat(), "active_curfews": 0,
             "enforcement_ready": True}))
        assert st._read_heartbeat()["enforcement_ready"] is True

    def test_heartbeat_without_the_key_reads_not_ready(self, st_with_heartbeat):
        """A heartbeat written by an older build has no such key. Default to
        NOT ready: the enforcer must prove it can act, not be assumed able."""
        st = st_with_heartbeat
        from datetime import datetime
        st.HEARTBEAT_PATH.write_text(json.dumps(
            {"last_tick": datetime.now().isoformat(), "active_curfews": 0}))
        view = st._read_heartbeat()
        assert view["stale"] is False
        assert view["enforcement_ready"] is False

    def test_emit_heartbeat_records_token_state(self, st_with_heartbeat, monkeypatch):
        """The emitter half: no bridge token => enforcement_ready False."""
        st = st_with_heartbeat
        monkeypatch.setattr(st, "_count_active_curfews", lambda: 0)
        monkeypatch.setattr(st, "_bridge_token", "", raising=False)
        st._emit_heartbeat()
        assert st._read_heartbeat()["enforcement_ready"] is False
        monkeypatch.setattr(st, "_bridge_token", "a-real-token", raising=False)
        st._emit_heartbeat()
        assert st._read_heartbeat()["enforcement_ready"] is True

    def test_old_heartbeat_is_stale(self, st_with_heartbeat):
        st = st_with_heartbeat
        from datetime import datetime, timedelta
        old = (datetime.now() - timedelta(hours=1)).isoformat()
        st.HEARTBEAT_PATH.write_text(json.dumps({"last_tick": old, "active_curfews": 0}))
        view = st._read_heartbeat(stale_after_s=300)
        assert view["stale"] is True
        assert view["age_seconds"] > 300

    def test_missing_heartbeat_reads_stale_no_raise(self, st_with_heartbeat):
        st = st_with_heartbeat
        # file does not exist
        view = st._read_heartbeat()
        assert view["stale"] is True
        assert view["last_tick"] is None

    def test_no_pii_in_view(self, st_with_heartbeat):
        st = st_with_heartbeat
        from datetime import datetime
        st.HEARTBEAT_PATH.write_text(json.dumps(
            {"last_tick": datetime.now().isoformat(), "active_curfews": 1, "pid": 99}))
        view = st._read_heartbeat()
        # only liveness keys; no names/macs/schedules surface here.
        # `enforcement_ready` (added 2026-08-09) is a bare bool — whether the
        # enforcer can reach the Firewalla at all. It names no device, no
        # person and no schedule, so it is safe on this unauthenticated route,
        # and it is the one fact that distinguishes "running" from "able to
        # act". This allowlist is deliberately exact: widening it is a
        # disclosure decision, so a new key must be justified here in writing.
        assert set(view) == {"now", "last_tick", "age_seconds", "stale",
                             "active_curfews", "stale_after_seconds",
                             "enforcement_ready"}
        assert isinstance(view["enforcement_ready"], bool)
        assert "pid" not in view


class TestLivenessAuthExemption:
    """The probe MUST be reachable by a token-less off-box peer; everything else
    under /screen/ MUST still be gated."""

    @pytest.mark.asyncio
    async def test_liveness_exempt_for_nonloopback_no_token(self):
        import screen_time as st
        sentinel = object()

        async def _handler(_req):
            return sentinel

        got = await st.screen_auth_guard(_FakeReq(path="/screen/liveness"), _handler)
        assert got is sentinel  # passed through, not 401

    @pytest.mark.asyncio
    async def test_status_still_gated_for_nonloopback_no_token(self, monkeypatch):
        import screen_time as st
        monkeypatch.setattr(st, "_SELF_IPS", frozenset())
        monkeypatch.setattr(st, "_get_screen_control_token", lambda: "")

        async def _handler(_req):
            raise AssertionError("handler must not run for an unauthorized request")

        resp = await st.screen_auth_guard(_FakeReq(path="/screen/status"), _handler)
        assert resp.status == 401


class TestLivenessHandler:
    @pytest.mark.asyncio
    async def test_handler_returns_200_with_view(self, st_with_heartbeat):
        st = st_with_heartbeat
        from datetime import datetime
        st.HEARTBEAT_PATH.write_text(json.dumps(
            {"last_tick": datetime.now().isoformat(), "active_curfews": 0}))
        resp = await st.handle_screen_liveness(_FakeReq())
        assert resp.status == 200
        body = json.loads(resp.body)
        assert body["stale"] is False
        assert "active_curfews" in body

    @pytest.mark.asyncio
    async def test_handler_honors_stale_after_query(self, st_with_heartbeat):
        st = st_with_heartbeat
        from datetime import datetime, timedelta
        old = (datetime.now() - timedelta(seconds=120)).isoformat()
        st.HEARTBEAT_PATH.write_text(json.dumps({"last_tick": old, "active_curfews": 0}))
        # tight threshold -> stale; loose -> fresh
        tight = json.loads((await st.handle_screen_liveness(
            _FakeReq(query={"stale_after": "60"}))).body)
        loose = json.loads((await st.handle_screen_liveness(
            _FakeReq(query={"stale_after": "600"}))).body)
        assert tight["stale"] is True
        assert loose["stale"] is False
