"""Hermetic tests for console early-stop (PS5, Xbox, Nintendo), exclude_from_pause,
and services-mode pause parity."""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

import console_grant
import nintendo_parental
import psn_family
import xbox_family


class _FakeJsonReq:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def test_psn_plan_today_lock_and_restore(tmp_path, monkeypatch):
    restore_path = tmp_path / "psn-window-restore.json"
    monkeypatch.setattr(psn_family, "WINDOW_RESTORE_PATH", restore_path)

    class Day:
        def __init__(self, start, end):
            self.window_start_minutes = start
            self.window_end_minutes = end

    class Playtime:
        def __init__(self):
            self.utc_offset_minutes = -300
            self.weekly_schedule = [Day(600, 1380) for _ in range(7)]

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
            writes.append("closed")

    async def write(_client, _member, weekday, start, end):
        writes.append((weekday, start, end))
        playtime.weekly_schedule[weekday] = Day(start, end)
        return True

    monkeypatch.setattr(psn_family, "_write_one_day_window", write)

    async def opener():
        return Client(), None

    # Saturday 16:22, stop until tomorrow wake (10:00 Sunday)
    now = datetime(2026, 11, 28, 16, 22)
    until = datetime(2026, 11, 29, 10, 0)
    res = asyncio.run(psn_family.lock_today_window(until, opener=opener, now=now))
    assert res["status"] == "locked"
    # Window end floored to 16:15 (975) so 16:22 is immediately outside_window
    assert res["window_start_minutes"] == 600
    assert res["window_end_minutes"] == 16 * 60 + 15
    assert res["restore_at"] == "2026-11-29T00:05:00"
    saved = json.loads(restore_path.read_text())
    assert saved["kind"] == "lock"
    assert saved["original_start"] == 600
    assert saved["original_end"] == 1380

    # Immediate restore on unblock/resume
    rel = asyncio.run(psn_family.restore_now(opener=opener, now=now, only_kind="lock"))
    assert rel["status"] == "restored"
    assert not restore_path.exists()
    assert playtime.weekly_schedule[5].window_start_minutes == 600
    assert playtime.weekly_schedule[5].window_end_minutes == 1380


def test_xbox_lock_block_until_and_cancel(tmp_path, monkeypatch):
    lock_path = tmp_path / "xbox-lock-state.json"
    monkeypatch.setattr(xbox_family, "LOCK_STATE_PATH", lock_path)
    monkeypatch.setattr(xbox_family, "_cache", {
        "configured": True,
        "error": None,
        "reason": "unrestricted",
        "blocked": False,
        "child": "Jordan Mercer",
        "children": [{"name": "Jordan Mercer", "user_id": "844424930152698"}],
    })

    posted = []

    async def fake_post(body):
        posted.append(body)

    now = datetime(2026, 11, 28, 16, 20, tzinfo=timezone.utc)
    until = datetime(2026, 11, 28, 18, 20, tzinfo=timezone.utc)
    res = asyncio.run(xbox_family.lock_block_until(until, poster=fake_post, now=now))
    assert res["status"] == "locked"
    assert posted[-1]["overrideType"] == "BlockUntil"
    assert posted[-1]["target"] == "Xbox"
    assert lock_path.exists()

    # Cancel restores cleanly
    rel = asyncio.run(xbox_family.cancel_lock(poster=fake_post, now=now))
    assert rel["status"] == "restored"
    assert posted[-1]["overrideType"] == "Cancel"
    assert not lock_path.exists()

    # Second cancel is idle (no extra POST)
    rel2 = asyncio.run(xbox_family.cancel_lock(poster=fake_post, now=now))
    assert rel2["status"] == "idle"
    assert len(posted) == 2


