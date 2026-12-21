"""Nintendo parental-controls read. Writes stay refused. No network."""

import nintendo_parental


def test_zero_limit_is_blocked():
    row = nintendo_parental.assess(
        limit_minutes=0,
        used_minutes=0,
        remaining_minutes=0,
        forced_termination=True,
        bedtime_start_minutes=None,
        bedtime_end_minutes=None,
        now_minutes=15 * 60,
    )
    assert row["blocked"] is True
    assert row["reason"] == "zero_limit"
    assert row["today_limit_seconds"] == 0


def test_no_cap_and_no_bedtime_is_unrestricted():
    row = nintendo_parental.assess(
        limit_minutes=-1,
        used_minutes=20,
        remaining_minutes=-1,
        forced_termination=False,
        bedtime_start_minutes=None,
        bedtime_end_minutes=0,
        now_minutes=15 * 60,
    )
    assert row["blocked"] is False
    assert row["reason"] == "unrestricted"
    assert row["today_limit_seconds"] is None


def test_suspend_when_the_allowance_is_used():
    row = nintendo_parental.assess(
        limit_minutes=120,
        used_minutes=120,
        remaining_minutes=0,
        forced_termination=True,
        bedtime_start_minutes=23 * 60,
        bedtime_end_minutes=7 * 60,
        now_minutes=15 * 60,
    )
    assert row["blocked"] is True
    assert row["reason"] == "limit_reached"
    assert row["on_limit_reached"] == "FORCE_SUSPEND"


def test_alarm_only_does_not_count_as_a_lock():
    row = nintendo_parental.assess(
        limit_minutes=60,
        used_minutes=90,
        remaining_minutes=0,
        forced_termination=False,
        bedtime_start_minutes=23 * 60,
        bedtime_end_minutes=7 * 60,
        now_minutes=15 * 60,
    )
    assert row["blocked"] is False
    assert row["reason"] == "limit_reached_alarm"


def test_bedtime_is_a_lock():
    row = nintendo_parental.assess(
        limit_minutes=180,
        used_minutes=10,
        remaining_minutes=170,
        forced_termination=True,
        bedtime_start_minutes=21 * 60 + 30,
        bedtime_end_minutes=7 * 60,
        now_minutes=22 * 60,
    )
    assert row["blocked"] is True
    assert row["reason"] == "outside_window"
    assert row["inside_window"] is False


def test_inside_the_window_with_time_left_is_open():
    row = nintendo_parental.assess(
        limit_minutes=180,
        used_minutes=30,
        remaining_minutes=150,
        forced_termination=True,
        bedtime_start_minutes=21 * 60 + 30,
        bedtime_end_minutes=7 * 60,
        now_minutes=16 * 60,
    )
    assert row["blocked"] is False
    assert row["reason"] == "within_limit"
    assert row["remaining_seconds"] == 150 * 60


def test_one_console_is_the_verdict():
    summary = nintendo_parental.summarize(
        [{"name": "Switch", "device_id": "abc", "blocked": False, "reason": "within_limit",
          "remaining_seconds": 3600}],
        None,
    )
    assert summary["blocked"] is False
    assert summary["device"] == "Switch"
    assert summary["remaining_seconds"] == 3600


def test_two_consoles_need_a_name():
    summary = nintendo_parental.summarize(
        [
            {"name": "Switch", "device_id": "abc", "blocked": False, "reason": "within_limit"},
            {"name": "Switch 2", "device_id": "def", "blocked": True, "reason": "zero_limit"},
        ],
        None,
    )
    assert summary["blocked"] is None
    assert summary["reason"] == "multiple_devices"


def test_named_console_is_selected():
    summary = nintendo_parental.summarize(
        [
            {"name": "Switch", "device_id": "abc", "blocked": False, "reason": "within_limit"},
            {"name": "Lite", "device_id": "def", "blocked": True, "reason": "outside_window",
             "model": "Switch Lite"},
        ],
        "lite",
    )
    assert summary["blocked"] is True
    assert summary["device"] == "Lite"
    assert summary["model"] == "Switch Lite"


def test_switch_screen_carries_the_read():
    assert nintendo_parental.screen_tracks_nintendo("switch", {})
    assert nintendo_parental.screen_tracks_nintendo("nintendo_switch_1", {})
    assert nintendo_parental.screen_tracks_nintendo("nintendo_switch_2", {})
    assert nintendo_parental.screen_tracks_nintendo("other", {"name": "Switch 2"})
    assert nintendo_parental.screen_tracks_nintendo("other", {"name": "Nintendo Switch"})
    assert not nintendo_parental.screen_tracks_nintendo("ps5", {"name": "PS5"})


def test_state_session_is_the_one_the_engine_can_delete(tmp_path, monkeypatch):
    state = tmp_path / "state" / "nintendo-parental-session"
    secret = tmp_path / "secrets" / "nintendo-parental-session"
    state.parent.mkdir()
    secret.parent.mkdir()
    state.write_text("session-token\n")
    secret.write_text("other-token\n")
    state.chmod(0o640)
    secret.chmod(0o640)
    monkeypatch.setattr(nintendo_parental, "SESSION_CANDIDATES", (state, secret))
    path, value = nintendo_parental._pending_session()
    assert path == state
    assert value == "session-token"


def test_writes_are_refused():
    device = type("Device", (), {"add_extra_time": lambda self, minutes: minutes})()
    app = type("App", (), {"set_safe_launch_setting": lambda self, value: value})()
    device.applications = {"1": app}
    api = type("Api", (), {"async_update_play_timer": lambda self, *a, **k: None})()
    parental = type("Parental", (), {"api": api, "devices": {"d": device}})()
    nintendo_parental._refuse_writes(parental)
    try:
        device.add_extra_time(30)
    except nintendo_parental.NintendoWriteDisabled:
        pass
    else:
        raise AssertionError("extra time must be refused")
    try:
        app.set_safe_launch_setting("ALLOW")
    except nintendo_parental.NintendoWriteDisabled:
        pass
    else:
        raise AssertionError("allow-list writes must be refused")
    try:
        api.async_update_play_timer()
    except nintendo_parental.NintendoWriteDisabled:
        pass
    else:
        raise AssertionError("timer writes must be refused")


def test_cached_status_has_no_session_token():
    # The suite shares this process. A live read earlier must not leak in.
    nintendo_parental._cache = nintendo_parental._empty("no_credentials")
    body = nintendo_parental.cached_status()
    assert "session_token" not in body
    assert body["reason"] == "no_credentials"
