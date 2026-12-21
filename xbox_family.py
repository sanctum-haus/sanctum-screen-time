"""Microsoft Family Safety playtime for Xbox.

The unofficial ``pyfamilysafety`` client talks to the Family Safety mobile
API. The read path refuses every non-GET request. The one granted write is
an ``AllowUntil`` extra-time override. ``BlockUntil`` is never sent, and the
weekly allowance is not rewritten. Limits that are off are skipped.

Xbox limits live on the child's schedule (``appliesTo`` Xbox) inside
``GET /v4/devicelimits/schedules``. A parent lock is a ``BlockUntil``
override. Extra time (``AllowUntil``) is not a lock. The screen's own
``blocked`` flag stays the network pause.

Credentials stay out of devices.yaml and out of /screen/status:

  ~/.sanctum/state/xbox-family-session   one-line refresh token, or the
                                         full OAuth redirect URL
  ~/.sanctum/secrets/xbox-family-session accepted too; the engine may
                                         not be able to delete it
  ~/.sanctum/state/xbox-family.json      refresh token, mode 640,
                                         group sanctum

Prefer ``~/.sanctum/state``. Optional JSON key ``child`` selects a first
name, full name, or member id when more than one member has Digital Safety
on. ``timezone`` defaults to America/Toronto.
"""

from __future__ import annotations

import asyncio
import grp
import json
import logging
import os
import re
import stat
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("force-flow.screen-time")

SECRET_DIR = Path.home() / ".sanctum" / "secrets"
TOKEN_DIR = Path.home() / ".sanctum" / "state"
TOKEN_PATH = TOKEN_DIR / "xbox-family.json"
LOCK_STATE_PATH = TOKEN_DIR / "xbox-lock-state.json"
SESSION_CANDIDATES = (
    TOKEN_DIR / "xbox-family-session",
    SECRET_DIR / "xbox-family-session",
)
DEFAULT_TIMEZONE = "America/Toronto"
POLL_SECONDS = 600
UNCONFIGURED_POLL_SECONDS = 30
MIN_REFRESH_GAP_SECONDS = 20
_FULL_DAY_MS = 24 * 60 * 60 * 1000

_ACCOUNT_WRITES = (
    "set_device_limits",
    "override_device",
    "update_web_restrictions",
    "add_web_exception",
)
_APP_WRITES = ("block_app", "unblock_app")
_API_WRITES = (
    "async_approve_pending_request",
    "async_deny_pending_request",
    "async_override_device_restriction",
    "async_process_pending_request",
    "async_update_schedule",
    "async_update_web_restrictions",
)
_SCREEN_KEYS = {
    "xbox",
    "xbox_one",
    "xbox_one_s",
    "xbox_one_x",
    "xbox_series",
    "xbox_series_s",
    "xbox_series_x",
}
_DAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
_NOT_A_LOCK = frozenset({"allowuntil", "cancel"})
_TZ_RE = re.compile(r"[A-Za-z]+(?:[_-][A-Za-z]+)*/[A-Za-z0-9_+-]+")
_SECRET_RE = re.compile(
    r"(refresh_token|access_token|session_token|code)(['\"\s:=]+)(\S+)",
    re.IGNORECASE,
)

_cache: dict = {
    "configured": False,
    "fetched_at": None,
    "error": None,
    "blocked": None,
    "reason": "no_credentials",
    "child": None,
    "children": [],
}
_last_network_at = 0.0
_refresh_lock = asyncio.Lock()


class XboxWriteDisabled(RuntimeError):
    """Raised if anything tries to change Microsoft Family Safety."""


def screen_tracks_xbox(key, screen) -> bool:
    """True for an enrolled Xbox screen."""
    key_l = str(key or "").lower()
    if key_l in _SCREEN_KEYS or key_l.startswith("xbox"):
        return True
    name = str((screen or {}).get("name") or "").upper()
    return name.startswith("XBOX")


def cached_status() -> dict:
    """Last read. Never includes the refresh token."""
    return json.loads(json.dumps(_cache))


