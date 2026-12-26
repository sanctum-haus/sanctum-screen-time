"""Small fixes of v4, the mirror registry, the slow lane and the web app.

1. Override target validation accepts schedule-format members — v3 matched
   only the legacy flat `curfew` key, so a kid configured with the (current)
   `schedule:` dict format got "Unknown target" on POST /screen/override.
2. Holidays editors and `_load_holidays()` share ONE path (HOLIDAYS_PATH).
   v3 had two constants: the loader read ~/.sanctum/screen-time/holidays.yaml
   while the POST/DELETE editors wrote ~/Projects/sanctum-screen-time/
   holidays.yaml — a POSTed holiday was never seen by enforcement.
3. Weekly digest is roster-driven: every `role: child` member is queried
   (blocked nights + bedtime); nothing is hardcoded to one kid.
4. Mirror registry: optional per-target `mirror:` block
   in devices.yaml, `schedule_hash` staleness tracking, and the
   POST /screen/mirror/<target> stamping endpoint.
5. Slow lane: POST /screen/slowlane throttles a target's
   MACs through the box QoS path with a MANDATORY expiry (box TTL is
   authoritative); DELETE lifts it; /screen/status exposes it while active.
6. One-app UI serving (engine side): the
   built React app is served at /app/ from $SCREEN_UI_DIST (default
   ~/.sanctum/screen-time/ui-dist), honest 404 JSON when not deployed,
   index.html fallback for client-side routes, /screen/* never shadowed,
   and the static files are NOT auth-gated (the guard covers /screen/* only).
"""
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml
from aiohttp import web


class _FakeJsonReq:
    def __init__(self, payload):
        self._p = payload
        self.remote = "127.0.0.1"
        self.headers = {}

    async def json(self):
        return self._p


class _FakeMatchReq:
    """Fake request for handlers that read request.match_info only."""

    def __init__(self, **match_info):
        self.match_info = match_info
        self.remote = "127.0.0.1"
        self.headers = {}


async def _quiet(session, *a, **k):
    return True


# ══════════════════════════════════════════════════════════════════════
# Fix 1: override accepts schedule-format members (no flat `curfew` key)
# ══════════════════════════════════════════════════════════════════════

@pytest.mark.asyncio
class TestOverrideScheduleFormatTarget:

    async def test_schedule_format_member_is_valid_target(self, patched_module, monkeypatch):
        st = patched_module
        # Precondition: sample_config jordan uses the schedule dict — the
        # legacy flat `curfew` key is absent. v3 validation rejected him.
        assert "curfew" not in st._cfg("family")["jordan"]
        monkeypatch.setattr(st, "_notify_parents", _quiet)

        resp = await st.handle_screen_override(
            _FakeJsonReq({"target": "jordan", "minutes": 30}))
        assert resp.status == 200
        data = json.loads(resp.text)
        assert data["target"] == "jordan"
        assert "jordan" in st._overrides

    async def test_legacy_flat_curfew_member_still_valid(self, patched_module, monkeypatch):
        st = patched_module
        st._config["family"]["legacykid"] = {
            "role": "child", "curfew": "21:00", "wake": "07:00",
        }
        monkeypatch.setattr(st, "_notify_parents", _quiet)

        resp = await st.handle_screen_override(
            _FakeJsonReq({"target": "legacykid", "minutes": 15}))
        assert resp.status == 200
        assert "legacykid" in st._overrides

    async def test_a_child_without_hours_is_valid_too(self, patched_module, monkeypatch):
        """Such a child closes at the default 22:00, so a parent can give more time."""
        st = patched_module
        st._config["family"]["newkid"] = {"role": "child"}
        assert st._get_effective_schedule(st._config["family"]["newkid"])[0] == "22:00"
        monkeypatch.setattr(st, "_notify_parents", _quiet)

        resp = await st.handle_screen_override(
            _FakeJsonReq({"target": "newkid", "minutes": 15}))
        assert resp.status == 200
        assert "newkid" in st._overrides

    async def test_unknown_target_still_rejected(self, patched_module, monkeypatch):
        st = patched_module
        monkeypatch.setattr(st, "_notify_parents", _quiet)
        resp = await st.handle_screen_override(
            _FakeJsonReq({"target": "nobody", "minutes": 30}))
        assert resp.status == 400
        assert "nobody" not in st._overrides

    async def test_scheduleless_parent_not_a_valid_target(self, patched_module, monkeypatch):
        st = patched_module
        # morgan (parent) has neither `curfew` nor `schedule` — must stay invalid.
        monkeypatch.setattr(st, "_notify_parents", _quiet)
        resp = await st.handle_screen_override(
            _FakeJsonReq({"target": "morgan", "minutes": 30}))
        assert resp.status == 400


