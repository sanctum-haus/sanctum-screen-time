"""Tests for the v4 Pause Button — group actions (Task 4).

POST /screen/pause {who, duration_minutes|until:'wake', reason} fans out over
all screens + 'shared' + each role:child member's enforce-MACs, blocking via
the existing paths and recording a kind='pause' hold per target (mandatory
expiry — nothing indefinite exists in v4). POST /screen/resume {who} releases
the pause holds and unblocks unless something else honestly holds the target
(active curfew, manual Block Now). Parents are structurally unreachable: the
target set is built ONLY from config-enumerated kid surfaces.
"""
import json as _json
import sqlite3
from datetime import datetime, timedelta

import pytest

import holds
from holds import Hold


class _FakeJsonReq:
    def __init__(self, payload):
        self._p = payload
        self.remote = "127.0.0.1"
        self.headers = {}

    async def json(self):
        return self._p


def _ok_outcomes(macs):
    return [{"mac": m, "ok": True, "error": None} for m in macs]


def _hold_rows(st, target=None):
    db = sqlite3.connect(str(st.DB_PATH))
    sql = "SELECT target, kind, reason, created_by, created_at, expires_at FROM holds"
    args = ()
    if target:
        sql += " WHERE target=?"
        args = (target,)
    rows = db.execute(sql, args).fetchall()
    db.close()
    return rows


def _blocked_state_row(st, target):
    db = sqlite3.connect(str(st.DB_PATH))
    row = db.execute(
        "SELECT category FROM blocked_state WHERE target=?", (target,)).fetchone()
    db.close()
    return row


def _active_curfew_strings():
    """curfew/wake HH:MM strings that make _is_curfew_active() True right now."""
    now = datetime.now()
    return ((now - timedelta(hours=1)).strftime("%H:%M"),
            (now + timedelta(hours=1)).strftime("%H:%M"))


def _inactive_curfew_strings():
    """curfew/wake HH:MM strings that make _is_curfew_active() False right now."""
    now = datetime.now()
    return ((now + timedelta(hours=1)).strftime("%H:%M"),
            (now - timedelta(hours=1)).strftime("%H:%M"))


def _spy_block(st, monkeypatch, captured=None, fail_macs=()):
    """Patch _apply_block_macs with a spy; MACs in fail_macs report failure."""
    fail = {m.upper() for m in fail_macs}

    async def block(session, macs, reason):
        if captured is not None:
            captured.append((list(macs), reason))
        return [{"mac": m, "ok": m.upper() not in fail,
                 "error": None if m.upper() not in fail else "block_failed"}
                for m in macs]

    async def block_services(session, mac, services, reason, expire_at=None):
        if captured is not None:
            captured.append(([mac], reason))
        return None if mac.upper() in fail else {"ok": True}

    monkeypatch.setattr(st, "_apply_block_macs", block)
    monkeypatch.setattr(st, "_block_services", block_services)


def _spy_unblock(st, monkeypatch, captured):
    async def unblock(session, macs, reason, drop_services=True):
        captured.append(list(macs))
        return _ok_outcomes(macs)

    monkeypatch.setattr(st, "_apply_unblock_macs", unblock)


def _one_screen_config(curfew, wake):
    """Minimal config: one screen only (no children, no shared devices)."""
    return {
        "family": {},
        "shared_devices": {},
        "screens": {"test_tv": {"name": "TV", "curfew": curfew, "wake": wake,
                                "macs": ["DD:EE:FF:00:0A:30"]}},
        "notifications": {},
    }


# All kid-surface MACs in the sample_config fixture (jordan opted into macpause).
FIXTURE_KID_MACS = {
    "DD:EE:FF:00:0A:30",                       # test_tv
    "DD:EE:FF:00:0A:31", "DD:EE:FF:00:0A:32",  # test_appletv
    "CC:DD:EE:00:0A:30",                       # shared test_console
    "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02",  # jordan personal
}


# ── POST /screen/pause — the Pause Button ─────────────────────────────