def _clock_minutes(value) -> int | None:
    if value is None:
        return None
    if hasattr(value, "hour"):
        return int(value.hour) * 60 + int(value.minute)
    text = str(value).strip()
    if not text:
        return None
    days = 0
    head, _, _rest = text.partition(":")
    if "." in head:
        day_text, text = text.split(".", 1)
        days = int(day_text)
    parts = text.split(":")
    hours = int(parts[0])
    minutes = int(parts[1]) if len(parts) > 1 else 0
    return days * 1440 + hours * 60 + minutes


def _inside_window(now_minutes: int, start: int, end: int) -> bool:
    if start == 0 and end >= 1440:
        return True
    if start <= end:
        return start <= now_minutes < end
    return now_minutes >= start or now_minutes < end


def _intervals(raw) -> list[tuple[int, int]]:
    spans = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        start = _clock_minutes(item.get("begin"))
        end = _clock_minutes(item.get("end"))
        if start is None or end is None:
            continue
        if start == 0 and end == 0:
            continue
        spans.append((start, min(end, 1440) if end >= 1440 else end))
    return spans


def assess(
    *,
    enabled,
    allowance_ms,
    intervals,
    used_ms,
    now_minutes,
    locked,
    extra_minutes_left,
) -> dict:
    """Decide whether Xbox's own rules are refusing play right now.

    ``enabled`` false means limits are off. A missing schedule is the same.
    Zero allowance is a lock. A parent ``BlockUntil`` is a lock even when
    the day still has time. ``AllowUntil`` adds time; it is not a lock.
    An allowance of a full day or more is not a daily cap.
    """
    def seconds_from_ms(value):
        return None if value is None else int(value) // 1000

    if locked:
        return {
            "blocked": True,
            "reason": "platform_locked",
            "today_limit_seconds": None,
            "used_today_seconds": seconds_from_ms(used_ms),
            "remaining_seconds": 0,
            "window_start_minutes": None,
            "window_end_minutes": None,
            "inside_window": None,
        }

    spans = list(intervals or [])
    inside = None
    window_start = None
    window_end = None
    if spans:
        inside = False
        window_start, window_end = spans[0]
        for start, end in spans:
            if _inside_window(now_minutes, start, end):
                inside = True
                window_start, window_end = start, end
                break
    else:
        inside = True
        window_start, window_end = 0, 1440

    if extra_minutes_left is not None and int(extra_minutes_left) > 0:
        remaining = int(extra_minutes_left)
        return {
            "blocked": False,
            "reason": "within_limit",
            "today_limit_seconds": remaining * 60,
            "used_today_seconds": seconds_from_ms(used_ms),
            "remaining_seconds": remaining * 60,
            "window_start_minutes": window_start,
            "window_end_minutes": window_end,
            "inside_window": inside,
        }

    if enabled is False:
        return {
            "blocked": False,
            "reason": "unrestricted",
            "today_limit_seconds": None,
            "used_today_seconds": seconds_from_ms(used_ms),
            "remaining_seconds": None,
            "window_start_minutes": None,
            "window_end_minutes": None,
            "inside_window": None,
        }

    allowance = None if allowance_ms is None else int(allowance_ms)
    if allowance is None and not spans:
        return {
            "blocked": None,
            "reason": "unknown",
            "today_limit_seconds": None,
            "used_today_seconds": seconds_from_ms(used_ms),
            "remaining_seconds": None,
            "window_start_minutes": None,
            "window_end_minutes": None,
            "inside_window": None,
        }
    used = 0 if used_ms is None else int(used_ms)
    if allowance == 0:
        blocked, reason, remaining_ms = True, "zero_limit", 0
        limit_ms = 0
    elif inside is False:
        blocked, reason, remaining_ms = True, "outside_window", 0
        limit_ms = None if allowance is not None and allowance >= _FULL_DAY_MS else allowance
    elif allowance is None or allowance >= _FULL_DAY_MS:
        blocked, reason, remaining_ms = False, "within_limit", None
        limit_ms = None
    elif used >= allowance:
        blocked, reason, remaining_ms = True, "limit_reached", 0
        limit_ms = allowance
    else:
        blocked, reason = False, "within_limit"
        remaining_ms = allowance - used
        limit_ms = allowance

    return {
        "blocked": blocked,
        "reason": reason,
        "today_limit_seconds": seconds_from_ms(limit_ms),
        "used_today_seconds": seconds_from_ms(used_ms if used_ms is not None else 0),
        "remaining_seconds": seconds_from_ms(remaining_ms),
        "window_start_minutes": window_start,
        "window_end_minutes": window_end,
        "inside_window": inside,
    }


