"""Discovery-registry restart survival + self-block protection.

2026-06-09 22:00 incident: restarting force-flow wiped the in-memory
`_discovered_devices`/`_known_macs` registry (discovery_log was WRITTEN on
every discovery but never READ back). With a child curfew active, the
unknown-device auto-pause then re-discovered the ENTIRE house as "new" and
mac-paused 17 infrastructure devices — Sonos rooms, the printer, an Apple
Watch, and the Mac Mini RUNNING SANCTUM ITSELF — paging critical for each.

Contracts pinned here:
  1. `_load_discovered_devices()` restores previously-discovered MACs from
     discovery_log into _known_macs/_discovered_devices at startup, so a
     restart can never re-classify an established device as new.
  2. The enforcement host's own MACs are UNBLOCKABLE: `_block_mac` refuses
     (no bridge call) — blocking yourself severs Sanctum from the box and is
     unrecoverable remotely. Defense in depth at the choke point.

Runs standalone (`python3 test_discovery_persistence.py`) AND under pytest.
"""
import asyncio
import os
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path

import screen_time as st


def _temp_db():
    fd, path = tempfile.mkstemp(prefix="sst-usage-", suffix=".db")
    os.close(fd)
    os.unlink(path)
    return Path(path)


def _seed_discovery(db_path, macs):
    db = sqlite3.connect(str(db_path))
    db.execute("""CREATE TABLE IF NOT EXISTS discovery_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TEXT NOT NULL, mac TEXT, name TEXT, category TEXT,
        manufacturer TEXT, auto_action TEXT)""")
    for mac in macs:
        db.execute(
            "INSERT INTO discovery_log (timestamp, mac, name, category, manufacturer, auto_action) "
            "VALUES (?,?,?,?,?,?)",
            (datetime.now().isoformat(), mac, "Sonos Living Room", "unknown",
             "Unknown", "alert"),
        )
    db.commit()
    db.close()


def test_load_discovered_devices_restores_known_macs():
    """A MAC discovered before a restart must be known after startup load."""
    db_path = _temp_db()
    orig_db, orig_known, orig_disc = st.DB_PATH, set(st._known_macs), dict(st._discovered_devices)
    try:
        st.DB_PATH = db_path
        _seed_discovery(db_path, ["48:A6:B8:00:0A:30", "F4:4E:B4:00:0A:10"])
        st._known_macs = set()
        st._discovered_devices = {}
        st._load_discovered_devices()
        assert "48:A6:B8:00:0A:30" in st._known_macs, (
            "restart amnesia: previously-discovered MAC unknown after load")
        assert "F4:4E:B4:00:0A:10" in st._known_macs
        assert "48:A6:B8:00:0A:30" in st._discovered_devices
    finally:
        st.DB_PATH = orig_db
        st._known_macs = orig_known
        st._discovered_devices = orig_disc
        db_path.unlink(missing_ok=True)


def test_load_discovered_devices_missing_db_is_quiet():
    """First boot (no DB yet) must not raise."""
    orig_db, orig_known = st.DB_PATH, set(st._known_macs)
    try:
        st.DB_PATH = Path("/nonexistent/nope/usage.db")
        st._load_discovered_devices()  # must not raise
    finally:
        st.DB_PATH = orig_db
        st._known_macs = orig_known


def test_self_macs_resolved_nonempty_and_uppercase():
    """The enforcement host has at least one interface MAC, normalized."""
    macs = st._resolve_self_macs()
    assert isinstance(macs, frozenset)  # immutable, same pattern as _SELF_IPS
    assert macs, "expected at least one interface MAC on the host"
    for m in macs:
        assert m == m.upper() and len(m) == 17, f"bad MAC normalization: {m!r}"


def test_block_mac_refuses_self():
    """Blocking the host running enforcement must be refused BEFORE any
    bridge call — self-block severs Sanctum from the box (2026-06-09 22:00:
    the auto-pause sweep paused the Mac Mini itself)."""
    async def scenario():
        calls = []

        async def fake_post(session, path, data=None):
            calls.append(path)
            return {"success": True, "verified": True}

        orig_post, orig_self = st._bridge_post, st._SELF_MACS
        try:
            st._bridge_post = fake_post
            st._SELF_MACS = {"D0:11:E5:00:0A:10"}
            res = await st._block_mac(None, "D0:11:E5:00:0A:10", reason="test")
            assert res is None, "self-block must be refused"
            assert calls == [], f"self-block must never reach the bridge: {calls}"
            # A non-self MAC still flows through.
            res2 = await st._block_mac(None, "AA:BB:CC:DD:EE:99", reason="test")
            assert res2 is not None
            assert calls, "non-self MAC must reach the bridge"
        finally:
            st._bridge_post = orig_post
            st._SELF_MACS = orig_self
    asyncio.run(scenario())


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"{len(fns)} tests passed")
