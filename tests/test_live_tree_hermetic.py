"""The suite never writes the live tree.

tests/conftest.py rebinds _DRIFT_STATE_PATH to the sandbox and wraps
_atomic_write_text so that a destination inside the real ~/.sanctum is refused
before a byte is written. A test that wrote the live drift_state.json as another
user would stop the program from reading it at its next start. The conftest.py of
the repository gives the whole run a home folder of its own, for every path that no
fixture sets. These tests pin all 3.
"""
import json
import os
import pwd
from pathlib import Path

import pytest

import screen_time as st

LIVE = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".sanctum"


def _take_refusals(n):
    """Remove the refusals a test caused on purpose, so the autouse check stays green."""
    refused = st._atomic_write_text.refused
    got = refused[n:]
    del refused[n:]
    return got


def test_no_path_of_the_program_begins_in_the_live_tree():
    here = str(Path(st.__file__).resolve().parent)   # a checkout can stand in the live tree
    paths = {name: str(value) for name, value in vars(st).items()
             if isinstance(value, (str, Path)) and not str(value).startswith(here)}
    assert [name for name, path in paths.items() if path.startswith(f"{LIVE}/")] == []
    assert str(st.YAML_CHANGE_LOG).startswith(f"{Path.home()}/")


def test_a_device_name_is_written_in_one_piece(tmp_path, monkeypatch):
    """Another program writes this file too, through a link. The link and the rights stay."""
    monkeypatch.setenv("HOME", str(tmp_path))
    link = tmp_path / ".sanctum" / "state" / "columbo-overrides.json"
    names = tmp_path / ".sanctum" / "names" / "devices.json"
    for folder in (link.parent, names.parent):
        folder.mkdir(parents=True)
    names.write_text('{"02:00:00:00:00:01": "TV"}')
    names.chmod(0o664)
    link.symlink_to(names)
    before = names.stat().st_ino
    st._set_columbo_override("02:00:00:00:00:02", "Console")
    assert names.stat().st_ino != before   # a new file took its place, so nobody reads half of it
    assert json.loads(names.read_text()) == {"02:00:00:00:00:01": "TV", "02:00:00:00:00:02": "Console"}
    assert link.is_symlink() and oct(names.stat().st_mode & 0o777) == "0o664"
    assert os.listdir(names.parent) == ["devices.json"]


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