def test_xbox_guard_override_type_blocks_wrong_type():
    class FakeApi:
        async def send_request(self, endpoint, body=None, **kwargs):
            return {"ok": True}

    api = FakeApi()
    xbox_family._guard_override_type(api, "BlockUntil")

    async def run():
        await api.send_request(
            "override_device_restriction",
            body={"target": "Xbox", "overrideType": "BlockUntil"},
        )
        with pytest.raises(xbox_family.XboxWriteDisabled):
            await api.send_request(
                "override_device_restriction",
                body={"target": "Xbox", "overrideType": "AllowUntil"},
            )

    asyncio.run(run())


def test_nintendo_lock_today_and_restore(tmp_path, monkeypatch):
    restore_path = tmp_path / "nintendo-timer-restore.json"
    monkeypatch.setattr(nintendo_parental, "TIMER_RESTORE_PATH", restore_path)
    monkeypatch.setattr(nintendo_parental, "_cache", {
        "configured": True,
        "error": None,
        "reason": "within_limit",
        "devices": [{"device_id": "sw-1", "name": "Switch 1"}],
    })

    orig_regs = {
        "timerMode": "EACH_DAY_OF_THE_WEEK",
        "restrictionMode": "ALARM",
        "eachDayOfTheWeekRegulations": {
            "saturday": {"timeToPlayInOneDay": {"enabled": True, "limitTime": 120}},
        },
    }
    calls = []

    class FakeApi:
        async def async_get_device_parental_control_setting(self, device_id):
            return {
                "json": {
                    "ownedDevice": {"device": {"extraPlayingTime": {"minutes": 30}}},
                    "playTimerRegulations": orig_regs,
                }
            }

        async def async_update_extra_playing_time(self, device_id, additional_time=None, cancel=False):
            calls.append(("extra", device_id, additional_time, cancel))
            return {"ok": True}

        async def async_update_play_timer(self, device_id, regs):
            calls.append(("timer", device_id, regs))
            return {"ok": True}

        async def async_update_unlock_code(self, *a, **k):
            raise AssertionError("must be refused")

    api = FakeApi()
    now = datetime(2026, 11, 28, 16, 20)  # Saturday
    until = datetime(2026, 11, 28, 18, 0)
    res = asyncio.run(
        nintendo_parental.lock_today(["nintendo_switch_1"], until, api=api, now=now)
    )
    assert res["status"] == "locked"
    assert res["devices"] == ["Switch 1"]
    assert calls[0] == ("extra", "sw-1", None, True)
    assert calls[1][0] == "timer"
    locked = calls[1][2]
    assert locked["restrictionMode"] == "FORCED_TERMINATION"
    assert locked["eachDayOfTheWeekRegulations"]["saturday"]["timeToPlayInOneDay"]["limitTime"] == 0
    assert restore_path.exists()

    # Guard refuses non-timer writes
    with pytest.raises(nintendo_parental.NintendoWriteDisabled):
        asyncio.run(api.async_update_unlock_code("sw-1", "9999"))

    # Restore puts original regs back
    rel = asyncio.run(nintendo_parental.restore_now(api=api))
    assert rel["status"] == "restored"
    assert calls[2] == ("timer", "sw-1", orig_regs)
    assert not restore_path.exists()


