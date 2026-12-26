"""The engine and the app in ui/ speak one language. This file proves the engine's half.

The engine is Python and the app is TypeScript, so no compiler looks at both.
This test asks the real engine every question that the app asks, in an invented
home and with a clock that stands still. It compares each answer with
ui/contract/engine.json.

The app's types, its demo home and its screen tests read the same file:

* an answer that changes in the engine turns this test red;
* an answer that the app reads in another way turns the tests in ui/ red.

When you change an answer on purpose, write the file again, read the
difference, and run the app's tests:

    SCREEN_CONTRACT_WRITE=1 python -m pytest -q tests/test_app_contract.py
    git diff ui/contract/engine.json
    (cd ui && npm run typecheck && npm test)

The firewall is a stand-in here, and nothing sends a message. All the rest is
the engine itself: holds, schedules, budgets, the log, and the check of the key.
"""
import json
import os
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

CONTRACT = Path(__file__).resolve().parent.parent / "ui" / "contract" / "engine.json"
WRITE = os.environ.get("SCREEN_CONTRACT_WRITE") == "1"

# A Friday evening. The fraction of a second is there because the engine's
# timestamps have one, so a reader that cannot take it fails here.
NOW = datetime(2026, 7, 17, 20, 45, 0, 250000)
PARENT = {"Authorization": "Bearer sample"}
OLD_KEY = {"Authorization": "Bearer old", "X-Forwarded-For": "192.0.2.20"}
MAC_BROWSER = {"User-Agent": "Mozilla/5.0"}  # a browser on the Mac itself needs no key
CALLERS = {"parent": PARENT, "old_key": OLD_KEY, "mac_browser": MAC_BROWSER}

ALEX_PHONE = "02:00:00:00:00:01"
SAM_TABLET = "02:00:00:00:00:02"
TV = "02:00:00:00:00:03"
CONSOLE_CABLE = "02:00:00:00:00:04"
CONSOLE_WIFI = "02:00:00:00:00:05"
FAMILY_COMPUTER = "02:00:00:00:00:06"
UNKNOWN_DEVICE = "02:00:00:00:00:07"

# devices.yaml of the invented home. Alex has his own Friday, Saturday and
# Sunday and a budget. Sam has neither, so both kinds of child are in the file.
HOME = {
    "family": {
        "papa": {"role": "parent", "personal_devices": []},
        "maman": {"role": "parent", "personal_devices": []},
        "Alex": {
            "role": "child",
            "schedule": {
                "weekday": {"curfew": "20:30", "wake": "07:00"},
                "friday": {"curfew": "22:00", "wake": "15:00"},
                "saturday": {"curfew": "22:00", "wake": "08:30"},
                "sunday": {"curfew": "20:30", "wake": "08:30"},
                "weekend": {"curfew": "22:00", "wake": "07:30"},
                "holiday": {"curfew": "22:15", "wake": "08:30"},
                "study_mode": {"curfew": "20:00", "wake": "07:00", "enabled": False},
            },
            "wind_down_minutes": 30,
            "wind_down_mbit": 5,
            "budget": {"daily_minutes": 120, "warn_at_pct": 80},
            "activity_limits": {
                "video_streaming": {"daily_minutes": 90},
                "gaming": {"daily_minutes": 60},
                "educational": {},
            },
            "personal_devices": [{"name": "Téléphone d'Alex", "mac": ALEX_PHONE}],
        },
        "Sam": {
            "role": "child",
            "schedule": {
                "weekday": {"curfew": "20:30", "wake": "07:00"},
                "weekend": {"curfew": "21:00", "wake": "07:00"},
                "holiday": {"curfew": "21:15", "wake": "08:00"},
            },
            "wind_down_minutes": 30,
            "wind_down_mbit": 3,
            "activity_limits": {
                "video_streaming": {"daily_minutes": 90},
                "gaming": {"daily_minutes": 60},
                "educational": {},
            },
            "personal_devices": [{"name": "Tablette de Sam", "mac": SAM_TABLET}],
        },
    },
    "shared_devices": {
        "ordi_famille": {"name": "Ordi de la famille", "mac": FAMILY_COMPUTER},
    },
    "screens": {
        "salon_tv": {
            "name": "Télé du salon",
            "schedule": {
                "weekday": {"curfew": "20:30", "wake": "07:00"},
                "weekend": {"curfew": "21:00", "wake": "07:00"},
            },
            "macs": [TV],
        },
        "console": {
            "name": "Console du sous-sol",
            "schedule": {
                "weekday": {"curfew": "20:00", "wake": "07:00"},
                "weekend": {"curfew": "21:30", "wake": "09:00"},
            },
            "macs": [CONSOLE_CABLE, CONSOLE_WIFI],
        },
    },
    "service_categories": {
        "gaming": ["roblox", "steam"],
        "social": ["instagram", "tiktok"],
        "streaming": ["netflix", "youtube"],
    },
}

