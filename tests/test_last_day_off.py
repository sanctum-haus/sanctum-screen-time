"""The last day off stays open from the holiday wake to the evening curfew.

The layer changes at noon to match tomorrow. On the last day off, Monday to
Friday, that used to close the screens from noon until the school wake.
All names, hours and dates here are invented.
"""
from datetime import date, datetime, timedelta

import house_schedule as hs
import screen_time as st


def _child():
    return {
        "role": "child",
        "schedule": {
            "weekday": {"wake": "15:30", "curfew": "20:30"},
            "friday": {"wake": "15:30", "curfew": "22:00"},
            "saturday": {"wake": "08:30", "curfew": "22:00"},
            "sunday": {"wake": "08:30", "curfew": "20:30"},
            "weekend": {"wake": "08:30", "curfew": "22:00"},
            "holiday": {"wake": "08:00", "curfew": "22:15"},
            "study_mode": {"enabled": False, "wake": "07:00", "curfew": "19:30"},
        },
    }


def _screen_without_named_days():
    schedule = dict(_child()["schedule"])
    for key in ("friday", "saturday", "sunday"):
        del schedule[key]
    return {"schedule": schedule}


SCHOOL_YEAR = {
    "holidays": [
        {"name": "Labour Day", "start": "2026-09-07"},
        {"name": "Fall break", "start": "2026-10-19", "end": "2026-10-20"},
        {"name": "Winter break", "start": "2026-12-23", "end": "2027-01-06"},
        {"name": "Exam 2027-01-20", "start": "2027-01-20"},
        {"name": "Teachers' day", "start": "2027-02-05"},
        {"name": "Spring break", "start": "2027-04-05", "end": "2027-04-09"},
        {"name": "Summer", "start": "2027-06-28", "end": "2027-08-29"},
    ],
    "custom": [],
}

LAST_DAYS_OFF = [
    "2026-09-07", "2026-10-20", "2027-01-06", "2027-02-05", "2027-04-09",
]


def _blocked(info, when):
    curfew, wake, _ = st._get_effective_schedule(info, when)
    return st._window_blocks(curfew, wake, when)


def test_the_last_day_off_is_open_after_noon_and_closes_at_the_school_curfew(monkeypatch):
    monkeypatch.setattr(st, "_holidays", SCHOOL_YEAR)
    info = _child()
    # Wednesday 2027-01-06 is the last day off. School starts again on Thursday.
    assert _blocked(info, datetime(2027, 1, 6, 7, 59)) is True
    assert _blocked(info, datetime(2027, 1, 6, 8, 0)) is False
    assert _blocked(info, datetime(2027, 1, 6, 11, 59)) is False
    assert _blocked(info, datetime(2027, 1, 6, 12, 0)) is False
    assert _blocked(info, datetime(2027, 1, 6, 13, 0)) is False
    assert _blocked(info, datetime(2027, 1, 6, 20, 29)) is False
    assert _blocked(info, datetime(2027, 1, 6, 20, 30)) is True
    # Thursday is a school day again.
    assert _blocked(info, datetime(2027, 1, 7, 13, 0)) is True
    assert _blocked(info, datetime(2027, 1, 7, 15, 30)) is False


def test_the_evening_still_follows_tomorrow(monkeypatch):
    monkeypatch.setattr(st, "_holidays", SCHOOL_YEAR)
    info = _child()
    assert st._get_effective_schedule(info, datetime(2027, 1, 6, 18, 0)) == ("20:30", "08:00", "weekday")
    # Friday 2027-02-05: the Friday curfew, open since the holiday wake.
    assert st._get_effective_schedule(info, datetime(2027, 2, 5, 13, 0)) == ("22:00", "08:00", "friday")
    # A day in the middle of a holiday keeps the holiday layer.
    assert st._get_effective_schedule(info, datetime(2026, 12, 24, 13, 0)) == ("22:15", "08:00", "holiday")
    # After the curfew, the wake is the school wake of tomorrow.
    assert st._get_effective_schedule(info, datetime(2027, 1, 6, 20, 30)) == ("20:30", "15:30", "weekday")


