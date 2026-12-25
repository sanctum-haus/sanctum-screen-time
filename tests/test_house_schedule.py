"""The house file decides the hours. No device is paused here."""

from datetime import date, datetime, timedelta

import house_schedule as hs


def _child():
    return {
        "role": "child",
        "schedule": {
            "weekday": {"wake": "15:30", "curfew": "20:30"},
            "friday": {"wake": "15:30", "curfew": "22:00"},
            "saturday": {"wake": "09:30", "curfew": "22:00"},
            "sunday": {"wake": "09:30", "curfew": "20:30"},
            "weekend": {"wake": "08:30", "curfew": "22:15"},
            "holiday": {"wake": "08:30", "curfew": "22:15"},
            "study_mode": {
                "enabled": False,
                "until": "2026-06-12",
                "wake": "07:00",
                "curfew": "20:00",
            },
        },
    }


def test_friday_afternoon_is_closed_until_the_wake():
    now = datetime(2026, 11, 27, 15, 0)
    row = hs.decide(_child(), now)
    assert row["layer"] == "friday"
    assert (row["wake"], row["curfew"]) == ("15:30", "22:00")
    assert row["blocked"] is True
    assert row["because"] == "friday"


def test_an_until_clock_opens_without_changing_the_standing_layer():
    now = datetime(2026, 11, 27, 15, 0)
    row = hs.decide(_child(), now, override_until=datetime(2026, 11, 27, 23, 0))
    assert row["blocked"] is False
    assert row["because"] == "until"
    assert row["layer"] == "friday"
    assert row["curfew"] == "22:00"


def test_study_mode_beats_friday_and_a_date_object_expires():
    info = _child()
    info["schedule"]["study_mode"]["enabled"] = True
    info["schedule"]["study_mode"]["until"] = date(2026, 11, 26)
    now = datetime(2026, 11, 27, 18, 0)
    assert hs.effective_schedule(info, now)[2] == "friday"
    info["schedule"]["study_mode"]["until"] = date(2026, 11, 27)
    curfew, wake, layer = hs.effective_schedule(info, now)
    assert (curfew, wake, layer) == ("20:00", "07:00", "study")


def test_holiday_night_beats_a_named_day():
    now = datetime(2026, 11, 27, 18, 0)
    curfew, wake, layer = hs.effective_schedule(_child(), now, holiday_night=True)
    assert (curfew, wake, layer) == ("22:15", "08:30", "holiday")


def test_unquoted_yaml_clock_still_parses():
    assert hs.parse_clock(21 * 60 + 30) == (21, 30)
    assert hs.window_blocks(1290, "16:00", datetime(2026, 11, 27, 22, 0)) is True


def test_override_that_has_ended_returns_to_the_standing_block():
    now = datetime(2026, 11, 27, 23, 30)
    row = hs.decide(_child(), now, override_until=now - timedelta(minutes=1))
    assert row["blocked"] is True
    assert row["because"] == "friday"
