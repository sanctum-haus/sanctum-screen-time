"""Tests for the v4 Reconciler Extension (Task 6, rate-capped).

_reconcile_non_screens() extends the tri-state desired-vs-observed
reconciliation from screens-only to shared devices + child enforce-MACs:

- runs every 4th tick (~2 min) — tick_count % 4 guard;
- ONE GET /hosts snapshot per pass — never a per-MAC GET storm;
- tri-state observation (None = unobservable = skip, never drift);
- drift alarm at DRIFT_ALARM_SECONDS;
- 'shared' gets the fail-closed pause after FAIL_CLOSED_GRACE_SECONDS
  (same as screens); 'personal' = re-enforce + alarm ONLY, never a
  fail-closed escalation (a false positive must not brick a kid's phone);
- honors hold expiry: a target whose only hold expired is never re-blocked;
- no-ops while the bridge circuit breaker is open.
"""
import sqlite3
from datetime import datetime, timedelta

import holds
from holds import Hold

SHARED_MAC = "CC:DD:EE:00:0A:30"                        # test_console
JORDAN_MACS = ["AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"]  # jordan personal


def _fake_hosts(st, monkeypatch, blocked_map, calls=None):
    """Patch _bridge_get with a single-snapshot /hosts fake.

    blocked_map: {mac: True|False} — the bridge's derived `blocked` field.
    A MAC absent from the map is absent from the snapshot (observes None).
    """
    async def fake_get(session, path):
        if calls is not None:
            calls.append(path)
        assert path == "/hosts", f"per-MAC GET storm: {path}"
        return {"hosts": [{"mac": m, "blocked": b}
                          for m, b in blocked_map.items()]}

    monkeypatch.setattr(st, "_bridge_get", fake_get)


def _spy_block(st, monkeypatch, captured):
    async def block(session, macs, reason):
        captured.append((list(macs), reason))
        return [{"mac": m, "ok": True, "error": None} for m in macs]

    monkeypatch.setattr(st, "_apply_block_macs", block)


def _spy_notify(st, monkeypatch, notes):
    async def notify(session, title, message, severity="warn"):
        notes.append((title, severity))
        return True

    monkeypatch.setattr(st, "_notify_parents", notify)


def _block_shared(st):
    """Put the shared target into honestly-blocked state (flag + curfew hold)."""
    st._blocked_shared["shared"] = True
    st._hold_set("shared", "curfew", "curfew (child schedule)", "system")


def _block_jordan(st):
    st._config["family"]["jordan"]["enforce_personal"] = "macpause"
    st._blocked_personal["jordan"] = True
    st._hold_set("jordan", "curfew", "curfew", "system")


# ── Under-enforcement detection + re-enforce ──────────────────────────

async def test_shared_console_unpaused_boxside_reenforced(patched_module, monkeypatch):
    """The console got unpaused box-side (mobile app / box reboot) during
    curfew → detected as drift and re-enforced through the existing path."""
    st = patched_module
    _block_shared(st)
    _fake_hosts(st, monkeypatch, {SHARED_MAC: False})
    captured, notes = [], []
    _spy_block(st, monkeypatch, captured)
    _spy_notify(st, monkeypatch, notes)

    await st._reconcile_non_screens(None, tick_count=0)

    assert len(captured) == 1
    macs, reason = captured[0]
    assert macs == [SHARED_MAC]
    assert "reconciler" in reason
    # a drift episode was opened; fresh drift (0s) → no alarm yet
    assert "ns:shared" in st._drift_state
    assert notes == []


async def test_personal_drift_reenforces_alarms_never_escalates(patched_module, monkeypatch):
    """Personal drift far past the fail-closed grace: re-enforce + warn alarm
    ONLY — no critical page, no escalation marker. A false positive must not
    brick a kid's phone all day."""
    st = patched_module
    _block_jordan(st)
    _fake_hosts(st, monkeypatch, {m: False for m in JORDAN_MACS})
    st._drift_state["ns:jordan"] = {
        "since": datetime.now() - timedelta(
            seconds=st.FAIL_CLOSED_GRACE_SECONDS + 60),
        "alarm_sent": False, "escalated": False}
    captured, notes = [], []
    _spy_block(st, monkeypatch, captured)
    _spy_notify(st, monkeypatch, notes)

    await st._reconcile_non_screens(None, tick_count=0)

    assert len(captured) == 1
    assert set(captured[0][0]) == set(JORDAN_MACS)
    assert "FAIL-CLOSED" not in captured[0][1]
    severities = [s for _, s in notes]
    assert "warn" in severities        # drift alarm fired
    assert "critical" not in severities  # NO escalation page
    assert st._drift_state["ns:jordan"]["escalated"] is False
    assert st._drift_state["ns:jordan"]["alarm_sent"] is True


