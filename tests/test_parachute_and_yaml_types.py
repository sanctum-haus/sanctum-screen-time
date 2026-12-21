"""Four fixes from the 2026-09-22 audit (Jordan's MacBook Air enrolment).

1. The Parachute was dead: force-flow runs as `sanctum`, the SSH key was
   0600 dan, and every cloud-down fallback failed "Permission denied"
   (23,205 failures, 0 successes). It now prefers a service-readable key in
   ~/.sanctum/secrets and probes itself once at boot, so "disarmed" is a log
   line and a heartbeat field instead of a silent miss.
2. YAML 1.1 turns an UNQUOTED 21:30 into the int 1290 — _parse_time accepts it.
3. An UNQUOTED study_mode `until:` arrives as a date — an expired study mode
   must stay expired (strptime used to raise, and the fail-closed branch
   switched the 21:00 lockdown back on).
4. `presence: false` keeps an always-on laptop out of "is the child awake".

Runs under pytest. Nothing here reaches the Firewalla: _fwblock_ssh and the
subprocess layer are patched, and conftest pins the box to TEST-NET-1.
"""
import asyncio
import json
from datetime import date, datetime, time as dtime

import pytest

import screen_time as st


# ── 1. Parachute ────────────────────────────────────────────────────────────

def test_parachute_prefers_service_readable_key(monkeypatch, tmp_path):
    monkeypatch.setattr(st.Path, "home", classmethod(lambda cls: tmp_path))
    legacy = tmp_path / ".sanctum/firewalla/keys/ssh_firewalla"
    assert st._default_fwblock_key() == str(legacy)  # un-provisioned: unchanged
    svc = tmp_path / ".sanctum/secrets/firewalla-parachute-ssh-key"
    svc.parent.mkdir(parents=True)
    svc.write_text("not-a-real-key")
    assert st._default_fwblock_key() == str(svc)


class _FakeProc:
    def __init__(self, rc, out):
        self.returncode = rc
        self._out = out

    async def communicate(self):
        return self._out, b""


def _capture_exec(monkeypatch, rc=0, out=b"ok"):
    seen = []

    async def fake_exec(*cmd, **kw):
        seen.append(list(cmd))
        return _FakeProc(rc, out)

    monkeypatch.setattr(st.asyncio, "create_subprocess_exec", fake_exec)
    return seen


def test_fwblock_ssh_omits_mac_for_status(monkeypatch):
    seen = _capture_exec(monkeypatch)
    ok, _ = asyncio.run(st._fwblock_ssh("status", None))
    assert ok
    assert seen[0][-1] == "status", seen[0]  # no trailing empty/None MAC arg


def test_fwblock_ssh_keeps_mac_and_args_for_block(monkeypatch):
    seen = _capture_exec(monkeypatch)
    asyncio.run(st._fwblock_ssh("block", "aa:bb:cc:dd:ee:01", "--for", "12h"))
    assert seen[0][-4:] == ["block", "aa:bb:cc:dd:ee:01", "--for", "12h"]


@pytest.mark.parametrize("ok,expected", [(True, True), (False, False)])
def test_parachute_selftest_publishes_verdict(monkeypatch, ok, expected):
    calls = []

    async def fake_ssh(verb, mac, *args):
        calls.append((verb, mac))
        return ok, "status output" if ok else "Load key: Permission denied"

    monkeypatch.setattr(st, "_fwblock_ssh", fake_ssh)
    monkeypatch.setattr(st, "FWBLOCK_ENABLED", True)
    monkeypatch.setattr(st, "_PARACHUTE_ARMED", None)
    asyncio.run(st._parachute_selftest())
    assert calls == [("status", None)]  # read-only verb, never block
    assert st._PARACHUTE_ARMED is expected