# ══════════════════════════════════════════════════════════════════════
# Fix 2: holidays editors + loader unified onto HOLIDAYS_PATH
# ══════════════════════════════════════════════════════════════════════

_CANONICAL_HOLIDAYS = (
    'holidays:\n'
    '  - name: "Congé de Noël"\n'
    '    start: "2026-12-23"\n'
    '    end: "2027-01-02"\n'
)


@pytest.mark.asyncio
class TestHolidaysSinglePath:

    async def test_post_holiday_visible_to_loader_same_path(self, patched_module):
        st = patched_module
        st.HOLIDAYS_PATH.write_text(_CANONICAL_HOLIDAYS)
        st._load_holidays()
        assert st._is_holiday("2026-09-25")[0] is False

        resp = await st.handle_screen_holidays_add(_FakeJsonReq(
            {"name": "Journée pédagogique", "start": "2026-09-25"}))
        assert resp.status == 200
        assert json.loads(resp.text)["success"] is True

        # The write landed on the SAME file the loader reads…
        assert "Journée pédagogique" in st.HOLIDAYS_PATH.read_text()
        # …the handler's hot reload made enforcement see it immediately…
        assert st._is_holiday("2026-09-25")[0] is True
        # …and a from-scratch load (restart path) sees it too.
        st._holidays = {}
        st._load_holidays()
        assert st._is_holiday("2026-09-25")[0] is True

    async def test_list_reports_the_loader_path(self, patched_module):
        st = patched_module
        st.HOLIDAYS_PATH.write_text(_CANONICAL_HOLIDAYS)
        resp = await st.handle_screen_holidays_list(object())
        assert resp.status == 200
        data = json.loads(resp.text)
        assert data["path"] == str(st.HOLIDAYS_PATH)
        assert data["holidays"][0]["name"] == "Congé de Noël"

    async def test_remove_holiday_updates_loader_cache(self, patched_module):
        st = patched_module
        # Two entries: the text-edit pipeline (pre-existing, unrelated to the
        # path fix) refuses to leave an empty `holidays:` key, so removal is
        # exercised with one entry remaining.
        st.HOLIDAYS_PATH.write_text(
            _CANONICAL_HOLIDAYS +
            '  - name: "Semaine de relâche"\n'
            '    start: "2027-03-01"\n'
            '    end: "2027-03-05"\n'
        )
        st._load_holidays()
        assert st._is_holiday("2026-12-25")[0] is True

        resp = await st.handle_screen_holidays_remove(
            _FakeMatchReq(name="Congé de Noël"))
        assert resp.status == 200
        assert "Congé de Noël" not in st.HOLIDAYS_PATH.read_text()
        assert st._is_holiday("2026-12-25")[0] is False
        # The untouched entry survives on the same path.
        assert st._is_holiday("2027-03-02")[0] is True

    async def test_remove_holiday_with_apostrophe_and_comment(self, patched_module):
        st = patched_module
        st.HOLIDAYS_PATH.write_text(
            _CANONICAL_HOLIDAYS +
            '  - name: "Vacances d\'été"  # summer break\n'
            '    start: "2027-07-01"\n'
            '    end: "2027-08-20"\n'
        )
        st._load_holidays()
        assert st._is_holiday("2027-07-10")[0] is True

        resp = await st.handle_screen_holidays_remove(
            _FakeMatchReq(name="Vacances d'été"))
        assert resp.status == 200
        body = json.loads(resp.text)
        assert body["removed"]["removed"] == 1
        assert "Vacances d'été" not in st.HOLIDAYS_PATH.read_text()
        assert st._is_holiday("2027-07-10")[0] is False
        assert st._is_holiday("2026-12-25")[0] is True

    async def test_bilingual_and_structured_exam_entries(self, patched_module):
        st = patched_module
        st.HOLIDAYS_PATH.write_text(_CANONICAL_HOLIDAYS)
        st._load_holidays()

        # Invalid calendar date rejected cleanly.
        bad = await st.handle_screen_holidays_add(_FakeJsonReq(
            {"name": "Bad Date", "start": "2027-02-30"}))
        assert bad.status == 400

        # Invalid kind rejected cleanly.
        bad_kind = await st.handle_screen_holidays_add(_FakeJsonReq(
            {"name": "Bad Kind", "start": "2027-05-01", "kind": "party"}))
        assert bad_kind.status == 400

        # Explicit kind="exam" works regardless of language.
        r1 = await st.handle_screen_holidays_add(_FakeJsonReq(
            {"name": "Midterms", "start": "2027-01-19", "end": "2027-01-21", "kind": "exam"}))
        assert r1.status == 200
        assert st._is_exam_day(datetime(2027, 1, 19, 10, 0)) is True
        assert st._is_exam_night(datetime(2027, 1, 18, 20, 0)) is True
        assert st._is_holiday_night(datetime(2027, 1, 18, 20, 0)) is False

        # English exam title works without explicit kind too.
        r2 = await st.handle_screen_holidays_add(_FakeJsonReq(
            {"name": "Exam period", "start": "2027-06-07", "end": "2027-06-11"}))
        assert r2.status == 200
        assert st._is_exam_day(datetime(2027, 6, 8, 10, 0)) is True
        assert st._is_holiday_night(datetime(2027, 6, 7, 20, 0)) is False