def test_a_block_on_the_last_day_off_lasts_until_the_next_real_opening(monkeypatch):
    """The expiry of a pause, of a console lock and of a DNS rule comes from here.
    A holiday wake used for the next school morning would end them hours early."""
    monkeypatch.setattr(st, "_holidays", SCHOOL_YEAR)
    school_open = datetime(2027, 1, 7, 15, 30)
    for info in (_child(), _screen_without_named_days()):
        assert st._next_wake_datetime(info, datetime(2027, 1, 6, 2, 0)) == datetime(2027, 1, 6, 8, 0)
        assert st._next_wake_datetime(info, datetime(2027, 1, 6, 13, 0)) == school_open
        assert st._next_wake_datetime(info, datetime(2027, 1, 6, 20, 30)) == school_open
        assert st._next_wake_datetime(info, datetime(2027, 1, 6, 23, 59)) == school_open


def test_only_the_hours_from_noon_to_the_school_wake_change_and_only_on_the_last_day_off(monkeypatch):
    """Every half hour of the school year, with and without the holiday-day rule."""
    monkeypatch.setattr(st, "_holidays", SCHOOL_YEAR)
    changed = {}
    for info in (_child(), _screen_without_named_days()):
        day = date(2026, 9, 1)
        while day <= date(2027, 6, 30):
            midnight = datetime(day.year, day.month, day.day)
            for half in range(48):
                when = midnight + timedelta(minutes=30 * half)
                # Both flags change only at midnight and at noon.
                if half in (0, 24):
                    night = st._is_holiday_night(when)
                    exam = {"exam_day": st._is_exam_day(when), "exam_night": st._is_exam_night(when)}
                    off_today = st._is_holiday_day(when)
                before = hs.effective_schedule(info, when, night, **exam)
                after = hs.effective_schedule(info, when, night, holiday_day=off_today, **exam)
                assert (before[0], before[2]) == (after[0], after[2]), when
                was, now = (hs.window_blocks(c, w, when) for c, w, _ in (before, after))
                assert not (now and not was), f"{when} was open and is now closed"
                if was and not now:
                    changed.setdefault(day.isoformat(), set()).add(when.strftime("%H:%M"))
            day += timedelta(days=1)
    noon_to_wake = {"12:00", "12:30", "13:00", "13:30", "14:00", "14:30", "15:00"}
    assert changed == {d: noon_to_wake for d in LAST_DAYS_OFF}


def test_an_exam_day_is_not_a_day_off(monkeypatch):
    monkeypatch.setattr(st, "_holidays", SCHOOL_YEAR)
    assert st._is_holiday_day(datetime(2027, 1, 6, 13, 0)) is True
    assert st._is_holiday_day(datetime(2027, 1, 7, 13, 0)) is False
    assert st._is_holiday_day(datetime(2027, 1, 20, 13, 0)) is False


def test_study_mode_and_schedules_without_a_holiday_layer_do_not_change():
    when = datetime(2027, 1, 6, 13, 0)
    studying = _child()
    studying["schedule"]["study_mode"]["enabled"] = True
    assert hs.effective_schedule(studying, when, holiday_day=True) == ("19:30", "07:00", "study")
    plain = {"schedule": {"weekday": {"wake": "15:30", "curfew": "20:30"},
                          "weekend": {"wake": "08:30", "curfew": "22:00"}}}
    assert hs.decide(plain, when, holiday_day=True)["blocked"] is True


def test_decide_knows_the_day_off_too():
    """The page and the answer to a parent come from `decide`, not only the pause."""
    when = datetime(2027, 1, 6, 13, 0)
    assert hs.decide(_child(), when, holiday_day=True)["blocked"] is False
    assert hs.decide(_child(), when)["blocked"] is True


def test_a_clock_that_cannot_be_read_keeps_the_screen_closed():
    """A typing mistake must not open a screen, and must not stop the engine."""
    when = datetime(2027, 1, 6, 13, 0)
    for bad in ("9h", "", None, "25:00", "09:00:00"):
        info = _child()
        info["schedule"]["holiday"] = {"wake": bad, "curfew": "22:15"}
        assert hs.decide(info, when, holiday_day=True)["blocked"] is True, bad
    info = _child()
    info["schedule"]["holiday"] = "closed"
    assert hs.decide(info, when, holiday_day=True)["blocked"] is True
    # A layer with no curfew has always meant "no curfew". It must not raise.
    info = _child()
    info["schedule"]["weekday"] = {"wake": "15:30", "curfew": None}
    assert hs.effective_schedule(info, when, holiday_day=True) == (None, "15:30", "weekday")
