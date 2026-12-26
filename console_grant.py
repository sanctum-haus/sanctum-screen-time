"""One-day extra time for PlayStation, Xbox, and Nintendo.

POST /screen/override already lifts Sanctum's network pause. When the
target is a console, or a child, this also moves that console's own timer:

- PlayStation ``add_time`` for today only, in 15-minute steps. An uncapped
  day is skipped. An open day is not a base of zero. The same grant moves
  today's playable hours when ``until`` asks for time outside that window,
  and the weekday's previous hours are written back on their own.
- Xbox ``AllowUntil``. ``BlockUntil`` is never sent. Limits that are off
  are skipped, so a grant cannot install a cap.
- Nintendo extra minutes. Bedtime is not confirmed. No paired console is a
  skip, not an error.

PIN changes, logout rules, app blocks, content filters, and weekly schedule
edits stay refused on the read client.
"""

from __future__ import annotations

import logging

import nintendo_parental
import psn_family
import xbox_family

log = logging.getLogger("force-flow.screen-time")

_LABELS = {
    "playstation": "PlayStation",
    "xbox": "Xbox",
    "nintendo": "Nintendo",
    "steam": "Steam Deck",
}
_REASONS = {
    "uncapped": "no daily cap to extend",
    "limits_off": "limits are off",
    "no_devices": "no Switch paired",
    "no_credentials": "not signed in",
    "read_failed": "the last read failed",
    "ambiguous": "could not tell the Switches apart",
    "device_not_found": "that Switch is not paired",
    "multiple_children": "more than one child on the account",
    "child_not_found": "that child is not on the account",
    "no_children": "no child on the account",
    "no_window": "no playable hours are set",
    "already_open": "hours already cover that",
    "no_family_timer": "no family-app hours; the network open is the lock",
    "bad_window": "that clock does not fit in one day",
    "secret_world_readable": "the login file is world-readable",
    "secret_unreadable": "the login file could not be read",
    "secret_missing_tokens": "the login file has no tokens",
    "already_blocked": "already outside playable hours",
}
_STOP_REASONS = {
    "bad_window": "already expired",
}


def screen_tracks_steam(key, screen) -> bool:
    """True for the enrolled Steam Deck. There is no Steam family-hours API."""
    if key in ("steam_deck", "steam"):
        return True
    name = str((screen or {}).get("name") or "").casefold()
    return name.startswith("steam deck")


def _tracks(key, screen) -> str | None:
    if psn_family.screen_tracks_psn(key, screen):
        return "playstation"
    if xbox_family.screen_tracks_xbox(key, screen):
        return "xbox"
    if nintendo_parental.screen_tracks_nintendo(key, screen):
        return "nintendo"
    if screen_tracks_steam(key, screen):
        return "steam"
    return None


def _child(target, family) -> bool:
    member = (family or {}).get(target)
    return isinstance(member, dict) and member.get("role") == "child"


def grant_keys(target, screens, family) -> list[str]:
    """Console screens whose native timer should move for this override."""
    screens = screens or {}
    screen = screens.get(target)
    if screen is not None and _tracks(target, screen):
        return [target]
    if not _child(target, family):
        return []
    keys = []
    for key, row in screens.items():
        if _tracks(key, row):
            keys.append(key)
    return keys


def extra_network_keys(target, screens, family) -> list[str]:
    """Console screens that still need the network pause lifted.

    The override target itself is already stored by the handler.
    """
    return [key for key in grant_keys(target, screens, family) if key != target]


def _hhmm(minutes: int) -> str:
    minutes = int(minutes)
    if minutes >= 1440:
        return "24:00"
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parent_note(rows: list[dict]) -> str:
    """One sentence fragment for the parent notification. No secrets."""
    bits = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        name = _LABELS.get(row.get("service"), row.get("service") or "console")
        status = row.get("status")
        if status == "granted" and row.get("window_start_minutes") is not None:
            hours = (
                f"{name} hours {_hhmm(row['window_start_minutes'])}"
                f"–{_hhmm(row['window_end_minutes'])}"
            )
            restore = str(row.get("restore_at") or "")
            if "T" in restore:
                hours = f"{hours}, usual hours return at {restore.split('T', 1)[1][:5]}"
            bits.append(hours)
        elif status == "granted" and row.get("until_clock"):
            bits.append(f"{name} until {row['until_clock']}")
        elif status == "granted" and row.get("bedtime_today"):
            bits.append(f"{name} extra time through bedtime today")
        elif status == "granted":
            minutes = row.get("minutes")
            bits.append(f"{name} +{minutes}min" if minutes else f"{name} updated")
        elif status == "skipped":
            if row.get("reason") == "already_open":
                continue
            why = _REASONS.get(row.get("reason"), "not changed")
            bits.append(f"{name} skipped ({why})")
        elif status == "restored":
            continue
        else:
            bits.append(f"{name} was not changed")
    return " ".join(bits)


async def _one(service: str, call) -> dict:
    try:
        row = await call
    except Exception as exc:
        log.warning("console extra time %s failed: %s", service, type(exc).__name__)
        return {"service": service, "status": "failed", "reason": "grant_failed"}
    if not isinstance(row, dict):
        return {"service": service, "status": "failed", "reason": "grant_failed"}
    row.setdefault("service", service)
    return row