# ══════════════════════════════════════════════════════════════════════
# Fix 3: weekly digest is roster-driven (every `role: child` member)
# ══════════════════════════════════════════════════════════════════════

def _seed_digest_rows(st, blocks, presence):
    """blocks: [(days_ago, target)]; presence: [(days_ago, member, HH, MM)]."""
    now = datetime.now()
    db = sqlite3.connect(str(st.DB_PATH))
    for days_ago, target in blocks:
        ts = (now - timedelta(days=days_ago)).isoformat()
        db.execute(
            "INSERT INTO enforcement_log (timestamp, target, action, reason, macs)"
            " VALUES (?, ?, 'block', 'curfew', '')",
            (ts, target),
        )
    for days_ago, member, hh, mm in presence:
        ts = (now - timedelta(days=days_ago)).replace(
            hour=hh, minute=mm, second=0, microsecond=0).isoformat()
        db.execute(
            "INSERT INTO presence_log (timestamp, member, online) VALUES (?, ?, 0)",
            (ts, member),
        )
    db.commit()
    db.close()


@pytest.fixture
def digest_capture(monkeypatch):
    """Capture the digest body; silence Signal + bridge app-usage."""
    sent = {}

    async def fake_notify(session, title, body, severity="info"):
        sent["title"] = title
        sent["body"] = body
        return True

    async def fake_signal(message):
        sent["signal"] = message

    async def fake_usage(session, begin_ts, end_ts):
        return []

    import screen_time as st
    monkeypatch.setattr(st, "_notify_parents", fake_notify)
    monkeypatch.setattr(st, "_send_signal_digest", fake_signal)
    monkeypatch.setattr(st, "_app_usage_lines", fake_usage)
    return sent


@pytest.mark.asyncio
class TestDigestRosterDriven:

    async def test_every_child_gets_a_blocked_nights_line(
            self, patched_module, digest_capture):
        st = patched_module
        st._config["family"]["zoe"] = {
            "role": "child",
            "schedule": {"weekday": {"curfew": "21:00", "wake": "07:00"}},
            "personal_devices": [],
        }
        _seed_digest_rows(
            st,
            blocks=[(1, "personal:jordan"), (2, "personal:jordan"),
                    (1, "personal:zoe")],
            presence=[(1, "zoe", 21, 40)],
        )

        await st._send_weekly_digest(session=None)

        body = digest_capture["body"]
        assert "Jordan: bloqué 2/7 nuits" in body
        assert "Zoe: bloqué 1/7 nuits" in body
        # zoe's bedtime line comes from HER presence rows, not jordan's.
        assert "21:40" in body

    async def test_no_hardcoded_child_when_roster_differs(
            self, patched_module, digest_capture):
        st = patched_module
        # Roster without jordan: no name may be hardcoded.
        st._config["family"] = {
            "zoe": {
                "role": "child",
                "schedule": {"weekday": {"curfew": "21:00", "wake": "07:00"}},
                "personal_devices": [],
            },
            "morgan": {"role": "parent", "personal_devices": []},
        }
        _seed_digest_rows(st, blocks=[(1, "personal:zoe")], presence=[])

        await st._send_weekly_digest(session=None)

        body = digest_capture["body"]
        assert "Jordan" not in body
        assert "Zoe: bloqué 1/7 nuits" in body

    async def test_manual_member_blocks_count_toward_nights(
            self, patched_module, digest_capture):
        st = patched_module
        # Manual member-target holds log target=<member> (not personal:<member>).
        _seed_digest_rows(st, blocks=[(1, "jordan"), (2, "personal:jordan")],
                          presence=[])

        await st._send_weekly_digest(session=None)

        assert "Jordan: bloqué 2/7 nuits" in digest_capture["body"]


# ══════════════════════════════════════════════════════════════════════
# Mirror registry: platform parental-control mirrors + staleness
# ══════════════════════════════════════════════════════════════════════
# Rung 2 of the enforcement ladder: the platform enforces its own
# copy of our schedule (Apple Downtime, Switch/Quest/Steam family apps).
# The engine records WHEN each mirror was configured and against WHICH
# schedule (sha256 of the schedule config), and flags staleness the moment
# the schedule drifts from what the platform still enforces.

