"""Calendar-day curfew layers for Friday, Saturday, and Sunday.

Jordan's week is not one weekend wake:
  Friday    16:00–23:00
  Saturday  10:00–23:00
  Sunday    10:00–21:30
  Mon–Thu   16:00–21:30

A device with no friday/saturday/sunday keys keeps the logical-night
weekend layer, so older schedules do not move.
"""
from datetime import datetime

import screen_time as st


def _screen():
    return {
        "schedule": {
            "weekday": {"curfew": "21:30", "wake": "16:00"},
            "weekend": {"curfew": "22:30", "wake": "10:00"},
            "friday": {"curfew": "23:00", "wake": "16:00"},
            "saturday": {"curfew": "23:00", "wake": "10:00"},
            "sunday": {"curfew": "21:30", "wake": "10:00"},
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
    assert st._get_effective_schedule(info, FRI_1500) == ("23:00", "16:00", "friday")
    assert st._get_effective_schedule(info, FRI_2029) == ("23:00", "16:00", "friday")
    assert st._get_effective_schedule(info, SAT_1100) == ("23:00", "10:00", "saturday")
    assert st._get_effective_schedule(info, SUN_1500) == ("21:30", "10:00", "sunday")
    assert st._get_effective_schedule(info, MON_1800) == ("21:30", "16:00", "weekday")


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
        "weekday": {"curfew": "21:30", "wake": "16:00"},
        "weekend": {"curfew": "22:30", "wake": "10:00"},
    }}
    # Friday morning is still Thursday's logical night → weekday.
    assert st._get_effective_schedule(info, _at(2026, 10, 9, 8, 0))[2] == "weekday"
    # Friday evening is a weekend night.
    assert st._get_effective_schedule(info, FRI_2029) == ("22:30", "10:00", "weekend")


def test_next_wake_after_friday_curfew_is_saturday_morning():
    info = _screen()
    wake = st._next_wake_datetime(info, FRI_2330)
    assert wake == _at(2026, 10, 10, 10, 0)


def test_next_wake_sunday_afternoon_is_monday_school_open():
    info = _screen()
    wake = st._next_wake_datetime(info, SUN_1500)
    assert wake == _at(2026, 10, 12, 16, 0)


def test_exam_season_keeps_2130_curfew_while_opening_post_exam_afternoon(monkeypatch):
    """During exam season (Période d'examens 2026-12-11..2026-12-17, Fin des examens
    2026-12-18..2026-12-20):
    - Nights before/during exams (including Friday Dec 11 & Saturday Dec 12) enforce
      21:30 weekday curfew so Jordan sleeps early for exams.
    - Daytime on exam-period days uses the early holiday/weekend wake (09:00/10:00)
      so afternoons open once the exam-focus hold releases.
    - Once the final exam day (Thu Dec 17) finishes, Thu evening transitions into
      Fin des examens (23:00 holiday curfew).
    """
    info = {
        "schedule": {
            "weekday": {"curfew": "21:30", "wake": "16:00"},
            "weekend": {"curfew": "23:00", "wake": "10:00"},
            "holiday": {"curfew": "23:00", "wake": "09:00"},
            "friday": {"curfew": "23:00", "wake": "16:00"},
            "saturday": {"curfew": "23:00", "wake": "10:00"},
            "sunday": {"curfew": "21:30", "wake": "10:00"},
        }
    }
    monkeypatch.setattr(
        st,
        "_holidays",
        {
            "holidays": [
                {"name": "Période d'examens", "start": "2026-12-11", "end": "2026-12-17"},
                {"name": "Fin des examens", "start": "2026-12-18", "end": "2026-12-20"},
                {"name": "Examen 2027-01-15", "start": "2027-01-15", "end": "2027-01-15"},
            ],
            "custom": [],
        },
    )

    # Wed Dec 9 night & Thu Dec 10 night (before Fri Dec 11 exam): 21:30 curfew, 16:00 school wake
    assert st._get_effective_schedule(info, _at(2026, 12, 9, 22, 0)) == ("21:30", "16:00", "weekday")
    assert st._get_effective_schedule(info, _at(2026, 12, 10, 22, 0)) == ("21:30", "16:00", "weekday")

    # Fri Dec 11 (exam day, more exams ahead): afternoon open (09:00 wake), 21:30 curfew (NOT 23:00!)
    assert st._get_effective_schedule(info, _at(2026, 12, 11, 15, 0)) == ("21:30", "09:00", "weekday")
    assert st._window_blocks("21:30", "09:00", _at(2026, 12, 11, 15, 0)) is False
    assert st._window_blocks("21:30", "09:00", _at(2026, 12, 11, 21, 35)) is True

    # Sat Dec 12 night inside exam cluster: still 21:30 curfew
    assert st._get_effective_schedule(info, _at(2026, 12, 12, 22, 0)) == ("21:30", "09:00", "weekday")

    # Thu Dec 17 (FINAL exam day): afternoon open, and Thu evening enters Fin des examens (23:00)!
    assert st._get_effective_schedule(info, _at(2026, 12, 17, 15, 0)) == ("23:00", "09:00", "holiday")

    # Lone Friday exam Jan 15: Thu night Jan 14 is 21:30 curfew; Fri afternoon Jan 15 opens (09:00), Fri night 23:00
    assert st._get_effective_schedule(info, _at(2027, 1, 14, 22, 0)) == ("21:30", "16:00", "weekday")
    assert st._get_effective_schedule(info, _at(2027, 1, 15, 15, 0)) == ("23:00", "09:00", "friday")

