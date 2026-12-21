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
    assert psn_family.screen_tracks_psn("other", {"name": "PS5-FE3A2A (Jordan)"})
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
        "window_start_minutes": 16 * 60,
        "window_end_minutes": 21 * 60 + 30,
    }
    # Monday Dec 21 (Congé de Noël), 10:59 -> widens 16:00-21:30 to 10:00-22:30
    plan = psn_family.plan_holiday_window(
        status, datetime(2026, 12, 21, 10, 59), 10 * 60, 22 * 60 + 30
    )
    assert plan["status"] == "holiday"
    assert plan["weekday"] == 0
    assert plan["window_start_minutes"] == 600
    assert plan["window_end_minutes"] == 1350
    assert plan["original_start"] == 960
    assert plan["original_end"] == 1290
    assert plan["restore_at"] == "2026-12-21T22:30:00"

    # Idempotent when Sony already holds 10:00-22:30
    already = dict(status, window_start_minutes=600, window_end_minutes=1350)
    skip_open = psn_family.plan_holiday_window(
        already, datetime(2026, 12, 21, 12, 0), 600, 1350
    )
    assert skip_open["status"] == "skipped"
    assert skip_open["reason"] == "already_open"

    # Never re-opens after curfew restore at 22:30
    skip_past = psn_family.plan_holiday_window(
        status, datetime(2026, 12, 21, 22, 35), 600, 1350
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
            self.weekly_schedule = [Day(960, 1290) for _ in range(7)]

    class Identity:
        account_id = "child-1"
        display_name = "Jordan Mercer"
        online_id = "prone-peach4"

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

    # 1. Holiday morning widens Monday 16:00-21:30 -> 10:00-22:30
    now = datetime(2026, 12, 21, 10, 59)
    res = asyncio.run(psn_family.sync_holiday_window(600, 1350, opener=opener, now=now))
    assert res["status"] == "holiday"
    assert writes == [(0, 600, 1350)]
    saved = json.loads(restore_path.read_text())
    assert saved["kind"] == "holiday"
    assert saved["original_start"] == 960
    assert saved["original_end"] == 1290
    assert saved["restore_at"] == "2026-12-21T22:30:00"

    # 2. Parent lock preserves original_start=960/end=1290 and blocks holiday re-open
    lock_res = asyncio.run(
        psn_family.lock_today_window(datetime(2026, 12, 22, 10, 0), opener=opener, now=datetime(2026, 12, 21, 14, 20))
    )
    assert lock_res["status"] == "locked"
    assert lock_res["original_start"] == 960
    assert lock_res["original_end"] == 1290
    locked_skip = asyncio.run(
        psn_family.sync_holiday_window(600, 1350, opener=opener, now=datetime(2026, 12, 21, 14, 30))
    )
    assert locked_skip["status"] == "skipped"
    assert locked_skip["reason"] == "locked"

    # 3. After parent lock releases, holiday alignment restores cleanly at 22:30
    asyncio.run(psn_family.restore_now(opener=opener, now=datetime(2026, 12, 21, 15, 0), only_kind="lock"))
    res2 = asyncio.run(psn_family.sync_holiday_window(600, 1350, opener=opener, now=datetime(2026, 12, 21, 15, 5)))
    assert res2["status"] == "holiday"
    restored = asyncio.run(psn_family.restore_if_due(now=datetime(2026, 12, 21, 22, 30), opener=opener))
    assert restored["status"] == "restored"
    assert not restore_path.exists()
    assert playtime.weekly_schedule[0].window_start_minutes == 960
    assert playtime.weekly_schedule[0].window_end_minutes == 1290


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
                "name": "PS5-FE3A2A (Jordan)",
                "schedule": {
                    "weekday": {"curfew": "21:30", "wake": "16:00"},
                    "weekend": {"curfew": "22:30", "wake": "10:00"},
                    "holiday": {"curfew": "22:30", "wake": "10:00"},
                    "friday": {"curfew": "22:30", "wake": "16:00"},
                    "saturday": {"curfew": "22:30", "wake": "10:00"},
                    "sunday": {"curfew": "21:30", "wake": "10:00"},
                },
            }
        },
    })
    monkeypatch.setattr(st, "_holidays", {
        "holidays": [
            {"name": "Congé de Noël", "start": "2026-12-21", "end": "2027-01-03"},
            {"name": "Journée pédagogique", "start": "2026-10-05", "end": "2026-10-05"},
        ],
        "custom": [],
    })

    # Congé de Noël Monday: 10:00 - 22:30 + 4h weekend limit
    assert st._psn_holiday_window(datetime(2026, 12, 21, 10, 59)) == (600, 1350, True)
    # Standalone Monday PD day (school Tuesday): 10:00 - 21:30 + 4h weekend limit
    assert st._psn_holiday_window(datetime(2026, 10, 5, 11, 0)) == (600, 1290, True)
    # Sunday night before holiday starts Monday: 10:00 - 22:30 (Sunday already 4h)
    assert st._psn_holiday_window(datetime(2026, 12, 20, 19, 0)) == (600, 1350, False)
    # Monday Jan 4 school resumes: None
    assert st._psn_holiday_window(datetime(2027, 1, 4, 10, 30)) is None
    # Active manual hold on ps5: None (fail-closed)
    conn = sqlite3.connect(str(db_path))
    holds.put_hold(
        conn,
        holds.Hold(
            target="ps5",
            kind="manual",
            reason="parent",
            created_by="dan",
            created_at="2026-12-21T10:00:00",
            expires_at="2026-12-21T18:00:00",
        ),
    )
    conn.close()
    assert st._psn_holiday_window(datetime(2026, 12, 21, 10, 59)) is None


