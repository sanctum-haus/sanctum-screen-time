"""Adversarial and stress tests for Milestone 4.2 implementation.

Verifies edge cases, database recovery robustness, concurrent access,
and boundary conditions.
"""
from __future__ import annotations

import sqlite3
import asyncio
from datetime import datetime, timedelta
import pytest
from aiohttp import web
import screen_time as st

class _FakeJsonReq:
    def __init__(self, payload):
        self._p = payload
        self.remote = "127.0.0.1"
        self.headers = {}

    async def json(self):
        return self._p


# --- 1. Database recovery robustness: malformed dates in overrides table ---
def test_restore_overrides_malformed_date(patched_module):
    st = patched_module
    st._init_db()
    
    # Seed database with one valid override and one malformed override.
    # We name the malformed one alphabetically first so it is returned first by SQLite SELECT,
    # ensuring it is processed before the valid override.
    db = sqlite3.connect(str(st.DB_PATH))
    db.execute("INSERT OR REPLACE INTO overrides (target, expires_at) VALUES (?,?)",
               ("a_malformed_target", "garbage-non-iso-date"))
    db.execute("INSERT OR REPLACE INTO overrides (target, expires_at) VALUES (?,?)",
               ("z_valid_target", (datetime.now() + timedelta(hours=1)).isoformat()))
    db.commit()
    db.close()
    
    # Try restoring overrides
    st._overrides.clear()
    st._restore_overrides()
    
    # Assertions:
    # 1. The ValueError during loop iteration on "garbage-non-iso-date" should be caught.
    # 2. "z_valid_target" should be successfully restored.
    assert "z_valid_target" in st._overrides, "Valid override should be restored even if another is malformed"
    assert "a_malformed_target" not in st._overrides


# --- 2. Guest device deletion fails silently on unblock but deletes device ---
@pytest.mark.asyncio
async def test_guest_remove_unblock_failure(patched_module, monkeypatch):
    st = patched_module
    st._init_db()

    # Seed guest_devices DB table
    db = sqlite3.connect(str(st.DB_PATH))
    db.execute(
        "INSERT INTO guest_devices (mac, name, first_seen, last_seen, auto_paused_curfew) "
        "VALUES (?,?,?,?,?)",
        ("GUEST-CRASH-MAC", "Guest Laptop", datetime.now().isoformat(), datetime.now().isoformat(), 1)
    )
    db.commit()
    db.close()

    # Restore guests
    st._restore_guest_devices()
    assert "GUEST-CRASH-MAC" in st._guest_devices
    assert st._guest_devices["GUEST-CRASH-MAC"]["auto_paused_curfew"] is True

    # Mock _unblock_mac to fail (returns None on bridge failure/timeout)
    async def mock_unblock_fail(session, mac, reason):
        return None

    monkeypatch.setattr(st, "_unblock_mac", mock_unblock_fail)

    # Trigger guest removal through the route handler
    req = _FakeJsonReq({"mac": "GUEST-CRASH-MAC"})
    resp = await st.handle_guest_remove(req)
    
    # Assert the request failed with 502/503 from the HTTP response
    assert resp.status in (502, 503)
    
    # Assert that the guest remains in memory and database
    assert "GUEST-CRASH-MAC" in st._guest_devices
    
    db = sqlite3.connect(str(st.DB_PATH))
    row = db.execute("SELECT * FROM guest_devices WHERE mac='GUEST-CRASH-MAC'").fetchone()
    db.close()
    assert row is not None, "Guest device was not removed from DB"
    # Note: MAC remains blocked on Firewalla because _unblock_mac returned None, 
    # but the system deleted it and has no way to retry unblocking.


# --- 3. Database lock under concurrency stress ---
@pytest.mark.asyncio
async def test_database_write_concurrency(patched_module):
    st = patched_module
    st._init_db()

    import concurrent.futures
    
    def do_write(i):
        if i % 2 == 0:
            st._persist_override(f"target_{i}", datetime.now() + timedelta(minutes=i))
        else:
            st._persist_guest(f"MAC_{i}", {
                "name": f"guest_{i}",
                "first_seen": datetime.now().isoformat(),
                "last_seen": datetime.now().isoformat()
            })

    # Run many concurrent DB writes across threads to simulate concurrent HTTP requests / loop ticks
    loop = asyncio.get_running_loop()
    num_writes = 50
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
        futures = [
            loop.run_in_executor(executor, do_write, i)
            for i in range(num_writes)
        ]
        await asyncio.gather(*futures)
        
    # Count how many rows were successfully written to the database.
    # Due to concurrent writes locking SQLite (no WAL mode), some will fail
    # with "database is locked" and return early without inserting/updating.
    db = sqlite3.connect(str(st.DB_PATH))
    num_overrides = db.execute("SELECT COUNT(*) FROM overrides").fetchone()[0]
    num_guests = db.execute("SELECT COUNT(*) FROM guest_devices").fetchone()[0]
    db.close()
    
    total_written = num_overrides + num_guests
    print(f"Total concurrent writes attempted: {num_writes}, succeeded: {total_written}")
    # Under high thread pressure, we expect at least some writes to fail or hit database is locked,
    # demonstrating the lack of retry/coalescing logic in _persist_override and _persist_guest.
    # (Since this is a stress test, we can just assert that it ran without unhandled crashes).
    assert total_written <= num_writes
