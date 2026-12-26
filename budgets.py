"""Screen Time v4 — per-child cross-device budgets (pure metering, SHADOW).

The differentiator: ONE daily entertainment allowance per kid, cumulative
across every device they own (iPhone + iPad + console + Quest + …). Family
Link is per-device, Nintendo is per-console — this meters the KID.

Pure module: every function takes an injected sqlite3 connection, an injected
`now` datetime (naive local, engine convention), and the member's MAC list.
No config globals, no enforcement side effects — screen_time.py owns the
config read, the shadow/armed gate (`budget_enforce`, default False), and any
actuation (routed through the existing activity hard-stop dispatcher path).

Logical day: the engine's noon-boundary night convention is reused
(`dt.hour >= 12`, same rule as _is_weekend_night / study-mode logical_date):
pre-noon hours belong to the day that started the PRIOR noon, so a 03:00
session still burns yesterday's budget — the allowance does not refill at
midnight while the kid is still up.
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, time, timedelta
from typing import Sequence

from activity.category_map import group_for

log = logging.getLogger("force-flow.screen-time.budgets")

#: Entertainment groups a budget meters. Messaging/educational/audio are
#: deliberately outside the allowance (we never budget talking to friends or
#: doing homework).
BUDGET_GROUPS = ("gaming", "video_streaming", "social")

DEFAULT_WARN_AT_PCT = 80


def logical_day_start(now: datetime) -> datetime:
    """Start (noon) of the logical day containing `now`.

    Pre-noon hours belong to the prior day's night — identical rule to the
    engine's `dt.date() if dt.hour >= 12 else (dt - 1 day).date()` convention.
    """
    logical_date = now.date() if now.hour >= 12 else (now.date() - timedelta(days=1))
    return datetime.combine(logical_date, time(hour=12))


def _used_minutes(conn: sqlite3.Connection, macs: Sequence[str],
                  now: datetime, groups: Sequence[str]) -> int:
    """Minutes of budgeted-group activity for these MACs in the logical day.

    Sums `category_activity.seconds` across every category that rolls up into
    one of `groups`, then floors ONCE to whole minutes (no per-category floor
    loss — 3 x 30s of Netflix is 1 minute, not 0)."""
    if not macs:
        return 0
    wanted = set(groups)
    bucket_floor = int(logical_day_start(now).timestamp() // 60)
    placeholders = ",".join("?" * len(macs))
    rows = conn.execute(
        f"""
        SELECT category, SUM(seconds)
        FROM category_activity
        WHERE mac IN ({placeholders}) AND minute_bucket >= ?
        GROUP BY category
        """,
        (*[m.upper() for m in macs], bucket_floor),
    ).fetchall()
    total_secs = sum(int(secs or 0) for category, secs in rows
                     if group_for(category) in wanted)
    return int(total_secs // 60)


def compute_budget(conn: sqlite3.Connection, member: str, budget_cfg,
                   now: datetime, macs: Sequence[str] = (),
                   groups: Sequence[str] = BUDGET_GROUPS,
                   armed: bool = False, bonus: int = 0) -> dict | None:
    """Meter a member's budget. Returns the payload dict, or None = feature off.

    `bonus` is the number of minutes that the child got on top of `daily_minutes` for this day.

    `budget_cfg` is the optional `family.<kid>.budget` mapping from
    devices.yaml. Absent, non-dict, or malformed (missing / non-integer /
    negative daily_minutes) all mean OFF — return None, never raise, so a
    typo'd yaml key can only ever disable the feature, not break status.

    Payload: {"daily_minutes", "used_minutes", "remaining_minutes",
    "warn_at_pct", "armed"} — remaining is clamped at 0 (exhausted, never
    negative). `armed` echoes what the caller knows: does a spent budget stop
    the devices, or is it only counted?
    """
    if not budget_cfg or not isinstance(budget_cfg, dict):
        return None
    try:
        daily = int(budget_cfg["daily_minutes"])
        if daily < 0:
            raise ValueError(f"negative daily_minutes: {daily}")
        daily += bonus
    except (KeyError, TypeError, ValueError, OverflowError) as e:
        log.warning(f"budget for {member}: malformed daily_minutes "
                    f"({budget_cfg!r}) — feature off: {e}")
        return None
    try:
        warn_at_pct = int(budget_cfg.get("warn_at_pct", DEFAULT_WARN_AT_PCT))
    except (TypeError, ValueError, OverflowError):
        log.warning(f"budget for {member}: malformed warn_at_pct "
                    f"({budget_cfg.get('warn_at_pct')!r}) — using default "
                    f"{DEFAULT_WARN_AT_PCT}")
        warn_at_pct = DEFAULT_WARN_AT_PCT

    used = _used_minutes(conn, macs, now, groups)
    return {
        "daily_minutes": daily,
        "used_minutes": used,
        "remaining_minutes": max(0, daily - used),
        "warn_at_pct": warn_at_pct,
        "armed": bool(armed),
    }
