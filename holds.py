"""Screen Time v4 — hold model with mandatory expiry.

Pure module: every function takes an injected sqlite3 connection and an
injected `now` datetime (naive local, matching the engine convention). No
enforcement side effects live here — screen_time.py owns blocking/unblocking;
this module owns the truth about WHY a target is held and until WHEN.

Doctrine (spec 2026-07-17): nothing indefinite exists in v4. Every hold kind
except 'curfew' MUST carry an expires_at — a Hold without one cannot even be
constructed (ValueError). 'curfew' holds are schedule-owned: the schedule,
not a timestamp, decides when they lift, so their expires_at is NULL.

Expiry boundary: expires_at == now is EXPIRED (the reaper releases on the
tick that reaches the timestamp, never one tick late).
"""
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime

log = logging.getLogger("force-flow.screen-time.holds")

HOLD_KINDS = ("manual", "curfew", "homework", "pause")

SCHEMA_SQL = """
    CREATE TABLE IF NOT EXISTS holds (
        target      TEXT NOT NULL,
        kind        TEXT NOT NULL,
        reason      TEXT,
        created_by  TEXT NOT NULL,
        created_at  TEXT NOT NULL,
        expires_at  TEXT,
        PRIMARY KEY (target, kind)
    );
    CREATE TABLE IF NOT EXISTS audit_log (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        ts      TEXT NOT NULL,
        actor   TEXT NOT NULL,
        method  TEXT NOT NULL,
        path    TEXT NOT NULL,
        target  TEXT,
        summary TEXT,
        status  INTEGER
    );
    CREATE INDEX IF NOT EXISTS idx_holds_target ON holds(target);
    CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
"""

_HOLD_COLUMNS = "target, kind, reason, created_by, created_at, expires_at"


@dataclass(frozen=True)
class Hold:
    target: str
    kind: str
    reason: str | None
    created_by: str
    created_at: str
    expires_at: str | None  # ISO local; NULL allowed ONLY for kind='curfew'

    def __post_init__(self):
        if self.kind not in HOLD_KINDS:
            raise ValueError(
                f"unknown hold kind {self.kind!r} (allowed: {HOLD_KINDS})")
        if self.expires_at is None and self.kind != "curfew":
            raise ValueError(
                f"hold kind={self.kind!r} requires expires_at — nothing "
                "indefinite exists in v4 (only kind='curfew' is schedule-owned)")


def init_schema(conn) -> None:
    """Create the holds + audit_log tables (idempotent, IF NOT EXISTS)."""
    conn.executescript(SCHEMA_SQL)


def put_hold(conn, hold: Hold) -> None:
    """Upsert a hold (PK target,kind — one hold per kind per target)."""
    # Hold.__post_init__ already enforces the expiry invariant; re-check here
    # so a caller can never smuggle an indefinite non-curfew row into the DB.
    if hold.kind not in HOLD_KINDS:
        raise ValueError(f"unknown hold kind {hold.kind!r} (allowed: {HOLD_KINDS})")
    if hold.expires_at is None and hold.kind != "curfew":
        raise ValueError(f"hold kind={hold.kind!r} requires expires_at")
    conn.execute(
        f"INSERT OR REPLACE INTO holds ({_HOLD_COLUMNS}) VALUES (?,?,?,?,?,?)",
        (hold.target, hold.kind, hold.reason, hold.created_by,
         hold.created_at, hold.expires_at))
    conn.commit()


def release_hold(conn, target, kind) -> bool:
    """Delete a hold. Returns True if a row was actually removed."""
    cur = conn.execute(
        "DELETE FROM holds WHERE target=? AND kind=?", (target, kind))
    conn.commit()
    return cur.rowcount > 0


def _is_expired(expires_at, now: datetime) -> bool:
    """expires_at == now is EXPIRED. NULL (curfew) never expires here —
    the schedule owns it. An unparseable timestamp counts as expired
    (fail-open: the worst-case failure is extra screen time, never a
    sticky invisible block — the exact class v4 kills)."""
    if expires_at is None:
        return False
    try:
        return datetime.fromisoformat(expires_at) <= now
    except (ValueError, TypeError) as e:
        log.error(f"hold expires_at unparseable ({expires_at!r}): {e} — treating as expired")
        return True


