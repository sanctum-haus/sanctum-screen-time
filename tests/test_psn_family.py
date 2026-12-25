"""PlayStation Family playtime is a read. Zero means blocked, not unlimited."""

import os
import stat

import psn_family
import screen_time as st


def test_zero_limit_is_blocked():
    row = psn_family.assess(
        today_limit_seconds=0,
        used_today_seconds=0,
        on_limit_reached="FORCE_LOGOUT",
        window_start_minutes=0,
        window_end_minutes=1440,
        now_minutes=14 * 60,
    )
    assert row["blocked"] is True
    assert row["reason"] == "zero_limit"
    assert row["remaining_seconds"] == 0


def test_unrestricted_when_no_limit_row():
    row = psn_family.assess(
        today_limit_seconds=None,
        used_today_seconds=0,
        on_limit_reached="",
        window_start_minutes=None,
        window_end_minutes=None,
        now_minutes=14 * 60,
    )
    assert row["blocked"] is False
    assert row["reason"] == "unrestricted"
    assert row["remaining_seconds"] is None


def test_logout_when_the_allowance_is_used():
    row = psn_family.assess(
        today_limit_seconds=3600,
        used_today_seconds=3600,
        on_limit_reached="FORCE_LOGOUT",
        window_start_minutes=0,
        window_end_minutes=1440,
        now_minutes=15 * 60,
    )
    assert row["blocked"] is True
    assert row["reason"] == "limit_reached_logout"


def test_notify_only_does_not_count_as_a_lock():
    row = psn_family.assess(
        today_limit_seconds=3600,
        used_today_seconds=4000,
        on_limit_reached="NOTIFY_ONLY",
        window_start_minutes=0,
        window_end_minutes=1440,
        now_minutes=15 * 60,
    )
    assert row["blocked"] is False
    assert row["reason"] == "limit_reached_notify_only"


def test_outside_the_playable_window_is_blocked():
    row = psn_family.assess(
        today_limit_seconds=7200,
        used_today_seconds=0,
        on_limit_reached="FORCE_LOGOUT",
        window_start_minutes=16 * 60,
        window_end_minutes=21 * 60,
        now_minutes=14 * 60,
    )
    assert row["blocked"] is True
    assert row["reason"] == "outside_window"
    assert row["inside_window"] is False


def test_inside_the_window_with_time_left_is_open():
    row = psn_family.assess(
        today_limit_seconds=7200,
        used_today_seconds=60,
        on_limit_reached="FORCE_LOGOUT",
        window_start_minutes=10 * 60,
        window_end_minutes=23 * 60,
        now_minutes=14 * 60,
    )
    assert row["blocked"] is False
    assert row["reason"] == "within_limit"
    assert row["remaining_seconds"] == 7140


def test_state_npsso_is_the_one_the_engine_can_delete(tmp_path, monkeypatch):
    state = tmp_path / "state" / "psn-family-npsso"
    secret = tmp_path / "secrets" / "psn-family-npsso"
    state.parent.mkdir()
    secret.parent.mkdir()
    state.write_text("from-state\n")
    secret.write_text("from-secrets\n")
    os.chmod(state, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP)
    os.chmod(secret, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP)
    monkeypatch.setattr(psn_family, "NPSSO_CANDIDATES", (state, secret))
    path, value = psn_family._pending_npsso()
    assert path == state
    assert value == "from-state"


def test_one_child_is_the_ps5_verdict():
    summary = psn_family.summarize(
        [{"display_name": "Jordan", "online_id": "jordan", "blocked": True, "reason": "zero_limit"}],
        None,
    )
    assert summary["blocked"] is True
    assert summary["reason"] == "zero_limit"
    assert summary["child"] == "Jordan"


def test_two_children_need_a_name():
    summary = psn_family.summarize(
        [
            {"display_name": "Jordan", "online_id": "a", "blocked": True, "reason": "zero_limit"},
            {"display_name": "Sam", "online_id": "s", "blocked": False, "reason": "within_limit"},
        ],
        None,
    )
    assert summary["blocked"] is None
    assert summary["reason"] == "multiple_children"