async def test_pause_kids_creates_holds_with_expiry_and_blocks(patched_module, monkeypatch):
    st = patched_module
    st._config["family"]["jordan"]["enforce_personal"] = "macpause"
    captured = []
    _spy_block(st, monkeypatch, captured)

    resp = await st.handle_screen_pause(_FakeJsonReq(
        {"who": "kids", "duration_minutes": 30, "reason": "souper"}))
    assert resp.status == 200
    body = _json.loads(resp.text)
    assert set(body["paused"]) == {"test_tv", "test_appletv", "shared", "jordan"}
    assert body["failures"] == []
    exp = datetime.fromisoformat(body["expires_at"])
    delta = (exp - datetime.now()).total_seconds()
    assert 28 * 60 < delta <= 30 * 60 + 5

    # every target got a kind='pause' hold WITH the 30-min expiry
    rows = _hold_rows(st)
    assert {(r[0], r[1]) for r in rows} == {
        (t, "pause") for t in ("test_tv", "test_appletv", "shared", "jordan")}
    for r in rows:
        assert r[2] == "souper" and r[3] == "parent"
        assert r[5] is not None  # mandatory expiry — nothing indefinite
        d = (datetime.fromisoformat(r[5]) - datetime.now()).total_seconds()
        assert 28 * 60 < d <= 30 * 60 + 5

    # blocked via the existing paths: every kid-surface MAC, flags set
    blocked_macs = {m for macs, _ in captured for m in macs}
    assert blocked_macs == FIXTURE_KID_MACS
    assert st._blocked_screens.get("test_tv") is True
    assert st._blocked_screens.get("test_appletv") is True
    assert st._blocked_shared.get("shared") is True
    assert st._blocked_personal.get("jordan") is True
    # pin mirror: the wake branches must not auto-revert a paused target
    for t in ("test_tv", "test_appletv", "shared", "jordan"):
        assert t in st._manual_blocks
    # v3 dual-write for rollback safety
    assert _blocked_state_row(st, "test_tv")[0] == "manual"


@pytest.mark.parametrize("payload", [
    {"who": "kids"},                                          # neither
    {"who": "kids", "duration_minutes": 30, "until": "wake"},  # both
    {"who": "kids", "until": "tomorrow"},                      # bad until
    {"who": "kids", "duration_minutes": 0},                    # below floor
    {"who": "kids", "duration_minutes": 1441},                 # above cap
    {"who": "kids", "duration_minutes": "abc"},                # not an int
])
async def test_pause_duration_validation_400(patched_module, monkeypatch, payload):
    st = patched_module
    captured = []
    _spy_block(st, monkeypatch, captured)
    resp = await st.handle_screen_pause(_FakeJsonReq(payload))
    assert resp.status == 400
    assert captured == []          # nothing was blocked
    assert _hold_rows(st) == []    # and no hold exists


async def test_pause_until_wake_expiry(patched_module, monkeypatch):
    st = patched_module
    _spy_block(st, monkeypatch)
    resp = await st.handle_screen_pause(_FakeJsonReq({"who": "kids", "until": "wake"}))
    assert resp.status == 200
    body = _json.loads(resp.text)
    # test_tv's flat schedule wakes at 07:00 — its hold expires exactly then
    (row,) = _hold_rows(st, "test_tv")
    exp = datetime.fromisoformat(row[5])
    assert exp > datetime.now()
    assert exp.strftime("%H:%M") == "07:00"
    # headline expiry = the LAST target to resume
    all_exp = [datetime.fromisoformat(r[5]) for r in _hold_rows(st)]
    assert datetime.fromisoformat(body["expires_at"]) == max(all_exp)


@pytest.mark.parametrize("who", [None, "jordan", ["dan"], ["ghost"], [], [42]])
async def test_pause_who_validation_400(patched_module, monkeypatch, who):
    st = patched_module
    captured = []
    _spy_block(st, monkeypatch, captured)
    resp = await st.handle_screen_pause(
        _FakeJsonReq({"who": who, "duration_minutes": 30}))
    assert resp.status == 400
    assert captured == []
    assert _hold_rows(st) == []


async def test_pause_who_list_resolves_member_macs(patched_module, monkeypatch):
    st = patched_module
    st._config["family"]["jordan"]["enforce_personal"] = "macpause"
    captured = []
    _spy_block(st, monkeypatch, captured)
    resp = await st.handle_screen_pause(
        _FakeJsonReq({"who": ["jordan"], "duration_minutes": 15}))
    assert resp.status == 200
    body = _json.loads(resp.text)
    assert "jordan" in body["paused"]
    blocked_macs = {m for macs, _ in captured for m in macs}
    assert {"AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"} <= blocked_macs


