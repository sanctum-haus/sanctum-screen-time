"""Unit tests for columbo's DHCP-hostname screens pass (deployed copy).

Loaded via importlib from deployed/columbo-phonebook.py; sh() and the
devices.yaml reader are monkeypatched so no network or box is involved.
"""
from __future__ import annotations

import importlib.util
import json
import time
import types
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "columbo_pb", Path(__file__).parent.parent / "deployed" / "columbo-phonebook.py")
pb = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pb)

XBOX = "2c:54:91:00:0a:12"
ROT = "aa:bb:cc:00:0a:e0"

LEASE = "1784390000 {mac} 192.0.2.147 {host} 01:xx\n"


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(pb, "screen_patterns", lambda: {"xbox_one": ["xboxone"]})
    monkeypatch.setattr(pb, "protected_macs", lambda book: set())
    notes = []
    monkeypatch.setattr(pb, "notify_screen", lambda t, m: notes.append((t, m)))
    def leases(text):
        monkeypatch.setattr(pb, "sh", lambda *a, **k: types.SimpleNamespace(stdout=text))
    return types.SimpleNamespace(leases=leases, notes=notes)


def test_first_pin(env):
    env.leases(LEASE.format(mac=XBOX, host="XboxOne"))
    book = {}
    hits = pb.screen_pass(book)
    assert hits == [("xbox_one", XBOX, "XboxOne")]
    assert book["_screens"]["xbox_one"]["mac"] == XBOX
    assert any("first pin" in m for _, m in env.notes)


def test_rotation_demotes_with_fresh_last_seen(env):
    book = {"_screens": {"xbox_one": {
        "mac": XBOX, "hostname": "XboxOne",
        "last_confirmed": time.time() - 20 * 86400,  # console away 20 days
        "prev": []}}}
    env.leases(LEASE.format(mac=ROT, host="XboxOne"))
    pb.screen_pass(book)
    rec = book["_screens"]["xbox_one"]
    assert rec["mac"] == ROT
    prevs = [q["mac"] for q in rec["prev"]]
    assert XBOX in prevs, "demoted MAC must survive horizon pruning THIS pass"


def test_multi_lease_keeps_current_stable(env):
    book = {"_screens": {"xbox_one": {
        "mac": XBOX, "hostname": "XboxOne", "last_confirmed": time.time(), "prev": []}}}
    env.leases(LEASE.format(mac=ROT, host="XboxOne") + LEASE.format(mac=XBOX, host="XboxOne"))
    pb.screen_pass(book)
    rec = book["_screens"]["xbox_one"]
    assert rec["mac"] == XBOX, "current pin must not flip while its lease is live"
    assert ROT in [q["mac"] for q in rec["prev"]], "other live MAC still enforceable"
    assert not any("re-pinned" in m for _, m in env.notes), "no rotation spam"


def test_dhcpv6_iaid_line_skipped(env):
    env.leases("1784390000 00:03:00:00:0a:10:91:5c:b9:cb 192.0.2.147 XboxOne *\n")
    book = {}
    assert pb.screen_pass(book) == []


def test_collision_refused(env, monkeypatch):
    monkeypatch.setattr(pb, "protected_macs", lambda book: {XBOX})
    env.leases(LEASE.format(mac=XBOX, host="XboxOne"))
    book = {}
    pb.screen_pass(book)
    assert not (book.get("_screens", {}).get("xbox_one", {}).get("mac"))
    assert any("collision" in t.lower() or "collision" in m.lower() for t, m in env.notes)


def test_rotation_notify_throttled(env):
    book = {}
    env.leases(LEASE.format(mac=XBOX, host="XboxOne"))
    pb.screen_pass(book)
    n = len(env.notes)
    pb.screen_pass(book)  # same pass again, same MAC
    assert len(env.notes) == n, "re-notify within throttle window is spam"


def test_corrupt_book_aborts_sample(tmp_path, monkeypatch):
    bad = tmp_path / "phonebook.json"
    bad.write_text("{corrupt")
    monkeypatch.setattr(pb, "BOOK", str(bad))
    assert pb.load_book() is None
    # save must never have happened: file content unchanged
    assert bad.read_text() == "{corrupt"
