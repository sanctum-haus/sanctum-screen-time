"""Nintendo Switch parental-controls playtime.

The unofficial ``pynintendoparental`` client talks to the Nintendo Switch
Parental Controls app API. The read path refuses every write. The one granted
write is today's extra minutes. A bedtime confirmation is never sent. PIN,
bedtime, and the standing daily cap stay refused.

Credentials stay out of devices.yaml and out of /screen/status:

  ~/.sanctum/state/nintendo-parental-session   one-line session token
  ~/.sanctum/secrets/nintendo-parental-session accepted too; the engine may
                                               not be able to delete it
  ~/.sanctum/state/nintendo-parental.json      session token, mode 640,
                                               group sanctum

Prefer ``~/.sanctum/state``. Optional JSON key ``device`` selects a console
name or id when the account has more than one. ``timezone`` defaults to
America/Toronto.
"""

from __future__ import annotations

import asyncio
import copy
import grp
import json
import logging
import os
import re
import stat
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("force-flow.screen-time")

SECRET_DIR = Path.home() / ".sanctum" / "secrets"
TOKEN_DIR = Path.home() / ".sanctum" / "state"
TOKEN_PATH = TOKEN_DIR / "nintendo-parental.json"
TIMER_RESTORE_PATH = TOKEN_DIR / "nintendo-timer-restore.json"
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
SESSION_CANDIDATES = (
    TOKEN_DIR / "nintendo-parental-session",
    SECRET_DIR / "nintendo-parental-session",
)
DEFAULT_TIMEZONE = "America/Toronto"
POLL_SECONDS = 600
UNCONFIGURED_POLL_SECONDS = 30
MIN_REFRESH_GAP_SECONDS = 20

_DEVICE_WRITES = (
    "set_new_pin",
    "add_extra_time",
    "cancel_extra_time",
    "update_max_daily_playtime",
    "set_restriction_mode",
    "set_bedtime_alarm",
    "set_bedtime_end_time",
    "set_timer_mode",
    "set_daily_restrictions",
    "set_functional_restriction_level",
)
_APP_WRITES = ("set_safe_launch_setting",)
_API_WRITE_PREFIXES = (
    "async_update_",
    "async_confirm_",
    "async_set_",
    "async_delete_",
    "async_add_",
)
_SCREEN_KEYS = {
    "switch",
    "switch_2",
    "switch2",
    "nintendo_switch",
    "nintendo_switch_1",
    "nintendo_switch_2",
}
_TZ_RE = re.compile(r"[A-Za-z]+(?:[_-][A-Za-z]+)*/[A-Za-z0-9_+-]+")
_SECRET_RE = re.compile(
    r"(session_token|access_token|id_token)(['\"\s:=]+)(\S+)",
    re.IGNORECASE,
)

_cache: dict = {
    "configured": False,
    "fetched_at": None,
    "error": None,
    "blocked": None,
    "reason": "no_credentials",
    "device": None,
    "devices": [],
}
_last_network_at = 0.0
_refresh_lock = asyncio.Lock()


class NintendoWriteDisabled(RuntimeError):
    """Raised if anything tries to change Nintendo parental controls."""


def screen_tracks_nintendo(key, screen) -> bool:
    """True for an enrolled Switch screen."""
    key_l = str(key or "").lower()
    if key_l in _SCREEN_KEYS or key_l.startswith("nintendo_switch"):
        return True
    name = str((screen or {}).get("name") or "").upper()
    return name.startswith("SWITCH") or name.startswith("NINTENDO")


def cached_status() -> dict:
    """Last read. Never includes the session token."""
    return json.loads(json.dumps(_cache))


def _inside_window(now, start, end):
    if now is None or start is None or end is None:
        return None
    start = int(start)
    end = int(end)
    now = int(now)
    if start == 0 and end >= 1440:
        return True
    if start <= end:
        return start <= now < end
    return now >= start or now < end