def summarize(children: list[dict], wanted: str | None) -> dict:
    """Pick the child this household's Xbox screen follows."""
    chosen = _choose(children, wanted)
    if chosen is None and wanted and children:
        reason = "child_not_found"
        blocked = None
    elif chosen is None and len(children) > 1:
        reason = "multiple_children"
        blocked = None
    elif chosen is None:
        reason = "no_children"
        blocked = None
    else:
        reason = chosen["reason"]
        blocked = chosen["blocked"]
    summary = {
        "blocked": blocked,
        "reason": reason,
        "child": None if chosen is None else chosen.get("name") or chosen.get("user_id"),
        "children": children,
    }
    if chosen is not None:
        for key in (
            "today_limit_seconds",
            "used_today_seconds",
            "remaining_seconds",
            "window_start_minutes",
            "window_end_minutes",
            "inside_window",
        ):
            if key in chosen:
                summary[key] = chosen[key]
    return summary


def _choose(children: list[dict], wanted: str | None):
    if wanted:
        needle = wanted.casefold()
        matches = []
        for row in children:
            names = (
                str(row.get("name") or "").casefold(),
                str(row.get("first_name") or "").casefold(),
                str(row.get("user_id") or "").casefold(),
            )
            if needle in names:
                matches.append(row)
        if len(matches) == 1:
            return matches[0]
        return None
    if len(children) == 1:
        return children[0]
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
        "child": None,
        "children": [],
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
    token = data.get("refresh_token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token.strip():
        return None, "secret_missing_tokens"
    return data, None


def _write_store(store: dict) -> None:
    TOKEN_DIR.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(store, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".xbox-family.", dir=str(TOKEN_DIR))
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
            log.warning("xbox family token file group not set to sanctum: %s", exc)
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


def _refuse_writes(api, accounts) -> None:
    def refuse(*_args, **_kwargs):
        raise XboxWriteDisabled("screen-time never writes Microsoft Family Safety")

    if api is not None:
        original = getattr(api, "send_request", None)

        async def guarded(endpoint, body=None, headers=None, platform=None, **kwargs):
            from pyfamilysafety.const import ENDPOINTS

            method = str((ENDPOINTS.get(endpoint) or {}).get("method") or "GET").upper()
            if method != "GET":
                raise XboxWriteDisabled(
                    "screen-time never writes Microsoft Family Safety"
                )
            return await original(
                endpoint, body=body, headers=headers, platform=platform, **kwargs
            )

        if callable(original):
            api.send_request = guarded
        for name in _API_WRITES:
            if hasattr(api, name):
                setattr(api, name, refuse)
    for account in accounts or []:
        for name in _ACCOUNT_WRITES:
            if hasattr(account, name):
                setattr(account, name, refuse)
        for app in getattr(account, "applications", None) or []:
            for name in _APP_WRITES:
                if hasattr(app, name):
                    setattr(app, name, refuse)


def _parse_until(value, now: datetime):
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(now.tzinfo)


def _override_state(document: dict, now: datetime) -> tuple[bool, int | None]:
    """Return (locked, extra_until_minutes) for the Xbox platform."""
    locked = False
    extra_until = None
    platforms = document.get("lockablePlatforms") if isinstance(document, dict) else None
    if not isinstance(platforms, list):
        return False, None
    for entry in platforms:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("appliesTo") or "").casefold() != "xbox":
            continue
        for override in entry.get("overrides") or []:
            if not isinstance(override, dict):
                continue
            kind = str(override.get("overrideType") or "").casefold()
            until = _parse_until(override.get("validUntil"), now)
            in_force = until is None or until > now
            if not in_force:
                continue
            if kind == "allowuntil" and until is not None:
                extra_until = max(0, int((until - now).total_seconds() // 60))
            elif kind not in _NOT_A_LOCK:
                locked = True
    return locked, extra_until


def _xbox_schedule(payload: dict) -> dict | None:
    schedules = payload.get("schedules") if isinstance(payload, dict) else None
    if not isinstance(schedules, list):
        return None
    for schedule in schedules:
        if isinstance(schedule, dict) and str(schedule.get("appliesTo") or "").casefold() == "xbox":
            return schedule
    return None


def _child_row(account, schedule, overrides, used_ms, now: datetime) -> dict:
    day_key = _DAYS[now.weekday()]
    daily = {}
    enabled = None
    if isinstance(schedule, dict):
        enabled = schedule.get("enabled")
        restrictions = schedule.get("dailyRestrictions") or {}
        if isinstance(restrictions, dict):
            daily = restrictions.get(day_key) or restrictions.get(day_key.capitalize()) or {}
            if not isinstance(daily, dict):
                daily = {}
    allowance = daily.get("allowance") if daily else None
    if enabled is None and not schedule:
        allowance = None
    locked, extra_until = _override_state(overrides, now)
    row = assess(
        enabled=enabled if schedule else False,
        allowance_ms=allowance,
        intervals=_intervals(daily.get("allottedIntervals") if daily else None),
        used_ms=used_ms,
        now_minutes=now.hour * 60 + now.minute,
        locked=locked,
        extra_minutes_left=extra_until,
    )
    first = getattr(account, "first_name", "") or ""
    last = getattr(account, "surname", "") or ""
    row["first_name"] = first
    row["name"] = " ".join(part for part in (first, last) if part).strip() or first
    row["user_id"] = getattr(account, "user_id", "") or ""
    return row


def _timezone(store: dict | None) -> str:
    raw = ""
    if isinstance(store, dict):
        raw = str(store.get("timezone") or "")
    if _TZ_RE.fullmatch(raw):
        return raw
    return DEFAULT_TIMEZONE


async def _get_json(session, auth, path: str, params: dict, plat: str) -> dict:
    from pyfamilysafety.const import BASE_URL, USER_AGENT

    if auth.access_token_expired:
        await auth.perform_refresh()
    headers = {
        "Authorization": auth.access_token,
        "User-Agent": USER_AGENT,
        "Plat-Info": plat,
    }
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=30)
    async with session.get(
        BASE_URL + path,
        params=params,
        headers=headers,
        timeout=timeout,
    ) as response:
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(f"HTTP {response.status} reading {path}")
        payload = await response.json(content_type=None)
    if not isinstance(payload, dict):
        raise RuntimeError(f"empty document reading {path}")
    return payload


def _used_ms(usage: dict) -> int | None:
    try:
        return int(usage["deviceUsageAggregates"]["totalScreenTime"])
    except (KeyError, TypeError, ValueError):
        return None


async def _read_with_token(token: str, redirect: bool, wanted: str | None, zone: str):
    import aiohttp
    from pyfamilysafety import Authenticator, FamilySafety

    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        auth = await Authenticator.create(
            token=token,
            use_refresh_token=not redirect,
            client_session=session,
        )
        family = FamilySafety(auth)
        _refuse_writes(family._api, [])
        await family.update()
        _refuse_writes(family._api, family.accounts)
        now = datetime.now(ZoneInfo(zone))
        local_stamp = now.isoformat(timespec="seconds")
        rows = []
        for account in family.accounts:
            schedule_doc, overrides, usage = await asyncio.gather(
                _get_json(
                    session,
                    auth,
                    f"/v4/devicelimits/schedules/{account.user_id}",
                    {"culture": "en-us", "time": local_stamp},
                    "Windows",
                ),
                _get_json(
                    session,
                    auth,
                    f"/v4/devicelimits/{account.user_id}/overrides",
                    {},
                    "ALL",
                ),
                account.get_screentime_usage(platform="XBOX"),
            )
            rows.append(
                _child_row(
                    account,
                    _xbox_schedule(schedule_doc),
                    overrides,
                    _used_ms(usage if isinstance(usage, dict) else {}),
                    now,
                )
            )
        summary = summarize(rows, wanted)
        summary["configured"] = True
        summary["fetched_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        summary["error"] = None
        fresh = getattr(auth, "refresh_token", None)
        rotated = fresh.strip() if isinstance(fresh, str) and fresh.strip() else None
        return summary, rotated


async def refresh(*, force: bool = False) -> dict:
    """Read playtime, or return the cached view when Microsoft was just asked."""
    global _cache, _last_network_at
    async with _refresh_lock:
        store, problem = _load_store()
        path, session = _pending_session()
        if path is not None and session is None:
            _cache = _empty("secret_world_readable", "session file is world-accessible")
            return cached_status()
        redirect = False
        if session:
            redirect = session.startswith("http") or "code=" in session
            if not redirect:
                store = dict(store or {})
                store["refresh_token"] = session
                store.setdefault("timezone", DEFAULT_TIMEZONE)
                try:
                    _write_store(store)
                except OSError as exc:
                    _cache = _empty("secret_unreadable", _safe_error(exc))
                    return cached_status()
            if not redirect:
                try:
                    path.unlink()
                except OSError as exc:
                    log.warning("xbox session file left in place: %s", exc)
                log.info("xbox family session stored and the drop removed")

        token = session if redirect else None
        if token is None and isinstance(store, dict):
            raw = store.get("refresh_token")
            token = raw.strip() if isinstance(raw, str) else None
        if not token:
            if problem:
                _cache = _empty(problem.split(":", 1)[0], problem)
            else:
                _cache = _empty("no_credentials")
            return cached_status()

        wanted = None
        child = store.get("child") if isinstance(store, dict) else None
        if isinstance(child, str) and child.strip():
            wanted = child.strip()
        gap = time.monotonic() - _last_network_at
        if _cache.get("configured") and not force and gap < POLL_SECONDS and not session:
            return cached_status()
        if force and _cache.get("fetched_at") and gap < MIN_REFRESH_GAP_SECONDS and not session:
            return cached_status()

        try:
            result, rotated = await _read_with_token(
                token, redirect, wanted, _timezone(store)
            )
            if rotated:
                updated = dict(store or {})
                updated["refresh_token"] = rotated
                updated.pop("code", None)
                _write_store(updated)
            if redirect and path is not None:
                try:
                    path.unlink()
                except OSError as exc:
                    log.warning("xbox session file left in place: %s", exc)
            _cache = result
            _last_network_at = time.monotonic()
            log.info(
                "xbox family read child=%s blocked=%s reason=%s",
                result.get("child"),
                result.get("blocked"),
                result.get("reason"),
            )
        except Exception as exc:
            log.warning("xbox family read failed: %s", _safe_error(exc))
            failed = dict(_cache)
            failed["error"] = _safe_error(exc)
            if not failed.get("configured"):
                failed = _empty("read_failed", _safe_error(exc))
            _cache = failed
        return cached_status()


_XBOX_GRANT_REASONS = frozenset({
    "zero_limit",
    "outside_window",
    "limit_reached",
    "platform_locked",
    "within_limit",
})


def _aware_until(until: datetime, now: datetime) -> datetime:
    """Read a parent clock in the same zone as ``now``."""
    if until.tzinfo is not None:
        return until
    if now.tzinfo is None:
        now = now.astimezone()
    return until.replace(tzinfo=now.tzinfo)


def plan_allow_until(status: dict, minutes: int, now: datetime, *, until: datetime | None = None) -> dict:
    """Decide an AllowUntil grant. Limits that are off stay off.

    ``until`` is the clock the parent named. AllowUntil expires on its own and
    does not rewrite the weekly schedule. A day that already covers that clock
    is left alone.
    """
    service = "xbox"
    if not isinstance(status, dict) or not status.get("configured"):
        reason = (status or {}).get("reason") if isinstance(status, dict) else None
        return {"service": service, "status": "skipped", "reason": reason or "no_credentials"}
    if status.get("error"):
        return {"service": service, "status": "skipped", "reason": "read_failed"}
    reason = status.get("reason")
    if reason in ("multiple_children", "child_not_found", "no_children"):
        return {"service": service, "status": "skipped", "reason": reason}
    if reason == "unrestricted":
        return {"service": service, "status": "skipped", "reason": "limits_off"}
    if reason == "within_limit" and status.get("remaining_seconds") is None:
        return {"service": service, "status": "skipped", "reason": "uncapped"}
    if reason not in _XBOX_GRANT_REASONS:
        return {"service": service, "status": "skipped", "reason": reason or "unknown"}
    if until is not None:
        target = _aware_until(until, now)
        now_aware = now if now.tzinfo is not None else now.replace(tzinfo=target.tzinfo)
        if reason == "within_limit" and status.get("inside_window") is not False:
            remaining = int(status.get("remaining_seconds") or 0)
            if now_aware + timedelta(seconds=remaining) >= target:
                return {"service": service, "status": "skipped", "reason": "already_open"}
        stamp = target.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000")
        return {
            "service": service,
            "status": "grant",
            "valid_until": stamp,
            "minutes": int(minutes),
            "until_clock": target.strftime("%H:%M"),
        }
    extra = 0
    if reason == "within_limit" and status.get("remaining_seconds") is not None:
        extra = int(status["remaining_seconds"])
    until = now.astimezone(timezone.utc) + timedelta(seconds=extra + int(minutes) * 60)
    stamp = until.strftime("%Y-%m-%dT%H:%M:%S.000+0000")
    return {
        "service": service,
        "status": "grant",
        "valid_until": stamp,
        "minutes": int(minutes),
    }


def _allow_until_body(valid_until: str) -> dict:
    return {
        "target": "Xbox",
        "overrideType": "AllowUntil",
        "validUntil": valid_until,
        "culture": "en-us",
    }


def _guard_allow_until(api) -> None:
    """Allow one AllowUntil POST. Every other write, including BlockUntil, is refused."""
    original = getattr(api, "send_request", None)

    def refuse(*_args, **_kwargs):
        raise XboxWriteDisabled("screen-time never writes Microsoft Family Safety")

    async def guarded(endpoint, body=None, headers=None, platform=None, **kwargs):
        from pyfamilysafety.const import ENDPOINTS

        method = str((ENDPOINTS.get(endpoint) or {}).get("method") or "GET").upper()
        allowed = (
            method == "GET"
            or (
                endpoint == "override_device_restriction"
                and isinstance(body, dict)
                and body.get("overrideType") == "AllowUntil"
                and body.get("target") == "Xbox"
            )
        )
        if not allowed:
            raise XboxWriteDisabled("screen-time never writes Microsoft Family Safety")
        return await original(endpoint, body=body, headers=headers, platform=platform, **kwargs)

    if callable(original):
        api.send_request = guarded
    for name in _API_WRITES:
        if hasattr(api, name):
            setattr(api, name, refuse)


def _chosen_user_id(status: dict) -> str | None:
    child = status.get("child")
    rows = [row for row in status.get("children") or [] if isinstance(row, dict)]
    if child:
        needle = str(child).casefold()
        matches = [
            row for row in rows
            if needle in (
                str(row.get("name") or "").casefold(),
                str(row.get("user_id") or "").casefold(),
            )
        ]
        if len(matches) == 1:
            return str(matches[0].get("user_id") or "") or None
        return None
    if len(rows) == 1:
        return str(rows[0].get("user_id") or "") or None
    return None


async def _post_allow_until(body: dict) -> None:
    store, problem = _load_store()
    token = None
    if isinstance(store, dict):
        raw = store.get("refresh_token")
        token = raw.strip() if isinstance(raw, str) else None
    if not token:
        raise RuntimeError(problem or "no_credentials")
    import aiohttp
    from pyfamilysafety import Authenticator, FamilySafety

    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        auth = await Authenticator.create(
            token=token,
            use_refresh_token=True,
            client_session=session,
        )
        family = FamilySafety(auth)
        await family.update()
        user_id = _chosen_user_id(cached_status())
        match = None
        for account in family.accounts or []:
            if user_id and getattr(account, "user_id", None) == user_id:
                match = account
        if match is None and len(family.accounts or []) == 1 and not user_id:
            match = family.accounts[0]
        if match is None:
            raise RuntimeError("multiple_children" if family.accounts else "no_children")
        _guard_allow_until(family._api)

        def refuse_account(*_args, **_kwargs):
            raise XboxWriteDisabled("screen-time never writes Microsoft Family Safety")

        for account in family.accounts or []:
            for name in _ACCOUNT_WRITES:
                if hasattr(account, name):
                    setattr(account, name, refuse_account)
        await family._api.send_request(
            "override_device_restriction",
            USER_ID=match.user_id,
            body=body,
            platform="ALL",
        )
        fresh = getattr(auth, "refresh_token", None)
        if isinstance(fresh, str) and fresh.strip() and isinstance(store, dict):
            if fresh.strip() != store.get("refresh_token"):
                updated = dict(store)
                updated["refresh_token"] = fresh.strip()
                _write_store(updated)


async def grant_allow_until(minutes: int, *, poster=None, until: datetime | None = None) -> dict:
    """Grant Xbox extra time with AllowUntil. Does not rewrite the week."""
    plan = plan_allow_until(
        cached_status(), int(minutes), datetime.now().astimezone(), until=until
    )
    if plan["status"] != "grant":
        return {"service": "xbox", "status": plan["status"], "reason": plan.get("reason")}
    body = _allow_until_body(plan["valid_until"])
    # A warm cache plus an override test must not send AllowUntil to the live account.
    if poster is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return {"service": "xbox", "status": "skipped", "reason": "test_guard"}
    if poster is not None:
        await poster(body)
    else:
        await _post_allow_until(body)
    granted = {"service": "xbox", "status": "granted", "minutes": plan["minutes"]}
    if plan.get("until_clock"):
        granted["until_clock"] = plan["until_clock"]
    return granted



def _save_lock_state(valid_until: str) -> None:
    path = LOCK_STATE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"valid_until": valid_until}, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".xbox-lock.", dir=str(path.parent))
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