@pytest.mark.asyncio
async def test_pause_excludes_parked_screen_and_honors_services_mode_and_console_stop(
    patched_module, monkeypatch
):
    st = patched_module
    st._config["screens"] = {
        "ps5": {
            "name": "PS5-FE3A2A (Jordan)",
            "macs": ["2C:9E:00:00:0A:10"],
            "schedule": {"weekday": {"curfew": "21:30", "wake": "16:00"}, "weekend": {"curfew": "23:00", "wake": "10:00"}},
        },
        "nepveu_asus": {
            "name": "Mercer-Asus (Jordan)",
            "macs": ["58:1C:F8:00:0A:10"],
            "exclude_from_pause": True,
            "schedule": {"weekday": {"curfew": "23:59", "wake": "00:00"}, "weekend": {"curfew": "23:59", "wake": "00:00"}},
        },
        "services_tv": {
            "name": "Services TV",
            "mode": "services",
            "blocked_services": ["youtube"],
            "macs": ["AA:BB:CC:DD:EE:01"],
            "schedule": {"weekday": {"curfew": "22:00", "wake": "10:00"}, "weekend": {"curfew": "23:00", "wake": "10:00"}},
        },
    }
    st._config["family"] = {
        "jordan": {
            "role": "child",
            "enforce_personal": "macpause",
            "personal_devices": [{"name": "Jordan iPhone", "mac": "12:2F:E8:00:0A:10"}],
            "schedule": {"weekday": {"curfew": "21:30", "wake": "16:00"}, "weekend": {"curfew": "23:00", "wake": "10:00"}},
        }
    }

    svc_calls = []
    mac_calls = []
    stop_calls = []
    release_calls = []

    async def fake_block_services(session, mac, services, reason, expire_at=None):
        svc_calls.append((mac, services, reason))
        return {"ok": True}

    async def fake_block_macs(session, macs, reason):
        mac_calls.append((list(macs), reason))
        return [{"mac": m, "ok": True, "error": None} for m in macs]

    async def fake_unblock_macs(session, macs, reason):
        return [{"mac": m, "ok": True, "error": None} for m in macs]

    async def fake_stop(targets, until, screens, family):
        stop_calls.append((list(targets), until))
        return [{"service": "playstation", "status": "locked"}]

    async def fake_release(targets, screens, family):
        release_calls.append(list(targets))
        return [{"service": "playstation", "status": "restored"}]

    monkeypatch.setattr(st, "_block_services", fake_block_services)
    monkeypatch.setattr(st, "_apply_block_macs", fake_block_macs)
    monkeypatch.setattr(st, "_apply_unblock_macs", fake_unblock_macs)
    monkeypatch.setattr(console_grant, "apply_stop", fake_stop)
    monkeypatch.setattr(console_grant, "apply_release", fake_release)
    # Test verifies pause/resume independent of wall-clock curfew hours (21:30-16:00).
    monkeypatch.setattr(st, "_target_curfew_active", lambda _t: False)

    resp = await st.handle_screen_pause(
        _FakeJsonReq({"who": "kids", "duration_minutes": 60, "reason": "dinner"})
    )
    assert resp.status == 200
    body = json.loads(resp.text)
    assert "ps5" in body["paused"]
    assert "services_tv" in body["paused"]
    assert "jordan" in body["paused"]
    assert "nepveu_asus" not in body["paused"]
    assert svc_calls == [("AA:BB:CC:DD:EE:01", ["youtube"], "pause")]
    assert all("58:1C:F8:00:0A:10" not in m for m, _ in mac_calls)
    assert all("AA:BB:CC:DD:EE:01" not in m for m, _ in mac_calls)
    assert len(stop_calls) == 1
    assert body["consoles"] == [{"service": "playstation", "status": "locked"}]

    # Resume releases console stop locks
    resp2 = await st.handle_screen_resume(_FakeJsonReq({"who": "kids"}))
    assert resp2.status == 200
    body2 = json.loads(resp2.text)
    assert len(release_calls) == 1
    assert body2["consoles"] == [{"service": "playstation", "status": "restored"}]


def test_xbox_cancel_lock_skips_post_when_state_expired(tmp_path, monkeypatch):
    lock_path = tmp_path / "xbox-lock-state.json"
    monkeypatch.setattr(xbox_family, "LOCK_STATE_PATH", lock_path)
    lock_path.write_text(json.dumps({"valid_until": "2026-11-28T23:00:00.000+0000"}))
    monkeypatch.setattr(xbox_family, "_cache", {
        "configured": True,
        "error": None,
        "reason": "locked",
        "blocked": True,
        "child": "Jordan Mercer",
        "children": [{"name": "Jordan Mercer", "user_id": "844424930152698"}],
    })
    posted = []

    async def fake_post(body):
        posted.append(body)

    after = datetime(2026, 11, 28, 23, 5, tzinfo=timezone.utc)
    res = asyncio.run(xbox_family.cancel_lock(poster=fake_post, now=after))
    assert res == {"service": "xbox", "status": "idle"}
    assert posted == []
    assert not lock_path.exists()