def _clock_minutes(value):
    if value is None:
        return None
    if hasattr(value, "hour"):
        return int(value.hour) * 60 + int(value.minute)
    return int(value)


def assess(
    *,
    limit_minutes,
    used_minutes,
    remaining_minutes,
    forced_termination,
    bedtime_start_minutes,
    bedtime_end_minutes,
    now_minutes,
) -> dict:
    """Decide whether Nintendo's own rules are refusing play right now.

    ``limit_minutes`` below zero is Nintendo's "no daily cap". Zero is a
    lock. A used-up cap suspends the game only when forced termination is
    on. Alarm-only leaves play allowed and says so. Bedtime is a lock while
    it is enabled: play runs from the end of bedtime until the alarm.
    """
    limit = None if limit_minutes is None or int(limit_minutes) < 0 else int(limit_minutes)
    used = int(used_minutes or 0)
    if remaining_minutes is None or int(remaining_minutes) < 0:
        remaining = None if limit is None else max(0, limit - used)
    else:
        remaining = int(remaining_minutes)
    bedtime_on = (
        bedtime_end_minutes not in (None, 0)
        and bedtime_start_minutes is not None
    )
    inside = None
    if bedtime_on:
        inside = _inside_window(now_minutes, int(bedtime_end_minutes), int(bedtime_start_minutes))

    if limit == 0:
        blocked, reason = True, "zero_limit"
    elif inside is False:
        blocked, reason = True, "outside_window"
    elif limit is None:
        blocked, reason = False, "within_limit" if bedtime_on else "unrestricted"
    elif remaining == 0:
        if forced_termination is False:
            blocked, reason = False, "limit_reached_alarm"
        else:
            blocked, reason = True, "limit_reached"
    else:
        blocked, reason = False, "within_limit"

    def seconds(minutes):
        return None if minutes is None else int(minutes) * 60

    return {
        "blocked": blocked,
        "reason": reason,
        "today_limit_seconds": seconds(limit),
        "used_today_seconds": seconds(used),
        "remaining_seconds": seconds(remaining),
        "on_limit_reached": "ALARM" if forced_termination is False else "FORCE_SUSPEND",
        "window_start_minutes": int(bedtime_end_minutes) if bedtime_on else None,
        "window_end_minutes": int(bedtime_start_minutes) if bedtime_on else None,
        "inside_window": inside,
    }


def summarize(devices: list[dict], wanted: str | None) -> dict:
    """Pick the console this household's Switch screen follows."""
    chosen = _choose(devices, wanted)
    if chosen is None and wanted and devices:
        reason = "device_not_found"
        blocked = None
    elif chosen is None and len(devices) > 1:
        reason = "multiple_devices"
        blocked = None
    elif chosen is None:
        reason = "no_devices"
        blocked = None
    else:
        reason = chosen["reason"]
        blocked = chosen["blocked"]
    summary = {
        "blocked": blocked,
        "reason": reason,
        "device": None if chosen is None else chosen.get("name") or chosen.get("device_id"),
        "devices": devices,
    }
    if chosen is not None:
        for key in (
            "today_limit_seconds",
            "used_today_seconds",
            "remaining_seconds",
            "on_limit_reached",
            "window_start_minutes",
            "window_end_minutes",
            "inside_window",
            "model",
        ):
            if key in chosen:
                summary[key] = chosen[key]
    return summary


def _choose(devices: list[dict], wanted: str | None):
    if wanted:
        needle = wanted.casefold()
        matches = [
            row for row in devices
            if needle in (
                str(row.get("name") or "").casefold(),
                str(row.get("device_id") or "").casefold(),
            )
        ]
        if len(matches) == 1:
            return matches[0]
        return None
    if len(devices) == 1:
        return devices[0]
    return None


def _safe_error(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    text = _SECRET_RE.sub(r"\1\2<redacted>", text)
    return text[:240]


def _secret_mode_ok(path: Path) -> bool:
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False
    return (st.st_mode & 0o007) == 0


def _read_secret_nofollow(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path), flags)
    with os.fdopen(fd, "r", encoding="utf-8") as fh:
        return fh.read()