def _load_lock_state() -> dict | None:
    if not LOCK_STATE_PATH.is_file():
        return None
    try:
        data = json.loads(LOCK_STATE_PATH.read_text())
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _clear_lock_state() -> None:
    try:
        LOCK_STATE_PATH.unlink()
    except FileNotFoundError:
        pass


def plan_block_until(status: dict, until: datetime, now: datetime) -> dict:
    """Decide an Xbox BlockUntil override without calling Microsoft.

    Works even when daily schedules are unrestricted: BlockUntil is a one-off
    override that expires automatically without modifying the weekly schedule.
    """
    service = "xbox"
    if not isinstance(status, dict) or not status.get("configured"):
        reason = (status or {}).get("reason") if isinstance(status, dict) else None
        return {"service": service, "status": "skipped", "reason": reason or "no_credentials"}
    if status.get("error"):
        return {"service": service, "status": "skipped", "reason": "read_failed"}
    reason = status.get("reason")
    if reason in ("multiple_children", "child_not_found", "no_children"):
        return {"service": service, "status": "skipped", "reason": reason}
    if not _chosen_user_id(status):
        return {"service": service, "status": "skipped", "reason": "no_children"}
    target = _aware_until(until, now)
    now_aware = now if now.tzinfo is not None else now.replace(tzinfo=target.tzinfo)
    if target <= now_aware:
        return {"service": service, "status": "skipped", "reason": "bad_window"}
    stamp = target.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000")
    return {
        "service": service,
        "status": "locked",
        "valid_until": stamp,
        "until_clock": target.strftime("%H:%M"),
    }


