"""The suite never writes the live tree.

tests/conftest.py rebinds _DRIFT_STATE_PATH to the sandbox and wraps
_atomic_write_text so that a destination inside the real ~/.sanctum is refused
before a byte is written. A test that wrote the live drift_state.json as another
user would stop the program from reading it at its next start. These tests pin
both halves.
"""
import os
from pathlib import Path

import pytest

import screen_time as st

LIVE = Path.home() / ".sanctum"


def _take_refusals(n):
    """Remove the refusals a test caused on purpose, so the autouse check stays green."""
    refused = st._atomic_write_text.refused
    got = refused[n:]
    del refused[n:]
    return got


def test_drift_state_path_is_not_the_live_file():
    p = Path(st._DRIFT_STATE_PATH).absolute()
    assert p != LIVE / "force-flow" / "drift_state.json"
    assert LIVE not in p.parents


def test_writer_refuses_the_live_tree_and_writes_nothing():
    probe = LIVE / "force-flow" / ".hermetic-probe-never-written"
    n = len(st._atomic_write_text.refused)
    with pytest.raises(PermissionError):
        st._atomic_write_text(probe, "x")
    assert _take_refusals(n) == [str(probe)]
    assert not probe.exists()


def test_writer_refuses_a_symlink_into_the_live_tree(tmp_path):
    link = tmp_path / "looks-local"
    os.symlink(LIVE / "force-flow", link)
    target = link / ".hermetic-probe-never-written"
    n = len(st._atomic_write_text.refused)
    with pytest.raises(PermissionError):
        st._atomic_write_text(target, "x")
    assert _take_refusals(n) == [str(target)]
    assert not (LIVE / "force-flow" / ".hermetic-probe-never-written").exists()


def test_writer_still_writes_a_tmp_path(tmp_path):
    target = tmp_path / "ok.json"
    st._atomic_write_text(target, "{}")
    assert target.read_text() == "{}"
    assert oct(target.stat().st_mode & 0o777) == "0o600"


def test_drift_save_lands_in_the_sandbox(patched_module):
    mod = patched_module
    mod._drift_state = {"ns:hermetic": {"since": None, "alarm_sent": False, "escalated": False}}
    n = len(mod._atomic_write_text.refused)
    mod._drift_state_save()
    assert mod._atomic_write_text.refused[n:] == []
    assert '"ns:hermetic"' in Path(mod._DRIFT_STATE_PATH).read_text()
