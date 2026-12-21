"""PlayStation Family playtime for the screen-time engine.

The unofficial ``psnfamily`` client talks to the PS Family app API. The read
client refuses every write. Two writes are granted. Today's extra time
(``add_time``) is 15-minute steps, and only when today already has a cap. An
uncapped day is skipped so the grant cannot install a limit. Today's playable
hours can move earlier, or end later, for this calendar day only. The weekday's
previous hours are written back when that change is no longer needed. Other
days, the logout rule, and parental-control writes stay refused.

Credentials stay out of devices.yaml and out of /screen/status:

  ~/.sanctum/state/psn-family-npsso    one-line family-manager npsso
  ~/.sanctum/secrets/psn-family-npsso   accepted too; the engine may not be
                                        able to delete a file dropped here
  ~/.sanctum/state/psn-family.json      exchanged tokens, mode 640, group sanctum

The npsso file is exchanged once. Drop it as mode 640, group sanctum, and not
world-readable. Prefer ``~/.sanctum/state``: that directory is writable by the
engine user, so the cookie is removed after the exchange. Optional JSON key
``child`` selects a display name or online id when the family has more than
one child.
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
from datetime import UTC, datetime, timedelta
from pathlib import Path

log = logging.getLogger("force-flow.screen-time")

SECRET_DIR = Path.home() / ".sanctum" / "secrets"
TOKEN_DIR = Path.home() / ".sanctum" / "state"
TOKEN_PATH = TOKEN_DIR / "psn-family.json"
# Standing weekday hours to put back after a one-day playable-hours open.
WINDOW_RESTORE_PATH = TOKEN_DIR / "psn-window-restore.json"
# State is first because the engine user can delete a file there. The secrets
# directory is not writable by that user, so a cookie dropped there can linger.
NPSSO_CANDIDATES = (
    TOKEN_DIR / "psn-family-npsso",
    SECRET_DIR / "psn-family-npsso",
)
POLL_SECONDS = 600
UNCONFIGURED_POLL_SECONDS = 30
MIN_REFRESH_GAP_SECONDS = 20

_WRITE_METHODS = (
    "set_playtime_schedule",
    "set_daily_limit",
    "set_schedule_day",
    "set_all_days_limit",
    "set_on_limit_action",
    "update_todays_playtime",
    "add_time",
    "remove_time",
    "set_parental_control",
    "set_bulk_parental_controls",
    "answer_game_exception",
    "remove_game_exception",
    "set_today_limit",
    "update_parental_control",
)

_SECRET_RE = re.compile(
    r"(npsso|access_token|refresh_token)(['\"\s:=]+)(\S+)",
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


class PsnFamilyWriteDisabled(RuntimeError):
    """Raised if anything tries to change PlayStation family settings."""


def screen_tracks_psn(key, screen) -> bool:
    """True for the enrolled PS5 screen."""
    if key == "ps5":
        return True
    name = str((screen or {}).get("name") or "")
    return name.upper().startswith("PS5")


def cached_status() -> dict:
    """Last read. Never includes tokens."""
    return json.loads(json.dumps(_cache))


def assess(
    *,
    today_limit_seconds,
    used_today_seconds,
    on_limit_reached,
    window_start_minutes,
    window_end_minutes,
    now_minutes,
) -> dict:
    """Decide whether Sony's playtime rules are refusing play right now.

    ``today_limit_seconds`` None means no limit row (unrestricted). 0 is
    PSN's P0D, which is blocked, not unlimited. A used-up limit logs the
    child out only when the end action is FORCE_LOGOUT. NOTIFY_ONLY leaves
    play allowed and says so.
    """
    action = (on_limit_reached or "").upper()
    used = int(used_today_seconds or 0)
    inside = _inside_window(now_minutes, window_start_minutes, window_end_minutes)
    remaining = None
    if today_limit_seconds is not None:
        remaining = max(0, int(today_limit_seconds) - used)

    if today_limit_seconds is None:
        blocked, reason = False, "unrestricted"
    elif int(today_limit_seconds) == 0:
        blocked, reason = True, "zero_limit"
    elif inside is False:
        blocked, reason = True, "outside_window"
    elif remaining == 0:
        if action == "NOTIFY_ONLY":
            blocked, reason = False, "limit_reached_notify_only"
        elif action == "FORCE_LOGOUT":
            blocked, reason = True, "limit_reached_logout"
        else:
            blocked, reason = True, "limit_reached"
    else:
        blocked, reason = False, "within_limit"

    return {
        "blocked": blocked,
        "reason": reason,
        "today_limit_seconds": today_limit_seconds,
        "used_today_seconds": used,
        "remaining_seconds": remaining,
        "on_limit_reached": action,
        "window_start_minutes": window_start_minutes,
        "window_end_minutes": window_end_minutes,
        "inside_window": inside,
    }


def summarize(children: list[dict], wanted: str | None) -> dict:
    """Pick the child this household's PS5 follows."""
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
        "child": None if chosen is None else chosen.get("display_name") or chosen.get("online_id"),
        "children": children,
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
            "online",
            "now_playing",
        ):
            if key in chosen:
                summary[key] = chosen[key]
    return summary


def _choose(children: list[dict], wanted: str | None):
    if wanted:
        needle = wanted.casefold()
        matches = [
            row for row in children
            if needle in (
                str(row.get("display_name") or "").casefold(),
                str(row.get("online_id") or "").casefold(),
            )
        ]
        if len(matches) == 1:
            return matches[0]
        return None
    if len(children) == 1:
        return children[0]
    return None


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


