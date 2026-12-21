"""Tests for holds.py — the v4 hold model with mandatory expiry (Task 1).

Covers, per the engine v4 plan:
  - construct-hold-without-expiry raises (except kind='curfew')
  - put / active / expired round-trip
  - expiry boundary: expires_at == now is EXPIRED
  - migration from blocked_state: manual -> manual-with-wake-expiry,
    curfew rows preserved, orphan (living_room_tv) deleted + logged,
    idempotent re-run, malformed row skipped (never raises)
  - sqlite persistence across reconnect

holds.py is a pure module (injectable conn + now, no enforcement side
effects), so no patched_module fixture is needed here.
"""
import sqlite3
from datetime import datetime, timedelta

import pytest

import holds
from holds import Hold, HOLD_KINDS


NOW = datetime(2026, 7, 17, 12, 0, 0)
FUTURE = (NOW + timedelta(hours=2)).isoformat()
PAST = (NOW - timedelta(hours=2)).isoformat()
WAKE = datetime(2026, 7, 18, 10, 0, 0)


@pytest.fixture
def conn():
    """In-memory DB with the holds schema applied."""
    c = sqlite3.connect(":memory:")
    holds.init_schema(c)
    yield c
    c.close()


def _mk(target="test_tv", kind="manual", reason=None, created_by="parent",
        created_at=NOW.isoformat(), expires_at=FUTURE):
    return Hold(target=target, kind=kind, reason=reason, created_by=created_by,
                created_at=created_at, expires_at=expires_at)


# ── Construction: nothing indefinite can even be constructed ─────────

@pytest.mark.parametrize("kind", [k for k in HOLD_KINDS if k != "curfew"])
def test_construct_without_expiry_raises(kind):
    with pytest.raises(ValueError):
        _mk(kind=kind, expires_at=None)


def test_curfew_hold_without_expiry_allowed():
    h = _mk(kind="curfew", expires_at=None)
    assert h.expires_at is None


def test_construct_unknown_kind_raises():
    with pytest.raises(ValueError):
        _mk(kind="forever")


# ── put / active / expired round-trip ─────────────────────────────────

def test_put_active_expired_round_trip(conn):
    live = _mk(target="test_tv", kind="manual", expires_at=FUTURE)
    dead = _mk(target="test_console", kind="pause", expires_at=PAST)
    curfew = _mk(target="shared", kind="curfew", expires_at=None)
    for h in (live, dead, curfew):
        holds.put_hold(conn, h)

    active = holds.active_holds(conn, NOW)
    assert live in active and curfew in active
    assert dead not in active

    expired = holds.expired_holds(conn, NOW)
    assert expired == [dead]  # curfew (NULL expiry) is never expired


def test_put_hold_is_upsert(conn):
    holds.put_hold(conn, _mk(reason="first"))
    holds.put_hold(conn, _mk(reason="second"))
    active = holds.active_holds(conn, NOW, target="test_tv")
    assert len(active) == 1
    assert active[0].reason == "second"


def test_active_holds_target_filter(conn):
    holds.put_hold(conn, _mk(target="test_tv"))
    holds.put_hold(conn, _mk(target="test_console"))
    only = holds.active_holds(conn, NOW, target="test_tv")
    assert [h.target for h in only] == ["test_tv"]


def test_release_hold(conn):
    holds.put_hold(conn, _mk())
    assert holds.release_hold(conn, "test_tv", "manual") is True
    assert holds.active_holds(conn, NOW, target="test_tv") == []
    # releasing again (or a never-held target) reports nothing deleted
    assert holds.release_hold(conn, "test_tv", "manual") is False


# ── Expiry boundary ────────────────────────────────────────────────────

def test_expires_at_equal_now_is_expired(conn):
    boundary = _mk(expires_at=NOW.isoformat())
    holds.put_hold(conn, boundary)
    assert holds.active_holds(conn, NOW) == []
    assert holds.expired_holds(conn, NOW) == [boundary]


# ── has_active_hold ────────────────────────────────────────────────────

def test_has_active_hold_default_kinds(conn):
    holds.put_hold(conn, _mk(target="test_tv", kind="curfew", expires_at=None))
    # curfew is not in the default ('manual','pause') kinds
    assert holds.has_active_hold(conn, NOW, "test_tv") is False
    holds.put_hold(conn, _mk(target="test_tv", kind="manual", expires_at=FUTURE))
    assert holds.has_active_hold(conn, NOW, "test_tv") is True