def test_parachute_selftest_disabled_does_not_probe(monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("must not SSH when the fallback is disabled")

    monkeypatch.setattr(st, "_fwblock_ssh", boom)
    monkeypatch.setattr(st, "FWBLOCK_ENABLED", False)
    monkeypatch.setattr(st, "_PARACHUTE_ARMED", None)
    asyncio.run(st._parachute_selftest())
    assert st._PARACHUTE_ARMED is None


def test_heartbeat_carries_parachute_state(monkeypatch, tmp_path):
    hb = tmp_path / "heartbeat.json"
    monkeypatch.setattr(st, "HEARTBEAT_PATH", hb)
    monkeypatch.setattr(st, "_PARACHUTE_ARMED", False)
    st._emit_heartbeat()
    assert json.loads(hb.read_text())["parachute_armed"] is False


# ── 2. Unquoted HH:MM ───────────────────────────────────────────────────────

@pytest.mark.parametrize("value,expected", [
    ("21:30", (21, 30)),
    (1290, (21, 30)),          # yaml.safe_load("curfew: 21:30")
    (dtime(21, 30), (21, 30)),
    (0, (0, 0)),
])
def test_parse_time_accepts_yaml_forms(value, expected):
    assert st._parse_time(value) == expected


@pytest.mark.parametrize("bad", ["", "2130", None, True, 24 * 60, -1, 21.5])
def test_parse_time_still_rejects_garbage(bad):
    with pytest.raises(ValueError):
        st._parse_time(bad)


def test_yaml_really_does_that():
    """Pin the premise, so the fix is removed if PyYAML ever stops doing it."""
    import yaml
    assert yaml.safe_load("c: 21:30")["c"] == 1290
    assert yaml.safe_load("u: 2026-06-25")["u"] == date(2026, 6, 25)


# ── 3. Unquoted study_mode until ────────────────────────────────────────────

def _study_kid(until):
    return {
        "role": "child",
        "schedule": {
            "study_mode": {"enabled": True, "curfew": "21:00", "wake": "07:00", "until": until},
            "weekday": {"curfew": "21:30", "wake": "07:00"},
            "weekend": {"curfew": "23:00", "wake": "09:00"},
        },
    }


TUE_EVENING = datetime(2026, 9, 22, 20, 0)


@pytest.mark.parametrize("until", ["2026-06-25", date(2026, 6, 25), datetime(2026, 6, 25, 0, 0)])
def test_expired_study_mode_stays_off_in_every_yaml_form(monkeypatch, until):
    monkeypatch.setattr(st, "_is_holiday_night", lambda dt: False)
    _, _, kind = st._get_effective_schedule(_study_kid(until), dt=TUE_EVENING)
    assert kind != "study"


@pytest.mark.parametrize("until", ["2026-12-31", date(2026, 12, 31)])
def test_future_study_mode_still_applies(monkeypatch, until):
    monkeypatch.setattr(st, "_is_holiday_night", lambda dt: False)
    curfew, _, kind = st._get_effective_schedule(_study_kid(until), dt=TUE_EVENING)
    assert (curfew, kind) == ("21:00", "study")


def test_malformed_until_still_fails_closed(monkeypatch):
    monkeypatch.setattr(st, "_is_holiday_night", lambda dt: False)
    _, _, kind = st._get_effective_schedule(_study_kid("not-a-date"), dt=TUE_EVENING)
    assert kind == "study"


# ── 4. presence: false ──────────────────────────────────────────────────────

def test_presence_false_device_is_not_a_presence_signal():
    info = {
        "role": "child",
        "phone_mac": "aa:bb:cc:dd:ee:10",
        "personal_devices": [
            {"name": "iPhone", "mac": "aa:bb:cc:dd:ee:10"},
            {"name": "Laptop", "mac": "aa:bb:cc:dd:ee:20", "presence": False},
            {"name": "iPad", "mac": "aa:bb:cc:dd:ee:30"},
        ],
    }
    macs = st._presence_member_macs("kid", info)
    assert macs == {"AA:BB:CC:DD:EE:10", "AA:BB:CC:DD:EE:30"}


def _quarantine(tmp_path, monkeypatch, macs):
    q = tmp_path / "quarantine.json"
    q.write_text(json.dumps({m: {"since": "2026-09-22T23:00:00", "by": "security-daemon"} for m in macs}))
    monkeypatch.setattr(st, "QUARANTINE_PATH", q)


def test_curfew_wake_never_lifts_a_security_quarantine(monkeypatch, tmp_path):
    """5. A curfew wake / ledger sweep must not unpause a quarantined MAC."""
    _quarantine(tmp_path, monkeypatch, ["aa:bb:cc:dd:ee:77"])
    inner = []

    async def fake_inner(session, mac, reason="wake"):
        inner.append(mac)
        return {"success": True, "verified": True}

    monkeypatch.setattr(st, "_unblock_mac_inner", fake_inner)
    monkeypatch.setattr(st, "_paused_ledger_clear", lambda mac: None)
    kept = asyncio.run(st._unblock_mac(None, "AA:BB:CC:DD:EE:77", "jordan personal wake"))
    freed = asyncio.run(st._unblock_mac(None, "AA:BB:CC:DD:EE:78", "jordan personal wake"))
    assert inner == ["AA:BB:CC:DD:EE:78"]          # the quarantined MAC never reached the box
    assert kept.get("kept_quarantined") is True
    assert st._unblock_landed(kept)                # curfew state clears; no retry storm
    assert "kept_quarantined" not in freed


@pytest.mark.parametrize("content", [None, "not json", "[]"])
def test_quarantine_file_missing_or_bad_means_none(monkeypatch, tmp_path, content):
    q = tmp_path / "quarantine.json"
    if content is not None:
        q.write_text(content)
    monkeypatch.setattr(st, "QUARANTINE_PATH", q)
    assert st._quarantined_macs() == {}


def test_presence_false_does_not_touch_enforcement():
    """Opting out of presence must NOT opt the laptop out of the curfew."""
    info = {
        "role": "child",
        "enforce_personal": "macpause",
        "personal_devices": [{"name": "Laptop", "mac": "aa:bb:cc:dd:ee:20", "presence": False}],
    }
    assert "AA:BB:CC:DD:EE:20" in st._personal_enforce_macs(info, member="kid")