async def test_shared_fail_closed_after_grace(patched_module, monkeypatch):
    """'shared' keeps the screens' fail-closed ladder: past the grace the
    drifted MACs are paused as a last resort + critical page, once per
    episode."""
    st = patched_module
    _block_shared(st)
    _fake_hosts(st, monkeypatch, {SHARED_MAC: False})
    st._drift_state["ns:shared"] = {
        "since": datetime.now() - timedelta(
            seconds=st.FAIL_CLOSED_GRACE_SECONDS + 60),
        "alarm_sent": True, "escalated": False}
    captured, notes = [], []
    _spy_block(st, monkeypatch, captured)
    _spy_notify(st, monkeypatch, notes)

    await st._reconcile_non_screens(None, tick_count=0)

    assert len(captured) == 1
    macs, reason = captured[0]
    assert macs == [SHARED_MAC]
    assert "FAIL-CLOSED" in reason
    assert [s for _, s in notes] == ["critical"]
    assert st._drift_state["ns:shared"]["escalated"] is True


async def test_shared_fail_closed_partial_keeps_retrying(patched_module, monkeypatch):
    """A partial fail-closed pause must NOT set escalated=True — the next
    pass retries the failed MAC(s) (2026-05-30 lesson, same as screens)."""
    st = patched_module
    _block_shared(st)
    st._config["shared_devices"]["test_console2"] = {
        "name": "Console 2", "mac": "CC:DD:EE:00:0A:31"}
    _fake_hosts(st, monkeypatch, {SHARED_MAC: False, "CC:DD:EE:00:0A:31": False})
    st._drift_state["ns:shared"] = {
        "since": datetime.now() - timedelta(
            seconds=st.FAIL_CLOSED_GRACE_SECONDS + 60),
        "alarm_sent": True, "escalated": False}
    notes = []
    _spy_notify(st, monkeypatch, notes)

    async def partial_block(session, macs, reason):
        return [{"mac": m, "ok": m != "CC:DD:EE:00:0A:31",
                 "error": None if m != "CC:DD:EE:00:0A:31" else "block_failed"}
                for m in macs]

    monkeypatch.setattr(st, "_apply_block_macs", partial_block)

    await st._reconcile_non_screens(None, tick_count=0)

    assert st._drift_state["ns:shared"]["escalated"] is False
    assert [s for _, s in notes] == ["critical"]  # loud, but retried next pass


# ── Hold expiry is honored ────────────────────────────────────────────

async def test_expired_hold_target_not_reblocked(patched_module, monkeypatch):
    """A target whose ONLY hold expired is never re-blocked — even when the
    in-memory flag survived (e.g. the expiry unblock failed and the wake path
    hasn't converged yet)."""
    st = patched_module
    st._config["family"]["jordan"]["enforce_personal"] = "macpause"
    st._blocked_personal["jordan"] = True
    past = (datetime.now() - timedelta(minutes=5)).isoformat()
    db = sqlite3.connect(str(st.DB_PATH))
    holds.put_hold(db, Hold("jordan", "pause", None, "parent", past, past))
    db.close()
    _fake_hosts(st, monkeypatch, {m: False for m in JORDAN_MACS})
    captured = []
    _spy_block(st, monkeypatch, captured)
    _spy_notify(st, monkeypatch, [])

    await st._reconcile_non_screens(None, tick_count=0)

    assert captured == []
    assert "ns:jordan" not in st._drift_state