def test_has_active_hold_expired_is_false(conn):
    holds.put_hold(conn, _mk(kind="pause", expires_at=PAST))
    assert holds.has_active_hold(conn, NOW, "test_tv") is False


def test_has_active_hold_kinds_override(conn):
    holds.put_hold(conn, _mk(target="test_tv", kind="curfew", expires_at=None))
    assert holds.has_active_hold(conn, NOW, "test_tv", kinds=("curfew",)) is True


# ── init_schema ────────────────────────────────────────────────────────

def test_init_schema_creates_audit_log(conn):
    conn.execute(
        "INSERT INTO audit_log (ts, actor, method, path, target, summary, status) "
        "VALUES (?,?,?,?,?,?,?)",
        (NOW.isoformat(), "parent", "POST", "/screen/block", "test_tv", "blocked", 200))
    conn.commit()
    rows = conn.execute("SELECT actor, status FROM audit_log").fetchall()
    assert rows == [("parent", 200)]


def test_init_schema_idempotent(conn):
    holds.put_hold(conn, _mk())
    holds.init_schema(conn)  # re-running must not drop or error
    assert len(holds.active_holds(conn, NOW)) == 1


# ── Migration from blocked_state ──────────────────────────────────────

KNOWN = {"test_tv", "test_appletv", "test_console", "shared", "nintendo_switch_1", "jordan"}


