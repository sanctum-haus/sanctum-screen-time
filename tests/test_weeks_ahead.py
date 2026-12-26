"""Two weeks of several homes: what the engine says of the hours ahead is what its curfew round does then."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

NIGHT = {"curfew": "20:30", "wake": "07:00"}
LATE = {"curfew": "22:00", "wake": "08:30"}
OFF = {"curfew": "22:15", "wake": "09:30"}

HOMES = {
    "own hours": {"curfew": "21:00", "wake": "06:45"},
    "no hours": {},
    "week and weekend": {"schedule": {"weekday": NIGHT, "weekend": LATE}},
    "days off": {"schedule": {"weekday": NIGHT, "weekend": LATE, "holiday": OFF}},
    "named days": {"schedule": {
        "weekday": NIGHT, "friday": {"curfew": "22:00", "wake": "15:00"},
        "saturday": {"curfew": "22:30", "wake": "08:30"}, "sunday": {"curfew": "20:00", "wake": "09:00"}, "holiday": OFF}},
    "friday alone": {"schedule": {"weekday": {"curfew": None, "wake": None}, "friday": {"curfew": "22:00", "wake": "08:00"}}},
    "weekend alone": {"schedule": {"weekday": {"curfew": None, "wake": None}, "weekend": LATE}},
    "weekend alone, after midnight": {"schedule": {
        "weekday": {"curfew": None, "wake": None}, "weekend": {"curfew": "01:15", "wake": "10:00"}}},
    "after midnight": {"schedule": {
        "weekday": {"curfew": "00:30", "wake": "07:00"}, "weekend": {"curfew": "01:15", "wake": "10:00"}, "holiday": OFF}},
    "study": {"schedule": {
        "weekday": NIGHT, "weekend": LATE,
        "study_mode": {"enabled": True, "curfew": "19:30", "wake": "06:30", "until": "2026-10-09"}}},
}
# A school day that opens after school, without a row of its own for Friday: at noon the weekend counts.
AFTER_SCHOOL = {"schedule": {"weekday": {"curfew": "20:30", "wake": "15:30"}, "weekend": LATE, "holiday": OFF}}

START, DAYS, STEP = datetime(2026, 10, 5), 14, timedelta(minutes=15)
CALENDAR = {"holidays": [{"name": "Exams", "start": "2026-10-15", "end": "2026-10-16", "kind": "exam"}],
            "custom": ["2026-10-13", "2026-10-14"]}


@pytest.mark.parametrize("home", [*HOMES, "after school"])
def test_the_hours_ahead(patched_module, monkeypatch, home):
    st, info = patched_module, HOMES.get(home, AFTER_SCHOOL)
    monkeypatch.setattr(st, "_holidays", CALENDAR)
    moment = START

    class StoppedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment

    monkeypatch.setattr(st, "datetime", StoppedDatetime)
    st._config["family"] = {"alex": {"role": "child", **info}}

    def closed(at):          # the rule of the round
        curfew, wake, _layer = st._get_effective_schedule(info, at)
        return bool(curfew and wake) and st._window_blocks(curfew, wake, at)

    steps = [START + i * STEP for i in range((DAYS + 9) * 96)]
    is_closed = [closed(at) for at in steps]

    def change(i):           # the index of the next change
        return next((j for j in range(i + 1, len(steps)) if is_closed[j] != is_closed[i]), None)

    def after_a_hold(at):    # what the status says of a pause that ends then
        pause = SimpleNamespace(kind="pause", created_by="parent", created_at="", expires_at=at.isoformat(), reason="")
        return st._hold_status_fields({"alex": [pause]}, "alex", [info])["then_curfew_until"]

    for i, at in enumerate(steps[:DAYS * 96]):
        assert after_a_hold(at) == (steps[change(i)].isoformat() if is_closed[i] else None), at
        moment = at + timedelta(minutes=7) if not is_closed[i] else at
        said = st._curfew_fields("alex", info, moment)
        assert said["curfew_active"] is is_closed[i], at
        if is_closed[i]:
            opens = steps[change(i)]
            assert (said["next_wake"], said["wake"]) == (opens.isoformat(), f"{opens:%H:%M}"), at
            assert said["minutes_until_curfew"] == 0
            assert st._shared_opens_at(moment) == opens, at
            continue
        next_wake = datetime.fromisoformat(said["next_wake"])
        assert moment < next_wake <= moment + timedelta(hours=48), at
        j = change(i)
        noon = (moment + timedelta(days=1)).replace(hour=12, minute=0)
        if j is None or steps[j] >= min(noon, moment + timedelta(hours=24)):
            assert (said["curfew"], said["wake"], said["minutes_until_curfew"]) == (None, None, 0), at
            continue
        assert said["curfew"] == f"{steps[j]:%H:%M}", at
        assert said["minutes_until_curfew"] == (steps[j] - moment).total_seconds() / 60, at
        opens = steps[change(j)]
        assert said["wake"] == f"{opens:%H:%M}", at
        if home != "after school" and "alone" not in home:
            # A block "until the wake" ends with the night, never in the next morning.
            assert next_wake == opens, at