@pytest.fixture
def mirror_module(patched_module, tmp_path, monkeypatch):
    """patched_module with the kickstart no-op'd and the audit log redirected
    (same guards as test_screen_time_writes: the yaml pipeline must not
    SIGTERM the test process or pollute ~/.sanctum/logs)."""
    st = patched_module
    monkeypatch.setattr(st, "YAML_CHANGE_LOG",
                        tmp_path / "devices-yaml-changes.jsonl")
    monkeypatch.setattr(st, "_delayed_kickstart", lambda: None)
    return st


@pytest.fixture
def mirror_app(mirror_module):
    application = web.Application()
    mirror_module.register_screen_routes(application)
    return application


@pytest.fixture
async def mirror_client(mirror_app, aiohttp_client):
    return await aiohttp_client(mirror_app)


def _disk_cfg(st):
    return yaml.safe_load(Path(st.DEVICES_PATH).read_text())


@pytest.mark.asyncio
class TestMirrorRegistry:

    async def test_no_mirror_key_no_mirror_in_status(self, mirror_client):
        """Absent config = feature off = no key (no-live-config rule)."""
        resp = await mirror_client.get("/screen/status")
        assert resp.status == 200
        data = await resp.json()
        assert data["children"] and data["screens"]  # non-vacuous
        for entry in data["children"] + data["screens"]:
            assert "mirror" not in entry

    async def test_stamp_writes_yaml_and_status_reports_stale_false(
            self, mirror_client, mirror_module):
        st = mirror_module
        resp = await mirror_client.post(
            "/screen/mirror/test_appletv", json={"platform": "apple_family"})
        assert resp.status == 200, await resp.text()
        body = await resp.json()
        assert body["ok"] is True
        assert body["target"] == "test_appletv"
        assert body["mirror"]["platform"] == "apple_family"

        # The stamp landed on disk through the snapshot+atomic-write pipeline.
        mirror = _disk_cfg(st)["screens"]["test_appletv"]["mirror"]
        assert mirror["platform"] == "apple_family"
        assert mirror["configured_at"]
        assert mirror["schedule_hash"]
        # Audit line written by the shared yaml pipeline.
        lines = [json.loads(ln) for ln in
                 Path(st.YAML_CHANGE_LOG).read_text().splitlines() if ln.strip()]
        assert lines[-1]["op"] == "mirror-stamp"

        # After the kickstart respawn (simulated: fresh config load), status
        # surfaces the mirror with stale=false — the platform copy matches.
        st._load_config()
        resp = await mirror_client.get("/screen/status")
        data = await resp.json()
        entry = next(s for s in data["screens"] if s["key"] == "test_appletv")
        assert entry["mirror"]["platform"] == "apple_family"
        assert entry["mirror"]["configured_at"] == str(mirror["configured_at"])
        assert entry["mirror"]["stale"] is False

    async def test_schedule_write_flips_stale_true(
            self, mirror_client, mirror_module):
        st = mirror_module
        resp = await mirror_client.post(
            "/screen/mirror/test_appletv", json={"platform": "apple_family"})
        assert resp.status == 200, await resp.text()

        resp = await mirror_client.post(
            "/screen/schedule/test_appletv",
            json={"layer": "weekday", "curfew": "20:30", "wake": "07:30"})
        assert resp.status == 200, await resp.text()

        # The schedule write preserved the mirror block on disk…
        assert _disk_cfg(st)["screens"]["test_appletv"]["mirror"][
            "platform"] == "apple_family"

        # …and the stamped hash no longer matches the live schedule.
        st._load_config()
        resp = await mirror_client.get("/screen/status")
        data = await resp.json()
        entry = next(s for s in data["screens"] if s["key"] == "test_appletv")
        assert entry["mirror"]["stale"] is True

    async def test_family_member_stampable_and_surfaced_on_child(
            self, mirror_client, mirror_module):
        st = mirror_module
        resp = await mirror_client.post(
            "/screen/mirror/jordan", json={"platform": "apple_downtime"})
        assert resp.status == 200, await resp.text()
        assert _disk_cfg(st)["family"]["jordan"]["mirror"][
            "platform"] == "apple_downtime"

        st._load_config()
        resp = await mirror_client.get("/screen/status")
        data = await resp.json()
        child = next(c for c in data["children"] if c["name"] == "jordan")
        assert child["mirror"]["platform"] == "apple_downtime"
        assert child["mirror"]["stale"] is False

    async def test_hand_authored_mirror_without_hash_is_stale(
            self, mirror_client, mirror_module):
        """A mirror entry that never carried a schedule_hash (hand-authored
        yaml) is honestly stale — we cannot prove the platform copy matches."""
        st = mirror_module
        st._config["screens"]["test_tv"]["mirror"] = {
            "platform": "switch_family",
            "configured_at": "2026-07-01T00:00:00",
        }
        resp = await mirror_client.get("/screen/status")
        data = await resp.json()
        entry = next(s for s in data["screens"] if s["key"] == "test_tv")
        assert entry["mirror"]["platform"] == "switch_family"
        assert entry["mirror"]["stale"] is True

    async def test_unknown_target_rejected(self, mirror_client):
        resp = await mirror_client.post(
            "/screen/mirror/nobody", json={"platform": "apple_family"})
        assert resp.status == 400
        body = await resp.json()
        assert "unknown target" in body["error"]

    async def test_missing_platform_rejected(self, mirror_client, mirror_module):
        st = mirror_module
        before = Path(st.DEVICES_PATH).read_text()
        for bad in ({}, {"platform": ""}, {"platform": 42}):
            resp = await mirror_client.post("/screen/mirror/test_appletv",
                                            json=bad)
            assert resp.status == 400, await resp.text()
        # No write happened on a validation failure.
        assert Path(st.DEVICES_PATH).read_text() == before