# The same family in a home with consoles whose makers count the time too. The
# engine reads their numbers from Sony, Nintendo and Microsoft every few
# minutes. Here the 3 readers have read once: a console whose time is used up,
# one with time left, and one that nobody connected. The network knows neither
# the Xbox nor the TV.
CONSOLES = {
    **HOME,
    "screens": {
        key: {"name": name, "macs": macs, "schedule": {"weekday": {"curfew": curfew, "wake": "07:00"}}}
        for key, name, macs, curfew in (
            ("ps5", "PS5 du salon", [CONSOLE_CABLE], "20:00"),
            ("switch", "Switch de Sam", [CONSOLE_WIFI], "21:30"),
            ("xbox", "Xbox du sous-sol", [], "21:30"),
            ("chambre_tv", "Télé de la chambre", [], "21:30"),
        )
    },
}

# The same family in a home where a spent budget closes something.
LIMITS = {**HOME, "budget_enforce": True, "activity_caps_enforce": True}

# Monday and Tuesday are days off. On Tuesday evening, school is tomorrow.
HOLIDAYS = {"holidays": [
    {"name": "Congé pédagogique", "start": "2026-07-20", "end": "2026-07-21"},
]}

# What the children did today: (device, service, first minute, minutes).
# Sam still plays at 20:45. The names of the services are the engine's own.
USAGE = [
    (ALEX_PHONE, "khan_academy", "16:00", 22),
    (ALEX_PHONE, "youtube", "17:00", 49),
    (ALEX_PHONE, "roblox", "19:00", 35),
    (SAM_TABLET, "khan_academy", "15:30", 15),
    (SAM_TABLET, "youtube", "16:30", 40),
    (SAM_TABLET, "roblox", "19:50", 55),
]
# The Wednesday after: Alex has used his 120 minutes up at 16:50.
USAGE_ON_WEDNESDAY = [
    (ALEX_PHONE, "youtube", "15:00", 70),
    (ALEX_PHONE, "roblox", "16:00", 50),
]
CREDITS = [
    ("Alex", "learning time", 10, "auto:educational"),
    ("Alex", "steps", 5, "auto:steps"),
    ("Sam", "learning time", 5, "auto:educational"),
]


class Clock:
    """The one clock of the recording. It moves only when a step moves it."""

    def __init__(self, moment):
        self.moment = moment

    def datetime_class(self):
        clock = self

        class StoppedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                moment = cls.fromisoformat(clock.moment.isoformat())
                return moment if tz is None else moment.astimezone(tz)

        return StoppedDatetime

    def time_module(self):
        clock = self

        class StoppedTime:
            @staticmethod
            def time():
                return clock.moment.timestamp()

            def __getattr__(self, name):
                return getattr(time, name)

        return StoppedTime()


