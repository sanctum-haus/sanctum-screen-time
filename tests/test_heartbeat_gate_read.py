"""The engine heartbeat stays 0600 (W2-S05) and still lets a secondary node's screen gate open it.

The gate opens heartbeat.json as _sanctumgate (O_RDONLY|O_NOFOLLOW, then fstat for its mtime and owner; it
never reads the content). A plain 0600 file refuses that open: on 2026-12-10 the K1 pA probe printed
GATE-PATHS-BAD heartbeat=denied and the gate's health carried heartbeat.mtime_age_s null. The engine now
adds one read-only ACL entry for each reader account that exists on the host, on the temp file before the
atomic replace, so the published file always has it. The mode bits stay 0600, so nobody else gains access,
and a host without the account (haus) runs no chmod at all.
"""
from __future__ import annotations

import getpass
import logging
import os
import pwd
import subprocess
import sys

import pytest

_REAL_RUN = subprocess.run


def _record_chmods(monkeypatch, result=None, exc=None):
    """Replace subprocess.run: /bin/chmod calls are recorded (and answered or raised); others pass through."""
    calls = []

    def fake_run(argv, *args, **kwargs):
        if list(argv)[:1] != ["/bin/chmod"]:
            return _REAL_RUN(argv, *args, **kwargs)
        calls.append(list(argv))
        if exc is not None:
            raise exc
        return result if result is not None else subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def _account(monkeypatch, exists):
    real = pwd.getpwnam

    def fake_getpwnam(name):
        if name == "_sanctumgate":
            if exists:
                return real(getpass.getuser())  # any real entry: only existence matters
            raise KeyError(name)
        return real(name)

    monkeypatch.setattr(pwd, "getpwnam", fake_getpwnam)


def _mode(p):
    return os.stat(p).st_mode & 0o777


def test_heartbeat_grants_read_to_the_gate_account_on_the_temp_file_and_stays_0600(patched_module, tmp_path, monkeypatch):
    st = patched_module
    hb = tmp_path / "heartbeat.json"
    monkeypatch.setattr(st, "HEARTBEAT_PATH", hb)
    _account(monkeypatch, exists=True)
    calls = _record_chmods(monkeypatch)

    st._emit_heartbeat()

    assert hb.is_file() and _mode(hb) == 0o600
    assert len(calls) == 1, calls
    argv = calls[0]
    assert argv[:4] == ["/bin/chmod", "-h", "+a", "user:_sanctumgate allow read"]
    target = argv[4]
    # the temp sibling, before the replace: never the published path, never another folder
    assert os.path.dirname(target) == str(tmp_path)
    assert os.path.basename(target).startswith(".heartbeat.json.")


def test_no_chmod_when_the_reader_account_is_absent(patched_module, tmp_path, monkeypatch):
    st = patched_module
    hb = tmp_path / "heartbeat.json"
    monkeypatch.setattr(st, "HEARTBEAT_PATH", hb)
    _account(monkeypatch, exists=False)
    calls = _record_chmods(monkeypatch)

    st._emit_heartbeat()

    assert calls == []
    assert hb.is_file() and _mode(hb) == 0o600


@pytest.mark.parametrize("outcome", ["exit1", "timeout", "oserror"])
def test_a_failed_grant_still_writes_the_heartbeat_and_logs_it(patched_module, tmp_path, monkeypatch, caplog, outcome):
    st = patched_module
    hb = tmp_path / "heartbeat.json"
    monkeypatch.setattr(st, "HEARTBEAT_PATH", hb)
    _account(monkeypatch, exists=True)
    if outcome == "exit1":
        calls = _record_chmods(monkeypatch, result=subprocess.CompletedProcess(["/bin/chmod"], 1, "", "chmod: Failed"))
    elif outcome == "timeout":
        calls = _record_chmods(monkeypatch, exc=subprocess.TimeoutExpired(["/bin/chmod"], 5))
    else:
        calls = _record_chmods(monkeypatch, exc=OSError("no chmod"))

    with caplog.at_level(logging.WARNING, logger="force-flow.screen-time"):
        st._emit_heartbeat()

    assert len(calls) == 1
    assert hb.is_file() and _mode(hb) == 0o600
    assert "heartbeat ACL" in caplog.text


def test_a_symlinked_heartbeat_is_still_refused_and_gets_no_grant(patched_module, tmp_path, monkeypatch):
    st = patched_module
    victim = tmp_path / "victim.txt"
    victim.write_text("precious")
    link = tmp_path / "heartbeat.json"
    link.symlink_to(victim)
    monkeypatch.setattr(st, "HEARTBEAT_PATH", link)
    _account(monkeypatch, exists=True)
    calls = _record_chmods(monkeypatch)

    st._emit_heartbeat()

    assert victim.read_text() == "precious"
    assert calls == []


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS ACLs")
def test_real_chmod_entry_survives_the_atomic_replace(patched_module, tmp_path, monkeypatch):
    """End to end with the real /bin/chmod: grant the current user (no root needed), read it back with ls -le."""
    st = patched_module
    me = getpass.getuser()
    hb = tmp_path / "heartbeat.json"
    monkeypatch.setattr(st, "HEARTBEAT_PATH", hb)
    monkeypatch.setattr(st, "HEARTBEAT_ACL_READERS", (me,))

    st._emit_heartbeat()
    st._emit_heartbeat()  # a second tick replaces the file: the new inode carries its own entry

    out = _REAL_RUN(["/bin/ls", "-le", str(hb)], capture_output=True, text=True).stdout
    assert f"user:{me} allow read" in out, out
    assert out.count("allow read") == 1, out
    assert _mode(hb) == 0o600