def _empty(reason: str, error: str | None = None) -> dict:
    return {
        "configured": False,
        "fetched_at": None,
        "error": error,
        "blocked": None,
        "reason": reason,
        "device": None,
        "devices": [],
    }


def _load_store() -> tuple[dict | None, str | None]:
    if TOKEN_PATH.is_symlink():
        return None, "secret_symlink_refused"
    if not TOKEN_PATH.is_file():
        return None, None
    if not _secret_mode_ok(TOKEN_PATH):
        return None, "secret_world_readable"
    try:
        data = json.loads(_read_secret_nofollow(TOKEN_PATH))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"secret_unreadable:{_safe_error(exc)}"
    token = data.get("session_token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token.strip():
        return None, "secret_missing_tokens"
    return data, None


def _write_store(store: dict) -> None:
    TOKEN_DIR.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(store, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".nintendo-parental.", dir=str(TOKEN_DIR))
    try:
        os.write(fd, payload.encode())
        os.fchmod(fd, 0o640)
        os.close(fd)
        fd = -1
        os.replace(tmp_name, TOKEN_PATH)
        tmp_name = ""
        os.chmod(TOKEN_PATH, 0o640)
        try:
            os.chown(TOKEN_PATH, -1, grp.getgrnam("sanctum").gr_gid)
        except (KeyError, PermissionError, OSError) as exc:
            log.warning("nintendo parental token file group not set to sanctum: %s", exc)
    finally:
        if fd >= 0:
            os.close(fd)
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _pending_session():
    """Return (path, value). A world-readable or symlinked file is (path, None)."""
    for path in SESSION_CANDIDATES:
        if path.is_symlink():
            return path, None
        if not path.is_file():
            continue
        if not _secret_mode_ok(path):
            return path, None
        try:
            text = _read_secret_nofollow(path).strip()
        except OSError:
            return path, None
        if text:
            return path, text
    return None, None


def _refuse_writes(parental) -> None:
    def refuse(*_args, **_kwargs):
        raise NintendoWriteDisabled(
            "screen-time never writes Nintendo parental controls"
        )

    api = getattr(parental, "api", None)
    if api is None:
        api = getattr(parental, "_api", None)
    if api is not None:
        for name in dir(api):
            if not name.startswith(_API_WRITE_PREFIXES):
                continue
            if callable(getattr(api, name, None)):
                setattr(api, name, refuse)
    for device in (getattr(parental, "devices", None) or {}).values():
        for name in _DEVICE_WRITES:
            if hasattr(device, name):
                setattr(device, name, refuse)
        apps = getattr(device, "applications", None) or {}
        for app in apps.values():
            for name in _APP_WRITES:
                if hasattr(app, name):
                    setattr(app, name, refuse)


def _device_row(device, now_minutes: int) -> dict:
    alarms = getattr(device, "alarms_enabled", None)
    end_m = _clock_minutes(getattr(device, "bedtime_end", None))
    start_m = _clock_minutes(getattr(device, "bedtime_alarm", None))
    if alarms is False or end_m in (None, 0):
        end_m = None
        start_m = None
    row = assess(
        limit_minutes=getattr(device, "limit_time", None),
        used_minutes=getattr(device, "today_playing_time", 0),
        remaining_minutes=getattr(device, "today_time_remaining", None),
        forced_termination=getattr(device, "forced_termination_mode", None),
        bedtime_start_minutes=start_m,
        bedtime_end_minutes=end_m,
        now_minutes=now_minutes,
    )
    row["name"] = getattr(device, "name", "") or ""
    row["device_id"] = getattr(device, "device_id", "") or ""
    row["model"] = str(getattr(device, "model", "") or "")
    players = []
    for player in (getattr(device, "players", None) or {}).values():
        nickname = getattr(player, "nickname", "") or ""
        if nickname:
            players.append(nickname)
    row["players"] = players
    return row


def _timezone(store: dict | None) -> str:
    raw = ""
    if isinstance(store, dict):
        raw = str(store.get("timezone") or "")
    if _TZ_RE.fullmatch(raw):
        return raw
    return DEFAULT_TIMEZONE


async def _read_with_token(token: str, wanted: str | None, timezone: str) -> tuple[dict, str | None]:
    import aiohttp
    from pynintendoparental import NintendoParental
    from pynintendoparental.authenticator import Authenticator

    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        from pynintendoparental.exceptions import NoDevicesFoundException

        auth = Authenticator(token, session)
        await auth.async_complete_login(use_session_token=True)
        try:
            parental = await NintendoParental.create(auth, timezone=timezone, lang="fr-CA")
        except NoDevicesFoundException:
            summary = summarize([], wanted)
            summary["configured"] = True
            summary["fetched_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
            summary["error"] = None
            fresh = getattr(auth, "session_token", None)
            rotated = fresh.strip() if isinstance(fresh, str) and fresh.strip() and fresh.strip() != token else None
            return summary, rotated
        _refuse_writes(parental)
        now = datetime.now(ZoneInfo(timezone))
        now_minutes = now.hour * 60 + now.minute
        rows = [_device_row(device, now_minutes) for device in parental.devices.values()]
        summary = summarize(rows, wanted)
        summary["configured"] = True
        summary["fetched_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        summary["error"] = None
        fresh = getattr(auth, "session_token", None)
        rotated = fresh.strip() if isinstance(fresh, str) and fresh.strip() and fresh.strip() != token else None
        return summary, rotated


async def refresh(*, force: bool = False) -> dict:
    """Read playtime, or return the cached view when Nintendo was just asked."""
    global _cache, _last_network_at
    async with _refresh_lock:
        store, problem = _load_store()
        path, session = _pending_session()
        if path is not None and session is None:
            _cache = _empty("secret_world_readable", "session file is world-accessible")
            return cached_status()
        if session:
            store = dict(store or {})
            store["session_token"] = session
            store.setdefault("timezone", DEFAULT_TIMEZONE)
            try:
                _write_store(store)
            except OSError as exc:
                _cache = _empty("secret_unreadable", _safe_error(exc))
                return cached_status()
            try:
                path.unlink()
            except OSError as exc:
                log.warning("nintendo session file left in place: %s", exc)
            log.info("nintendo parental session stored and the drop removed")

        token = None
        if isinstance(store, dict):
            raw = store.get("session_token")
            token = raw.strip() if isinstance(raw, str) else None
        if not token:
            if problem:
                _cache = _empty(problem.split(":", 1)[0], problem)
            else:
                _cache = _empty("no_credentials")
            return cached_status()

        wanted = None
        device = store.get("device") if isinstance(store, dict) else None
        if isinstance(device, str) and device.strip():
            wanted = device.strip()
        gap = time.monotonic() - _last_network_at
        if _cache.get("configured") and not force and gap < POLL_SECONDS and not session:
            return cached_status()
        if force and _cache.get("fetched_at") and gap < MIN_REFRESH_GAP_SECONDS and not session:
            return cached_status()

        try:
            result, rotated = await _read_with_token(token, wanted, _timezone(store))
            if rotated and isinstance(store, dict):
                updated = dict(store)
                updated["session_token"] = rotated
                _write_store(updated)
            _cache = result
            _last_network_at = time.monotonic()
            log.info(
                "nintendo parental read device=%s blocked=%s reason=%s",
                result.get("device"),
                result.get("blocked"),
                result.get("reason"),
            )
        except Exception as exc:
            log.warning("nintendo parental read failed: %s", _safe_error(exc))
            failed = dict(_cache)
            failed["error"] = _safe_error(exc)
            if not failed.get("configured"):
                failed = _empty("read_failed", _safe_error(exc))
            _cache = failed
        return cached_status()


_SWITCH_2 = re.compile(r"switch\s*2|\b2\b", re.IGNORECASE)


def switch_label(name: str) -> str | None:
    """Map a console name to a screen key. ``2`` marks Switch 2."""
    text = str(name or "")
    folded = text.casefold()
    if "switch" not in folded and not folded.startswith("nintendo"):
        return None
    if _SWITCH_2.search(text):
        return "nintendo_switch_2"
    return "nintendo_switch_1"


def select_grant_devices(devices: list[dict], screen_keys: list[str]) -> tuple[list[dict], str | None]:
    """Pick paired consoles for this grant.

    A child override passes every Switch key and grants each paired console
    once. One named Switch with two unnamed consoles is ambiguous.
    """
    keys = [key for key in screen_keys if screen_tracks_nintendo(key, {})]
    if not keys:
        return [], None
    rows = [row for row in devices or [] if isinstance(row, dict)]
    if not rows:
        return [], "no_devices"
    chosen = []
    seen = set()
    unlabeled = []
    for row in rows:
        label = switch_label(row.get("name") or "")
        device_id = str(row.get("device_id") or "")
        if label and label not in keys:
            continue
        if label is None:
            unlabeled.append(row)
            continue
        if device_id in seen:
            continue
        seen.add(device_id)
        chosen.append(row)
    if unlabeled:
        if len(keys) >= 2 or len(rows) == 1:
            for row in unlabeled:
                device_id = str(row.get("device_id") or "")
                if device_id in seen:
                    continue
                seen.add(device_id)
                chosen.append(row)
        elif not chosen:
            return [], "ambiguous"
    if not chosen:
        return [], "device_not_found" if rows else "no_devices"
    return chosen, None


def _guard_extra_time(api, *, allow_bedtime_today: bool = False) -> None:
    """Allow today's extra minutes. The standing bedtime alarm stays refused.

    ``allow_bedtime_today`` permits the one confirm Nintendo asks for when
    today's extra time runs into the alarm. That confirm is today's grant.
    It is not ``update_play_timer`` and it does not set the weekday alarm.
    """
    update = api.async_update_extra_playing_time
    confirm = api.async_confirm_extra_playing_time

    async def guarded_update(device_id, additional_time=None, cancel=False):
        if cancel or additional_time is None or int(additional_time) < 1:
            raise NintendoWriteDisabled(
                "screen-time never writes Nintendo parental controls"
            )
        return await update(device_id, additional_time=int(additional_time), cancel=False)

    async def guarded_confirm(device_id, additional_time, with_bedtime):
        if with_bedtime and not allow_bedtime_today:
            raise NintendoWriteDisabled(
                "screen-time does not move Nintendo bedtime"
            )
        return await confirm(device_id, int(additional_time), bool(with_bedtime))

    parental = type("Parental", (), {"api": api, "devices": {}})()
    _refuse_writes(parental)
    api.async_update_extra_playing_time = guarded_update
    api.async_confirm_extra_playing_time = guarded_confirm


def _device_capped(row: dict) -> bool:
    return row.get("today_limit_seconds") is not None


async def _open_grant_api(*, allow_bedtime_today: bool = False):
    store, problem = _load_store()
    token = None
    if isinstance(store, dict):
        raw = store.get("session_token")
        token = raw.strip() if isinstance(raw, str) else None
    if not token:
        raise RuntimeError(problem or "no_credentials")
    import aiohttp
    from pynintendoparental import NintendoParental
    from pynintendoparental.authenticator import Authenticator

    timeout = aiohttp.ClientTimeout(total=30)
    session = aiohttp.ClientSession(timeout=timeout)
    try:
        auth = Authenticator(token, session)
        await auth.async_complete_login(use_session_token=True)
        parental = await NintendoParental.create(
            auth, timezone=_timezone(store), lang="fr-CA"
        )
        api = getattr(parental, "api", None) or getattr(parental, "_api", None)
        if api is None:
            raise RuntimeError("grant_failed")
        _guard_extra_time(api, allow_bedtime_today=allow_bedtime_today)
    except Exception:
        await session.close()
        raise
    return session, api


def _bedtime_today(row: dict, until: datetime | None, now: datetime) -> bool:
    """True when today's extra time has to cover the alarm, not the daily cap."""
    if until is None:
        return False
    if row.get("inside_window") is False or row.get("reason") == "outside_window":
        return True
    end = row.get("window_end_minutes")
    if end is None:
        return False
    if until.date() > now.date():
        return True
    return (until.hour * 60 + until.minute) > int(end)


async def grant_extra(
    minutes: int,
    screen_keys: list[str],
    *,
    api=None,
    until: datetime | None = None,
    now: datetime | None = None,
) -> dict:
    """Add extra minutes on the paired Switches.

    When ``until`` runs into the bedtime alarm, the confirm Nintendo asks for
    includes today's alarm. The standing bedtime is not edited.
    """
    service = "nintendo"
    status = cached_status()
    if not status.get("configured"):
        return {"service": service, "status": "skipped", "reason": status.get("reason") or "no_credentials"}
    if status.get("error"):
        return {"service": service, "status": "skipped", "reason": "read_failed"}
    chosen, problem = select_grant_devices(status.get("devices") or [], screen_keys)
    if problem:
        return {"service": service, "status": "skipped", "reason": problem}
    capped = [row for row in chosen if _device_capped(row)]
    if not capped:
        return {"service": service, "status": "skipped", "reason": "uncapped"}
    clock = now or datetime.now()
    during = any(_bedtime_today(row, until, clock) for row in capped)
    # A warm cache plus an override test must not add minutes on a live Switch.
    if api is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return {"service": service, "status": "skipped", "reason": "test_guard"}
    own_session = None
    if api is None:
        own_session, api = await _open_grant_api(allow_bedtime_today=during)
    else:
        _guard_extra_time(api, allow_bedtime_today=during)
    try:
        granted = []
        bedtime = False
        for row in capped:
            device_id = row.get("device_id")
            if not device_id:
                continue
            include = _bedtime_today(row, until, clock)
            response = await api.async_update_extra_playing_time(device_id, int(minutes))
            payload = response.get("json") if isinstance(response, dict) else None
            if isinstance(payload, dict) and payload.get("nextStepDetail"):
                await api.async_confirm_extra_playing_time(
                    device_id, int(minutes), include
                )
                bedtime = bedtime or include
            name = row.get("name") or device_id
            granted.append(name)
        if not granted:
            return {"service": service, "status": "failed", "reason": "grant_failed"}
        result = {
            "service": service,
            "status": "granted",
            "minutes": int(minutes),
            "devices": granted,
        }
        if bedtime:
            result["bedtime_today"] = True
        return result
    finally:
        if own_session is not None:
            await own_session.close()




def _load_timer_restore() -> dict | None:
    if not TIMER_RESTORE_PATH.is_file():
        return None
    try:
        data = json.loads(TIMER_RESTORE_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("devices"), dict):
        return None
    return data


def _save_timer_restore(record: dict) -> None:
    path = TIMER_RESTORE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(record, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".nintendo-timer.", dir=str(path.parent))
    try:
        os.write(fd, payload.encode())
        os.fchmod(fd, 0o640)
        os.close(fd)
        fd = -1
        os.replace(tmp_name, path)
        tmp_name = ""
        os.chmod(path, 0o640)
        try:
            os.chown(path, -1, grp.getgrnam("sanctum").gr_gid)
        except (KeyError, PermissionError, OSError):
            pass
    finally:
        if fd >= 0:
            os.close(fd)
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _clear_timer_restore() -> None:
    try:
        TIMER_RESTORE_PATH.unlink()
    except FileNotFoundError:
        pass


def build_locked_regulations(regs: dict, weekday: int) -> dict:
    """Return a copy of playTimerRegulations with today set to 0m + FORCED_TERMINATION."""
    locked = copy.deepcopy(regs)
    locked["restrictionMode"] = "FORCED_TERMINATION"
    mode = str(locked.get("timerMode") or "DAILY").upper()
    if mode == "EACH_DAY_OF_THE_WEEK":
        by_day = locked.setdefault("eachDayOfTheWeekRegulations", {})
        day_reg = by_day.setdefault(_DAYS[int(weekday) % 7], {})
        day_reg["timeToPlayInOneDay"] = {"enabled": True, "limitTime": 0}
    else:
        daily = locked.setdefault("dailyRegulations", {})
        daily["timeToPlayInOneDay"] = {"enabled": True, "limitTime": 0}
    return locked


def _guard_lock_api(api) -> None:
    """Allow play-timer lock/restore and extra-time cancel only."""
    update_timer = api.async_update_play_timer
    update_extra = api.async_update_extra_playing_time

    async def guarded_extra(device_id, additional_time=None, cancel=False):
        if not cancel:
            raise NintendoWriteDisabled("screen-time lock path only cancels extra time")
        return await update_extra(device_id, cancel=True)

    async def guarded_timer(device_id, play_timer_regulations):
        if not isinstance(play_timer_regulations, dict):
            raise NintendoWriteDisabled("invalid play timer regulations")
        return await update_timer(device_id, play_timer_regulations)

    def refuse(*_args, **_kwargs):
        raise NintendoWriteDisabled("screen-time never writes Nintendo parental controls")

    for name in dir(api):
        if not name.startswith(_API_WRITE_PREFIXES):
            continue
        if callable(getattr(api, name, None)):
            setattr(api, name, refuse)
    api.async_update_play_timer = guarded_timer
    api.async_update_extra_playing_time = guarded_extra


async def _open_lock_api():
    store, problem = _load_store()
    token = None
    if isinstance(store, dict):
        raw = store.get("session_token")
        token = raw.strip() if isinstance(raw, str) else None
    if not token:
        raise RuntimeError(problem or "no_credentials")
    import aiohttp
    from pynintendoparental import NintendoParental
    from pynintendoparental.authenticator import Authenticator

    timeout = aiohttp.ClientTimeout(total=30)
    session = aiohttp.ClientSession(timeout=timeout)
    try:
        auth = Authenticator(token, session)
        await auth.async_complete_login(use_session_token=True)
        parental = await NintendoParental.create(
            auth, timezone=_timezone(store), lang="fr-CA"
        )
        api = getattr(parental, "api", None) or getattr(parental, "_api", None)
        if api is None:
            raise RuntimeError("lock_failed")
        _guard_lock_api(api)
    except Exception:
        await session.close()
        raise
    return session, api


async def lock_today(
    screen_keys: list[str],
    until: datetime,
    *,
    api=None,
    now: datetime | None = None,
) -> dict:
    """Suspend paired Switches today (0m + FORCED_TERMINATION) and schedule restore."""
    service = "nintendo"
    status = cached_status()
    if not status.get("configured"):
        return {"service": service, "status": "skipped", "reason": status.get("reason") or "no_credentials"}
    if status.get("error"):
        return {"service": service, "status": "skipped", "reason": "read_failed"}
    chosen, problem = select_grant_devices(status.get("devices") or [], screen_keys)
    if problem:
        return {"service": service, "status": "skipped", "reason": problem}
    if api is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return {"service": service, "status": "skipped", "reason": "test_guard"}
    clock = now or datetime.now()
    if until.date() == clock.date() and until > clock:
        restore_at = until.replace(second=0, microsecond=0)
    else:
        restore_at = (
            clock.replace(hour=0, minute=0, second=0, microsecond=0)
            + timedelta(days=1, minutes=5)
        )
    own_session = None
    if api is None:
        own_session, api = await _open_lock_api()
    else:
        _guard_lock_api(api)
    try:
        existing = _load_timer_restore() or {"devices": {}}
        saved_devices = dict(existing.get("devices") or {})
        locked_names = []
        for row in chosen:
            device_id = row.get("device_id")
            if not device_id:
                continue
            pcs_resp = await api.async_get_device_parental_control_setting(device_id)
            pcs = pcs_resp.get("json") if isinstance(pcs_resp, dict) else None
            if not isinstance(pcs, dict):
                continue
            extra = (
                pcs.get("ownedDevice", {})
                .get("device", {})
                .get("extraPlayingTime")
            )
            if extra:
                await api.async_update_extra_playing_time(device_id, cancel=True)
            regs = pcs.get("playTimerRegulations")
            if not isinstance(regs, dict):
                continue
            if device_id not in saved_devices:
                saved_devices[device_id] = copy.deepcopy(regs)
            locked_regs = build_locked_regulations(saved_devices[device_id], clock.weekday())
            await api.async_update_play_timer(device_id, locked_regs)
            locked_names.append(row.get("name") or device_id)
        if not locked_names:
            return {"service": service, "status": "failed", "reason": "lock_failed"}
        _save_timer_restore({
            "restore_at": restore_at.isoformat(timespec="seconds"),
            "devices": saved_devices,
        })
        log.info("nintendo locked devices=%s restores %s", locked_names, restore_at.isoformat(timespec="seconds"))
        return {
            "service": service,
            "status": "locked",
            "devices": locked_names,
            "restore_at": restore_at.isoformat(timespec="seconds"),
        }
    finally:
        if own_session is not None:
            await own_session.close()


async def restore_if_due(now: datetime | None = None, *, api=None, force: bool = False) -> dict:
    """Restore saved Nintendo Switch playTimerRegulations once the lock expires (or on resume)."""
    record = _load_timer_restore()
    if not record:
        return {"service": "nintendo", "status": "idle"}
    clock = now or datetime.now()
    if not force:
        try:
            restore_at = datetime.fromisoformat(str(record.get("restore_at") or ""))
        except ValueError:
            return {"service": "nintendo", "status": "failed", "reason": "bad_restore"}
        if clock < restore_at:
            return {"service": "nintendo", "status": "waiting", "restore_at": record["restore_at"]}
    if api is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return {"service": "nintendo", "status": "skipped", "reason": "test_guard"}
    own_session = None
    if api is None:
        own_session, api = await _open_lock_api()
    else:
        _guard_lock_api(api)
    try:
        for device_id, regs in (record.get("devices") or {}).items():
            await api.async_update_play_timer(device_id, regs)
        _clear_timer_restore()
        log.info("nintendo play timers restored (%d device(s))", len(record.get("devices") or {}))
        return {"service": "nintendo", "status": "restored"}
    finally:
        if own_session is not None:
            await own_session.close()


async def restore_now(*, api=None) -> dict:
    return await restore_if_due(api=api, force=True)


def _seconds_until_restore(now: datetime | None = None) -> float | None:
    record = _load_timer_restore()
    if not record:
        return None
    try:
        restore_at = datetime.fromisoformat(str(record.get("restore_at") or ""))
    except ValueError:
        return None
    clock = now or datetime.now()
    return (restore_at - clock).total_seconds()


async def poll_forever() -> None:
    """Slow read. Never on the 30-second enforcement tick."""
    while True:
        try:
            await restore_if_due()
            status = await refresh()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("nintendo parental poll failed: %s", _safe_error(exc))
            status = _cache
        delay = (
            POLL_SECONDS
            if status.get("configured") or status.get("reason") == "read_failed"
            else UNCONFIGURED_POLL_SECONDS
        )
        wait = _seconds_until_restore()
        if wait is not None and 0 < wait < delay:
            delay = wait + 1
        await asyncio.sleep(delay)