async def test_pause_parent_macs_never_touched(patched_module, monkeypatch):
    """Parents are structurally unreachable — even a perverse config that opts
    the parent into macpause must not put a parent MAC in the blast radius."""
    st = patched_module
    st._config["family"]["jordan"]["enforce_personal"] = "macpause"
    st._config["family"]["dan"]["personal_devices"] = [
        {"name": "Dan's phone", "mac": "BB:CC:DD:00:0A:30"}]
    st._config["family"]["dan"]["enforce_personal"] = "macpause"
    captured = []
    _spy_block(st, monkeypatch, captured)

    resp = await st.handle_screen_pause(
        _FakeJsonReq({"who": "kids", "duration_minutes": 30}))
    assert resp.status == 200
    body = _json.loads(resp.text)
    blocked_macs = {m for macs, _ in captured for m in macs}
    assert "BB:CC:DD:00:0A:30" not in blocked_macs
    assert "dan" not in body["paused"]
    assert _hold_rows(st, "dan") == []


async def test_pause_partial_failure_207_holds_only_for_succeeded(patched_module, monkeypatch):
    st = patched_module
    # shared console MAC fails on the bridge; both screens succeed
    _spy_block(st, monkeypatch, fail_macs=["CC:DD:EE:00:0A:30"])
    resp = await st.handle_screen_pause(
        _FakeJsonReq({"who": "kids", "duration_minutes": 30}))
    assert resp.status == 207
    body = _json.loads(resp.text)
    assert body["status"] == "paused_partial"
    # `jordan` joined this set on 2026-08-05, when network MAC-pause became the
    # DEFAULT for role: child — pausing "kids" now covers his personal devices
    # too, not just the screens. The contract under test is unchanged: only
    # targets the box actually delivered are reported paused and get holds.
    assert set(body["paused"]) == {"jordan", "test_tv", "test_appletv"}
    assert [f["target"] for f in body["failures"]] == ["shared"]
    # holds ONLY for targets the box actually delivered
    assert {r[0] for r in _hold_rows(st)} == {"jordan", "test_tv", "test_appletv"}
    assert "shared" not in st._blocked_shared
    assert "shared" not in st._manual_blocks
    assert _blocked_state_row(st, "shared") is None


async def test_pause_all_fail_502(patched_module, monkeypatch):
    st = patched_module
    _spy_block(st, monkeypatch, fail_macs=FIXTURE_KID_MACS)
    resp = await st.handle_screen_pause(
        _FakeJsonReq({"who": "kids", "duration_minutes": 30}))
    assert resp.status == 502
    body = _json.loads(resp.text)
    assert body["paused"] == []
    assert body["failures"]
    assert _hold_rows(st) == []


async def test_pause_clears_override(patched_module, monkeypatch):
    st = patched_module
    st._overrides["test_tv"] = datetime.now() + timedelta(minutes=60)
    _spy_block(st, monkeypatch)
    resp = await st.handle_screen_pause(
        _FakeJsonReq({"who": "kids", "duration_minutes": 30}))
    assert resp.status == 200
    assert "test_tv" not in st._overrides


async def test_status_shows_pause_hold(patched_module, monkeypatch):
    st = patched_module
    _spy_block(st, monkeypatch)
    await st.handle_screen_pause(
        _FakeJsonReq({"who": "kids", "duration_minutes": 30, "reason": "devoirs"}))
    resp = await st.handle_screen_status(object())
    data = _json.loads(resp.text)
    tv = next(s for s in data["screens"] if s["key"] == "test_tv")
    assert tv["hold_kind"] == "pause"
    assert tv["held_by"] == "parent"
    assert tv["hold_reason"] == "devoirs"
    assert tv["hold_expires_at"] is not None


# ── The pause hold survives the enforcement tick ──────────────────────

async def test_pause_survives_screen_wake_branch(patched_module, monkeypatch):
    """Outside curfew the screens wake branch unblocks blocked screens — a
    pause hold must pin the block exactly like a manual Block Now does."""
    st = patched_module
    curfew, wake = _inactive_curfew_strings()
    st._config = _one_screen_config(curfew, wake)
    _spy_block(st, monkeypatch)
    resp = await st.handle_screen_pause(
        _FakeJsonReq({"who": "kids", "duration_minutes": 60}))
    assert resp.status == 200
    called = []

    async def spy_unblock_mac(session, mac, reason):
        called.append(mac)
        return {"ok": True}

    monkeypatch.setattr(st, "_unblock_mac", spy_unblock_mac)
    monkeypatch.setattr(st, "_unblock_services", spy_unblock_mac)
    await st._enforce_curfews(None)
    assert called == []  # the pause hold held
    assert st._blocked_screens.get("test_tv") is True