async def apply(target, minutes: int, screens, family, *, until=None, keys=None) -> list[dict]:
    """Grant today's extra time. Empty when this target has no console.

    ``until`` is the clock the network override ends. PlayStation moves today's
    playable hours and puts the weekday back. Xbox sends AllowUntil for that
    clock, which expires on its own. Nintendo adds today's minutes and, when
    the clock runs into the alarm, confirms today's bedtime only. Steam Deck
    has no family-app timer, so the network open is the whole lock.

    ``keys`` names the consoles when the caller chose them. With 0 ``minutes``
    only the clock moves: nothing is added to a timer.
    """
    keys = grant_keys(target, screens, family) if keys is None else list(keys)
    if not keys:
        return []
    screens = screens or {}
    rows = []
    if any(_tracks(key, screens.get(key)) == "playstation" for key in keys):
        if minutes:
            rows.append(await _one("playstation", psn_family.grant_today(int(minutes))))
        if until is not None:
            rows.append(
                await _one(
                    "playstation", psn_family.grant_today_window(until)
                )
            )
    if any(_tracks(key, screens.get(key)) == "xbox" for key in keys):
        rows.append(
            await _one(
                "xbox", xbox_family.grant_allow_until(int(minutes), until=until)
            )
        )
    switch_keys = [
        key for key in keys if _tracks(key, screens.get(key)) == "nintendo"
    ]
    if switch_keys and minutes:
        rows.append(
            await _one(
                "nintendo",
                nintendo_parental.grant_extra(
                    int(minutes), switch_keys, until=until
                ),
            )
        )
    if any(_tracks(key, screens.get(key)) == "steam" for key in keys):
        rows.append({
            "service": "steam",
            "status": "skipped",
            "reason": "no_family_timer",
        })
    return rows


def _all_console_keys(targets, screens, family) -> list[str]:
    """Deduplicated tracked console keys covered by one or more targets."""
    if isinstance(targets, str):
        targets = [targets]
    seen = set()
    out = []
    for t in targets or []:
        for key in grant_keys(t, screens, family):
            if key not in seen:
                seen.add(key)
                out.append(key)
    return out


async def apply_stop(targets, until, screens, family) -> list[dict]:
    """Apply console family-app early-stop locks alongside a network block/pause.

    Best-effort / fail-soft: a console API hiccup never rolls back the
    Firewalla network pause.
    """
    keys = _all_console_keys(targets, screens, family)
    if not keys:
        return []
    screens = screens or {}
    rows = []
    if any(_tracks(key, screens.get(key)) == "playstation" for key in keys):
        rows.append(await _one("playstation", psn_family.lock_today_window(until)))
    if any(_tracks(key, screens.get(key)) == "xbox" for key in keys):
        rows.append(await _one("xbox", xbox_family.lock_block_until(until)))
    switch_keys = [
        key for key in keys if _tracks(key, screens.get(key)) == "nintendo"
    ]
    if switch_keys:
        rows.append(
            await _one("nintendo", nintendo_parental.lock_today(switch_keys, until))
        )
    if any(_tracks(key, screens.get(key)) == "steam" for key in keys):
        rows.append({
            "service": "steam",
            "status": "skipped",
            "reason": "no_family_timer",
        })
    return rows


async def apply_release(targets, screens, family) -> list[dict]:
    """Release any Sanctum-placed console early-stop locks on unblock/resume/override."""
    keys = _all_console_keys(targets, screens, family)
    if not keys:
        return []
    screens = screens or {}
    rows = []
    if any(_tracks(key, screens.get(key)) == "playstation" for key in keys):
        row = await _one("playstation", psn_family.restore_now(only_kind="lock"))
        if row.get("status") != "idle":
            rows.append(row)
    if any(_tracks(key, screens.get(key)) == "xbox" for key in keys):
        row = await _one("xbox", xbox_family.cancel_lock())
        if row.get("status") != "idle":
            rows.append(row)
    if any(_tracks(key, screens.get(key)) == "nintendo" for key in keys):
        row = await _one("nintendo", nintendo_parental.restore_now())
        if row.get("status") != "idle":
            rows.append(row)
    return rows


def stop_note(rows: list[dict]) -> str:
    """One sentence fragment for parent notifications on early-stop."""
    bits = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        name = _LABELS.get(row.get("service"), row.get("service") or "console")
        status = row.get("status")
        if status == "locked":
            restore = str(row.get("restore_at") or "")
            until_clock = row.get("until_clock")
            if until_clock:
                bits.append(f"{name} locked until {until_clock}")
            elif "T" in restore:
                bits.append(f"{name} locked (hours restore at {restore.split('T', 1)[1][:5]})")
            else:
                bits.append(f"{name} locked")
        elif status == "skipped":
            reason = row.get("reason")
            why = _STOP_REASONS.get(reason) or _REASONS.get(reason, "not changed")
            bits.append(f"{name} skipped ({why})")
        elif status == "restored":
            bits.append(f"{name} unlocked")
        else:
            bits.append(f"{name} was not changed")
    return " ".join(bits)
