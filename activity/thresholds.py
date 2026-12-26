"""Threshold evaluator — reads a kid's activity_limits config + current counts,
decides whether to do nothing, nudge, or hard-stop.

Config shape in devices.yaml:

    family:
      jordan:
        activity_limits:
          video_streaming:
            daily_minutes: 180          # soft cap
            nudge_at: [60, 120]         # Sonos/notification reminders at these totals
            hard_stop_at: 180           # force-override restriction at this total
          gaming:
            daily_minutes: 120
            nudge_at: [60, 90]
            hard_stop_at: 120
          social:
            daily_minutes: 60
            nudge_at: [30, 45]
            hard_stop_at: 60
          divided_attention:
            min_minutes_simultaneous: 30   # how long 2+ groups must overlap to count
            daily_warn_after_events: 2     # from the next episode on, the notice says which time it is
            episode_gap_minutes: 15        # a pause shorter than this does not end an episode
            remind_every_minutes: 60       # one reminder per this long while it lasts (0 = none)

Pure logic: no side effects. The caller (Force Flow) translates a ThresholdDecision
into actual Sonos announcements / overrides / notifications.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum


class ThresholdAction(Enum):
    OK = "ok"                        # under nudge threshold
    NUDGE = "nudge"                  # crossed a nudge boundary since last check
    HARD_STOP = "hard_stop"          # at or past daily cap
    DIVIDED_ATTENTION = "divided_attention"  # 2+ entertainment groups active


@dataclass(frozen=True)
class ThresholdDecision:
    action: ThresholdAction
    member: str
    group: str                       # e.g. "video_streaming" or "divided_attention"
    current_minutes: int
    limit_minutes: int | None = None
    nudge_mark_crossed: int | None = None  # which mark just tripped, for messaging
    message: str = ""


def evaluate_thresholds(
    member: str,
    limits_cfg: dict,
    minutes_by_group: dict[str, int],
    last_nudge_marks: dict[str, int] | None = None,
    divided_attention_events_today: int = 0,
) -> list[ThresholdDecision]:
    """Return every fired decision for a member given current state.

    Args:
        member: kid name
        limits_cfg: activity_limits dict from devices.yaml (for this kid)
        minutes_by_group: {"video_streaming": 92, "gaming": 15, ...} for today
        last_nudge_marks: {"video_streaming": 60, ...} — highest nudge already
            fired today; used to avoid re-nudging at the same mark. Caller
            persists and updates this after acting on the decision.
        divided_attention_events_today: how many divided-attention events
            have already been logged today for this member

    An empty list means "everything OK right now."
    """
    last_nudge_marks = last_nudge_marks or {}
    out: list[ThresholdDecision] = []

    for group, group_cfg in (limits_cfg or {}).items():
        if group == "divided_attention":
            continue  # handled separately below

        current = int(minutes_by_group.get(group, 0))
        cap = cap_minutes(group_cfg)

        if cap is not None and current >= cap:
            out.append(ThresholdDecision(
                action=ThresholdAction.HARD_STOP,
                member=member,
                group=group,
                current_minutes=current,
                limit_minutes=cap,
                message=f"{member}: {group} hit daily cap ({current}/{cap} min).",
            ))
            continue

        marks = group_cfg.get("nudge_at") if isinstance(group_cfg, dict) else None
        marks = map(_number, marks if isinstance(marks, (list, tuple)) else ())
        nudge_at = sorted(mark for mark in marks if mark is not None)
        last = int(last_nudge_marks.get(group, 0))
        # Find the highest nudge mark at/below current_minutes that we haven't fired yet
        fired_mark: int | None = None
        for mark in nudge_at:
            if current >= mark and mark > last:
                fired_mark = mark
        if fired_mark is not None:
            out.append(ThresholdDecision(
                action=ThresholdAction.NUDGE,
                member=member,
                group=group,
                current_minutes=current,
                limit_minutes=cap,
                nudge_mark_crossed=fired_mark,
                message=f"{member}: {current} min of {group} today — soft reminder at {fired_mark} min.",
            ))

    return out


def cap_minutes(group_cfg) -> int | None:
    """The minutes after which this limit closes its group. None: it closes
    nothing, because it has no cap, or because of a mistake in it."""
    row = group_cfg if isinstance(group_cfg, dict) else {}
    return _number(row.get("hard_stop_at") or row.get("daily_minutes"))


def _number(value, default: int | None = None) -> int | None:
    """A whole number, or the default. Never raises. These settings are read on
    the tick that carries every child's hard stops: a typo in one of them, like
    `gaming: 60` or `hard_stop_at: 1h`, must not stop it."""
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def ordinal(n: int) -> str:
    """1 -> "1st", 2 -> "2nd", 11 -> "11th", 23 -> "23rd"."""
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _group_words(groups: set[str]) -> str:
    """{"video_streaming", "gaming"} -> "gaming + video streaming"."""
    return " + ".join(g.replace("_", " ") for g in sorted(groups))


def _divided_cfg(limits_cfg) -> dict:
    """The divided_attention block of a member's limits, or {} when it is
    missing or is not a mapping."""
    da_cfg = limits_cfg.get("divided_attention") if isinstance(limits_cfg, dict) else None
    return da_cfg if isinstance(da_cfg, dict) else {}


def _whole(da_cfg: dict, key: str, default: int) -> int:
    """A whole number from the config, or the default when the value is
    missing, null or not a number."""
    return _number(da_cfg.get(key, default), default)


def divided_attention_decision(
    member: str,
    limits_cfg: dict,
    groups_active_now: set[str],
    minutes_divided_today: int,
    events_today: int,
) -> ThresholdDecision | None:
    """Is this member in a qualifying overlap right now, and how would the
    notice for a NEW episode read?

    This answers for one instant. It is true on every tick for as long as the
    overlap lasts, so it must not be dispatched or counted directly: one long
    overlap would become a notice and an "event" on every tick.
    Whether a tick opens an episode, continues one or is
    due a reminder is decided by divided_attention_step, which is what the
    engine calls.

    groups_active_now should have been filtered to entertainment groups by the
    caller (e.g. video_streaming, gaming, social — not messaging, not audio).
    minutes_divided_today is the caller's estimate of the time this member had
    ≥2 such groups at once today. events_today is the number of episodes
    already counted today, so the notice built here is for episode
    events_today + 1.
    """
    da_cfg = _divided_cfg(limits_cfg)
    min_overlap = _whole(da_cfg, "min_minutes_simultaneous", 30)
    event_cap = _whole(da_cfg, "daily_warn_after_events", 2)

    if len(groups_active_now) < 2:
        return None
    if minutes_divided_today < min_overlap:
        return None
    what = f"{_group_words(groups_active_now)} at the same time ({minutes_divided_today} min today)"
    if events_today < event_cap:
        message = f"{member}: {what}"
    else:
        # Past the daily count: say which time this is.
        message = f"{member}: {ordinal(events_today + 1)} time today, {what}"
    return ThresholdDecision(
        action=ThresholdAction.DIVIDED_ATTENTION,
        member=member,
        group="divided_attention",
        current_minutes=minutes_divided_today,
        limit_minutes=min_overlap,
        message=message,
    )


#: An overlap seen now belongs to the stored episode only if that episode was
#: last seen within this long (or within the configured gap, when that is
#: longer). It is NOT the gap: a gap shorter than the engine's tick must not
#: turn every tick into a new episode, which is the flood this module exists
#: to prevent.
_UNSEEN_LIMIT_S = 15 * 60


@dataclass(frozen=True)
class DividedAttentionEpisode:
    """One continuous stretch of divided attention, as the engine remembers it
    between ticks. Times are epoch seconds."""
    started: float        # the tick that opened it
    last_active: float    # the last tick that saw the overlap
    last_notified: float  # the last parent notice for it (the opening one, or a reminder)


@dataclass(frozen=True)
class DividedAttentionStep:
    """What one tick means for one member."""
    decision: ThresholdDecision | None        # a parent notice to send now, or None
    episode: DividedAttentionEpisode | None   # what to remember for the next tick
    new_episode: bool                         # this tick opened an episode: count ONE event
    #: What to remember INSTEAD when the notice could not be handed over. Nothing
    #: for an opening (it opens again on the next tick). For a reminder, the same
    #: episode, seen now, with the reminder still due: a pager that is down for
    #: 20 minutes must not turn one episode into two.
    episode_if_unsent: DividedAttentionEpisode | None


def divided_attention_step(
    member: str,
    limits_cfg: dict,
    groups_active_now: set[str],
    minutes_divided_today: int,
    events_today: int,
    episode: DividedAttentionEpisode | None,
    now: float,
) -> DividedAttentionStep:
    """Advance one member's divided-attention episode by one tick.

    An episode is one event however long it lasts:

    * the first qualifying tick opens it: one parent notice, one event;
    * while it lasts, one reminder every ``remind_every_minutes`` (default 60,
      0 = none), measured from the last notice;
    * it ends once the overlap has been absent for ``episode_gap_minutes``
      (default 15). A shorter pause changes nothing, and does not restart the
      reminder clock. Most pauses in real use are shorter than that.

    Pure: the caller passes the clock and the stored episode, and keeps what
    comes back. When the notice in ``decision`` could not be handed over, the
    caller keeps ``episode_if_unsent`` instead and does not count the event,
    so the next tick tries again.
    """
    da_cfg = _divided_cfg(limits_cfg)
    gap_s = max(0, _whole(da_cfg, "episode_gap_minutes", 15)) * 60
    remind_s = max(0, _whole(da_cfg, "remind_every_minutes", 60)) * 60

    opening = divided_attention_decision(
        member, limits_cfg, groups_active_now, minutes_divided_today, events_today)
    if opening is None:
        # No qualifying overlap on this tick. An open episode stays open until
        # the gap has passed.
        if episode is not None and now - episode.last_active >= gap_s:
            episode = None
        return DividedAttentionStep(None, episode, False, episode)

    if episode is not None and now - episode.last_active >= max(gap_s, _UNSEEN_LIMIT_S):
        # Nobody watched this member for so long that calling it the same
        # stretch would be a guess (the engine skipped them, or was failing).
        episode = None
    if episode is None:
        return DividedAttentionStep(
            opening, DividedAttentionEpisode(now, now, now), True, None)

    seen = replace(episode, last_active=now)
    if remind_s and now - episode.last_notified >= remind_s:
        lasted = int((now - episode.started) // 60)
        reminder = replace(opening, message=(
            f"{member}: still {_group_words(groups_active_now)} at the same time, "
            f"{lasted} min in a row ({minutes_divided_today} min today)"))
        return DividedAttentionStep(reminder, replace(seen, last_notified=now), False, seen)
    return DividedAttentionStep(None, seen, False, seen)