async def test_pause_survives_personal_wake_branch(patched_module, monkeypatch):
    st = patched_module
    curfew, wake = _inactive_curfew_strings()
    st._config = {
        "family": {"jordan": {
            "role": "child", "curfew": curfew, "wake": wake,
            "enforce_personal": "macpause",
            "personal_devices": [{"name": "p", "mac": "AA:BB:CC:DD:EE:01"}],
        }},
        "shared_devices": {}, "screens": {}, "notifications": {},
    }
    _spy_block(st, monkeypatch)
    resp = await st.handle_screen_pause(
        _FakeJsonReq({"who": ["jordan"], "duration_minutes": 60}))
    assert resp.status == 200
    called = []
    _spy_unblock(st, monkeypatch, called)
    await st._enforce_curfews(None)
    assert called == []  # the pause hold held
    assert st._blocked_personal.get("jordan") is True


async def test_reaper_releases_expired_pause_hold(patched_module, monkeypatch):
    """An expired pause hold is released by the per-tick reaper: unblocked
    outside curfew, mirror + flags cleared."""
    st = patched_module
    curfew, wake = _inactive_curfew_strings()
    st._config = _one_screen_config(curfew, wake)
    past = (datetime.now() - timedelta(minutes=5)).isoformat()
    db = sqlite3.connect(str(st.DB_PATH))
    holds.put_hold(db, Hold("test_tv", "pause", None, "parent", past, past))
    db.close()
    st._blocked_screens["test_tv"] = True
    st._manual_blocks["test_tv"] = past
    called = []
    _spy_unblock(st, monkeypatch, called)
    await st._reap_expired_holds(None)
    assert called == [["DD:EE:FF:00:0A:30"]]
    assert "test_tv" not in st._blocked_screens
    assert "test_tv" not in st._manual_blocks
    assert _hold_rows(st) == []


async def test_reaper_expired_pause_keeps_manual_block(patched_module, monkeypatch):
    """MATERIAL (review 2026-07-17): an expired pause must NOT defeat a
    surviving manual Block Now. Repro: expired pause + active manual (120 min
    left), outside curfew — the reaper releases the pause row only; the MACs
    stay blocked, the mirror keeps the manual expiry, status stays truthful
    (hold_kind='manual' on a device that IS still blocked)."""
    st = patched_module
    curfew, wake = _inactive_curfew_strings()
    st._config = _one_screen_config(curfew, wake)
    now = datetime.now()
    past = (now - timedelta(minutes=5)).isoformat()
    manual_exp = (now + timedelta(minutes=120)).isoformat()
    db = sqlite3.connect(str(st.DB_PATH))
    holds.put_hold(db, Hold("test_tv", "pause", None, "parent", past, past))
    holds.put_hold(db, Hold("test_tv", "manual", "puni", "parent", past, manual_exp))
    db.close()
    st._blocked_screens["test_tv"] = True
    st._manual_blocks["test_tv"] = manual_exp
    called = []
    _spy_unblock(st, monkeypatch, called)
    await st._reap_expired_holds(None)
    assert called == []  # parent's explicit Block Now was not silently defeated
    assert st._blocked_screens.get("test_tv") is True
    assert st._manual_blocks.get("test_tv") == manual_exp
    rows = _hold_rows(st, "test_tv")
    assert [(r[1], r[5]) for r in rows] == [("manual", manual_exp)]  # pause reaped
    assert _blocked_state_row(st, "test_tv")[0] == "manual"  # v3 dual-write kept


async def test_reaper_expired_manual_keeps_pause_block(patched_module, monkeypatch):
    """Symmetric case: an expired manual hold must not lift a live pause
    early. The reaper releases the manual row, recomputes the mirror to the
    surviving pause pin, and leaves the MACs blocked."""
    st = patched_module
    curfew, wake = _inactive_curfew_strings()
    st._config = _one_screen_config(curfew, wake)
    now = datetime.now()
    past = (now - timedelta(minutes=5)).isoformat()
    pause_exp = (now + timedelta(minutes=45)).isoformat()
    db = sqlite3.connect(str(st.DB_PATH))
    holds.put_hold(db, Hold("test_tv", "manual", "puni", "parent", past, past))
    holds.put_hold(db, Hold("test_tv", "pause", "souper", "parent", past, pause_exp))
    db.close()
    st._blocked_screens["test_tv"] = True
    st._manual_blocks["test_tv"] = past
    called = []
    _spy_unblock(st, monkeypatch, called)
    await st._reap_expired_holds(None)
    assert called == []  # the live pause holds
    assert st._blocked_screens.get("test_tv") is True
    assert st._manual_blocks.get("test_tv") == pause_exp  # mirror recomputed
    rows = _hold_rows(st, "test_tv")
    assert [(r[1], r[5]) for r in rows] == [("pause", pause_exp)]  # manual reaped