class Box:
    """The firewall. It remembers what it paused, and a device can refuse."""

    ASLEEP = {CONSOLE_WIFI}  # not in the box's list of devices, so its state is unknown

    def __init__(self):
        self.paused = set()
        self.refuses = set()
        self.slow_lane = True

    async def block_mac(self, session, mac, reason="curfew", target=None):
        if mac in self.refuses:
            return None
        self.paused.add(mac)
        return {"success": True, "verified": True}

    async def unblock_mac(self, session, mac, reason="wake"):
        if mac in self.refuses:
            return None
        self.paused.discard(mac)
        return {"success": True, "verified": True}

    async def block_services(self, session, mac, services, reason="curfew", expire_at=None):
        return None if mac in self.refuses else {"success": True}

    async def clear_service_rules(self, session, mac, reason="wake"):
        return {"ok": mac not in self.refuses, "cleaned": 0, "failures": []}

    async def get(self, session, path):
        if path == "/info":
            return {"capabilities": {"qos": self.slow_lane, "qos_engine": self.slow_lane}}
        if path == "/hosts":
            names = {
                ALEX_PHONE: "Téléphone d'Alex", SAM_TABLET: "Tablette de Sam",
                TV: "Télé du salon", CONSOLE_CABLE: "Console du sous-sol",
                CONSOLE_WIFI: "Console du sous-sol", FAMILY_COMPUTER: "Ordi de la famille",
                UNKNOWN_DEVICE: "appareil-inconnu",
            }
            return {"hosts": [
                {"mac": mac, "name": name, "ip": f"192.0.2.{10 + i}", "online": True,
                 "blocked": mac in self.paused}
                for i, (mac, name) in enumerate(names.items()) if mac not in self.ASLEEP
            ]}
        return None

    async def post(self, session, path, data=None):
        mac = path.split("/")[2]
        return None if mac in self.refuses else {"success": True}


class Recording:
    """Asks the engine and keeps each question with its answer."""

    def __init__(self, st, client, clock, box):
        self.st, self.client, self.clock, self.box = st, client, clock, box
        self.home = None
        self.exchanges = {}

    async def _send(self, method, path, body, headers):
        response = await self.client.request(method, path, json=body, headers=headers)
        return response.status, await response.json()

    async def before(self, moment, method, path, body, *, status=200, headers=PARENT):
        """Something that happened earlier. Only its traces are in the recording."""
        self.clock.moment = datetime.fromisoformat(moment)
        got, reply = await self._send(method, path, body, headers)
        assert got == status, (path, body, got, reply)

    async def engine_round(self, moment):
        """What the engine's own loop does with devices, holds, curfews and budgets."""
        self.clock.moment = datetime.fromisoformat(moment)
        await self.st._poll_presence(None)
        await self.st._reap_expired_holds(None)
        await self.st._enforce_curfews(None)
        await self.st._evaluate_budgets(None)

    def move(self, home, config):
        """Another home from here on. Its name stands in `setup`."""
        self.home = home
        self.st.DEVICES_PATH.write_text(yaml.safe_dump(config, sort_keys=False, allow_unicode=True))
        self.st._load_config()

    async def ask(self, name, method, path, body=None, *, status=200,
                  refuses=(), slow_lane=True, clock=None, caller="parent"):
        """One question of the app. `setup` in the file says what was special."""
        setup = {}
        if self.home is not None:
            setup["home"] = self.home
        if caller != "parent":
            setup["caller"] = caller
        if refuses:
            setup["refuses"] = list(refuses)
        if not slow_lane:
            setup["slow_lane"] = False
        self.box.refuses, self.box.slow_lane = set(refuses), slow_lane
        if clock is not None:
            setup["clock"] = clock
            await self.engine_round(clock)
        self.st._winddown_caps.update({"at": 0.0, "ready": None})
        got, reply = await self._send(method, path, body, CALLERS[caller])
        self.box.refuses, self.box.slow_lane = set(), True
        assert got == status, (name, got, reply)
        if "snapshot_path" in reply:  # the folder is the test's own
            reply["snapshot_path"] = Path(reply["snapshot_path"]).name
        assert name not in self.exchanges, name
        self.exchanges[name] = {
            "method": method, "path": path,
            **({"body": body} if body is not None else {}),
            **({"setup": setup} if setup else {}),
            "status": got, "reply": reply,
        }