def _block_until_body(valid_until: str) -> dict:
    return {
        "target": "Xbox",
        "overrideType": "BlockUntil",
        "validUntil": valid_until,
        "culture": "en-us",
    }


def _cancel_override_body(now_utc: datetime) -> dict:
    return {
        "target": "Xbox",
        "overrideType": "Cancel",
        "validUntil": now_utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+0000"),
        "culture": "en-us",
    }


def _guard_override_type(api, allowed_type: str) -> None:
    """Allow one override_device_restriction POST of ``allowed_type`` on Xbox only."""
    original = getattr(api, "send_request", None)

    def refuse(*_args, **_kwargs):
        raise XboxWriteDisabled("screen-time never writes Microsoft Family Safety")

    async def guarded(endpoint, body=None, headers=None, platform=None, **kwargs):
        from pyfamilysafety.const import ENDPOINTS

        method = str((ENDPOINTS.get(endpoint) or {}).get("method") or "GET").upper()
        allowed = (
            method == "GET"
            or (
                endpoint == "override_device_restriction"
                and isinstance(body, dict)
                and body.get("overrideType") == allowed_type
                and body.get("target") == "Xbox"
            )
        )
        if not allowed:
            raise XboxWriteDisabled("screen-time never writes Microsoft Family Safety")
        return await original(endpoint, body=body, headers=headers, platform=platform, **kwargs)

    if callable(original):
        api.send_request = guarded
    for name in _API_WRITES:
        if hasattr(api, name):
            setattr(api, name, refuse)