# ══════════════════════════════════════════════════════════════════════
# Slow lane: manual QoS throttle, mandatory expiry
# ══════════════════════════════════════════════════════════════════════
# The winddown dimmer gets a face: a parent can throttle a target (screen,
# 'shared', or member) to N mbit for a bounded window. NOT a block — no hold
# is recorded; the box TTL is authoritative and the in-memory entry exists
# only so /screen/status tells the truth while the throttle is live.

class _ThrottleBridge:
    """Captures /host/<mac>/throttle|unthrottle posts; per-MAC failure knob."""

    def __init__(self, qos_ready=True, fail_macs=()):
        self.posts = []
        self.qos_ready = qos_ready
        self.fail_macs = {m.upper() for m in fail_macs}

    async def post(self, session, path, data=None):
        self.posts.append((path, data))
        mac = path.split("/")[2].upper()
        if mac in self.fail_macs:
            return {"success": False, "error": "box refused"}
        return {"success": True}

    async def ready(self, session):
        return self.qos_ready


@pytest.fixture
def slowlane_env(patched_module, monkeypatch):
    """(module, bridge) with the bridge captured and QoS capable."""
    st = patched_module
    bridge = _ThrottleBridge()
    monkeypatch.setattr(st, "_bridge_post", bridge.post)
    monkeypatch.setattr(st, "_bridge_qos_ready", bridge.ready)
    return st, bridge


def _throttle_posts(bridge):
    return [p for p in bridge.posts if p[0].endswith("/throttle")]


def _unthrottle_posts(bridge):
    return [p for p in bridge.posts if p[0].endswith("/unthrottle")]