@pytest.mark.asyncio
async def test_reap_expired_holds_releases_console_locks(patched_module, monkeypatch):
    st = patched_module
    st._config["screens"] = {
        "xbox_one": {
            "name": "Xbox One (Shared)",
            "macs": ["14:CB:65:00:0A:10"],
            "schedule": {"weekday": {"curfew": "23:55", "wake": "00:05"}, "weekend": {"curfew": "23:55", "wake": "00:05"}},
        },
        "nintendo_switch_2": {
            "name": "Nintendo Switch 2",
            "macs": [],
            "schedule": {"weekday": {"curfew": "23:55", "wake": "00:05"}, "weekend": {"curfew": "23:55", "wake": "00:05"}},
        },
    }
    released = []

    async def fake_unblock_macs(session, macs, reason):
        return [{"mac": m, "ok": True, "error": None} for m in macs]

    async def fake_release(targets, screens, family):
        released.extend(targets)
        return [{"service": "xbox", "status": "restored"}]

    monkeypatch.setattr(st, "_apply_unblock_macs", fake_unblock_macs)
    monkeypatch.setattr(st, "_target_curfew_active", lambda _t: False)
    monkeypatch.setattr(console_grant, "apply_release", fake_release)

    # Plant two expired manual holds (one MAC-backed, one console-only)
    import sqlite3
    import holds
    from datetime import timedelta
    past = datetime.now() - timedelta(minutes=5)
    db = sqlite3.connect(str(st.DB_PATH))
    created = (past - timedelta(minutes=1)).isoformat()
    holds.put_hold(db, holds.Hold(target="xbox_one", kind="manual", reason="test", created_by="parent", created_at=created, expires_at=past.isoformat()))
    holds.put_hold(db, holds.Hold(target="nintendo_switch_2", kind="manual", reason="test", created_by="parent", created_at=created, expires_at=past.isoformat()))
    db.close()
    st._blocked_screens["xbox_one"] = True
    st._blocked_screens["nintendo_switch_2"] = True

    await st._reap_expired_holds(None)
    assert "xbox_one" in released
    assert "nintendo_switch_2" in released
    assert "xbox_one" not in st._blocked_screens
    assert "nintendo_switch_2" not in st._blocked_screens