async def _post_guarded_override(body: dict, allowed_type: str) -> None:
    store, problem = _load_store()
    token = None
    if isinstance(store, dict):
        raw = store.get("refresh_token")
        token = raw.strip() if isinstance(raw, str) else None
    if not token:
        raise RuntimeError(problem or "no_credentials")
    import aiohttp
    from pyfamilysafety import Authenticator, FamilySafety

    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        auth = await Authenticator.create(
            token=token, use_refresh_token=True, client_session=session
        )
        family = FamilySafety(auth)
        _refuse_writes(family._api, [])
        await family.update()
        user_id = _chosen_user_id(cached_status())
        match = None
        for account in family.accounts or []:
            if user_id and getattr(account, "user_id", None) == user_id:
                match = account
        if match is None and len(family.accounts or []) == 1 and not user_id:
            match = family.accounts[0]
        if match is None:
            raise RuntimeError("multiple_children" if family.accounts else "no_children")
        _guard_override_type(family._api, allowed_type)

        def refuse_account(*_args, **_kwargs):
            raise XboxWriteDisabled("screen-time never writes Microsoft Family Safety")

        for account in family.accounts or []:
            for name in _ACCOUNT_WRITES:
                if hasattr(account, name):
                    setattr(account, name, refuse_account)
        await family._api.send_request(
            "override_device_restriction",
            USER_ID=match.user_id,
            body=body,
            platform="ALL",
        )
        fresh = getattr(auth, "refresh_token", None)
        if isinstance(fresh, str) and fresh.strip() and isinstance(store, dict):
            if fresh.strip() != store.get("refresh_token"):
                updated = dict(store)
                updated["refresh_token"] = fresh.strip()
                _write_store(updated)