@pytest.mark.asyncio
class TestSlowlane:

    async def test_happy_path_throttles_each_mac_with_expire(self, slowlane_env):
        st, bridge = slowlane_env
        before = datetime.now()
        resp = await st.handle_screen_slowlane(_FakeJsonReq(
            {"target": "test_appletv", "mbit": 5, "duration_minutes": 60}))
        assert resp.status == 200, resp.text
        data = json.loads(resp.text)
        assert data["target"] == "test_appletv"
        assert data["mbit"] == 5

        # One throttle POST per MAC (test_appletv has two), mbit + expire set.
        throttles = _throttle_posts(bridge)
        assert len(throttles) == 2, bridge.posts
        macs_hit = {p[0].split("/")[2] for p in throttles}
        assert macs_hit == {"DD:EE:FF:00:0A:31", "DD:EE:FF:00:0A:32"}
        expected_expire = (before + timedelta(minutes=60)).timestamp()
        for _, body in throttles:
            assert body["mbit"] == 5
            assert abs(body["expire"] - expected_expire) < 120, body

        # The response expiry matches what the box was told (ISO local).
        resp_expire = datetime.fromisoformat(data["expires_at"])
        assert abs(resp_expire.timestamp() - expected_expire) < 120
        # In-memory mirror recorded for the status surface.
        assert st._slowlane["test_appletv"]["mbit"] == 5

    async def test_member_target_resolves_enforce_macs(self, slowlane_env):
        st, bridge = slowlane_env
        st._config["family"]["jordan"]["enforce_personal"] = "macpause"
        resp = await st.handle_screen_slowlane(_FakeJsonReq(
            {"target": "jordan", "mbit": 2, "duration_minutes": 30}))
        assert resp.status == 200, resp.text
        macs_hit = {p[0].split("/")[2] for p in _throttle_posts(bridge)}
        assert macs_hit == {"AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"}

    async def test_member_without_enforce_macs_400(self, slowlane_env):
        """Slow-lane on a member with nothing enforceable is a 400.

        MAC-pause is the DEFAULT for ``role: child``. Opt him out explicitly
        so the test pins the contract rather than the default.
        """
        st, bridge = slowlane_env
        st._config["family"]["jordan"]["enforce_personal"] = "off"
        resp = await st.handle_screen_slowlane(_FakeJsonReq(
            {"target": "jordan", "mbit": 2, "duration_minutes": 30}))
        assert resp.status == 400
        assert "enforce_personal" in json.loads(resp.text)["error"]
        assert bridge.posts == []

    async def test_missing_duration_400(self, slowlane_env):
        st, bridge = slowlane_env
        resp = await st.handle_screen_slowlane(_FakeJsonReq(
            {"target": "test_appletv", "mbit": 5}))
        assert resp.status == 400
        assert "duration_minutes" in json.loads(resp.text)["error"]
        assert bridge.posts == []
        assert "test_appletv" not in st._slowlane

    async def test_bad_duration_and_mbit_400(self, slowlane_env):
        st, bridge = slowlane_env
        for payload in (
            {"target": "test_appletv", "mbit": 5, "duration_minutes": 0},
            {"target": "test_appletv", "mbit": 5, "duration_minutes": 481},
            {"target": "test_appletv", "mbit": 5, "duration_minutes": "abc"},
            {"target": "test_appletv", "mbit": 0.5, "duration_minutes": 60},
            {"target": "test_appletv", "mbit": 51, "duration_minutes": 60},
            {"target": "test_appletv", "mbit": "fast", "duration_minutes": 60},
            {"target": "test_appletv", "duration_minutes": 60},
        ):
            resp = await st.handle_screen_slowlane(_FakeJsonReq(payload))
            assert resp.status == 400, (payload, resp.text)
        assert bridge.posts == []

    async def test_unknown_target_400(self, slowlane_env):
        st, bridge = slowlane_env
        resp = await st.handle_screen_slowlane(_FakeJsonReq(
            {"target": "nobody", "mbit": 5, "duration_minutes": 60}))
        assert resp.status == 400
        assert bridge.posts == []

    async def test_no_qos_501_honest_message(self, patched_module, monkeypatch):
        st = patched_module
        bridge = _ThrottleBridge(qos_ready=False)
        monkeypatch.setattr(st, "_bridge_post", bridge.post)
        monkeypatch.setattr(st, "_bridge_qos_ready", bridge.ready)
        resp = await st.handle_screen_slowlane(_FakeJsonReq(
            {"target": "test_appletv", "mbit": 5, "duration_minutes": 60}))
        assert resp.status == 501
        assert "QoS" in json.loads(resp.text)["error"]
        assert _throttle_posts(bridge) == []
        assert "test_appletv" not in st._slowlane

    async def test_partial_throttle_failure_502_no_state(
            self, patched_module, monkeypatch):
        st = patched_module
        bridge = _ThrottleBridge(fail_macs=["DD:EE:FF:00:0A:32"])
        monkeypatch.setattr(st, "_bridge_post", bridge.post)
        monkeypatch.setattr(st, "_bridge_qos_ready", bridge.ready)
        resp = await st.handle_screen_slowlane(_FakeJsonReq(
            {"target": "test_appletv", "mbit": 5, "duration_minutes": 60}))
        assert resp.status == 502
        data = json.loads(resp.text)
        assert data["failures"] and data["failures"][0]["mac"] == "DD:EE:FF:00:0A:32"
        # A status entry may never claim more than the box delivered — the
        # partial throttle self-expires on the box, nothing is recorded here.
        assert "test_appletv" not in st._slowlane

    async def test_status_exposes_active_slowlane_then_expiry_drops_it(
            self, slowlane_env):
        st, bridge = slowlane_env
        resp = await st.handle_screen_slowlane(_FakeJsonReq(
            {"target": "test_appletv", "mbit": 3, "duration_minutes": 45}))
        assert resp.status == 200, resp.text

        resp = await st.handle_screen_status(object())
        data = json.loads(resp.text)
        entry = next(s for s in data["screens"] if s["key"] == "test_appletv")
        assert entry["slowlane"]["mbit"] == 3
        assert entry["slowlane"]["expires_at"] == st._slowlane["test_appletv"]["expires_at"]
        # Targets with no active slow lane carry no key (absent = off rule).
        other = next(s for s in data["screens"] if s["key"] == "test_tv")
        assert "slowlane" not in other

        # Expiry passed → the entry vanishes from status AND memory (the box
        # TTL already lifted the real throttle; we just stop claiming it).
        st._slowlane["test_appletv"]["expires_at"] = (
            datetime.now() - timedelta(seconds=1)).isoformat()
        resp = await st.handle_screen_status(object())
        data = json.loads(resp.text)
        entry = next(s for s in data["screens"] if s["key"] == "test_appletv")
        assert "slowlane" not in entry
        assert "test_appletv" not in st._slowlane

    async def test_status_exposes_member_slowlane(self, slowlane_env):
        st, bridge = slowlane_env
        st._config["family"]["jordan"]["enforce_personal"] = "macpause"
        resp = await st.handle_screen_slowlane(_FakeJsonReq(
            {"target": "jordan", "mbit": 2, "duration_minutes": 30}))
        assert resp.status == 200, resp.text
        resp = await st.handle_screen_status(object())
        data = json.loads(resp.text)
        child = next(c for c in data["children"] if c["name"] == "jordan")
        assert child["slowlane"]["mbit"] == 2

    async def test_delete_unthrottles_each_mac_and_clears_state(
            self, slowlane_env):
        st, bridge = slowlane_env
        resp = await st.handle_screen_slowlane(_FakeJsonReq(
            {"target": "test_appletv", "mbit": 5, "duration_minutes": 60}))
        assert resp.status == 200, resp.text

        resp = await st.handle_screen_slowlane_clear(
            _FakeMatchReq(target="test_appletv"))
        assert resp.status == 200, resp.text
        macs_hit = {p[0].split("/")[2] for p in _unthrottle_posts(bridge)}
        assert macs_hit == {"DD:EE:FF:00:0A:31", "DD:EE:FF:00:0A:32"}
        assert "test_appletv" not in st._slowlane

    async def test_delete_unknown_target_400(self, slowlane_env):
        st, bridge = slowlane_env
        resp = await st.handle_screen_slowlane_clear(
            _FakeMatchReq(target="nobody"))
        assert resp.status == 400
        assert bridge.posts == []

    async def test_delete_failure_keeps_state_502(
            self, patched_module, monkeypatch):
        st = patched_module
        bridge = _ThrottleBridge()
        monkeypatch.setattr(st, "_bridge_post", bridge.post)
        monkeypatch.setattr(st, "_bridge_qos_ready", bridge.ready)
        resp = await st.handle_screen_slowlane(_FakeJsonReq(
            {"target": "test_appletv", "mbit": 5, "duration_minutes": 60}))
        assert resp.status == 200, resp.text

        bridge.fail_macs = {"DD:EE:FF:00:0A:31"}
        resp = await st.handle_screen_slowlane_clear(
            _FakeMatchReq(target="test_appletv"))
        assert resp.status == 502
        # The box may still be throttling — status keeps saying so until the
        # authoritative box TTL runs out (or a retried DELETE succeeds).
        assert "test_appletv" in st._slowlane

    async def test_routes_registered(self, patched_module):
        st = patched_module
        app = web.Application()
        st.register_screen_routes(app)
        routes = {(r.method, r.resource.canonical)
                  for r in app.router.routes() if r.resource is not None}
        assert ("POST", "/screen/slowlane") in routes
        assert ("DELETE", "/screen/slowlane/{target}") in routes