@pytest.mark.asyncio
async def test_enforce_curfews_locks_and_releases_console(patched_module, monkeypatch):
    st = patched_module
    st._config["screens"] = {
        "xbox_one": {
            "name": "Xbox One (Shared)",
            "macs": ["14:CB:65:00:0A:10"],
            "schedule": {"weekday": {"curfew": "21:30", "wake": "10:00"}, "weekend": {"curfew": "21:30", "wake": "10:00"}},
        },
        "nintendo_switch_2": {
            "name": "Nintendo Switch 2",
            "macs": [],
            "schedule": {"weekday": {"curfew": "21:30", "wake": "10:00"}, "weekend": {"curfew": "21:30", "wake": "10:00"}},
        },
    }
    st._config["family"] = {}
    st._config["shared_devices"] = {}
    st._blocked_screens.clear()
    st._console_curfew_backoff.clear()

    stops, releases, notices = [], [], []

    async def fake_block_mac(session, mac, reason):
        return {"ok": True}

    async def fake_unblock_mac(session, mac, reason):
        return {"ok": True}

    async def fake_unblock_services(session, mac, services, reason):
        return {"ok": True}

    async def fake_stop(targets, until, screens, family):
        stops.append(list(targets))
        svc = "xbox" if "xbox_one" in targets else "nintendo"
        return [{"service": svc, "status": "locked", "until_clock": "10:00"}]

    async def fake_release(targets, screens, family):
        releases.append(list(targets))
        return [{"service": "xbox", "status": "restored"}]

    async def fake_notify(session, title, msg, sev="info"):
        notices.append((title, msg, sev))

    monkeypatch.setattr(st, "_block_mac", fake_block_mac)
    monkeypatch.setattr(st, "_unblock_mac", fake_unblock_mac)
    monkeypatch.setattr(st, "_unblock_services", fake_unblock_services)
    monkeypatch.setattr(st, "_notify_parents", fake_notify)
    monkeypatch.setattr(console_grant, "apply_stop", fake_stop)
    monkeypatch.setattr(console_grant, "apply_release", fake_release)

    # Curfew active -> both MAC-backed Xbox and MAC-less Switch 2 lock via console_grant
    monkeypatch.setattr(st, "_is_curfew_active", lambda c, w: True)
    await st._enforce_curfews(None)
    assert ["xbox_one"] in stops
    assert ["nintendo_switch_2"] in stops
    assert "xbox_one" in st._blocked_screens
    assert "nintendo_switch_2" in st._blocked_screens
    assert any("Xbox locked until 10:00" in m for _, m, _ in notices)
    assert any("Nintendo locked until 10:00" in m for _, m, _ in notices)

    # Curfew ends -> both wake and release console locks
    monkeypatch.setattr(st, "_is_curfew_active", lambda c, w: False)
    await st._enforce_curfews(None)
    assert ["xbox_one"] in releases
    assert ["nintendo_switch_2"] in releases
    assert "xbox_one" not in st._blocked_screens
    assert "nintendo_switch_2" not in st._blocked_screens


@pytest.mark.asyncio
async def test_handle_screen_block_console_only_without_macs(patched_module, monkeypatch):
    st = patched_module
    st._config["screens"] = {
        "nintendo_switch_2": {
            "name": "Nintendo Switch 2",
            "macs": [],
            "schedule": {"weekday": {"curfew": "21:30", "wake": "10:00"}, "weekend": {"curfew": "23:00", "wake": "10:00"}},
        },
    }

    async def fake_stop_locked(targets, until, screens, family):
        return [{"service": "nintendo", "status": "locked", "until_clock": "10:00"}]

    monkeypatch.setattr(console_grant, "apply_stop", fake_stop_locked)
    resp = await st.handle_screen_block(_FakeJsonReq({"target": "nintendo_switch_2", "minutes": 45}))
    assert resp.status == 200
    body = json.loads(resp.text)
    assert body["status"] == "blocked"
    assert body["macs"] == []
    assert body["consoles"] == [{"service": "nintendo", "status": "locked", "until_clock": "10:00"}]
    assert "nintendo_switch_2" in st._blocked_screens

    # Unpaired Switch with no MACs still returns honest 400 with consoles detail
    st._blocked_screens.clear()

    async def fake_stop_skipped(targets, until, screens, family):
        return [{"service": "nintendo", "status": "skipped", "reason": "no_devices"}]

    monkeypatch.setattr(console_grant, "apply_stop", fake_stop_skipped)
    resp2 = await st.handle_screen_block(_FakeJsonReq({"target": "nintendo_switch_2", "minutes": 45}))
    assert resp2.status == 400
    body2 = json.loads(resp2.text)
    assert body2["consoles"] == [{"service": "nintendo", "status": "skipped", "reason": "no_devices"}]


def test_stop_note_bad_window_distinct_from_parent_note():
    assert "already expired" in console_grant.stop_note(
        [{"service": "xbox", "status": "skipped", "reason": "bad_window"}]
    )
    assert "one day" in console_grant.parent_note(
        [{"service": "playstation", "status": "skipped", "reason": "bad_window"}]
    )