def test_named_child_is_selected():
    summary = psn_family.summarize(
        [
            {"display_name": "Jordan", "online_id": "a", "blocked": False, "reason": "within_limit"},
            {"display_name": "Sam", "online_id": "s", "blocked": True, "reason": "zero_limit"},
        ],
        "sam",
    )
    assert summary["child"] == "Sam"
    assert summary["blocked"] is True


def test_ps5_screen_carries_the_read(tmp_path):
    assert psn_family.screen_tracks_psn("ps5", {})
    assert psn_family.screen_tracks_psn("other", {"name": "PS5-0A0B0C (Jordan)"})
    assert not psn_family.screen_tracks_psn("xbox_one", {"name": "Xbox One (shared)"})
    world = tmp_path / "open"
    world.write_text("x")
    os.chmod(world, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
    assert psn_family._secret_mode_ok(world) is False
    tight = tmp_path / "tight"
    tight.write_text("x")
    os.chmod(tight, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP)
    assert psn_family._secret_mode_ok(tight) is True


def test_status_route_is_registered():
    import inspect
    src = inspect.getsource(st.register_screen_routes)
    assert '"/screen/psn"' in src
    assert '"/screen/nintendo"' in src
    assert '"/screen/xbox"' in src
    assert st.handle_screen_psn is not None
    assert st.handle_screen_nintendo is not None
    assert st.handle_screen_xbox is not None


def test_write_methods_are_refused():
    import asyncio
    from psnfamily import OhanaClient

    async def run():
        client = OhanaClient()
        psn_family._refuse_writes(client)
        try:
            client.set_daily_limit("child", 0)
        except psn_family.PsnFamilyWriteDisabled:
            return True
        finally:
            await client.close()
        return False

    assert asyncio.run(run()) is True


def test_plan_holiday_window_widens_weekday_and_skips_after_curfew():
    from datetime import datetime

    status = {
        "configured": True,
        "error": None,
        "reason": "outside_window",
        "window_start_minutes": 15 * 60,
        "window_end_minutes": 20 * 60 + 30,
    }
    # A holiday Monday, 10:59 -> widens 15:00-20:30 to 08:30-22:15
    plan = psn_family.plan_holiday_window(
        status, datetime(2020, 12, 21, 10, 59), 8 * 60 + 30, 22 * 60 + 15
    )
    assert plan["status"] == "holiday"
    assert plan["weekday"] == 0
    assert plan["window_start_minutes"] == 510
    assert plan["window_end_minutes"] == 1335
    assert plan["original_start"] == 900
    assert plan["original_end"] == 1230
    assert plan["restore_at"] == "2020-12-21T22:15:00"

    # Idempotent when Sony already holds the holiday hours
    already = dict(status, window_start_minutes=510, window_end_minutes=1335)
    skip_open = psn_family.plan_holiday_window(
        already, datetime(2020, 12, 21, 12, 0), 510, 1335
    )
    assert skip_open["status"] == "skipped"
    assert skip_open["reason"] == "already_open"

    # Never re-opens after the curfew
    skip_past = psn_family.plan_holiday_window(
        status, datetime(2020, 12, 21, 22, 35), 510, 1335
    )
    assert skip_past["status"] == "skipped"
    assert skip_past["reason"] == "past_window"


def test_sync_holiday_window_write_restore_and_respects_parent_lock(tmp_path, monkeypatch):
    import asyncio
    import json
    from datetime import datetime

    restore_path = tmp_path / "psn-window-restore.json"
    monkeypatch.setattr(psn_family, "WINDOW_RESTORE_PATH", restore_path)

    class Day:
        def __init__(self, start, end):
            self.window_start_minutes = start
            self.window_end_minutes = end

    class Playtime:
        def __init__(self):
            self.utc_offset_minutes = -300
            self.weekly_schedule = [Day(900, 1230) for _ in range(7)]

    class Identity:
        account_id = "child-1"
        display_name = "Jordan Mercer"
        online_id = "example-player"

    class Member:
        identity = Identity()

    playtime = Playtime()
    writes = []

    class Client:
        tokens = None

        async def get_children(self):
            return [Member()]

        async def get_playtime(self, account_id):
            return playtime

        async def close(self):
            pass

    async def write(_client, _member, weekday, start, end):
        writes.append((weekday, start, end))
        playtime.weekly_schedule[weekday] = Day(start, end)
        return True

    monkeypatch.setattr(psn_family, "_write_one_day_window", write)

    async def opener():
        return Client(), None

    # 1. A holiday morning widens the hours of Monday
    now = datetime(2020, 12, 21, 10, 59)
    res = asyncio.run(psn_family.sync_holiday_window(510, 1335, opener=opener, now=now))
    assert res["status"] == "holiday"
    assert writes == [(0, 510, 1335)]
    saved = json.loads(restore_path.read_text())
    assert saved["kind"] == "holiday"
    assert saved["original_start"] == 900
    assert saved["original_end"] == 1230
    assert saved["restore_at"] == "2020-12-21T22:15:00"

    # 2. A parent lock keeps the original hours and blocks the holiday re-open
    lock_res = asyncio.run(
        psn_family.lock_today_window(datetime(2020, 12, 22, 10, 0), opener=opener, now=datetime(2020, 12, 21, 14, 20))
    )
    assert lock_res["status"] == "locked"
    assert lock_res["original_start"] == 900
    assert lock_res["original_end"] == 1230
    locked_skip = asyncio.run(
        psn_family.sync_holiday_window(510, 1335, opener=opener, now=datetime(2020, 12, 21, 14, 30))
    )
    assert locked_skip["status"] == "skipped"
    assert locked_skip["reason"] == "locked"

    # 3. After the parent lock ends, the holiday hours hold until 22:15 and then go back
    asyncio.run(psn_family.restore_now(opener=opener, now=datetime(2020, 12, 21, 15, 0), only_kind="lock"))
    res2 = asyncio.run(psn_family.sync_holiday_window(510, 1335, opener=opener, now=datetime(2020, 12, 21, 15, 5)))
    assert res2["status"] == "holiday"
    restored = asyncio.run(psn_family.restore_if_due(now=datetime(2020, 12, 21, 22, 15), opener=opener))
    assert restored["status"] == "restored"
    assert not restore_path.exists()
    assert playtime.weekly_schedule[0].window_start_minutes == 900
    assert playtime.weekly_schedule[0].window_end_minutes == 1230


def test_screen_time_psn_holiday_window_matrix(tmp_path, monkeypatch):
    from datetime import datetime
    import sqlite3
    import holds

    db_path = tmp_path / "usage.db"
    conn = sqlite3.connect(str(db_path))
    holds.init_schema(conn)
    conn.close()

    monkeypatch.setattr(st, "DB_PATH", db_path)
    monkeypatch.setattr(st, "_blocked_screens", set())
    monkeypatch.setattr(st, "_config", {
        "family": {"jordan": {"role": "child"}},
        "screens": {
            "ps5": {
                "name": "PS5-0A0B0C (Jordan)",
                "schedule": {
                    "weekday": {"curfew": "20:30", "wake": "15:00"},
                    "weekend": {"curfew": "22:15", "wake": "08:30"},
                    "holiday": {"curfew": "22:15", "wake": "08:30"},
                    "friday": {"curfew": "22:15", "wake": "15:00"},
                    "saturday": {"curfew": "22:15", "wake": "08:30"},
                    "sunday": {"curfew": "20:30", "wake": "08:30"},
                },
            }
        },
    })
    monkeypatch.setattr(st, "_holidays", {
        "holidays": [
            {"name": "Congé de Noël", "start": "2020-12-21", "end": "2021-01-01"},
            {"name": "Journée pédagogique", "start": "2026-11-09", "end": "2026-11-09"},
        ],
        "custom": [],
    })

    # The first Monday of the holidays: holiday hours and the weekend limit
    assert st._psn_holiday_window(datetime(2020, 12, 21, 10, 59)) == (510, 1335, True)
    # 1 free Monday with school on Tuesday: an early start, the weekday curfew
    assert st._psn_holiday_window(datetime(2026, 11, 9, 11, 0)) == (510, 1230, True)
    # The Sunday before the holidays: holiday hours, Sunday has its own limit
    assert st._psn_holiday_window(datetime(2020, 12, 20, 19, 0)) == (510, 1335, False)
    # Monday Jan 4 school resumes: None
    assert st._psn_holiday_window(datetime(2021, 1, 4, 10, 30)) is None
    # Active manual hold on ps5: None (fail-closed)
    conn = sqlite3.connect(str(db_path))
    holds.put_hold(
        conn,
        holds.Hold(
            target="ps5",
            kind="manual",
            reason="parent",
            created_by="morgan",
            created_at="2020-12-28T10:00:00",
            expires_at="2020-12-28T18:00:00",
        ),
    )
    conn.close()
    assert st._psn_holiday_window(datetime(2020, 12, 28, 10, 59)) is None


def test_sync_holiday_window_applies_the_weekend_limit_and_restores_it(tmp_path, monkeypatch):
    import asyncio
    import json
    from datetime import datetime

    restore_path = tmp_path / "psn-window-restore.json"
    monkeypatch.setattr(psn_family, "WINDOW_RESTORE_PATH", restore_path)

    class Day:
        def __init__(self, start, end, dur):
            self.window_start_minutes = start
            self.window_end_minutes = end
            self.duration_seconds = dur

    class Playtime:
        def __init__(self):
            self.utc_offset_minutes = -300
            # Mon-Fri: 1 h 30 (5400 s); Sat-Sun: 3 h (10800 s)
            self.weekly_schedule = [
                Day(900, 1230, 5400),
                Day(900, 1230, 5400),
                Day(900, 1230, 5400),
                Day(900, 1230, 5400),
                Day(900, 1320, 5400),
                Day(510, 1320, 10800),
                Day(510, 1230, 10800),
            ]

    class Identity:
        account_id = "child-1"
        display_name = "Jordan Mercer"
        online_id = "example-player"

    class Member:
        identity = Identity()

    playtime = Playtime()
    writes = []

    class Client:
        tokens = None

        async def get_children(self):
            return [Member()]

        async def get_playtime(self, account_id):
            return playtime

        async def close(self):
            pass

    async def write(_client, _member, weekday, start, end, *, duration_seconds=None):
        writes.append((weekday, start, end, duration_seconds))
        old_dur = playtime.weekly_schedule[weekday].duration_seconds
        playtime.weekly_schedule[weekday] = Day(
            start, end, old_dur if duration_seconds is None else duration_seconds
        )
        return True

    monkeypatch.setattr(psn_family, "_write_one_day_window", write)

    async def opener():
        return Client(), None

    # 1. A holiday Monday widens the hours and raises the daily limit
    now = datetime(2020, 12, 21, 11, 15)
    res = asyncio.run(
        psn_family.sync_holiday_window(510, 1335, use_weekend_limit=True, opener=opener, now=now)
    )
    assert res["status"] == "holiday"
    assert res["window_start_minutes"] == 510
    assert res["window_end_minutes"] == 1335
    assert res["duration_seconds"] == 10800
    assert res["original_limit_seconds"] == 5400
    assert writes[-1] == (0, 510, 1335, 10800)
    saved = json.loads(restore_path.read_text())
    assert saved["original_limit_seconds"] == 5400
    assert saved["target_limit_seconds"] == 10800

    # 2. A repeated poll changes nothing
    skip = asyncio.run(
        psn_family.sync_holiday_window(510, 1335, use_weekend_limit=True, opener=opener, now=datetime(2020, 12, 21, 12, 0))
    )
    assert skip["status"] == "skipped"
    assert skip["reason"] == "already_open"

    # 3. A parent lock on a holiday keeps the original limit
    lock_res = asyncio.run(
        psn_family.lock_today_window(datetime(2020, 12, 22, 10, 0), opener=opener, now=datetime(2020, 12, 21, 14, 0))
    )
    assert lock_res["status"] == "locked"
    assert json.loads(restore_path.read_text())["original_limit_seconds"] == 5400

    # 4. At the restore, Monday gets its own hours and its own limit back
    restored = asyncio.run(
        psn_family.restore_if_due(now=datetime(2020, 12, 22, 0, 10), opener=opener)
    )
    assert restored["status"] == "restored"
    assert not restore_path.exists()
    assert playtime.weekly_schedule[0].window_start_minutes == 900
    assert playtime.weekly_schedule[0].window_end_minutes == 1230
    assert playtime.weekly_schedule[0].duration_seconds == 5400
