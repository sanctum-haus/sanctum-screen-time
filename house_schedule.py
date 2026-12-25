"""The house file's schedule decision.

A clock, a member's layers, and an optional until-time. Nothing here pauses
a device or talks to a family app. screen_time asks this module, then enforces.

Precedence, highest first:
  study_mode, holiday night, friday / saturday / sunday,
  weekend night, weekday.
A holiday opens at the holiday wake and stays open until that evening's
curfew. The evening curfew still depends on whether tomorrow is off.
An override_until that is still ahead opens the window without changing
the layer that will return when it ends.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta


def parse_clock(value) -> tuple[int, int]:
    """Hour and minute. Accepts "21:30", a time, or minutes-from-midnight.

    YAML 1.1 reads an unquoted 21:30 as the integer 1290. A hand edit that
    drops the quotes must still parse.
    """
    if isinstance(value, time):
        return value.hour, value.minute
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 24 * 60:
        return divmod(value, 60)
    if not isinstance(value, str) or not value or ":" not in value:
        raise ValueError(f"Invalid time string: {value!r}")
    try:
        hour, minute = value.split(":")
        return int(hour), int(minute)
    except Exception as exc:
        raise ValueError(f"Failed to parse time string {value!r}: {exc}") from exc


def window_blocks(curfew, wake, now: datetime) -> bool:
    """True when now is outside the open window [wake, curfew)."""
    c_h, c_m = parse_clock(curfew)
    w_h, w_m = parse_clock(wake)
    curfew_at = now.replace(hour=c_h, minute=c_m, second=0, microsecond=0)
    wake_at = now.replace(hour=w_h, minute=w_m, second=0, microsecond=0)
    if curfew_at > wake_at:
        return now >= curfew_at or now < wake_at
    return curfew_at <= now < wake_at


def _logical_night(now: datetime):
    return now.date() if now.hour >= 12 else (now - timedelta(days=1)).date()


def weekend_night(now: datetime) -> bool:
    """Friday or Saturday evening. Hours before noon belong to the prior night."""
    return _logical_night(now).weekday() in (4, 5)


def _study_active(study: dict, now: datetime) -> bool:
    if not study.get("enabled"):
        return False
    until_value = study.get("until")
    if not until_value:
        return True
    try:
        if isinstance(until_value, datetime):
            until = until_value.date()
        elif isinstance(until_value, date):
            until = until_value
        else:
            until = datetime.strptime(str(until_value), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return True
    return _logical_night(now) <= until


def _earlier_clock(candidate, current):
    """Return `candidate` if it parses to an earlier wall clock than `current`."""
    if not candidate:
        return current
    try:
        if parse_clock(candidate) < parse_clock(current):
            return candidate
    except ValueError:
        pass
    return current


def _holiday_day_wake(schedule, curfew, wake, now):
    """The holiday wake while it keeps today's window open, else `wake`.

    Only the holiday layer counts. A schedule without one keeps its own hours.
    A clock that cannot be read also keeps `wake`, so a typing mistake in the
    house file cannot open a screen.
    """
    try:
        day_wake = _earlier_clock((schedule.get("holiday") or {}).get("wake"), wake)
        if not window_blocks(curfew, day_wake, now):
            return day_wake
    except (AttributeError, TypeError, ValueError):
        pass
    return wake


def effective_schedule(
    info: dict,
    now: datetime,
    holiday_night: bool = False,
    *,
    exam_day: bool = False,
    exam_night: bool = False,
    holiday_day: bool = False,
):
    """Return (curfew, wake, layer) for this member or screen at now.

    Holiday rule:
    - `holiday_day`: today is a day off. The layer changes at noon to match
      tomorrow. On the last day off, the holiday wake holds until the evening
      curfew, so the screens do not close again from noon to the school wake. The
      curfew and the layer do not change. After the curfew, the wake is tomorrow's again.

    Exam-period rules:
    - `exam_day`: lifts `wake` to the holiday/weekend morning wake so once today's
      `exam-focus` hold releases after the exam ends, the afternoon opens instead of
      staying locked until the school-day wake.
    - `exam_night`: enforces the `weekday` bedtime curfew whenever an exam
      or active exam-period day is tomorrow, even on Friday/Saturday nights.
    """
    schedule = (info or {}).get("schedule")
    if not schedule:
        return (
            (info or {}).get("curfew", "22:00"),
            (info or {}).get("wake", "07:00"),
            "legacy",
        )

    study = schedule.get("study_mode") or {}
    if _study_active(study, now):
        return study.get("curfew", "20:00"), study.get("wake", "07:00"), "study"

    if holiday_night and not exam_night and "holiday" in schedule:
        layer_cfg = schedule["holiday"] or {}
        curfew, wake, layer = layer_cfg.get("curfew", "23:00"), layer_cfg.get("wake", "09:00"), "holiday"
    else:
        curfew = wake = layer = None
        for weekday, key in ((4, "friday"), (5, "saturday"), (6, "sunday")):
            if now.weekday() == weekday and key in schedule:
                layer_cfg = schedule[key] or {}
                if layer_cfg.get("curfew") and layer_cfg.get("wake"):
                    curfew, wake, layer = layer_cfg.get("curfew"), layer_cfg.get("wake"), key
                    break
        if curfew is None:
            if weekend_night(now) and "weekend" in schedule:
                layer_cfg = schedule["weekend"] or {}
                curfew, wake, layer = layer_cfg.get("curfew", "23:00"), layer_cfg.get("wake", "09:00"), "weekend"
            else:
                layer_cfg = schedule.get("weekday", schedule)
                curfew, wake, layer = layer_cfg.get("curfew", "21:30"), layer_cfg.get("wake", "07:00"), "weekday"

    if exam_day:
        early_layer = schedule.get("holiday") or schedule.get("weekend") or {}
        wake = _earlier_clock(early_layer.get("wake"), wake)

    if exam_night:
        weekday_layer = schedule.get("weekday", schedule) or {}
        weekday_curfew = weekday_layer.get("curfew", "21:30")
        curfew = _earlier_clock(weekday_curfew, curfew)
        layer = "weekday"

    if holiday_day:
        wake = _holiday_day_wake(schedule, curfew, wake, now)

    return curfew, wake, layer


def decide(
    info: dict,
    now: datetime,
    *,
    holiday_night: bool = False,
    exam_day: bool = False,
    exam_night: bool = False,
    holiday_day: bool = False,
    override_until: datetime | None = None,
) -> dict:
    """The parent question: what hours apply now, and is the screen open.

    override_until wins until that clock. The standing layer is still reported
    so the caller can say when the usual hours return.
    """
    curfew, wake, layer = effective_schedule(
        info, now, holiday_night,
        exam_day=exam_day, exam_night=exam_night, holiday_day=holiday_day,
    )
    blocked = bool(curfew and wake and window_blocks(curfew, wake, now))
    because = layer
    if override_until is not None and now < override_until:
        blocked = False
        because = "until"
    return {
        "curfew": curfew,
        "wake": wake,
        "layer": layer,
        "blocked": blocked,
        "because": because,
    }