# ══════════════════════════════════════════════════════════════════════
# One-app UI served at /app/ (engine side)
# ══════════════════════════════════════════════════════════════════════


class _FakeGuardReq:
    """Fake request for driving screen_auth_guard directly."""

    def __init__(self, path, remote="192.168.2.5", method="GET"):
        self.path = path
        self.remote = remote
        self.method = method
        self.headers = {}


def _deploy_ui(dist):
    """Simulate the deploy script: a built ui/dist copied into place."""
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "index.html").write_text(
        "<!DOCTYPE html><html><body>ONE-APP-SHELL</body></html>")
    assets = dist / "assets"
    assets.mkdir(exist_ok=True)
    (assets / "app.js").write_text("console.log('one-app');")


@pytest.fixture
def ui_env(patched_module, monkeypatch, tmp_path):
    """(st, dist) — UI_DIST_DIR pointed at a tmp dist dir, env override off.

    The dist starts ABSENT (not-deployed posture); tests that need a
    deployed app call _deploy_ui(dist)."""
    st = patched_module
    monkeypatch.delenv("SCREEN_UI_DIST", raising=False)
    dist = tmp_path / "ui-dist"
    monkeypatch.setattr(st, "UI_DIST_DIR", dist, raising=False)
    return st, dist


@pytest.fixture
async def ui_client(ui_env, aiohttp_client):
    st, dist = ui_env
    application = web.Application()
    st.register_screen_routes(application)
    client = await aiohttp_client(application)
    return client, dist


