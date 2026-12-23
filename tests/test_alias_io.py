"""The alias table is read from memory, not from the disk for each question.

One tick of the engine used to open usage.db thousands of times, only to read
device names. Each open and close of a WAL database makes and deletes 2 side files,
so the worker wrote several MB per second to the SSD, day and night.

Every test here uses `patched_module`: it is the fixture that moves DB_PATH to a
temporary file. A test without it could open the live usage.db.
"""
import sqlite3

MAC = "02:00:00:00:11:01"


def _count_opens(st, monkeypatch):
    real, opens = sqlite3.connect, []
    monkeypatch.setattr(
        st.sqlite3, "connect",
        lambda *a, **k: (opens.append(1), real(*a, **k))[1],
    )
    return opens


def _sql(st, statement, args=()):
    db = sqlite3.connect(str(st.DB_PATH))
    db.execute(statement, args)
    db.commit()
    db.close()


def _later(st, monkeypatch, seconds):
    now = st.time.monotonic() + seconds
    monkeypatch.setattr(st.time, "monotonic", lambda: now)


def test_a_host_scan_does_not_open_the_database_per_mac(patched_module, monkeypatch):
    st = patched_module
    st._aliases_for_mac(MAC)
    opens = _count_opens(st, monkeypatch)
    for i in range(50):
        st._screens_matching_identity(mac=f"02:00:00:00:00:{i:02X}", hostname=f"Laptop {i}")
    assert len(opens) <= 1


def test_the_same_alias_is_written_once_and_seen_at_once(patched_module, monkeypatch):
    st = patched_module
    assert st._aliases_for_mac(MAC) == []
    st._remember_alias(MAC, "Den Room")
    assert st._aliases_for_mac(MAC) == ["Den Room"]
    opens = _count_opens(st, monkeypatch)
    for _ in range(20):
        st._remember_alias(MAC, "Den Room")
    assert opens == []


def test_a_second_alias_of_the_same_mac_is_seen_at_once(patched_module):
    st = patched_module
    st._remember_alias(MAC, "Den Room")
    assert st._aliases_for_mac(MAC) == ["Den Room"]
    st._remember_alias(MAC, "Attic")
    assert st._aliases_for_mac(MAC) == ["Attic", "Den Room"]


def test_a_row_added_by_hand_is_seen_after_5_minutes(patched_module, monkeypatch):
    st = patched_module
    assert st._aliases_for_mac(MAC) == []
    _sql(st, "INSERT INTO device_aliases VALUES (?,?,?,?)", (MAC, "By Hand", "x", "x"))
    _later(st, monkeypatch, st._ALIAS_CACHE_S + 1)
    assert st._aliases_for_mac(MAC) == ["By Hand"]


def test_a_row_that_disappeared_is_written_back(patched_module, monkeypatch):
    st = patched_module
    st._remember_alias(MAC, "Den Room")
    _sql(st, "DELETE FROM device_aliases")
    _later(st, monkeypatch, st._ALIAS_CACHE_S + 1)
    st._remember_alias(MAC, "Den Room")
    assert st._aliases_for_mac(MAC) == ["Den Room"]


def test_last_seen_still_moves_once_an_hour(patched_module, monkeypatch):
    st = patched_module
    st._remember_alias(MAC, "Den Room")
    _sql(st, "UPDATE device_aliases SET last_seen='old'")
    _later(st, monkeypatch, st._ALIAS_REWRITE_S + 1)
    st._remember_alias(MAC, "Den Room")
    db = sqlite3.connect(str(st.DB_PATH))
    last_seen = db.execute("SELECT last_seen FROM device_aliases").fetchone()[0]
    db.close()
    assert last_seen != "old"


def test_an_unreadable_database_gives_no_alias_and_is_asked_again(patched_module, monkeypatch):
    st = patched_module
    real = sqlite3.connect

    def broken(*a, **k):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(st.sqlite3, "connect", broken)
    assert st._aliases_for_mac(MAC) == []
    monkeypatch.setattr(st.sqlite3, "connect", real)
    _sql(st, "CREATE TABLE IF NOT EXISTS device_aliases (mac TEXT NOT NULL, alias TEXT NOT NULL, "
             "first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, PRIMARY KEY (mac, alias))")
    _sql(st, "INSERT INTO device_aliases VALUES (?,?,?,?)", (MAC, "Den Room", "x", "x"))
    assert st._aliases_for_mac(MAC) == ["Den Room"]