def _safe_error(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    text = _SECRET_RE.sub(r"\1\2<redacted>", text)
    return text[:240]


def _secret_mode_ok(path: Path) -> bool:
    """Group-readable is required for the sanctum user. World access and symlinks are not."""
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
    """Return (store, error_reason). store is None when there is nothing to call."""
    if TOKEN_PATH.is_symlink():
        return None, "secret_symlink_refused"
    if TOKEN_PATH.is_file():
        if not _secret_mode_ok(TOKEN_PATH):
            return None, "secret_world_readable"
        try:
            data = json.loads(_read_secret_nofollow(TOKEN_PATH))
        except (OSError, json.JSONDecodeError) as exc:
            return None, f"secret_unreadable:{_safe_error(exc)}"
        if not isinstance(data, dict) or not isinstance(data.get("tokens"), dict):
            return None, "secret_missing_tokens"
        return data, None
    return None, None


def _write_store(store: dict) -> None:
    TOKEN_DIR.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(store, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".psn-family.", dir=str(TOKEN_DIR))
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
            log.warning("psn family token file group not set to sanctum: %s", exc)
    finally:
        if fd >= 0:
            os.close(fd)
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _refuse_writes(client) -> None:
    def refuse(*_args, **_kwargs):
        raise PsnFamilyWriteDisabled(
            "screen-time never writes PlayStation family settings"
        )

    for name in _WRITE_METHODS:
        if hasattr(client, name):
            setattr(client, name, refuse)


def _window_for_today(playtime, now_utc: datetime):
    weekly_days = set()
    for limit in playtime.limits:
        if getattr(limit, "recurrence", "") != "WEEKLY":
            continue
        start = getattr(getattr(limit, "next_range", None), "start", "") or ""
        day = playtime._local_weekday(start)
        if day is not None:
            weekly_days.add(day)
    local = now_utc + timedelta(minutes=int(playtime.utc_offset_minutes or 0))
    if local.weekday() not in weekly_days:
        return None, None, local.hour * 60 + local.minute
    day = playtime.weekly_schedule[local.weekday()]
    return day.window_start_minutes, day.window_end_minutes, local.hour * 60 + local.minute


def _child_row(member, playtime, presence, now_utc: datetime) -> dict:
    start, end, now_minutes = _window_for_today(playtime, now_utc)
    row = assess(
        today_limit_seconds=playtime.today_limit_seconds,
        used_today_seconds=playtime.used_today_seconds,
        on_limit_reached=playtime.on_limit_reached,
        window_start_minutes=start,
        window_end_minutes=end,
        now_minutes=now_minutes,
    )
    identity = member.identity
    row["display_name"] = identity.display_name or ""
    row["online_id"] = identity.online_id or ""
    if presence is not None:
        row["online"] = bool(presence.is_online)
        row["now_playing"] = presence.now_playing_title or ""
        row["platform"] = presence.now_playing_platform or presence.last_platform or ""
    else:
        row["online"] = None
        row["now_playing"] = ""
        row["platform"] = ""
    return row


async def _read_with_client(client, wanted: str | None) -> dict:
    _refuse_writes(client)
    children = await client.get_children()
    presences = await client.get_presences(
        [child.identity.account_id for child in children if child.identity.account_id]
    )
    by_account = {p.account_id: p for p in presences}
    now_utc = datetime.now(UTC)
    rows = []
    for child in children:
        playtime = await client.get_playtime(child.identity.account_id)
        rows.append(
            _child_row(child, playtime, by_account.get(child.identity.account_id), now_utc)
        )
    summary = summarize(rows, wanted)
    summary["configured"] = True
    summary["fetched_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    summary["error"] = None
    return summary


async def _client_from_store(store: dict):
    from psnfamily import OhanaClient, TokenSet

    tokens = TokenSet.from_dict(store["tokens"])
    client = OhanaClient(tokens=tokens)
    _refuse_writes(client)
    return client


def _pending_npsso():
    """Return (path, value). A world-readable or symlinked file is (path, None)."""
    for path in NPSSO_CANDIDATES:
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


async def _exchange_npsso(npsso: str, wanted: str | None, source: Path) -> dict:
    from psnfamily import OhanaClient

    client = OhanaClient()
    _refuse_writes(client)
    try:
        tokens = await client.authenticate(npsso.strip())
    except Exception:
        # A rejected cookie must not be retried every poll.
        try:
            source.unlink()
        except OSError:
            pass
        await client.close()
        raise
    try:
        _write_store({"child": wanted, "tokens": tokens.to_dict()})
    except Exception:
        await client.close()
        raise
    try:
        source.unlink()
    except OSError as exc:
        log.warning("psn family npsso file left in place: %s", exc)
    log.info("psn family npsso exchanged and removed")
    return client


async def refresh(*, force: bool = False) -> dict:
    """Read playtime, or return the cached view when Sony was just asked."""
    global _cache, _last_network_at
    async with _refresh_lock:
        store, problem = _load_store()
        wanted = None
        if store is not None:
            child = store.get("child")
            wanted = child.strip() if isinstance(child, str) and child.strip() else None
        npsso_path, npsso = _pending_npsso()
        if npsso_path is not None and npsso is None:
            _cache = _empty("secret_world_readable", "npsso file is world-accessible")
            return cached_status()

        if store is None and not npsso:
            if problem:
                _cache = _empty(problem.split(":", 1)[0], problem)
            else:
                _cache = _empty("no_credentials")
            return cached_status()

        gap = time.monotonic() - _last_network_at
        if _cache.get("configured") and not force and gap < POLL_SECONDS and not npsso:
            return cached_status()
        if force and _cache.get("fetched_at") and gap < MIN_REFRESH_GAP_SECONDS and not npsso:
            return cached_status()

        client = None
        try:
            if npsso:
                client = await _exchange_npsso(npsso, wanted, npsso_path)
                if store is None:
                    store = {"child": wanted}
            else:
                client = await _client_from_store(store)
            result = await _read_with_client(client, wanted)
            fresh = client.tokens
            if fresh is not None and store is not None:
                updated = dict(store)
                updated["tokens"] = fresh.to_dict()
                if updated["tokens"] != store.get("tokens"):
                    _write_store(updated)
            _cache = result
            _last_network_at = time.monotonic()
            log.info(
                "psn family read child=%s blocked=%s reason=%s",
                result.get("child"),
                result.get("blocked"),
                result.get("reason"),
            )
        except Exception as exc:
            log.warning("psn family read failed: %s", _safe_error(exc))
            failed = dict(_cache)
            failed["error"] = _safe_error(exc)
            if not failed.get("configured"):
                failed = _empty("read_failed", _safe_error(exc))
            _cache = failed
        finally:
            if client is not None:
                await client.close()
        return cached_status()


_TODAY_GRANT_METHODS = frozenset({
    "add_time",
    "set_today_limit",
    "update_todays_playtime",
})


def _refuse_except_today(client) -> None:
    """Leave today's one-day grant callable. Refuse every other write."""

    def refuse(*_args, **_kwargs):
        raise PsnFamilyWriteDisabled(
            "screen-time never writes PlayStation family settings"
        )

    for name in _WRITE_METHODS:
        if name in _TODAY_GRANT_METHODS:
            continue
        if hasattr(client, name):
            setattr(client, name, refuse)


def _quantize_up(seconds: int, quantum: int = 900) -> int:
    """Round a grant up to Sony's 15-minute step. Never round a grant to zero."""
    seconds = int(seconds)
    if seconds <= 0 or quantum <= 0:
        return 0
    return ((seconds + quantum - 1) // quantum) * quantum


def plan_today_grant(status: dict, minutes: int) -> dict:
    """Decide the PlayStation grant without calling Sony.

    ``today_limit_seconds`` None is an uncapped day. The library would treat
    that as a base of zero and install a limit, so this returns a skip.
    """
    service = "playstation"
    if not isinstance(status, dict) or not status.get("configured"):
        reason = (status or {}).get("reason") if isinstance(status, dict) else None
        return {"service": service, "status": "skipped", "reason": reason or "no_credentials"}
    if status.get("error"):
        return {"service": service, "status": "skipped", "reason": "read_failed"}
    reason = status.get("reason")
    if reason in ("multiple_children", "child_not_found", "no_children"):
        return {"service": service, "status": "skipped", "reason": reason}
    if status.get("today_limit_seconds") is None:
        return {"service": service, "status": "skipped", "reason": "uncapped"}
    added = _quantize_up(int(minutes) * 60)
    if added <= 0:
        return {"service": service, "status": "skipped", "reason": "uncapped"}
    return {"service": service, "status": "grant", "seconds": added, "minutes": added // 60}


def _floor_quarter(minutes: int) -> int:
    """Round a clock down to Sony's 15-minute mark, clamped to one day."""
    minutes = max(0, min(1440, int(minutes)))
    return (minutes // 15) * 15


def _at_minutes(day: datetime, minutes: int) -> datetime:
    """Clock on ``day`` at ``minutes`` from midnight. 1440 is the next midnight."""
    minutes = int(minutes)
    base = day.replace(hour=0, minute=0, second=0, microsecond=0)
    if minutes >= 1440:
        return base + timedelta(days=1)
    return base.replace(hour=minutes // 60, minute=minutes % 60)


def _hhmm(minutes: int) -> str:
    minutes = int(minutes)
    if minutes >= 1440:
        return "24:00"
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def plan_today_window(status: dict, now: datetime, until: datetime, *, original: dict | None = None) -> dict:
    """Decide a one-day playable-hours change. Does not call Sony.

    The start moves earlier only while ``now`` is still before today's start.
    The end moves later only when ``until`` is after today's end, and never
    past midnight. A request that ends before the standing start is put back
    when that request ends. A request that reaches the standing start is put
    back once that start arrives, so the rest of the standing window is the
    weekday's own hours. Other days are not in this plan.
    """
    service = "playstation"
    if not isinstance(status, dict) or not status.get("configured"):
        reason = (status or {}).get("reason") if isinstance(status, dict) else None
        return {"service": service, "status": "skipped", "reason": reason or "no_credentials"}
    if status.get("error"):
        return {"service": service, "status": "skipped", "reason": "read_failed"}
    reason = status.get("reason")
    if reason in ("multiple_children", "child_not_found", "no_children"):
        return {"service": service, "status": "skipped", "reason": reason}
    start = status.get("window_start_minutes")
    end = status.get("window_end_minutes")
    if start is None or end is None:
        return {"service": service, "status": "skipped", "reason": "no_window"}
    start, end = int(start), int(end)
    if original:
        base_start = int(original["original_start"])
        base_end = int(original["original_end"])
    else:
        base_start, base_end = start, end
    now_m = now.hour * 60 + now.minute
    open_at = _floor_quarter(now_m)
    if until.date() > now.date():
        want_end = 1440
    else:
        want_end = until.hour * 60 + until.minute
    new_start = min(start, open_at) if now_m < start else start
    new_end = min(1440, want_end) if want_end > end else end
    if new_end <= new_start:
        return {"service": service, "status": "skipped", "reason": "bad_window"}
    if new_start == start and new_end == end:
        return {"service": service, "status": "skipped", "reason": "already_open"}
    standing_start_at = _at_minutes(now, base_start)
    if new_end > base_end:
        restore_at = _at_minutes(now, new_end)
    elif until < standing_start_at:
        restore_at = until.replace(second=0, microsecond=0)
    else:
        restore_at = standing_start_at
    return {
        "service": service,
        "status": "grant",
        "weekday": now.weekday(),
        "window_start_minutes": new_start,
        "window_end_minutes": new_end,
        "original_start": base_start,
        "original_end": base_end,
        "restore_at": restore_at.isoformat(timespec="seconds"),
    }


def _load_restore() -> dict | None:
    path = WINDOW_RESTORE_PATH
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("psn window restore unreadable: %s", _safe_error(exc))
        return None
    if not isinstance(data, dict):
        return None
    for key in ("weekday", "original_start", "original_end", "restore_at"):
        if key not in data:
            return None
    return data


def _save_restore(record: dict) -> None:
    path = WINDOW_RESTORE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(record, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".psn-window.", dir=str(path.parent))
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
        except (KeyError, PermissionError, OSError) as exc:
            log.warning("psn window restore group not set to sanctum: %s", exc)
    finally:
        if fd >= 0:
            os.close(fd)
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _clear_restore() -> None:
    try:
        WINDOW_RESTORE_PATH.unlink()
    except FileNotFoundError:
        pass


def _shift_until(until: datetime, offset_minutes: int) -> datetime:
    """Move a house-local clock by the gap between the Mac and Sony's offset."""
    if until.tzinfo is not None:
        until = until.astimezone().replace(tzinfo=None)
    mac_off = int(datetime.now().astimezone().utcoffset().total_seconds() // 60)
    return until + timedelta(minutes=int(offset_minutes) - mac_off)


def _wanted_child(store: dict | None) -> str | None:
    if not isinstance(store, dict):
        return None
    child = store.get("child")
    if isinstance(child, str) and child.strip():
        return child.strip()
    return None


def _pick_member(children, wanted: str | None):
    if wanted:
        needle = wanted.casefold()
        matches = []
        for member in children or []:
            identity = getattr(member, "identity", None)
            names = (
                str(getattr(identity, "display_name", "") or "").casefold(),
                str(getattr(identity, "online_id", "") or "").casefold(),
            )
            if needle in names:
                matches.append(member)
        if len(matches) == 1:
            return matches[0]
        return None
    if len(children or []) == 1:
        return children[0]
    return None


async def _open_grant_client():
    store, problem = _load_store()
    if not store:
        raise RuntimeError(problem or "no_credentials")
    from psnfamily import OhanaClient, TokenSet

    client = OhanaClient(tokens=TokenSet.from_dict(store["tokens"]))
    return client, store


async def grant_today(minutes: int, *, opener=None) -> dict:
    """Add minutes to today's PlayStation cap. Does not change the week."""
    plan = plan_today_grant(cached_status(), int(minutes))
    if plan["status"] != "grant":
        return plan
    # A warm cache plus an override test must not add time on the live console.
    if opener is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return {"service": "playstation", "status": "skipped", "reason": "test_guard"}
    if opener is None:
        opener = _open_grant_client
    client, store = await opener()
    try:
        _refuse_except_today(client)
        children = await client.get_children()
        member = _pick_member(children, _wanted_child(store))
        if member is None:
            reason = "no_children" if not children else "multiple_children"
            return {"service": "playstation", "status": "skipped", "reason": reason}
        account_id = member.identity.account_id
        playtime = await client.get_playtime(account_id)
        if getattr(playtime, "today_limit_seconds", None) is None:
            return {"service": "playstation", "status": "skipped", "reason": "uncapped"}
        ok = await client.add_time(member, plan["seconds"])
        fresh = getattr(client, "tokens", None)
        if fresh is not None and isinstance(store, dict):
            updated = dict(store)
            updated["tokens"] = fresh.to_dict()
            if updated["tokens"] != store.get("tokens"):
                _write_store(updated)
        if not ok:
            return {"service": "playstation", "status": "failed", "reason": "rejected"}
        return {
            "service": "playstation",
            "status": "granted",
            "minutes": plan["minutes"],
        }
    finally:
        await client.close()


def _remember_window(
    start: int,
    end: int,
    now_minutes: int,
    *,
    today_limit_seconds: int | None = None,
) -> None:
    """Show the window (and optional daily limit) we just wrote before the next Sony read."""
    global _cache
    if not isinstance(_cache, dict) or not _cache.get("configured"):
        return

    def _apply(row: dict) -> dict:
        row = dict(row)
        inside = _inside_window(now_minutes, start, end)
        row["window_start_minutes"] = start
        row["window_end_minutes"] = end
        row["inside_window"] = inside
        if today_limit_seconds is not None:
            lim = int(today_limit_seconds)
            used = int(row.get("used_today_seconds") or 0)
            rem = max(0, lim - used)
            row["today_limit_seconds"] = lim
            row["remaining_seconds"] = rem
            if inside and rem > 0 and row.get("reason") in ("outside_window", "limit_reached_logout", "limit_reached"):
                row["blocked"] = False
                row["reason"] = "within_limit"
        if inside and row.get("reason") == "outside_window":
            row["blocked"] = False
            row["reason"] = "within_limit"
        elif inside is False:
            row["blocked"] = True
            row["reason"] = "outside_window"
        return row

    updated = _apply(_cache)
    children = []
    for row in updated.get("children") or []:
        children.append(_apply(row) if isinstance(row, dict) else row)
    updated["children"] = children
    _cache = updated


async def _write_one_day_window(
    client,
    member,
    weekday: int,
    start: int,
    end: int,
    *,
    duration_seconds: int | None = None,
) -> bool:
    """Move one weekday's playable hours (and optional daily limit). Other days stay.

    ``set_schedule_day`` writes through ``set_playtime_schedule``. That method
    stays refused on the instance, so this binds the class method for the one
    call and puts the refusal back.
    """
    from psnfamily import OhanaClient

    refused = getattr(client, "set_playtime_schedule", None)
    client.set_playtime_schedule = OhanaClient.set_playtime_schedule.__get__(
        client, OhanaClient
    )
    try:
        kwargs: dict = {
            "window_start_minutes": int(start),
            "window_end_minutes": int(end),
        }
        if duration_seconds is not None:
            kwargs["duration_seconds"] = int(duration_seconds)
        return await OhanaClient.set_schedule_day(
            client,
            member,
            int(weekday),
            **kwargs,
        )
    finally:
        if refused is not None:
            client.set_playtime_schedule = refused


def _window_on(playtime, weekday: int):
    schedule = getattr(playtime, "weekly_schedule", None) or []
    if weekday < 0 or weekday >= len(schedule):
        return None, None
    day = schedule[weekday]
    return day.window_start_minutes, day.window_end_minutes


def _limit_on(playtime, weekday: int) -> int | None:
    schedule = getattr(playtime, "weekly_schedule", None) or []
    if weekday < 0 or weekday >= len(schedule):
        return None
    day = schedule[weekday]
    val = getattr(day, "duration_seconds", None)
    if val is None:
        val = getattr(day, "limit_seconds", None)
    return None if val is None else int(val)


def _weekend_limit_seconds(playtime) -> int | None:
    """Return Sony PSN's own Saturday/Sunday daily cap in seconds (e.g. 14400 = 4h)."""
    vals = []
    for wd in (5, 6):
        lim = _limit_on(playtime, wd)
        if lim is not None and lim > 0:
            vals.append(lim)
    return max(vals) if vals else None


async def restore_if_due(now: datetime | None = None, *, opener=None) -> dict:
    """Put the weekday's playable hours (and daily limit, if widened) back once over."""
    record = _load_restore()
    if not record:
        return {"service": "playstation", "status": "idle"}
    now = now or datetime.now()
    try:
        restore_at = datetime.fromisoformat(str(record["restore_at"]))
    except ValueError:
        log.warning("psn window restore clock is unreadable")
        return {"service": "playstation", "status": "failed", "reason": "bad_restore"}
    if now < restore_at:
        return {
            "service": "playstation",
            "status": "waiting",
            "restore_at": record["restore_at"],
        }
    if opener is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return {"service": "playstation", "status": "skipped", "reason": "test_guard"}
    if opener is None:
        opener = _open_grant_client
    weekday = int(record["weekday"])
    original_start = int(record["original_start"])
    original_end = int(record["original_end"])
    orig_lim_raw = record.get("original_limit_seconds")
    original_limit = None if orig_lim_raw is None else int(orig_lim_raw)
    client, store = await opener()
    try:
        _refuse_except_today(client)
        children = await client.get_children()
        member = _pick_member(children, _wanted_child(store))
        if member is None:
            reason = "no_children" if not children else "multiple_children"
            return {"service": "playstation", "status": "skipped", "reason": reason}
        if original_limit is not None:
            ok = await _write_one_day_window(
                client,
                member,
                weekday,
                original_start,
                original_end,
                duration_seconds=original_limit,
            )
        else:
            ok = await _write_one_day_window(
                client, member, weekday, original_start, original_end
            )
        if not ok:
            return {"service": "playstation", "status": "failed", "reason": "rejected"}
        playtime = await client.get_playtime(member.identity.account_id)
        seen_start, seen_end = _window_on(playtime, weekday)
        if int(seen_start or -1) != original_start or int(seen_end or -1) != original_end:
            return {"service": "playstation", "status": "failed", "reason": "rejected"}
        if original_limit is not None:
            seen_lim = _limit_on(playtime, weekday)
            if seen_lim is not None and seen_lim != original_limit:
                return {"service": "playstation", "status": "failed", "reason": "rejected"}
        _clear_restore()
        _remember_window(
            original_start,
            original_end,
            now.hour * 60 + now.minute,
            today_limit_seconds=original_limit,
        )
        log.info(
            "psn window restored weekday=%s %s-%s limit=%s",
            weekday,
            _hhmm(original_start),
            _hhmm(original_end),
            original_limit,
        )
        return {"service": "playstation", "status": "restored"}
    finally:
        await client.close()


async def grant_today_window(until: datetime, *, opener=None, now: datetime | None = None) -> dict:
    """Open today's playable hours through ``until``. The weekday is put back later.

    Does not change the daily cap, the logout rule, or any other day. A supplied
    ``now`` is the same clock as ``until`` (tests). Otherwise both are read in
    Sony's offset.
    """
    if opener is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return {"service": "playstation", "status": "skipped", "reason": "test_guard"}
    await restore_if_due(now=now, opener=opener)
    if opener is None:
        opener = _open_grant_client
    client, store = await opener()
    try:
        _refuse_except_today(client)
        children = await client.get_children()
        member = _pick_member(children, _wanted_child(store))
        if member is None:
            reason = "no_children" if not children else "multiple_children"
            return {"service": "playstation", "status": "skipped", "reason": reason}
        playtime = await client.get_playtime(member.identity.account_id)
        if now is not None:
            local_now = now
            local_until = until
            start, end = _window_on(playtime, local_now.weekday())
        else:
            now_utc = datetime.now(UTC)
            start, end, _now_minutes = _window_for_today(playtime, now_utc)
            offset = int(getattr(playtime, "utc_offset_minutes", 0) or 0)
            local_now = (now_utc + timedelta(minutes=offset)).replace(tzinfo=None)
            local_until = _shift_until(until, offset)
        record = _load_restore()
        original = None
        if record and int(record["weekday"]) == local_now.weekday():
            original = record
        plan = plan_today_window(
            {
                "configured": True,
                "error": None,
                "reason": "within_limit",
                "window_start_minutes": start,
                "window_end_minutes": end,
            },
            local_now,
            local_until,
            original=original,
        )
        if plan["status"] != "grant":
            return plan
        ok = await _write_one_day_window(
            client,
            member,
            plan["weekday"],
            plan["window_start_minutes"],
            plan["window_end_minutes"],
        )
        fresh = getattr(client, "tokens", None)
        if fresh is not None and isinstance(store, dict):
            updated = dict(store)
            updated["tokens"] = fresh.to_dict()
            if updated["tokens"] != store.get("tokens"):
                _write_store(updated)
        if not ok:
            return {"service": "playstation", "status": "failed", "reason": "rejected"}
        saved = {
            "weekday": plan["weekday"],
            "original_start": plan["original_start"],
            "original_end": plan["original_end"],
            "restore_at": plan["restore_at"],
        }
        if original and original.get("original_limit_seconds") is not None:
            saved["original_limit_seconds"] = int(original["original_limit_seconds"])
        _save_restore(saved)
        _remember_window(
            plan["window_start_minutes"],
            plan["window_end_minutes"],
            local_now.hour * 60 + local_now.minute,
        )
        log.info(
            "psn window today %s-%s restores %s",
            _hhmm(plan["window_start_minutes"]),
            _hhmm(plan["window_end_minutes"]),
            plan["restore_at"],
        )
        return plan
    finally:
        await client.close()



def plan_today_lock(
    status: dict,
    now: datetime,
    until: datetime,
    *,
    original: dict | None = None,
) -> dict:
    """Decide a one-day PlayStation early-stop window change without calling Sony.

    Moves today's playable window so ``now`` sits outside it (triggering Sony's
    FORCE_LOGOUT on the console even for offline/disc play). Restores the
    weekday's standing hours at ``until`` when ``until`` is today, or at 00:05
    tomorrow once today's weekday is over.
    """
    service = "playstation"
    if not isinstance(status, dict) or not status.get("configured"):
        reason = (status or {}).get("reason") if isinstance(status, dict) else None
        return {"service": service, "status": "skipped", "reason": reason or "no_credentials"}
    if status.get("error"):
        return {"service": service, "status": "skipped", "reason": "read_failed"}
    reason = status.get("reason")
    if reason in ("multiple_children", "child_not_found", "no_children"):
        return {"service": service, "status": "skipped", "reason": reason}
    start = status.get("window_start_minutes")
    end = status.get("window_end_minutes")
    if start is None or end is None:
        return {"service": service, "status": "skipped", "reason": "no_window"}
    start, end = int(start), int(end)
    if original and int(original.get("weekday", -1)) == now.weekday():
        base_start = int(original["original_start"])
        base_end = int(original["original_end"])
    else:
        base_start, base_end = start, end

    now_m = now.hour * 60 + now.minute
    inside = _inside_window(now_m, start, end)
    until_same_day = until.date() == now.date()
    until_m = (until.hour * 60 + until.minute) if until_same_day else 1440

    if not inside:
        # Already past today's window, or stop ends before today's window even opens.
        if now_m >= end or (now_m < start and until_m <= start):
            return {"service": service, "status": "skipped", "reason": "already_blocked"}

    close_end = _floor_quarter(now_m)
    if inside and close_end > start:
        new_start, new_end = start, close_end
    elif now_m >= 15:
        new_start, new_end = 0, 15
    else:
        new_start, new_end = 1425, 1440

    if until_same_day and until > now:
        restore_at = until.replace(second=0, microsecond=0)
    else:
        next_day = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        restore_at = next_day + timedelta(minutes=5)

    return {
        "service": service,
        "status": "locked",
        "weekday": now.weekday(),
        "window_start_minutes": new_start,
        "window_end_minutes": new_end,
        "original_start": base_start,
        "original_end": base_end,
        "restore_at": restore_at.isoformat(timespec="seconds"),
    }


async def lock_today_window(
    until: datetime, *, opener=None, now: datetime | None = None
) -> dict:
    """Close today's PlayStation playable hours so Sony enforces FORCE_LOGOUT.

    Saves the standing weekday hours in WINDOW_RESTORE_PATH (kind='lock') and
    restores them at ``until`` (if today) or 00:05 tomorrow, or immediately on
    unblock/resume/override.
    """
    if opener is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return {"service": "playstation", "status": "skipped", "reason": "test_guard"}
    if opener is None:
        opener = _open_grant_client
    client, store = await opener()
    try:
        _refuse_except_today(client)
        children = await client.get_children()
        member = _pick_member(children, _wanted_child(store))
        if member is None:
            reason = "no_children" if not children else "multiple_children"
            return {"service": "playstation", "status": "skipped", "reason": reason}
        playtime = await client.get_playtime(member.identity.account_id)
        if now is not None:
            local_now = now
            local_until = until
            start, end = _window_on(playtime, local_now.weekday())
        else:
            now_utc = datetime.now(UTC)
            start, end, _now_minutes = _window_for_today(playtime, now_utc)
            offset = int(getattr(playtime, "utc_offset_minutes", 0) or 0)
            local_now = (now_utc + timedelta(minutes=offset)).replace(tzinfo=None)
            local_until = _shift_until(until, offset)
        record = _load_restore()
        original = record if (record and int(record["weekday"]) == local_now.weekday()) else None
        plan = plan_today_lock(
            {
                "configured": True,
                "error": None,
                "reason": "within_limit",
                "window_start_minutes": start,
                "window_end_minutes": end,
            },
            local_now,
            local_until,
            original=original,
        )
        if plan["status"] != "locked":
            return plan
        ok = await _write_one_day_window(
            client,
            member,
            plan["weekday"],
            plan["window_start_minutes"],
            plan["window_end_minutes"],
        )
        fresh = getattr(client, "tokens", None)
        if fresh is not None and isinstance(store, dict):
            updated = dict(store)
            updated["tokens"] = fresh.to_dict()
            if updated["tokens"] != store.get("tokens"):
                _write_store(updated)
        if not ok:
            return {"service": "playstation", "status": "failed", "reason": "rejected"}
        saved = {
            "kind": "lock",
            "weekday": plan["weekday"],
            "original_start": plan["original_start"],
            "original_end": plan["original_end"],
            "restore_at": plan["restore_at"],
        }
        if original and original.get("original_limit_seconds") is not None:
            saved["original_limit_seconds"] = int(original["original_limit_seconds"])
        _save_restore(saved)
        _remember_window(
            plan["window_start_minutes"],
            plan["window_end_minutes"],
            local_now.hour * 60 + local_now.minute,
        )
        log.info(
            "psn window locked today %s-%s restores %s",
            _hhmm(plan["window_start_minutes"]),
            _hhmm(plan["window_end_minutes"]),
            plan["restore_at"],
        )
        return plan
    finally:
        await client.close()


async def restore_now(
    *, opener=None, now: datetime | None = None, only_kind: str | None = None
) -> dict:
    """Immediately restore saved PlayStation weekday hours (e.g. on unblock/resume)."""
    record = _load_restore()
    if not record:
        return {"service": "playstation", "status": "idle"}
    if only_kind is not None and record.get("kind") != only_kind:
        return {"service": "playstation", "status": "idle"}
    if opener is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return {"service": "playstation", "status": "skipped", "reason": "test_guard"}
    if opener is None:
        opener = _open_grant_client
    now = now or datetime.now()
    weekday = int(record["weekday"])
    original_start = int(record["original_start"])
    original_end = int(record["original_end"])
    orig_lim_raw = record.get("original_limit_seconds")
    original_limit = None if orig_lim_raw is None else int(orig_lim_raw)
    client, store = await opener()
    try:
        _refuse_except_today(client)
        children = await client.get_children()
        member = _pick_member(children, _wanted_child(store))
        if member is None:
            reason = "no_children" if not children else "multiple_children"
            return {"service": "playstation", "status": "skipped", "reason": reason}
        if original_limit is not None:
            ok = await _write_one_day_window(
                client,
                member,
                weekday,
                original_start,
                original_end,
                duration_seconds=original_limit,
            )
        else:
            ok = await _write_one_day_window(
                client, member, weekday, original_start, original_end
            )
        if not ok:
            return {"service": "playstation", "status": "failed", "reason": "rejected"}
        _clear_restore()
        _remember_window(
            original_start,
            original_end,
            now.hour * 60 + now.minute,
            today_limit_seconds=original_limit,
        )
        log.info(
            "psn window restored immediately weekday=%s %s-%s limit=%s",
            weekday,
            _hhmm(original_start),
            _hhmm(original_end),
            original_limit,
        )
        return {"service": "playstation", "status": "restored"}
    finally:
        await client.close()


def plan_holiday_window(
    status: dict,
    now: datetime,
    want_start: int,
    want_end: int,
    *,
    want_limit_seconds: int | None = None,
    original: dict | None = None,
) -> dict:
    """Decide a one-day PlayStation holiday-window (and weekend daily cap) alignment.

    Sony PSN Family only holds a static Mon-Sun weekly schedule, so school
    holidays on weekdays inherit the school-day start (e.g. 16:00), end
    (e.g. 21:30), and daily cap (e.g. 2h). This widens today's playable hours
    to cover [want_start, want_end) (e.g. 10:00-22:30) and, when requested,
    raises today's daily limit to Sony's weekend cap (e.g. 4h), then schedules
    automatic restore of the standing weekday hours and limit at ``want_end``
    (or 00:05 next day if midnight). Never widens after ``want_end`` has passed.
    """
    service = "playstation"
    if not isinstance(status, dict) or not status.get("configured"):
        reason = (status or {}).get("reason") if isinstance(status, dict) else None
        return {"service": service, "status": "skipped", "reason": reason or "no_credentials"}
    if status.get("error"):
        return {"service": service, "status": "skipped", "reason": "read_failed"}
    reason = status.get("reason")
    if reason in ("multiple_children", "child_not_found", "no_children"):
        return {"service": service, "status": "skipped", "reason": reason}
    start = status.get("window_start_minutes")
    end = status.get("window_end_minutes")
    if start is None or end is None:
        return {"service": service, "status": "skipped", "reason": "no_window"}
    start, end = int(start), int(end)
    want_s = _floor_quarter(want_start)
    want_e = min(1440, _floor_quarter(want_end))
    if want_e <= want_s:
        return {"service": service, "status": "skipped", "reason": "bad_window"}
    now_m = now.hour * 60 + now.minute
    if now_m >= want_e:
        return {"service": service, "status": "skipped", "reason": "past_window"}
    cur_lim_raw = status.get("today_limit_seconds")
    cur_limit = None if cur_lim_raw is None else int(cur_lim_raw)
    same_day_orig = original if (original and int(original.get("weekday", -1)) == now.weekday()) else None
    if same_day_orig:
        base_start = int(same_day_orig["original_start"])
        base_end = int(same_day_orig["original_end"])
        orig_lim = same_day_orig.get("original_limit_seconds")
        base_limit = int(orig_lim) if orig_lim is not None else cur_limit
    else:
        base_start, base_end, base_limit = start, end, cur_limit
    new_start = min(start, want_s)
    new_end = min(1440, max(end, want_e))
    new_limit = cur_limit
    if want_limit_seconds is not None and cur_limit is not None and int(want_limit_seconds) > cur_limit:
        new_limit = _quantize_up(int(want_limit_seconds))
    limit_changed = new_limit != cur_limit
    if new_start == start and new_end == end and not limit_changed:
        return {"service": service, "status": "skipped", "reason": "already_open"}
    if new_end >= 1440:
        next_day = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        restore_at = next_day + timedelta(minutes=5)
    else:
        restore_at = _at_minutes(now, new_end)
    plan = {
        "service": service,
        "status": "holiday",
        "weekday": now.weekday(),
        "window_start_minutes": new_start,
        "window_end_minutes": new_end,
        "original_start": base_start,
        "original_end": base_end,
        "restore_at": restore_at.isoformat(timespec="seconds"),
    }
    if limit_changed or (same_day_orig and same_day_orig.get("original_limit_seconds") is not None):
        plan["duration_seconds"] = new_limit
        plan["original_limit_seconds"] = base_limit
    return plan


async def sync_holiday_window(
    want_start: int,
    want_end: int,
    *,
    use_weekend_limit: bool = False,
    opener=None,
    now: datetime | None = None,
) -> dict:
    """Align today's Sony PSN playable hours (and weekend daily cap) to the holiday schedule.

    Refuses while a parent ``kind == 'lock'`` override is active. Idempotent:
    when the cached window + limit already satisfy today's holiday schedule or
    curfew has passed, skips without opening a Sony API connection.
    """
    if opener is None and os.environ.get("PYTEST_CURRENT_TEST"):
        return {"service": "playstation", "status": "skipped", "reason": "test_guard"}
    await restore_if_due(now=now, opener=opener)
    record = _load_restore()
    if record and record.get("kind") == "lock":
        return {"service": "playstation", "status": "skipped", "reason": "locked"}
    want_s = _floor_quarter(want_start)
    want_e = min(1440, _floor_quarter(want_end))
    if want_e <= want_s:
        return {"service": "playstation", "status": "skipped", "reason": "bad_window"}
    if opener is None:
        local_check = now or datetime.now()
        if local_check.hour * 60 + local_check.minute >= want_e:
            return {"service": "playstation", "status": "skipped", "reason": "past_window"}
        if _cache.get("configured") and not _cache.get("error"):
            cs = _cache.get("window_start_minutes")
            ce = _cache.get("window_end_minutes")
            cl = _cache.get("today_limit_seconds")
            win_ok = cs is not None and ce is not None and int(cs) <= want_s and int(ce) >= want_e
            if use_weekend_limit and local_check.weekday() < 5 and cl is not None:
                lim_ok = bool(
                    record
                    and record.get("kind") == "holiday"
                    and int(record.get("weekday", -1)) == local_check.weekday()
                    and record.get("target_limit_seconds") is not None
                    and int(cl) >= int(record["target_limit_seconds"])
                )
            else:
                lim_ok = True
            if win_ok and lim_ok:
                return {"service": "playstation", "status": "skipped", "reason": "already_open"}
        opener = _open_grant_client
    client, store = await opener()
    try:
        _refuse_except_today(client)
        children = await client.get_children()
        member = _pick_member(children, _wanted_child(store))
        if member is None:
            reason = "no_children" if not children else "multiple_children"
            return {"service": "playstation", "status": "skipped", "reason": reason}
        playtime = await client.get_playtime(member.identity.account_id)
        if now is not None:
            local_now = now
            start, end = _window_on(playtime, local_now.weekday())
        else:
            now_utc = datetime.now(UTC)
            start, end, _now_minutes = _window_for_today(playtime, now_utc)
            offset = int(getattr(playtime, "utc_offset_minutes", 0) or 0)
            local_now = (now_utc + timedelta(minutes=offset)).replace(tzinfo=None)
        cur_limit = _limit_on(playtime, local_now.weekday())
        want_limit = _weekend_limit_seconds(playtime) if use_weekend_limit else None
        original = record if (record and int(record["weekday"]) == local_now.weekday()) else None
        plan = plan_holiday_window(
            {
                "configured": True,
                "error": None,
                "reason": "within_limit",
                "window_start_minutes": start,
                "window_end_minutes": end,
                "today_limit_seconds": cur_limit,
            },
            local_now,
            want_s,
            want_e,
            want_limit_seconds=want_limit,
            original=original,
        )
        if plan["status"] != "holiday":
            return plan
        new_dur = plan.get("duration_seconds")
        if new_dur is not None:
            ok = await _write_one_day_window(
                client,
                member,
                plan["weekday"],
                plan["window_start_minutes"],
                plan["window_end_minutes"],
                duration_seconds=int(new_dur),
            )
        else:
            ok = await _write_one_day_window(
                client,
                member,
                plan["weekday"],
                plan["window_start_minutes"],
                plan["window_end_minutes"],
            )
        fresh = getattr(client, "tokens", None)
        if fresh is not None and isinstance(store, dict):
            updated = dict(store)
            updated["tokens"] = fresh.to_dict()
            if updated["tokens"] != store.get("tokens"):
                _write_store(updated)
        if not ok:
            return {"service": "playstation", "status": "failed", "reason": "rejected"}
        saved = {
            "kind": "holiday",
            "weekday": plan["weekday"],
            "original_start": plan["original_start"],
            "original_end": plan["original_end"],
            "restore_at": plan["restore_at"],
        }
        if plan.get("original_limit_seconds") is not None:
            saved["original_limit_seconds"] = int(plan["original_limit_seconds"])
            saved["target_limit_seconds"] = int(new_dur)
        _save_restore(saved)
        _remember_window(
            plan["window_start_minutes"],
            plan["window_end_minutes"],
            local_now.hour * 60 + local_now.minute,
            today_limit_seconds=new_dur,
        )
        log.info(
            "psn holiday window today %s-%s limit=%s restores %s",
            _hhmm(plan["window_start_minutes"]),
            _hhmm(plan["window_end_minutes"]),
            new_dur,
            plan["restore_at"],
        )
        return plan
    finally:
        await client.close()


def _seconds_until_restore(now: datetime | None = None) -> float | None:
    record = _load_restore()
    if not record:
        return None
    try:
        restore_at = datetime.fromisoformat(str(record["restore_at"]))
    except ValueError:
        return None
    now = now or datetime.now()
    return (restore_at - now).total_seconds()


async def poll_forever(holiday_window_fn=None) -> None:
    """Slow read + automatic holiday-day playable-window & weekend-cap alignment.

    Never runs on the 30-second enforcement tick.
    """
    while True:
        try:
            await restore_if_due()
            status = await refresh()
            if (
                holiday_window_fn is not None
                and status.get("configured")
                and not status.get("error")
            ):
                try:
                    desired = holiday_window_fn()
                except Exception as exc:
                    log.warning("psn holiday window lookup failed: %s", _safe_error(exc))
                    desired = None
                if desired is not None:
                    if len(desired) >= 3:
                        want_start, want_end, use_weekend_limit = desired[0], desired[1], bool(desired[2])
                    else:
                        want_start, want_end, use_weekend_limit = desired[0], desired[1], False
                    await sync_holiday_window(
                        int(want_start),
                        int(want_end),
                        use_weekend_limit=use_weekend_limit,
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("psn family poll failed: %s", _safe_error(exc))
            status = _cache
        delay = POLL_SECONDS if status.get("configured") else UNCONFIGURED_POLL_SECONDS
        wait = _seconds_until_restore()
        if wait is not None and 0 < wait < delay:
            delay = wait + 1
        await asyncio.sleep(delay)