async def test_expired_hold_skipped_while_sibling_target_reenforced(patched_module, monkeypatch):
    """Mixed pass: jordan's only hold expired (skip) while shared is honestly
    blocked and drifting (re-enforce) — intent is per-target."""
    st = patched_module
    _block_shared(st)
    st._config["family"]["jordan"]["enforce_personal"] = "macpause"
    st._blocked_personal["jordan"] = True
    past = (datetime.now() - timedelta(minutes=5)).isoformat()
    db = sqlite3.connect(str(st.DB_PATH))
    holds.put_hold(db, Hold("jordan", "manual", "puni", "parent", past, past))
    db.close()
    _fake_hosts(st, monkeypatch,
                {SHARED_MAC: False, **{m: False for m in JORDAN_MACS}})
    captured = []
    _spy_block(st, monkeypatch, captured)
    _spy_notify(st, monkeypatch, [])

    await st._reconcile_non_screens(None, tick_count=0)

    assert len(captured) == 1
    assert captured[0][0] == [SHARED_MAC]   # jordan's MACs untouched
    assert "ns:jordan" not in st._drift_state


# ── Tri-state: unobservable is never drift ────────────────────────────

async def test_unobservable_macs_skip_never_drift(patched_module, monkeypatch):
    """A MAC absent from the /hosts snapshot observes None → skip, never
    'allowed'. Sleeping devices drop out of the box inventory during curfew
    (the 2026-06-09 storm class)."""
    st = patched_module
    _block_shared(st)
    _fake_hosts(st, monkeypatch, {})  # console absent from snapshot
    captured = []
    _spy_block(st, monkeypatch, captured)
    _spy_notify(st, monkeypatch, [])

    await st._reconcile_non_screens(None, tick_count=0)

    assert captured == []
    assert "ns:shared" not in st._drift_state


async def test_convergence_clears_episode(patched_module, monkeypatch):
    st = patched_module
    _block_shared(st)
    st._drift_state["ns:shared"] = {
        "since": datetime.now() - timedelta(seconds=300),
        "alarm_sent": True, "escalated": False}
    _fake_hosts(st, monkeypatch, {SHARED_MAC: True})  # box says blocked
    captured = []
    _spy_block(st, monkeypatch, captured)
    _spy_notify(st, monkeypatch, [])

    await st._reconcile_non_screens(None, tick_count=0)

    assert captured == []
    assert "ns:shared" not in st._drift_state


# ── Load caps: cadence, snapshot reuse, backoff, breaker ──────────────

async def test_every_4th_tick_cadence(patched_module, monkeypatch):
    """Runs on tick 0, 4, 8, … only — one /hosts GET per eligible pass."""
    st = patched_module
    _block_shared(st)
    calls, captured = [], []
    _fake_hosts(st, monkeypatch, {SHARED_MAC: True}, calls=calls)  # converged
    _spy_block(st, monkeypatch, captured)
    _spy_notify(st, monkeypatch, [])

    for t in range(8):
        await st._reconcile_non_screens(None, tick_count=t)

    assert len(calls) == 2  # ticks 0 and 4 only
    assert captured == []


async def test_no_intent_skips_hosts_snapshot(patched_module, monkeypatch):
    """Nothing intended-blocked → no /hosts GET at all (rate cap)."""
    st = patched_module
    calls = []
    _fake_hosts(st, monkeypatch, {}, calls=calls)
    _spy_block(st, monkeypatch, [])

    await st._reconcile_non_screens(None, tick_count=0)

    assert calls == []


async def test_reenforce_backoff_between_passes(patched_module, monkeypatch):
    """A target that refuses to converge is not hammered every pass —
    exponential backoff (60s floor), same doctrine as the screens
    reconciler's 2026-06-09 fix."""
    st = patched_module
    _block_shared(st)
    _fake_hosts(st, monkeypatch, {SHARED_MAC: False})
    captured = []
    _spy_block(st, monkeypatch, captured)
    _spy_notify(st, monkeypatch, [])

    await st._reconcile_non_screens(None, tick_count=0)
    await st._reconcile_non_screens(None, tick_count=0)

    assert len(captured) == 1  # second immediate pass is inside the backoff


async def test_breaker_open_noop(patched_module, monkeypatch):
    """Bridge circuit breaker open → no observation, no enforcement, no GET —
    the breaker already paged once; don't hammer a dead bridge."""
    st = patched_module
    _block_shared(st)
    monkeypatch.setattr(st, "_bridge_circuit_open", lambda: True)
    calls, captured = [], []
    _fake_hosts(st, monkeypatch, {SHARED_MAC: False}, calls=calls)
    _spy_block(st, monkeypatch, captured)
    _spy_notify(st, monkeypatch, [])

    await st._reconcile_non_screens(None, tick_count=0)

    assert calls == []
    assert captured == []