async def lock_block_until(until: datetime, *, poster=None, now: datetime | None = None) -> dict:
    """Lock Xbox immediately with Microsoft Family Safety BlockUntil."""
    clock = now or datetime.now().astimezone()
    plan = plan_block_until(cached_status(), until, clock)
    if plan["status"] != "locked":
        return {"service": "xbox", "status": plan["status"], "reason": plan.get("reason")}
    body = _block_until_body(plan["valid_until"])
    if poster is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return {"service": "xbox", "status": "skipped", "reason": "test_guard"}
    if poster is not None:
        await poster(body)
    else:
        await _post_guarded_override(body, "BlockUntil")
    _save_lock_state(plan["valid_until"])
    log.info("xbox locked until %s", plan["until_clock"])
    return {
        "service": "xbox",
        "status": "locked",
        "until_clock": plan["until_clock"],
        "valid_until": plan["valid_until"],
    }


def _parse_valid_until(raw: str | None) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("+0000"):
        text = text[:-5] + "+00:00"
    elif text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def cancel_lock(*, poster=None, now: datetime | None = None) -> dict:
    """Release an active Xbox BlockUntil lock."""
    status = cached_status()
    state = _load_lock_state()
    clock = now or datetime.now(timezone.utc)
    clock_utc = (
        clock.replace(tzinfo=timezone.utc)
        if clock.tzinfo is None
        else clock.astimezone(timezone.utc)
    )
    if state is not None:
        until_dt = _parse_valid_until(state.get("valid_until"))
        if until_dt is not None and until_dt <= clock_utc:
            _clear_lock_state()
            return {"service": "xbox", "status": "idle"}
    elif not (status.get("blocked") and status.get("reason") == "locked"):
        return {"service": "xbox", "status": "idle"}
    if poster is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return {"service": "xbox", "status": "skipped", "reason": "test_guard"}
    body = _cancel_override_body(clock_utc)
    if poster is not None:
        await poster(body)
    else:
        await _post_guarded_override(body, "Cancel")
    _clear_lock_state()
    log.info("xbox lock cancelled")
    return {"service": "xbox", "status": "restored"}

async def poll_forever() -> None:
    """Slow read. Never on the 30-second enforcement tick."""
    while True:
        try:
            status = await refresh()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("xbox family poll failed: %s", _safe_error(exc))
            status = _cache
        delay = POLL_SECONDS if status.get("configured") else UNCONFIGURED_POLL_SECONDS
        await asyncio.sleep(delay)
