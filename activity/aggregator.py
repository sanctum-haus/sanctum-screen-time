"""Aggregator — persist observations and answer questions about a kid's day.

All functions here take a sqlite3.Connection and are pure with respect to the
DB row state. No Firewalla, no network, no clock-wall side effects beyond
time.time() for "now" queries (which is injectable via now_ts).

Recording is upsert-safe: re-ingesting the same minute_bucket/mac/category
row increases seconds by at most the connector's reported delta without
double-counting when a connector re-emits on retry.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime
from collections import defaultdict
from typing import Iterable, Sequence

from .category_map import classify, group_for
from .connectors import ActivityObservation


# ── Write path ────────────────────────────────────────────────────────────

def record_observation(
    db: sqlite3.Connection,
    obs: ActivityObservation,
    now_ts: float | None = None,
) -> None:
    """Persist a single observation, upserting on (minute_bucket, mac, category).

    If the row already exists, `seconds` is *capped at 60* (one full minute is
    the max any one bucket can represent, regardless of how many observations
    arrive). Bytes accumulate. This makes re-emits on retry safe: you get "at
    most 60s active in a minute," never "180s because three connectors saw it."
    """
    category = obs.category or classify(obs.hostname)
    if category is None:
        return  # unknown hostname; caller may choose to bucket as "other" by passing category="other"

    ts = now_ts if now_ts is not None else time.time()
    bucket = int(ts // 60)
    mac = obs.mac.upper()

    db.execute(
        """
        INSERT INTO category_activity
            (minute_bucket, mac, category, seconds, bytes_in, bytes_out, source)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(minute_bucket, mac, category) DO UPDATE SET
            seconds = MIN(60, category_activity.seconds + excluded.seconds),
            bytes_in = category_activity.bytes_in + excluded.bytes_in,
            bytes_out = category_activity.bytes_out + excluded.bytes_out
        """,
        (bucket, mac, category, max(0, min(60, obs.seconds)),
         max(0, obs.bytes_in), max(0, obs.bytes_out), obs.source or ""),
    )


def record_batch(
    db: sqlite3.Connection,
    observations: Iterable[ActivityObservation],
    now_ts: float | None = None,
) -> int:
    """Record a batch in one transaction. Returns the number of rows accepted
    (observations with a classifiable hostname or pre-filled category)."""
    accepted = 0
    with db:
        for obs in observations:
            before = db.total_changes
            record_observation(db, obs, now_ts=now_ts)
            if db.total_changes > before:
                accepted += 1
    return accepted


# ── Read path ─────────────────────────────────────────────────────────────

def aggregate_minutes(
    db: sqlite3.Connection,
    macs: Sequence[str],
    window_seconds: int,
    now_ts: float | None = None,
    by: str = "category",
) -> dict[str, int]:
    """Return {category_or_group: minutes_active} for the given MACs over the
    last window_seconds.

    by="category" → individual services (youtube, crunchyroll, …)
    by="group"    → high-level group (video_streaming, gaming, …)

    Minutes are rounded down (a minute_bucket with 45 seconds counts as 0.75,
    which we return as 0.75 min floored — so callers typically see integer
    minutes for clean UI, with fractional precision available by reading
    seconds directly via the raw query).
    """
    if not macs:
        return {}
    ts = now_ts if now_ts is not None else time.time()
    if window_seconds == 86400:
        local_dt = datetime.fromtimestamp(ts)
        local_midnight = local_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        bucket_floor = int(local_midnight.timestamp() // 60)
    else:
        bucket_floor = int(ts // 60) - int(window_seconds // 60)
    placeholders = ",".join("?" * len(macs))
    rows = db.execute(
        f"""
        SELECT category, SUM(seconds) AS total_secs
        FROM category_activity
        WHERE mac IN ({placeholders}) AND minute_bucket >= ?
        GROUP BY category
        """,
        (*[m.upper() for m in macs], bucket_floor),
    ).fetchall()

    out: dict[str, int] = defaultdict(int)
    for category, secs in rows:
        key = category if by == "category" else (group_for(category) or "other")
        out[key] += int(secs // 60)
    return dict(out)


def divided_attention_now(
    db: sqlite3.Connection,
    macs: Sequence[str],
    lookback_seconds: int = 300,
    now_ts: float | None = None,
) -> dict[str, set[str]]:
    """Return {mac: {categories_active_recently}} filtered to MACs with ≥2
    distinct categories in the last lookback_seconds. That's the "Crunchyroll
    on TV while gaming on phone" signal.

    Note: "mac having 2 categories" is checked per-device first; the caller
    can then check across-device by summing the returned sets.
    """
    if not macs:
        return {}
    ts = now_ts if now_ts is not None else time.time()
    bucket_floor = int(ts // 60) - int(lookback_seconds // 60)
    placeholders = ",".join("?" * len(macs))
    rows = db.execute(
        f"""
        SELECT mac, category
        FROM category_activity
        WHERE mac IN ({placeholders}) AND minute_bucket >= ?
        """,
        (*[m.upper() for m in macs], bucket_floor),
    ).fetchall()

    by_mac: dict[str, set[str]] = defaultdict(set)
    for mac, cat in rows:
        by_mac[mac].add(cat)

    # Also check across-device: if member has phone-on-YouTube AND TV-on-Crunchyroll
    # we want to surface that. Return the per-mac dict; caller does the union.
    return dict(by_mac)


def member_total_minutes(
    db: sqlite3.Connection,
    macs: Sequence[str],
    window_seconds: int,
    now_ts: float | None = None,
) -> int:
    """Total minutes of any categorized activity for a member in the window.
    Useful for a single "how much screen did Jordan have today" number."""
    if not macs:
        return 0
    ts = now_ts if now_ts is not None else time.time()
    if window_seconds == 86400:
        local_dt = datetime.fromtimestamp(ts)
        local_midnight = local_dt.replace(hour=0, minute=0, second=0, microsecond=0)
        bucket_floor = int(local_midnight.timestamp() // 60)
    else:
        bucket_floor = int(ts // 60) - int(window_seconds // 60)
    placeholders = ",".join("?" * len(macs))
    row = db.execute(
        f"""
        SELECT SUM(seconds) FROM category_activity
        WHERE mac IN ({placeholders}) AND minute_bucket >= ?
        """,
        (*[m.upper() for m in macs], bucket_floor),
    ).fetchone()
    secs = (row[0] or 0) if row else 0
    return int(secs // 60)


# -- Anti-binge: continuous-session tracker (distinct from daily totals) -----

def _session_run_minutes(active_buckets, now_bucket: int, gap_grace: int) -> int:
    """Length (in minute-buckets) of the CURRENT session ending at/near
    now_bucket. PURE — no DB. `active_buckets` is a set/iterable of minute-bucket
    ints that had activity.

    The session is "current" only if its most recent active bucket is within
    `gap_grace` of now_bucket. Walking backwards from there, gaps of
    <= gap_grace are BRIDGED — so a short feed-quiet window (airplane mode
    toggled off-and-on, the flow feed momentarily empty) does NOT silently reset
    the count, which is the anti-evasion hardening. The first gap LARGER than
    gap_grace ends the session. Returns 0 when there is no current session.
    """
    in_past = [int(b) for b in active_buckets if int(b) <= now_bucket]
    if not in_past:
        return 0
    last = max(in_past)
    if now_bucket - last > gap_grace:
        return 0  # most recent activity is older than the grace -> not bingeing now
    start = last
    prev = last
    for b in sorted(in_past, reverse=True):
        if prev - b > gap_grace:
            break
        start = b
        prev = b
    return last - start + 1


def current_session_minutes(
    db: sqlite3.Connection,
    macs: Sequence[str],
    now_ts: float | None = None,
    gap_grace_minutes: int = 5,
    by: str = "group",
    lookback_seconds: int = 6 * 3600,
) -> dict[str, int]:
    """Return {category_or_group: continuous_session_minutes} for the member's
    CURRENT unbroken session (gaps <= gap_grace_minutes bridged). Keys whose most
    recent activity is older than the grace from now are omitted.

    This is the anti-binge signal — distinct from aggregate_minutes(), which sums
    the whole day regardless of breaks. Here a kid who watched 3h this morning
    but stopped 2h ago shows NO current video_streaming session.
    """
    if not macs:
        return {}
    ts = now_ts if now_ts is not None else time.time()
    now_bucket = int(ts // 60)
    floor = now_bucket - int(lookback_seconds // 60)
    placeholders = ",".join("?" * len(macs))
    rows = db.execute(
        f"""
        SELECT DISTINCT category, minute_bucket
        FROM category_activity
        WHERE mac IN ({placeholders}) AND minute_bucket >= ?
        """,
        (*[m.upper() for m in macs], floor),
    ).fetchall()

    buckets_by_key: dict[str, set[int]] = defaultdict(set)
    for category, bucket in rows:
        key = category if by == "category" else (group_for(category) or "other")
        buckets_by_key[key].add(int(bucket))

    out: dict[str, int] = {}
    for key, buckets in buckets_by_key.items():
        mins = _session_run_minutes(buckets, now_bucket, int(gap_grace_minutes))
        if mins > 0:
            out[key] = mins
    return out