async def test_pause_keeps_manual_mirror_expiry(patched_module, monkeypatch):
    """Minor (review 2026-07-17): pausing an already-manually-blocked target
    must not replace the mirror's manual expiry with the (shorter) pause
    expiry — the top-priority pin owns the mirror value, the same rule
    _hold_release already applies on the way out."""
    st = patched_module
    curfew, wake = _inactive_curfew_strings()
    st._config = _one_screen_config(curfew, wake)
    manual_exp = st._hold_set("test_tv", "manual", "puni", "parent", minutes=120)
    _spy_block(st, monkeypatch)
    resp = await st.handle_screen_pause(
        _FakeJsonReq({"who": "kids", "duration_minutes": 30}))
    assert resp.status == 200
    assert st._manual_blocks.get("test_tv") == manual_exp  # manual pin owns it
    assert {r[1] for r in _hold_rows(st, "test_tv")} == {"manual", "pause"}


def test_restore_mirror_prefers_manual_pin_over_pause(patched_module):
    """Restart restore mirrors the top-priority pin's expiry too: the holds
    table returns rows ORDER BY kind ('manual' < 'pause'), so a last-write
    mirror would let the pause row clobber the manual expiry."""
    st = patched_module
    now = datetime.now()
    manual_exp = (now + timedelta(minutes=120)).isoformat()
    pause_exp = (now + timedelta(minutes=30)).isoformat()
    db = sqlite3.connect(str(st.DB_PATH))
    holds.put_hold(db, Hold("test_tv", "manual", "puni", "parent",
                            now.isoformat(), manual_exp))
    holds.put_hold(db, Hold("test_tv", "pause", "souper", "parent",
                            now.isoformat(), pause_exp))
    db.close()
    st._restore_blocked_state()
    assert st._manual_blocks.get("test_tv") == manual_exp
    assert st._blocked_screens.get("test_tv") is True


# ── POST /screen/resume ────────────────────────────────────────────────

async def test_resume_after_curfew_unblocks(patched_module, monkeypatch):
    st = patched_module
    curfew, wake = _inactive_curfew_strings()
    st._config = _one_screen_config(curfew, wake)
    _spy_block(st, monkeypatch)
    await st.handle_screen_pause(_FakeJsonReq({"who": "kids", "duration_minutes": 60}))

    called = []
    _spy_unblock(st, monkeypatch, called)
    resp = await st.handle_screen_resume(_FakeJsonReq({"who": "kids"}))
    assert resp.status == 200
    body = _json.loads(resp.text)
    assert body["resumed"] == ["test_tv"]
    assert body["failures"] == []
    assert called == [["DD:EE:FF:00:0A:30"]]
    assert "test_tv" not in st._blocked_screens
    assert "test_tv" not in st._manual_blocks
    assert _hold_rows(st) == []
    assert _blocked_state_row(st, "test_tv") is None


async def test_resume_during_curfew_keeps_blocked(patched_module, monkeypatch):
    """Resume mid-curfew releases the pause hold but does NOT unblock — the
    block converts to an honest schedule-owned curfew hold."""
    st = patched_module
    curfew, wake = _active_curfew_strings()
    st._config = _one_screen_config(curfew, wake)
    _spy_block(st, monkeypatch)
    await st.handle_screen_pause(_FakeJsonReq({"who": "kids", "duration_minutes": 60}))

    called = []
    _spy_unblock(st, monkeypatch, called)
    resp = await st.handle_screen_resume(_FakeJsonReq({"who": "kids"}))
    assert resp.status == 200
    body = _json.loads(resp.text)
    assert body["resumed"] == []
    assert body["still_blocked"] == [{"target": "test_tv", "reason": "curfew"}]
    assert called == []  # curfew keeps it blocked
    assert st._blocked_screens.get("test_tv") is True
    rows = _hold_rows(st, "test_tv")
    assert [(r[1], r[5]) for r in rows] == [("curfew", None)]  # honest state
    assert _blocked_state_row(st, "test_tv")[0] == "screen"