def _hold_from_row(row):
    """Build a Hold from a DB row, or None if the row violates the model
    (hand-edited DB). Skipped rows are logged, never raised — a corrupt row
    must not 500 the status endpoint."""
    try:
        return Hold(*row)
    except (ValueError, TypeError) as e:
        log.error(f"holds row skipped (malformed): {row!r}: {e}")
        return None


def _all_holds(conn, target=None):
    sql = f"SELECT {_HOLD_COLUMNS} FROM holds"
    params = ()
    if target is not None:
        sql += " WHERE target=?"
        params = (target,)
    sql += " ORDER BY target, kind"
    rows = conn.execute(sql, params).fetchall()
    return [h for h in (_hold_from_row(r) for r in rows) if h is not None]


def active_holds(conn, now: datetime, target=None) -> list:
    """Unexpired holds, optionally filtered to one target."""
    return [h for h in _all_holds(conn, target)
            if not _is_expired(h.expires_at, now)]


def expired_holds(conn, now: datetime) -> list:
    """Holds whose expires_at has passed (the reaper's worklist).
    curfew holds (NULL expiry) never appear — the schedule owns those."""
    return [h for h in _all_holds(conn) if _is_expired(h.expires_at, now)]


def has_active_hold(conn, now: datetime, target, kinds=("manual", "pause")) -> bool:
    """True if the target carries an unexpired hold of any of the given kinds."""
    return any(h.kind in kinds for h in active_holds(conn, now, target=target))


def migrate_blocked_state(conn, known_targets: set, next_wake_fn, now: datetime,
                          log_fn) -> dict:
    """One-time (but idempotent) migration of v3 `blocked_state` rows into holds.

    - category='manual'  -> kind='manual', expires_at=next_wake_fn(target)
      (the sticky-block class dies here: every migrated manual block gets a
      mandatory wake expiry).
    - any other category -> kind='curfew', expires_at=NULL (schedule-owned).
    - target not in known_targets -> orphan: blocked_state row DELETEd + logged
      ("migration-orphan-reaped"), no hold created.
    - non-orphan blocked_state rows are KEPT (dual-write compat: the old binary
      still reads blocked_state on rollback).
    - malformed rows (or a next_wake_fn failure) are skipped + logged via
      log_fn — this function never raises on row content.

    Returns {"migrated": n, "orphans_reaped": [...], "manual_converted": [...]}.
    """
    result = {"migrated": 0, "orphans_reaped": [], "manual_converted": []}
    try:
        rows = conn.execute("SELECT target, category FROM blocked_state").fetchall()
    except sqlite3.OperationalError as e:
        log_fn(f"holds-migration: no blocked_state table to migrate ({e})")
        return result
    for target, category in rows:
        try:
            if not target:
                log_fn(f"holds-migration: malformed row skipped "
                       f"(target={target!r}, category={category!r})")
                continue
            if target not in known_targets:
                conn.execute("DELETE FROM blocked_state WHERE target=?", (target,))
                result["orphans_reaped"].append(target)
                log_fn(f"holds-migration: migration-orphan-reaped {target!r} "
                       f"(category={category!r}) — not in config, blocked_state row deleted")
                continue
            if category == "manual":
                wake = next_wake_fn(target)
                expires_at = wake.isoformat() if isinstance(wake, datetime) else wake
                hold = Hold(target=target, kind="manual",
                            reason="migrated from blocked_state (manual)",
                            created_by="migration", created_at=now.isoformat(),
                            expires_at=expires_at)
                result["manual_converted"].append(target)
            else:
                hold = Hold(target=target, kind="curfew",
                            reason=f"migrated from blocked_state ({category})",
                            created_by="migration", created_at=now.isoformat(),
                            expires_at=None)
            put_hold(conn, hold)
            result["migrated"] += 1
            log_fn(f"holds-migration: {target} ({category}) -> kind={hold.kind} "
                   f"expires_at={hold.expires_at}")
        except Exception as e:
            log_fn(f"holds-migration: row skipped "
                   f"(target={target!r}, category={category!r}): {e}")
    conn.commit()
    log_fn(f"holds-migration: complete — migrated={result['migrated']} "
           f"orphans_reaped={result['orphans_reaped']} "
           f"manual_converted={result['manual_converted']}")
    return result
