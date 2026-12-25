"""Calendar-day curfew layers for Friday, Saturday, and Sunday.

A week is not one weekend wake. The sample week of this file:
  Friday    15:30 to 22:00
  Saturday  09:30 to 22:00
  Sunday    09:30 to 20:30
  Mon-Thu   15:30 to 20:30

A device with no friday/saturday/sunday keys keeps the logical-night
weekend layer, so older schedules do not move.
"""
from datetime import datetime

import screen_time as st


def _screen():
    return {
        "schedule": {
            "weekday": {"curfew": "20:30", "wake": "15:30"},
            "weekend": {"curfew": "22:15", "wake": "08:30"},
            "friday": {"curfew": "22:00", "wake": "15:30"},
            "saturday": {"curfew": "22:00", "wake": "09:30"},
            "sunday": {"curfew": "20:30", "wake": "09:30"},
        }
    }


def _at(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm)


# 2026-10-09 is a Friday.
FRI_1500 = _at(2026, 10, 9, 15, 0)
FRI_2029 = _at(2026, 10, 9, 20, 29)
FRI_2330 = _at(2026, 10, 9, 23, 30)
SAT_0900 = _at(2026, 10, 10, 9, 0)
SAT_1100 = _at(2026, 10, 10, 11, 0)
SAT_2330 = _at(2026, 10, 10, 23, 30)
SUN_0900 = _at(2026, 10, 11, 9, 0)
SUN_1500 = _at(2026, 10, 11, 15, 0)
SUN_2200 = _at(2026, 10, 11, 22, 0)
MON_1000 = _at(2026, 10, 12, 10, 0)
MON_1800 = _at(2026, 10, 12, 18, 0)
MON_2200 = _at(2026, 10, 12, 22, 0)


def test_named_days_resolve_to_that_calendar_day(monkeypatch):
    monkeypatch.setattr(st, "_is_holiday_night", lambda dt: False)
    info = _screen()
    assert st._get_effective_schedule(info, FRI_1500) == ("22:00", "15:30", "friday")
    assert st._get_effective_schedule(info, FRI_2029) == ("22:00", "15:30", "friday")
    assert st._get_effective_schedule(info, SAT_1100) == ("22:00", "09:30", "saturday")
    assert st._get_effective_schedule(info, SUN_1500) == ("20:30", "09:30", "sunday")
    assert st._get_effective_schedule(info, MON_1800) == ("20:30", "15:30", "weekday")


def test_named_day_windows_block_outside_the_open_hours(monkeypatch):
    monkeypatch.setattr(st, "_is_holiday_night", lambda dt: False)
    info = _screen()
    cases = [
        (FRI_1500, True),
        (FRI_2029, False),
        (FRI_2330, True),
        (SAT_0900, True),
        (SAT_1100, False),
        (SAT_2330, True),
        (SUN_0900, True),
        (SUN_1500, False),
        (SUN_2200, True),
        (MON_1000, True),
        (MON_1800, False),
        (MON_2200, True),
    ]
    for when, blocked in cases:
        curfew, wake, _ = st._get_effective_schedule(info, when)
        assert st._window_blocks(curfew, wake, when) is blocked, when


def test_legacy_weekend_layer_unchanged_without_named_days(monkeypatch):
    monkeypatch.setattr(st, "_is_holiday_night", lambda dt: False)
    info = {"schedule": {
        "weekday": {"curfew": "20:30", "wake": "15:30"},
        "weekend": {"curfew": "22:15", "wake": "08:30"},
    }}
    # Friday morning is still Thursday's logical night → weekday.
    assert st._get_effective_schedule(info, _at(2026, 10, 9, 8, 0))[2] == "weekday"
    # Friday evening is a weekend night.
    assert st._get_effective_schedule(info, FRI_2029) == ("22:15", "08:30", "weekend")


def test_next_wake_after_friday_curfew_is_saturday_morning():
    info = _screen()
    wake = st._next_wake_datetime(info, FRI_2330)
    assert wake == _at(2026, 10, 10, 9, 30)


def test_next_wake_sunday_afternoon_is_monday_school_open():
    info = _screen()
    wake = st._next_wake_datetime(info, SUN_1500)
    assert wake == _at(2026, 10, 12, 15, 30)


def test_exam_season_keeps_the_weekday_curfew_and_opens_the_afternoon(monkeypatch):
    """A sample exam season: the nights before and during the exams keep the
    weekday curfew, and the afternoon opens once the exam-focus hold ends."""
    info = {
        "schedule": {
            "weekday": {"curfew": "20:30", "wake": "15:30"},
            "weekend": {"curfew": "22:00", "wake": "09:30"},
            "holiday": {"curfew": "22:15", "wake": "08:30"},
            "friday": {"curfew": "22:00", "wake": "15:30"},
            "saturday": {"curfew": "22:00", "wake": "09:30"},
            "sunday": {"curfew": "20:30", "wake": "09:30"},
        }
    }
    monkeypatch.setattr(
        st,
        "_holidays",
        {
            "holidays": [
                {"name": "Période d'examens", "start": "2028-05-05", "end": "2028-05-11"},
                {"name": "Fin des examens", "start": "2028-05-12", "end": "2028-05-14"},
                {"name": "Examen 2028-06-09", "start": "2028-06-09", "end": "2028-06-09"},
            ],
            "custom": [],
        },
    )

    # The 2 nights before the first exam
    assert st._get_effective_schedule(info, _at(2028, 5, 3, 22, 0)) == ("20:30", "15:30", "weekday")
    assert st._get_effective_schedule(info, _at(2028, 5, 4, 22, 0)) == ("20:30", "15:30", "weekday")

    # A Friday exam with more exams ahead
    assert st._get_effective_schedule(info, _at(2028, 5, 5, 15, 0)) == ("20:30", "08:30", "weekday")
    assert st._window_blocks("20:30", "08:30", _at(2028, 5, 5, 15, 0)) is False
    assert st._window_blocks("20:30", "08:30", _at(2028, 5, 5, 20, 35)) is True

    # The Saturday between 2 exams
    assert st._get_effective_schedule(info, _at(2028, 5, 6, 22, 0)) == ("20:30", "08:30", "weekday")

    # The last exam day
    assert st._get_effective_schedule(info, _at(2028, 5, 11, 15, 0)) == ("22:15", "08:30", "holiday")

    # 1 exam alone on a Friday
    assert st._get_effective_schedule(info, _at(2028, 6, 8, 22, 0)) == ("20:30", "15:30", "weekday")
    assert st._get_effective_schedule(info, _at(2028, 6, 9, 15, 0)) == ("22:00", "08:30", "friday")