def test_sync_holiday_window_applies_weekend_4h_limit_and_restores_2h(tmp_path, monkeypatch):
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
            # Mon-Fri: 16:00-21:30 2h (7200s); Sat-Sun: 10:00-23:00/21:30 4h (14400s)
            self.weekly_schedule = [
                Day(960, 1290, 7200),
                Day(960, 1290, 7200),
                Day(960, 1290, 7200),
                Day(960, 1290, 7200),
                Day(960, 1380, 7200),
                Day(600, 1380, 14400),
                Day(600, 1290, 14400),
            ]

    class Identity:
        account_id = "child-1"
        display_name = "Jordan Mercer"
        online_id = "prone-peach4"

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

    # 1. Holiday Monday upgrades BOTH window (10:00-22:30) and daily limit (2h -> 4h)
    now = datetime(2026, 12, 21, 11, 15)
    res = asyncio.run(
        psn_family.sync_holiday_window(600, 1350, use_weekend_limit=True, opener=opener, now=now)
    )
    assert res["status"] == "holiday"
    assert res["window_start_minutes"] == 600
    assert res["window_end_minutes"] == 1350
    assert res["duration_seconds"] == 14400
    assert res["original_limit_seconds"] == 7200
    assert writes[-1] == (0, 600, 1350, 14400)
    saved = json.loads(restore_path.read_text())
    assert saved["original_limit_seconds"] == 7200
    assert saved["target_limit_seconds"] == 14400

    # 2. Repeat poll is idempotent (already 10:00-22:30 + 4h)
    skip = asyncio.run(
        psn_family.sync_holiday_window(600, 1350, use_weekend_limit=True, opener=opener, now=datetime(2026, 12, 21, 12, 0))
    )
    assert skip["status"] == "skipped"
    assert skip["reason"] == "already_open"

    # 3. Parent lock during 4h holiday keeps original_limit_seconds=7200
    lock_res = asyncio.run(
        psn_family.lock_today_window(datetime(2026, 12, 22, 10, 0), opener=opener, now=datetime(2026, 12, 21, 14, 0))
    )
    assert lock_res["status"] == "locked"
    assert json.loads(restore_path.read_text())["original_limit_seconds"] == 7200

    # 4. At curfew/restore, Monday restores BOTH 16:00-21:30 AND 2h (7200s)
    restored = asyncio.run(
        psn_family.restore_if_due(now=datetime(2026, 12, 22, 0, 10), opener=opener)
    )
    assert restored["status"] == "restored"
    assert not restore_path.exists()
    assert playtime.weekly_schedule[0].window_start_minutes == 960
    assert playtime.weekly_schedule[0].window_end_minutes == 1290
    assert playtime.weekly_schedule[0].duration_seconds == 7200