@pytest.mark.asyncio
class TestAppUiServing:

    async def test_routes_registered(self, ui_env):
        st, _dist = ui_env
        application = web.Application()
        st.register_screen_routes(application)
        canon = {r.resource.canonical
                 for r in application.router.routes()
                 if r.resource is not None}
        assert "/app/" in canon
        assert "/app/{path}" in canon

    async def test_serves_index_at_app_root(self, ui_client):
        client, dist = ui_client
        _deploy_ui(dist)
        resp = await client.get("/app/")
        assert resp.status == 200
        assert "text/html" in resp.headers.get("Content-Type", "")
        assert "ONE-APP-SHELL" in await resp.text()

    async def test_serves_static_asset(self, ui_client):
        client, dist = ui_client
        _deploy_ui(dist)
        resp = await client.get("/app/assets/app.js")
        assert resp.status == 200
        assert "one-app" in await resp.text()

    async def test_index_fallback_for_client_routes(self, ui_client):
        """Unknown non-file path under /app/ serves the shell (SPA routing)."""
        client, dist = ui_client
        _deploy_ui(dist)
        resp = await client.get("/app/schedule")
        assert resp.status == 200
        assert "ONE-APP-SHELL" in await resp.text()

    async def test_a_browser_asks_each_time_for_the_newest_app(self, ui_client):
        """Without a word about it, a phone can show the app from before for days. Each build
        gives new names to the files in assets/, so a phone may keep those."""
        client, dist = ui_client
        _deploy_ui(dist)
        (dist / "manifest.json").write_text("{}")
        for path in ("/app/", "/app/index.html", "/app/schedule", "/app/manifest.json",
                     "/pwa/", "/pwa/manifest.json"):
            resp = await client.get(path)
            assert (resp.status, resp.headers.get("Cache-Control")) == (200, "no-cache"), path
        resp = await client.get("/app/assets/app.js")
        assert "immutable" in resp.headers["Cache-Control"]
        again = await client.get("/app/", headers={
            "If-None-Match": (await client.get("/app/")).headers["ETag"]})
        assert (again.status, again.headers.get("Cache-Control")) == (304, "no-cache")

    async def test_a_missing_file_of_a_build_is_no_page(self, ui_client):
        """A page in the place of a script leaves the screen white, without a reason."""
        client, dist = ui_client
        _deploy_ui(dist)
        resp = await client.get("/app/assets/from-before.js")
        assert resp.status == 404 and "json" in resp.headers["Content-Type"]

    async def test_missing_dist_is_honest_404_json(self, ui_client):
        client, dist = ui_client
        assert not dist.exists()  # nothing deployed
        resp = await client.get("/app/")
        assert resp.status == 404
        data = await resp.json()
        assert data["error"] == "UI not deployed"
        assert str(dist) in data["detail"]

    async def test_missing_dist_subpath_also_honest_404(self, ui_client):
        client, dist = ui_client
        resp = await client.get("/app/assets/app.js")
        assert resp.status == 404
        data = await resp.json()
        assert data["error"] == "UI not deployed"

    async def test_env_override_wins(self, ui_env, aiohttp_client, tmp_path,
                                     monkeypatch):
        """$SCREEN_UI_DIST beats the default dir (dev/deploy override)."""
        st, default_dist = ui_env
        assert not default_dist.exists()
        env_dist = tmp_path / "env-dist"
        _deploy_ui(env_dist)
        monkeypatch.setenv("SCREEN_UI_DIST", str(env_dist))
        application = web.Application()
        st.register_screen_routes(application)
        client = await aiohttp_client(application)
        resp = await client.get("/app/")
        assert resp.status == 200
        assert "ONE-APP-SHELL" in await resp.text()

    async def test_does_not_shadow_screen_routes(self, ui_client):
        """/screen/* answers exactly as before with the /app/ routes live."""
        client, dist = ui_client
        _deploy_ui(dist)
        resp = await client.get("/screen/status")
        assert resp.status == 200
        data = await resp.json()
        assert data["children"] and data["screens"]  # the real payload

    async def test_path_traversal_rejected(self, ui_env):
        st, dist = ui_env
        _deploy_ui(dist)
        outside = dist.parent / f"{dist.name}-old"   # its name begins like the folder of the app
        outside.mkdir()
        (outside / "secret.txt").write_text("private")
        (dist / "link.txt").symlink_to(outside / "secret.txt")
        for path in ("../devices.yaml", "assets/../../devices.yaml", str(outside / "secret.txt"),
                     f"../{outside.name}/secret.txt", "link.txt"):
            resp = await st.handle_app_file(_FakeMatchReq(path=path))
            assert resp.status == 403, path

    async def test_auth_guard_does_not_gate_app_paths(self, ui_env,
                                                      monkeypatch):
        """A LAN phone with no token can load the shell — the guard covers
        /screen/* only; the bearer token gates the API calls the app makes,
        never the static files."""
        st, _dist = ui_env
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE",
                            Path("/nonexistent-xyz"))
        for path in ("/app/", "/app/index.html", "/app/assets/app.js"):
            handler = AsyncMock(return_value="OK")
            result = await st.screen_auth_guard(
                _FakeGuardReq(path=path), handler)
            assert result == "OK"
            handler.assert_awaited_once()