def _seed_blocked_state(conn, rows):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS blocked_state (
            target TEXT PRIMARY KEY,
            category TEXT NOT NULL,
            blocked_at TEXT NOT NULL
        )""")
    conn.executemany(
        "INSERT OR REPLACE INTO blocked_state (target, category, blocked_at) VALUES (?,?,?)",
        rows)
    conn.commit()


@pytest.fixture
def logged():
    lines = []
    return lines


def test_migration_manual_gets_wake_expiry(conn, logged):
    _seed_blocked_state(conn, [("nintendo_switch_1", "manual", PAST)])
    result = holds.migrate_blocked_state(
        conn, KNOWN, next_wake_fn=lambda t: WAKE, now=NOW, log_fn=logged.append)
    assert result["migrated"] == 1
    assert result["manual_converted"] == ["nintendo_switch_1"]
    (h,) = holds.active_holds(conn, NOW, target="nintendo_switch_1")
    assert h.kind == "manual"
    assert h.expires_at == WAKE.isoformat()
    assert h.created_by == "migration"


def test_migration_curfew_rows_preserved(conn, logged):
    _seed_blocked_state(conn, [
        ("test_tv", "screen", PAST),
        ("shared", "shared", PAST),
        ("jordan", "personal", PAST),
    ])
    result = holds.migrate_blocked_state(
        conn, KNOWN, next_wake_fn=lambda t: WAKE, now=NOW, log_fn=logged.append)
    assert result["migrated"] == 3
    assert result["manual_converted"] == []
    for target in ("test_tv", "shared", "jordan"):
        (h,) = holds.active_holds(conn, NOW, target=target)
        assert h.kind == "curfew"
        assert h.expires_at is None  # schedule-owned
    # non-orphan blocked_state rows are kept (dual-write compat for rollback)
    kept = conn.execute("SELECT COUNT(*) FROM blocked_state").fetchone()[0]
    assert kept == 3


def test_migration_orphan_deleted_and_logged(conn, logged):
    _seed_blocked_state(conn, [
        ("living_room_tv", "screen", PAST),
        ("test_tv", "screen", PAST),
    ])
    result = holds.migrate_blocked_state(
        conn, KNOWN, next_wake_fn=lambda t: WAKE, now=NOW, log_fn=logged.append)
    assert result["orphans_reaped"] == ["living_room_tv"]
    assert result["migrated"] == 1
    # orphan row deleted from blocked_state, no hold created
    left = conn.execute("SELECT target FROM blocked_state").fetchall()
    assert left == [("test_tv",)]
    assert holds.active_holds(conn, NOW, target="living_room_tv") == []
    assert any("migration-orphan-reaped" in line for line in logged)


def test_migration_idempotent_rerun(conn, logged):
    _seed_blocked_state(conn, [
        ("living_room_tv", "screen", PAST),
        ("nintendo_switch_1", "manual", PAST),
        ("test_tv", "screen", PAST),
    ])
    first = holds.migrate_blocked_state(
        conn, KNOWN, next_wake_fn=lambda t: WAKE, now=NOW, log_fn=logged.append)
    second = holds.migrate_blocked_state(
        conn, KNOWN, next_wake_fn=lambda t: WAKE, now=NOW, log_fn=logged.append)
    assert first["migrated"] == second["migrated"] == 2
    assert second["orphans_reaped"] == []  # orphan already reaped on first run
    count = conn.execute("SELECT COUNT(*) FROM holds").fetchone()[0]
    assert count == 2  # no duplicates (PK upsert)


def test_migration_malformed_row_skipped_never_raises(conn, logged):
    _seed_blocked_state(conn, [("test_tv", "screen", PAST)])
    # sqlite allows NULL in a non-INTEGER PRIMARY KEY column
    conn.execute("INSERT INTO blocked_state (target, category, blocked_at) VALUES (NULL, 'manual', ?)", (PAST,))
    conn.commit()
    result = holds.migrate_blocked_state(
        conn, KNOWN, next_wake_fn=lambda t: WAKE, now=NOW, log_fn=logged.append)
    assert result["migrated"] == 1  # good row still migrated
    assert any("skipped" in line for line in logged)


def test_migration_next_wake_failure_skips_row(conn, logged):
    _seed_blocked_state(conn, [
        ("nintendo_switch_1", "manual", PAST),
        ("test_tv", "screen", PAST),
    ])

    def broken_wake(target):
        raise RuntimeError("no schedule")

    result = holds.migrate_blocked_state(
        conn, KNOWN, next_wake_fn=broken_wake, now=NOW, log_fn=logged.append)
    assert result["migrated"] == 1  # curfew row unaffected
    assert result["manual_converted"] == []
    assert any("skipped" in line for line in logged)


def test_migration_no_blocked_state_table(conn, logged):
    result = holds.migrate_blocked_state(
        conn, KNOWN, next_wake_fn=lambda t: WAKE, now=NOW, log_fn=logged.append)
    assert result == {"migrated": 0, "orphans_reaped": [], "manual_converted": []}


# ── Persistence across reconnect ──────────────────────────────────────

def test_sqlite_persistence_across_reconnect(tmp_path):
    db_path = tmp_path / "holds.db"
    c1 = sqlite3.connect(str(db_path))
    holds.init_schema(c1)
    holds.put_hold(c1, _mk(target="test_tv", kind="manual", expires_at=FUTURE))
    c1.close()

    c2 = sqlite3.connect(str(db_path))
    holds.init_schema(c2)  # startup path re-runs schema; must be safe
    (h,) = holds.active_holds(c2, NOW, target="test_tv")
    assert h.kind == "manual"
    assert h.expires_at == FUTURE
    c2.close()


# ══════════════════════════════════════════════════════════════════════
# Task 2: engine integration — holds replace _manual_blocks
# (screen_time.py consumes the Task 1 API; these tests drive the real
# handlers/tick helpers against the patched_module fixture.)
# ══════════════════════════════════════════════════════════════════════
import json as _json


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


# ── Manual block = hold with mandatory expiry ─────────────────────────

@pytest.mark.asyncio
async def test_manual_block_default_expiry_is_next_wake(patched_module, monkeypatch):
    st = patched_module

    async def ok_block(session, macs, reason):
        return _ok_outcomes(macs)

    monkeypatch.setattr(st, "_apply_block_macs", ok_block)
    resp = await st.handle_screen_block(_FakeJsonReq({"target": "test_tv"}))
    assert resp.status == 200
    body = _json.loads(resp.text)
    assert body["expires_at"]  # the response tells the parent until WHEN
    parsed = datetime.fromisoformat(body["expires_at"])
    assert parsed > datetime.now()
    assert parsed.strftime("%H:%M") == "07:00"  # test_tv wake per fixture config
    # mirror + DB agree — nothing indefinite exists
    assert st._manual_blocks["test_tv"] == body["expires_at"]
    rows = _hold_rows(st, "test_tv")
    assert [(r[1], r[5]) for r in rows] == [("manual", body["expires_at"])]
    # dual-write: the v3 blocked_state row is still written for rollback
    assert _blocked_state_row(st, "test_tv")[0] == "manual"


@pytest.mark.asyncio
async def test_manual_block_explicit_minutes(patched_module, monkeypatch):
    st = patched_module

    async def ok_block(session, macs, reason):
        return _ok_outcomes(macs)

    monkeypatch.setattr(st, "_apply_block_macs", ok_block)
    resp = await st.handle_screen_block(
        _FakeJsonReq({"target": "test_tv", "minutes": 45}))
    assert resp.status == 200
    body = _json.loads(resp.text)
    parsed = datetime.fromisoformat(body["expires_at"])
    delta = (parsed - datetime.now()).total_seconds()
    assert 43 * 60 < delta <= 45 * 60 + 5


@pytest.mark.asyncio
async def test_manual_block_bad_minutes_is_400(patched_module):
    st = patched_module
    resp = await st.handle_screen_block(
        _FakeJsonReq({"target": "test_tv", "minutes": "abc"}))
    assert resp.status == 400
    resp = await st.handle_screen_block(
        _FakeJsonReq({"target": "test_tv", "minutes": -5}))
    assert resp.status == 400


@pytest.mark.asyncio
async def test_manual_block_partial_failure_creates_no_hold(patched_module, monkeypatch):
    """Partial-success fix: require ALL MACs ok (was any()) — on partial there
    is no hold, no flags, no blocked_state row; 502 with failures[]."""
    st = patched_module

    # test_appletv is mode=services: the manual path is DNS-only (hub-safe,
    # 2026-07-24), so partial failure is injected at _block_services — the
    # honesty contract (no hold, no flags, 502) must hold through THAT path.
    calls = {"n": 0}

    async def partial_services(session, mac, services, reason="curfew",
                               expire_at=None):
        calls["n"] += 1
        return None if calls["n"] == 1 else {"ok": True}

    monkeypatch.setattr(st, "_block_services", partial_services)
    resp = await st.handle_screen_block(_FakeJsonReq({"target": "test_appletv"}))
    assert resp.status == 502
    body = _json.loads(resp.text)
    assert body["status"] == "blocked_partial"
    assert len(body["failures"]) == 1
    assert _hold_rows(st, "test_appletv") == []
    assert "test_appletv" not in st._manual_blocks
    assert "test_appletv" not in st._blocked_screens
    assert _blocked_state_row(st, "test_appletv") is None


# ── Member targets resolve to enforce-MACs (macpause) ─────────────────

@pytest.mark.asyncio
async def test_member_target_block_and_unblock(patched_module, monkeypatch):
    st = patched_module
    st._config["family"]["jordan"]["enforce_personal"] = "macpause"
    captured = {}

    async def ok_block(session, macs, reason):
        captured["block"] = list(macs)
        return _ok_outcomes(macs)

    async def ok_unblock(session, macs, reason, drop_services=True):
        captured["unblock"] = list(macs)
        return _ok_outcomes(macs)

    monkeypatch.setattr(st, "_apply_block_macs", ok_block)
    monkeypatch.setattr(st, "_apply_unblock_macs", ok_unblock)

    resp = await st.handle_screen_block(_FakeJsonReq({"target": "jordan"}))
    assert resp.status == 200
    assert captured["block"] == ["AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"]
    assert st._blocked_personal.get("jordan") is True
    assert "jordan" in st._manual_blocks
    rows = _hold_rows(st, "jordan")
    assert [r[1] for r in rows] == ["manual"]
    assert _blocked_state_row(st, "jordan")[0] == "manual"

    resp = await st.handle_screen_unblock(_FakeJsonReq({"target": "jordan"}))
    assert resp.status == 200
    assert captured["unblock"] == ["AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"]
    assert "jordan" not in st._blocked_personal
    assert "jordan" not in st._manual_blocks
    assert _hold_rows(st, "jordan") == []
    assert _blocked_state_row(st, "jordan") is None


@pytest.mark.asyncio
async def test_member_without_enforce_optin_is_400(patched_module):
    """A member with NO enforceable personal devices is a 400.

    Rewritten 2026-08-09. This used to assert that fixture-jordan was such a
    member, but the 2026-08-05 doctrine made network MAC-pause the DEFAULT for
    ``role: child`` — the Wi-Fi curfew is the floor, Apple Screen Time is the
    extra layer. Jordan is a child, so he now has enforce macs and correctly
    returns 200; the old expectation was asserting pre-doctrine behaviour.

    The contract itself is still worth pinning, so aim it at a member who
    genuinely has nothing to enforce: opted out at the child level.
    """
    st = patched_module
    st._config["family"]["jordan"]["enforce_personal"] = "off"
    resp = await st.handle_screen_block(_FakeJsonReq({"target": "jordan"}))
    assert resp.status == 400
    body = _json.loads(resp.text)
    assert "macpause" in body["error"]


@pytest.mark.asyncio
async def test_personal_wake_branch_respects_manual_hold(patched_module, monkeypatch):
    """A member manual hold must survive the §1c wake branch outside curfew —
    same guard shared/screens already had."""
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
    st._blocked_personal["jordan"] = True
    st._manual_blocks["jordan"] = (datetime.now() + timedelta(hours=2)).isoformat()
    called = []

    async def spy_unblock(session, macs, reason, drop_services=True):
        called.append(list(macs))
        return _ok_outcomes(macs)

    monkeypatch.setattr(st, "_apply_unblock_macs", spy_unblock)
    await st._enforce_curfews(None)
    assert called == []  # the manual hold held
    assert st._blocked_personal.get("jordan") is True


# ── Per-tick reaper ────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_reap_expired_hold_unblocks_outside_curfew(patched_module, monkeypatch):
    st = patched_module
    curfew, wake = _inactive_curfew_strings()
    st._config["screens"] = {
        "test_tv": {"name": "TV", "curfew": curfew, "wake": wake,
                    "macs": ["DD:EE:FF:00:0A:30"]}}
    past = (datetime.now() - timedelta(minutes=5)).isoformat()
    db = sqlite3.connect(str(st.DB_PATH))
    holds.put_hold(db, Hold("test_tv", "manual", None, "parent", past, past))
    db.execute("INSERT OR REPLACE INTO blocked_state (target, category, blocked_at) "
               "VALUES ('test_tv','manual',?)", (past,))
    db.commit()
    db.close()
    st._blocked_screens["test_tv"] = True
    st._manual_blocks["test_tv"] = past
    called = []

    async def spy_unblock(session, macs, reason, drop_services=True):
        called.append(list(macs))
        return _ok_outcomes(macs)

    monkeypatch.setattr(st, "_apply_unblock_macs", spy_unblock)
    await st._reap_expired_holds(None)
    assert called == [["DD:EE:FF:00:0A:30"]]
    assert "test_tv" not in st._manual_blocks
    assert "test_tv" not in st._blocked_screens
    assert _hold_rows(st) == []
    assert _blocked_state_row(st, "test_tv") is None  # dual-write cleared too


@pytest.mark.asyncio
async def test_reap_expired_hold_keeps_curfew_block(patched_module, monkeypatch):
    """Reaping an expired manual hold mid-curfew releases the hold but does NOT
    unblock — the block converts to an honest curfew hold."""
    st = patched_module
    curfew, wake = _active_curfew_strings()
    st._config["screens"] = {
        "test_tv": {"name": "TV", "curfew": curfew, "wake": wake,
                    "macs": ["DD:EE:FF:00:0A:30"]}}
    past = (datetime.now() - timedelta(minutes=5)).isoformat()
    db = sqlite3.connect(str(st.DB_PATH))
    holds.put_hold(db, Hold("test_tv", "manual", None, "parent", past, past))
    db.commit()
    db.close()
    st._blocked_screens["test_tv"] = True
    st._manual_blocks["test_tv"] = past
    called = []

    async def spy_unblock(session, macs, reason, drop_services=True):
        called.append(list(macs))
        return _ok_outcomes(macs)

    monkeypatch.setattr(st, "_apply_unblock_macs", spy_unblock)
    await st._reap_expired_holds(None)
    assert called == []  # curfew keeps it blocked
    assert st._blocked_screens.get("test_tv") is True
    assert "test_tv" not in st._manual_blocks  # but the manual hold is gone
    rows = _hold_rows(st, "test_tv")
    assert [(r[1], r[5]) for r in rows] == [("curfew", None)]  # honest state
    assert _blocked_state_row(st, "test_tv")[0] == "screen"  # v3 dual-write


# ── Expiry survives restart ────────────────────────────────────────────

@pytest.mark.asyncio
async def test_hold_expiry_survives_restart(patched_module, monkeypatch):
    st = patched_module

    async def ok_block(session, macs, reason):
        return _ok_outcomes(macs)

    monkeypatch.setattr(st, "_apply_block_macs", ok_block)
    resp = await st.handle_screen_block(
        _FakeJsonReq({"target": "test_tv", "minutes": 5}))
    expires = _json.loads(resp.text)["expires_at"]

    st._blocked_screens.clear()
    st._manual_blocks.clear()
    st._restore_blocked_state()
    # restored WITH the original expiry — not rearmed-forever like v3
    assert st._manual_blocks.get("test_tv") == expires
    assert st._blocked_screens.get("test_tv") is True
    # a second restore must not clobber the explicit expiry back to next-wake
    st._restore_blocked_state()
    assert st._manual_blocks.get("test_tv") == expires


def test_restore_migrates_v3_blocked_state_first_boot(patched_module):
    """First v4 boot (empty holds table): v3 blocked_state rows migrate in —
    manual gets a wake expiry, curfew rows become schedule-owned curfew holds,
    orphans not in config are reaped."""
    st = patched_module
    now = datetime.now().isoformat()
    db = sqlite3.connect(str(st.DB_PATH))
    db.executemany(
        "INSERT OR REPLACE INTO blocked_state (target, category, blocked_at) VALUES (?,?,?)",
        [("test_tv", "screen", now), ("shared", "shared", now),
         ("test_appletv", "manual", now), ("living_room_tv", "screen", now)])
    db.commit()
    db.close()

    st._restore_blocked_state()

    rows = {r[0]: r for r in _hold_rows(st)}
    assert rows["test_tv"][1] == "curfew" and rows["test_tv"][5] is None
    assert rows["shared"][1] == "curfew"
    assert rows["test_appletv"][1] == "manual"
    assert rows["test_appletv"][5] is not None  # mandatory wake expiry
    exp = datetime.fromisoformat(rows["test_appletv"][5])
    assert datetime.now() < exp < datetime.now() + timedelta(hours=25)
    assert "living_room_tv" not in rows  # orphan reaped
    assert _blocked_state_row(st, "living_room_tv") is None
    # in-memory flags + mirror restored
    assert st._blocked_screens.get("test_tv") is True
    assert st._blocked_screens.get("test_appletv") is True
    assert st._blocked_shared.get("shared") is True
    assert st._manual_blocks.get("test_appletv") == rows["test_appletv"][5]


# ── /screen/status exposes the hold — no invisible state, ever ────────

@pytest.mark.asyncio
async def test_status_exposes_hold_fields(patched_module):
    st = patched_module
    st._hold_set("test_tv", "manual", "sieste", "parent", minutes=30)
    st._blocked_screens["test_tv"] = True

    resp = await st.handle_screen_status(object())
    data = _json.loads(resp.text)
    tv = next(s for s in data["screens"] if s["key"] == "test_tv")
    assert tv["hold_kind"] == "manual"
    assert tv["held_by"] == "parent"
    assert tv["hold_reason"] == "sieste"
    assert tv["hold_expires_at"] == st._manual_blocks["test_tv"]
    assert tv["held_since"]
    # unheld targets carry the fields too, all None (visible non-state)
    atv = next(s for s in data["screens"] if s["key"] == "test_appletv")
    assert atv["hold_kind"] is None
    assert data["children"][0]["hold_kind"] is None
    assert data["shared_devices"][0]["hold_kind"] is None


# ── Explicit actions release holds (override / redeem / unblock) ──────

@pytest.mark.asyncio
async def test_override_releases_manual_hold_row(patched_module, monkeypatch):
    st = patched_module
    st._hold_set("test_tv", "manual", None, "parent", minutes=60)
    st._blocked_screens["test_tv"] = True

    async def ok_unblock_mac(session, mac, reason):
        return {"ok": True}

    async def quiet(session, *a, **k):
        return True

    monkeypatch.setattr(st, "_unblock_mac", ok_unblock_mac)
    monkeypatch.setattr(st, "_notify_parents", quiet)
    resp = await st.handle_screen_override(
        _FakeJsonReq({"target": "test_tv", "minutes": 30}))
    assert resp.status == 200
    assert "test_tv" not in st._manual_blocks
    assert _hold_rows(st, "test_tv") == []  # DB hold released, not just mirror
    assert _blocked_state_row(st, "test_tv") is None