async def test_resume_noop_for_unpaused_targets(patched_module, monkeypatch):
    """Resume must never touch a target that was not paused — a curfew-blocked
    screen stays blocked, an unblocked screen stays untouched."""
    st = patched_module
    curfew, wake = _active_curfew_strings()
    st._config = _one_screen_config(curfew, wake)
    st._hold_set("test_tv", "curfew", f"curfew {curfew}", "system")
    st._blocked_screens["test_tv"] = True
    called = []
    _spy_unblock(st, monkeypatch, called)
    resp = await st.handle_screen_resume(_FakeJsonReq({"who": "kids"}))
    assert resp.status == 200
    body = _json.loads(resp.text)
    assert body["resumed"] == []
    assert called == []
    assert st._blocked_screens.get("test_tv") is True
    rows = _hold_rows(st, "test_tv")
    assert [r[1] for r in rows] == ["curfew"]  # untouched


async def test_resume_respects_manual_hold(patched_module, monkeypatch):
    """A manual Block Now outlives a group resume: the pause hold is released
    but the manual hold keeps pinning the block."""
    st = patched_module
    curfew, wake = _inactive_curfew_strings()
    st._config = _one_screen_config(curfew, wake)
    st._hold_set("test_tv", "manual", "puni", "parent", minutes=120)
    _spy_block(st, monkeypatch)
    await st.handle_screen_pause(_FakeJsonReq({"who": "kids", "duration_minutes": 30}))

    called = []
    _spy_unblock(st, monkeypatch, called)
    resp = await st.handle_screen_resume(_FakeJsonReq({"who": "kids"}))
    assert resp.status == 200
    body = _json.loads(resp.text)
    assert body["resumed"] == []
    assert body["still_blocked"] == [{"target": "test_tv", "reason": "manual hold"}]
    assert called == []
    assert st._blocked_screens.get("test_tv") is True
    rows = _hold_rows(st, "test_tv")
    assert [r[1] for r in rows] == ["manual"]  # pause gone, manual stays
    assert "test_tv" in st._manual_blocks  # mirror recomputed to the manual pin


async def test_resume_partial_unblock_failure_207(patched_module, monkeypatch):
    st = patched_module
    curfew, wake = _inactive_curfew_strings()
    st._config = _one_screen_config(curfew, wake)
    _spy_block(st, monkeypatch)
    await st.handle_screen_pause(_FakeJsonReq({"who": "kids", "duration_minutes": 60}))

    async def bad_unblock(session, macs, reason, drop_services=True):
        return [{"mac": m, "ok": False, "error": "unblock_failed"} for m in macs]

    monkeypatch.setattr(st, "_apply_unblock_macs", bad_unblock)
    resp = await st.handle_screen_resume(_FakeJsonReq({"who": "kids"}))
    assert resp.status == 502  # nothing resumed
    body = _json.loads(resp.text)
    assert body["resumed"] == []
    assert [f["target"] for f in body["failures"]] == ["test_tv"]
    # flag kept so the wake path retries next tick (pause hold already gone)
    assert st._blocked_screens.get("test_tv") is True


# ── Box-open actions release pause holds (no hold may outlive the box) ─

async def test_unblock_releases_pause_hold(patched_module, monkeypatch):
    st = patched_module
    _spy_block(st, monkeypatch)
    await st.handle_screen_pause(_FakeJsonReq({"who": "kids", "duration_minutes": 60}))
    assert _hold_rows(st, "test_tv")

    called = []
    _spy_unblock(st, monkeypatch, called)
    resp = await st.handle_screen_unblock(_FakeJsonReq({"target": "test_tv"}))
    assert resp.status == 200
    assert _hold_rows(st, "test_tv") == []  # pause hold released with the box open
    assert "test_tv" not in st._manual_blocks
    assert "test_tv" not in st._blocked_screens


async def test_override_releases_pause_hold(patched_module, monkeypatch):
    st = patched_module
    _spy_block(st, monkeypatch)
    await st.handle_screen_pause(_FakeJsonReq({"who": "kids", "duration_minutes": 60}))
    assert _hold_rows(st, "test_tv")

    async def ok_unblock_mac(session, mac, reason):
        return {"ok": True}

    async def quiet(session, *a, **k):
        return True

    monkeypatch.setattr(st, "_unblock_mac", ok_unblock_mac)
    monkeypatch.setattr(st, "_notify_parents", quiet)
    resp = await st.handle_screen_override(
        _FakeJsonReq({"target": "test_tv", "minutes": 30}))
    assert resp.status == 200
    assert _hold_rows(st, "test_tv") == []  # box is open — no hold may remain
    assert "test_tv" not in st._manual_blocks