def _seed_usage(db_path, day, usage):
    db = sqlite3.connect(str(db_path))
    for mac, service, start, minutes in usage:
        first = datetime.fromisoformat(f"{day}T{start}")
        for i in range(minutes):
            bucket = int((first + timedelta(minutes=i)).timestamp() // 60)
            db.execute(
                "INSERT INTO category_activity "
                "(minute_bucket, mac, category, seconds, bytes_in, bytes_out, source) "
                "VALUES (?, ?, ?, 60, 0, 0, 'sample')", (bucket, mac, service))
    db.commit()
    db.close()


def _seed_credits(db_path):
    db = sqlite3.connect(str(db_path))
    for member, reason, minutes, granted_by in CREDITS:
        db.execute(
            "INSERT INTO credits (timestamp, member, reason, minutes, granted_by, redeemed) "
            "VALUES (?, ?, ?, ?, ?, 0)",
            (f"{NOW:%Y-%m-%d}T19:00:00", member, reason, minutes, granted_by))
    db.commit()
    db.close()


async def _the_days_before(r):
    """Real requests at earlier hours. They fill the log and leave one block standing."""
    for target, platform in (("Alex", "apple_downtime"), ("Sam", "apple_downtime"),
                             ("console", "nintendo")):
        await r.before("2026-07-02T19:30:00", "POST", f"/screen/mirror/{target}",
                       {"platform": platform})
    # Sam's weekday changed after the mirror was set, so that mirror is old.
    await r.before("2026-07-12T10:15:00", "POST", "/screen/schedule/Sam",
                   {"layer": "weekday", "curfew": "20:00", "wake": "07:00"})
    await r.before("2026-07-14T18:30:00", "POST", "/screen/homework",
                   {"target": "Alex", "action": "start", "minutes": 45})
    await r.before("2026-07-14T19:10:00", "POST", "/screen/homework",
                   {"target": "Alex", "action": "stop"})
    await r.before("2026-07-15T16:30:00", "POST", "/screen/override",
                   {"target": "Sam", "minutes": 30})
    # A program on the Mac itself needs no key.
    await r.before("2026-07-15T17:20:00", "POST", "/screen/slowlane",
                   {"target": "console", "mbit": 5, "duration_minutes": 60}, headers={})
    await r.before("2026-07-16T18:02:00", "POST", "/screen/pause",
                   {"who": "kids", "duration_minutes": 60})
    await r.before("2026-07-16T18:40:00", "POST", "/screen/resume", {"who": "kids"})
    await r.before("2026-07-17T19:30:00", "POST", "/screen/block", {"target": "console"})
    # Somebody on the network tries without the key.
    await r.before("2026-07-17T19:42:00", "POST", "/screen/unblock", {"target": "console"},
                   status=401, headers={"X-Forwarded-For": "192.0.2.10"})
    await r.engine_round("2026-07-17T20:33:00")
    await r.engine_round("2026-07-17T20:44:48")
    r.clock.moment = NOW


async def _the_evening(r):
    """Every question of the app, one after the other. Each answer builds on the last."""
    ask = r.ask

    # The 5 screens of the app when it opens.
    await ask("status_at_rest", "GET", "/screen/status")
    await ask("coverage_at_rest", "GET", "/screen/coverage")
    await ask("schedule_at_rest", "GET", "/screen/schedule")
    await ask("limits_alex", "GET", "/screen/limits?member=Alex")
    await ask("limits_sam", "GET", "/screen/limits?member=Sam")
    await ask("homework_at_rest", "GET", "/screen/homework/status")
    await ask("audit_at_rest", "GET", "/screen/audit?days=7")

    # Pause, and the end of a pause. The console stays blocked: a parent did that.
    await ask("pause_everyone", "POST", "/screen/pause", {"who": "kids", "duration_minutes": 60})
    await ask("status_everyone_paused", "GET", "/screen/status")
    await ask("resume_everyone", "POST", "/screen/resume", {"who": "kids"})
    await ask("status_resumed", "GET", "/screen/status")
    await ask("pause_sam_until_wake", "POST", "/screen/pause", {"who": ["Sam"], "until": "wake"})
    await ask("status_sam_paused", "GET", "/screen/status")
    # More time does not end a pause on the child's own devices.
    await ask("more_time_in_a_pause", "POST", "/screen/override", {"target": "Sam", "minutes": 15})
    await ask("status_more_time_in_a_pause", "GET", "/screen/status")
    await ask("resume_sam", "POST", "/screen/resume", {"who": ["Sam"]})
    await ask("status_sam_resumed", "GET", "/screen/status")

    # Block and unblock. More time does not end a block on the child's own devices either.
    await ask("block_sam", "POST", "/screen/block", {"target": "Sam"})
    await ask("status_sam_blocked", "GET", "/screen/status")
    await ask("more_time_in_a_block", "POST", "/screen/override", {"target": "Sam", "minutes": 15})
    await ask("status_more_time_in_a_block", "GET", "/screen/status")
    await ask("unblock_sam", "POST", "/screen/unblock", {"target": "Sam"})
    await ask("status_sam_unblocked", "GET", "/screen/status")
    await ask("unblock_console", "POST", "/screen/unblock", {"target": "console"})
    await ask("status_console_open", "GET", "/screen/status")
    await ask("block_console", "POST", "/screen/block", {"target": "console"})
    await ask("block_shared", "POST", "/screen/block", {"target": "shared"})
    await ask("status_shared_blocked", "GET", "/screen/status")
    await ask("unblock_shared", "POST", "/screen/unblock", {"target": "shared"})

    # More time. Before a curfew it counts from the curfew, and a second tap adds to the first.
    await ask("more_time_alex", "POST", "/screen/override",
              {"target": "Alex", "until": "2026-07-17T22:15:00"})
    await ask("more_time_alex_again", "POST", "/screen/override",
              {"target": "Alex", "until": "2026-07-17T22:45:00"})
    await ask("more_time_tv_until", "POST", "/screen/override",
              {"target": "salon_tv", "until": "23:30"})
    await ask("more_time_console", "POST", "/screen/override", {"target": "console", "minutes": 30})
    await ask("more_time_shared_until", "POST", "/screen/override",
              {"target": "shared", "until": "23:30"})
    await ask("status_more_time", "GET", "/screen/status")

    # Homework.
    await ask("homework_start", "POST", "/screen/homework", {"target": "Alex", "action": "start"})
    await ask("homework_running", "GET", "/screen/homework/status")
    await ask("homework_stop", "POST", "/screen/homework", {"target": "Alex", "action": "stop"})
    await ask("homework_stopped", "GET", "/screen/homework/status")

    # The slow lane.
    await ask("slow_console", "POST", "/screen/slowlane",
              {"target": "console", "mbit": 5, "duration_minutes": 60})
    await ask("slow_shared", "POST", "/screen/slowlane",
              {"target": "shared", "mbit": 2, "duration_minutes": 30})
    await ask("status_slow", "GET", "/screen/status")
    await ask("slow_console_end", "DELETE", "/screen/slowlane/console")
    await ask("slow_shared_end", "DELETE", "/screen/slowlane/shared")

    # The week, and the mirrors on the phones and consoles.
    await ask("schedule_write", "POST", "/screen/schedule/Alex",
              {"layer": "friday", "curfew": "22:30", "wake": "15:00"})
    await ask("schedule_after_write", "GET", "/screen/schedule")
    await ask("status_mirrors_old", "GET", "/screen/status")
    await ask("mirror_alex", "POST", "/screen/mirror/Alex", {"platform": "apple_downtime"})
    await ask("mirror_tv", "POST", "/screen/mirror/salon_tv", {"platform": "apple_downtime"})
    await ask("status_mirrors_fresh", "GET", "/screen/status")

    # What the engine refuses.
    await ask("pause_in_other_words", "POST", "/screen/pause", {"target": "all", "minutes": 60},
              status=400)
    await ask("pause_without_end", "POST", "/screen/pause", {"who": "kids"}, status=400)
    await ask("more_time_too_long", "POST", "/screen/override", {"target": "Alex", "minutes": 121},
              status=400)
    await ask("more_time_too_far", "POST", "/screen/override",
              {"target": "Alex", "until": "08:00"}, status=400)
    await ask("more_time_in_the_past", "POST", "/screen/override",
              {"target": "Alex", "until": "2026-07-17T20:15:00"}, status=400)
    await ask("more_time_for_nobody", "POST", "/screen/override", {"target": "x", "minutes": 15},
              status=400)
    await ask("limits_of_nobody", "GET", "/screen/limits?member=x", status=404)
    await ask("schedule_after_midnight", "POST", "/screen/schedule/Sam",
              {"layer": "saturday", "curfew": "00:30", "wake": "10:00"}, status=400)

    # A device that does not obey. Nothing here may look like a success.
    await ask("block_refused", "POST", "/screen/block", {"target": "salon_tv"},
              status=502, refuses=[TV])
    await ask("pause_partly_refused", "POST", "/screen/pause",
              {"who": "kids", "duration_minutes": 60}, status=207, refuses=[CONSOLE_WIFI])
    await ask("status_partly_paused", "GET", "/screen/status")
    await ask("resume_partly_refused", "POST", "/screen/resume", {"who": "kids"},
              status=207, refuses=[TV])
    await ask("status_partly_resumed", "GET", "/screen/status")
    await ask("unblock_refused", "POST", "/screen/unblock", {"target": "salon_tv"},
              status=502, refuses=[TV])
    await ask("unblock_tv", "POST", "/screen/unblock", {"target": "salon_tv"})
    await ask("pause_refused", "POST", "/screen/pause", {"who": "kids", "duration_minutes": 60},
              status=502,
              refuses=[ALEX_PHONE, SAM_TABLET, TV, CONSOLE_CABLE, CONSOLE_WIFI, FAMILY_COMPUTER])
    await ask("slow_refused", "POST", "/screen/slowlane",
              {"target": "console", "mbit": 5, "duration_minutes": 60},
              status=502, refuses=[CONSOLE_CABLE])
    await ask("slow_end_refused", "DELETE", "/screen/slowlane/console",
              status=502, refuses=[CONSOLE_CABLE])
    await ask("slow_unavailable", "POST", "/screen/slowlane",
              {"target": "console", "mbit": 5, "duration_minutes": 60},
              status=501, slow_lane=False)
    # Homework and more time count at once, and the engine asks a late device again.
    await ask("homework_partly_refused", "POST", "/screen/homework",
              {"target": "Sam", "action": "start"}, refuses=[TV, FAMILY_COMPUTER])
    await ask("homework_running_partly", "GET", "/screen/homework/status")
    await ask("homework_end_refused", "POST", "/screen/homework",
              {"target": "Sam", "action": "stop"}, refuses=[FAMILY_COMPUTER])
    await ask("block_tv", "POST", "/screen/block", {"target": "salon_tv"})
    await ask("more_time_tv_refused", "POST", "/screen/override",
              {"target": "salon_tv", "until": "21:00"}, refuses=[TV])
    await ask("status_more_time_tv_refused", "GET", "/screen/status")
    await ask("unblock_tv_again", "POST", "/screen/unblock", {"target": "salon_tv"})
    # The log has all of it, also what was refused.
    await ask("audit_after_the_evening", "GET", "/screen/audit?days=7")

    # Later: Sam's curfew came at 21:00, and with it the TV and the family computer.
    await ask("block_console_again", "POST", "/screen/block", {"target": "console"})
    # The tablet does not obey, so the curfew counts and the tablet is open.
    await ask("status_curfew_not_obeyed", "GET", "/screen/status",
              clock="2026-07-17T21:00:30.250000", refuses=[SAM_TABLET])
    await ask("status_in_curfew", "GET", "/screen/status", clock="2026-07-17T21:10:00.250000")
    await ask("pause_in_curfew", "POST", "/screen/pause", {"who": "kids", "duration_minutes": 30})
    await ask("status_paused_in_curfew", "GET", "/screen/status")
    await ask("resume_in_curfew", "POST", "/screen/resume", {"who": "kids"})
    await ask("status_resumed_in_curfew", "GET", "/screen/status")
    await ask("more_time_in_curfew", "POST", "/screen/override", {"target": "Sam", "minutes": 15})
    # The engine opens the device in its next round, up to 30 seconds later.
    await ask("status_more_time_in_curfew", "GET", "/screen/status")
    await ask("status_open_in_curfew", "GET", "/screen/status", clock="2026-07-17T21:10:30.250000")
    await ask("more_time_in_curfew_again", "POST", "/screen/override",
              {"target": "Sam", "until": "2026-07-17T21:40:00"})
    # In a curfew, "unblock" holds for 3 minutes only. More time needs an override.
    await ask("unblock_in_curfew", "POST", "/screen/unblock", {"target": "salon_tv"})
    await ask("status_unblocked_in_curfew", "GET", "/screen/status")
    await ask("status_curfew_is_back", "GET", "/screen/status", clock="2026-07-17T21:14:00.250000")

    # A phone with an old key. After 5 wrong tries the engine stops to look for 5 minutes.
    await ask("old_key", "GET", "/screen/status", status=401, caller="old_key")
    for _ in range(4):
        await r.before(r.clock.moment.isoformat(), "GET", "/screen/coverage", None,
                       status=401, headers=OLD_KEY)
    await ask("old_key_too_often", "GET", "/screen/status", status=429, caller="old_key")

    # A browser on the Mac itself can look, and it needs the parents' unlock to change something.
    r.st._PARENT_UNLOCK_POLICY.write_text('{"enabled": true}')
    await ask("look_without_unlock", "GET", "/screen/homework/status", caller="mac_browser")
    await ask("pause_without_unlock", "POST", "/screen/pause",
              {"who": "kids", "duration_minutes": 60}, status=403, caller="mac_browser")
    r.st._PARENT_UNLOCK_POLICY.unlink()

    # 2 evenings of the days off: the hours of a holiday, then those before a school day.
    await ask("schedule_day_off", "GET", "/screen/schedule", clock="2026-07-20T18:00:00.250000")
    await ask("schedule_last_day_off", "GET", "/screen/schedule",
              clock="2026-07-21T18:00:00.250000")

    r.move("consoles", CONSOLES)
    await ask("status_consoles", "GET", "/screen/status")
    await ask("coverage_consoles", "GET", "/screen/coverage")

    # 2 taps on +15 for a child, before the curfew. The PS5 is closed already and
    # stays closed. The maker of the Switch gets 15 minutes for each tap.
    await ask("more_time_with_consoles", "POST", "/screen/override",
              {"target": "Alex", "until": "2026-07-21T20:45"}, clock="2026-07-21T20:10:00.250000")
    await ask("more_time_with_consoles_again", "POST", "/screen/override",
              {"target": "Alex", "until": "2026-07-21T21:00"})
    await ask("status_more_time_with_consoles", "GET", "/screen/status")
    # The third tap counts too, and the maker of the Switch does not take it.
    await ask("more_time_maker_refused", "POST", "/screen/override",
              {"target": "Alex", "until": "2026-07-21T21:15:00"}, refuses=["nintendo"])

    # A spent budget closes games and videos on the child's own devices, and a parent opens them.
    r.move("limits", LIMITS)
    _seed_usage(r.st.DB_PATH, "2026-07-22", USAGE_ON_WEDNESDAY)
    await ask("status_limit_reached", "GET", "/screen/status", clock="2026-07-22T17:20:00.250000")
    await ask("unblock_limit", "POST", "/screen/unblock", {"target": "Alex"})
    await ask("status_limit_opened", "GET", "/screen/status", clock="2026-07-22T17:21:00.250000")


def _consoles_read(st):
    """What the engine keeps after it asked Sony and Nintendo. Nobody connected the Xbox."""
    read = {"configured": True, "fetched_at": "2026-07-21T17:58:00-04:00", "error": None}
    sony = st.psn_family.assess(
        today_limit_seconds=7200, used_today_seconds=7200, on_limit_reached="FORCE_LOGOUT",
        window_start_minutes=None, window_end_minutes=None, now_minutes=18 * 60)
    nintendo = st.nintendo_parental.assess(
        limit_minutes=60, used_minutes=25, remaining_minutes=35, forced_termination=True,
        bedtime_start_minutes=None, bedtime_end_minutes=None, now_minutes=18 * 60)
    return {
        st.psn_family: {
            **st.psn_family.summarize([{**sony, "display_name": "Alex"}], None), **read},
        st.nintendo_parental: {
            **st.nintendo_parental.summarize([{**nintendo, "name": "Switch de Sam"}], None), **read},
        st.xbox_family: st.xbox_family._empty("no_credentials"),
    }


@pytest.fixture
def engine(patched_module, monkeypatch, tmp_path):
    """The engine with the invented home, a stopped clock and a stand-in for the firewall."""
    st = patched_module
    clock, box = Clock(NOW), Box()

    async def nothing(*_args, **_kwargs):
        return True

    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "sample")
    monkeypatch.setattr(st, "datetime", clock.datetime_class())
    monkeypatch.setattr(st, "time", clock.time_module())
    import activity.aggregator
    monkeypatch.setattr(activity.aggregator, "time", clock.time_module())
    for name, stand_in in {
        "_block_mac": box.block_mac, "_unblock_mac": box.unblock_mac,
        "_block_services": box.block_services, "_clear_service_rules": box.clear_service_rules,
        "_bridge_get": box.get, "_bridge_post": box.post,
        "_notify_parents": nothing, "_sonos_warning": nothing, "_start_loop": nothing,
        "_arp_mac_set": set,
        "YAML_CHANGE_LOG": tmp_path / "devices-yaml-changes.jsonl",
        "_PARENT_UNLOCK_POLICY": tmp_path / "parent-unlock-policy.json",
        "_PARENT_UNLOCK_STATE": tmp_path / "parent-unlock-state.json",
        "_winddown_caps": {"at": 0.0, "ready": None},
        # The real stamp names a folder and a commit of this computer.
        "BUILD": {"git_sha": None,
                  "src_sha256": {"screen_time": None, "holds": None, "budgets": None},
                  "tree": "", "loaded_at": None},
    }.items():
        monkeypatch.setattr(st, name, stand_in)
    st.DEVICES_PATH.write_text(yaml.safe_dump(HOME, sort_keys=False, allow_unicode=True))
    st._load_config()
    st.HOLIDAYS_PATH.write_text(yaml.safe_dump(HOLIDAYS, allow_unicode=True))
    st._load_holidays()
    for reader, state in _consoles_read(st).items():
        monkeypatch.setattr(reader, "_cache", state)

    async def nintendo_adds(minutes, _keys, **_kwargs):
        if "nintendo" in box.refuses:
            raise TimeoutError
        return {"service": "nintendo", "status": "granted", "minutes": minutes, "devices": ["Switch de Sam"]}

    monkeypatch.setattr(st.nintendo_parental, "grant_extra", nintendo_adds)
    _seed_usage(st.DB_PATH, f"{NOW:%Y-%m-%d}", USAGE)
    _seed_credits(st.DB_PATH)
    return st, clock, box


async def _record(engine):
    st, clock, box = engine
    app = web.Application()
    st.register_screen_routes(app)
    async with TestClient(TestServer(app)) as client:
        r = Recording(st, client, clock, box)
        await _the_days_before(r)
        home = yaml.safe_load(st.DEVICES_PATH.read_text())
        await _the_evening(r)
    return {"clock": NOW.isoformat(), "home": home, "exchanges": r.exchanges}


def _differences(old, new, where=""):
    """Each place where 2 recordings differ, one readable line for each."""
    if isinstance(old, dict) and isinstance(new, dict):
        for key in old:
            if key not in new:
                yield f"{where}/{key}: the engine no longer sends it"
            else:
                yield from _differences(old[key], new[key], f"{where}/{key}")
        for key in new:
            if key not in old:
                yield f"{where}/{key}: new, {new[key]!r}"
    elif isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for i, pair in enumerate(zip(old, new)):
            yield from _differences(*pair, f"{where}/{i}")
    elif type(old) is not type(new) or old != new:
        yield f"{where}: was {old!r}, is {new!r}"


async def test_the_engine_answers_the_app_as_recorded(engine):
    recorded = json.loads(json.dumps(await _record(engine)))
    if WRITE:
        CONTRACT.parent.mkdir(exist_ok=True)
        CONTRACT.write_text(json.dumps(recorded, indent=2, ensure_ascii=False) + "\n",
                            encoding="utf-8")
        pytest.skip(f"wrote {len(recorded['exchanges'])} exchanges to {CONTRACT}")
    changed = list(_differences(json.loads(CONTRACT.read_text(encoding="utf-8")), recorded))
    assert not changed, (
        "The engine answers the app in another way than ui/contract/engine.json says:\n  "
        + "\n  ".join(changed[:30])
        + "\nIf you want this change, see the top of this file.")
