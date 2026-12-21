"""Bedtime wind-down — throttle before the curfew guillotine.

A child with ``wind_down_minutes: N`` gets their network-enforced personal
devices rate-limited (default 1 Mbit down) for the N minutes before their
EFFECTIVE curfew (study-mode/holiday/weekend aware, since the window derives
from _get_effective_schedule's output). Streaming and gaming degrade
gracefully; messaging keeps working. At curfew the existing hard block takes
over and the throttle self-expires on the box (duration-converted there).

Contracts pinned:
  1. Inside the window: one throttle POST per enforced MAC with
     expire ≈ curfew + slack, applied exactly once per (day, curfew) window.
  2. Outside the window / curfew already active / feature unset: no calls.
  3. Window exited without curfew landing (override extended the night):
     the throttle is LIFTED (unthrottle), not left to strangle the evening.
  4. QoS capability gate: no box QoS engine → feature silently inert.

Runs standalone AND under pytest.
"""
import asyncio
from datetime import datetime, timedelta

import screen_time as st


def _kid(curfew_dt: datetime, wind_down: int = 30, mbit=None) -> dict:
    info = {
        "role": "child",
        "enforce_personal": "macpause",
        "wind_down_minutes": wind_down,
        "personal_devices": [
            {"name": "iPhone", "mac": "AA:BB:CC:DD:EE:51"},
            {"name": "iPad", "mac": "AA:BB:CC:DD:EE:52"},
        ],
        "schedule": {"weekday": {"curfew": curfew_dt.strftime("%H:%M"), "wake": "07:00"},
                     "weekend": {"curfew": curfew_dt.strftime("%H:%M"), "wake": "07:00"}},
    }
    if mbit is not None:
        info["wind_down_mbit"] = mbit
    return info


class _Bridge:
    def __init__(self, qos_ready=True):
        self.posts: list[tuple[str, dict | None]] = []
        self.qos_ready = qos_ready

    async def post(self, session, path, data=None):
        self.posts.append((path, data))
        return {"success": True, "verified": True}

    async def ready(self, session):
        return self.qos_ready


def _run_tick(info, bridge, member="jordan"):
    macs = st._personal_enforce_macs(info)
    curfew, wake, _ = st._get_effective_schedule(info)
    curfew_on = st._is_curfew_active(curfew, wake)
    orig_post, orig_ready = st._bridge_post, st._bridge_qos_ready
    st._bridge_post = bridge.post
    st._bridge_qos_ready = bridge.ready
    try:
        asyncio.run(st._winddown_tick(None, member, info, macs, curfew, curfew_on))
    finally:
        st._bridge_post, st._bridge_qos_ready = orig_post, orig_ready


def _reset():
    st._winddown_state.clear()


def test_inside_window_throttles_each_mac_once():
    _reset()
    curfew = datetime.now() + timedelta(minutes=15)   # 15 min out, window 30
    info = _kid(curfew, wind_down=30)
    bridge = _Bridge()
    _run_tick(info, bridge)
    throttles = [p for p in bridge.posts if p[0].endswith("/throttle")]
    assert len(throttles) == 2, f"one throttle per MAC: {bridge.posts}"
    path, body = throttles[0]
    assert "AA:BB:CC:DD:EE:51" in path
    assert body["mbit"] == 1.0
    # expire lands just past the curfew (epoch; the bridge converts to duration)
    expected = curfew.replace(second=0, microsecond=0).timestamp() + 300
    assert abs(body["expire"] - expected) < 120, body
    # Second tick in the same window: no re-POST.
    _run_tick(info, bridge)
    throttles = [p for p in bridge.posts if p[0].endswith("/throttle")]
    assert len(throttles) == 2, "window must apply exactly once"


def test_custom_mbit_respected():
    _reset()
    info = _kid(datetime.now() + timedelta(minutes=10), wind_down=30, mbit=2.5)
    bridge = _Bridge()
    _run_tick(info, bridge)
    assert bridge.posts and bridge.posts[0][1]["mbit"] == 2.5


def test_before_window_no_calls():
    _reset()
    info = _kid(datetime.now() + timedelta(minutes=120), wind_down=30)
    bridge = _Bridge()
    _run_tick(info, bridge)
    assert bridge.posts == []


def test_curfew_active_no_throttle():
    _reset()
    # Curfew started 10 minutes ago → hard block owns the device.
    info = _kid(datetime.now() - timedelta(minutes=10), wind_down=30)
    bridge = _Bridge()
    _run_tick(info, bridge)
    assert all(not p[0].endswith("/throttle") for p in bridge.posts), bridge.posts


def test_feature_unset_is_inert():
    _reset()
    info = _kid(datetime.now() + timedelta(minutes=15), wind_down=0)
    bridge = _Bridge()
    _run_tick(info, bridge)
    assert bridge.posts == []


def test_qos_unavailable_is_inert():
    _reset()
    info = _kid(datetime.now() + timedelta(minutes=15), wind_down=30)
    bridge = _Bridge(qos_ready=False)
    _run_tick(info, bridge)
    assert bridge.posts == []


def test_window_exit_without_curfew_lifts_throttle():
    _reset()
    bridge = _Bridge()
    # Apply inside the window…
    info = _kid(datetime.now() + timedelta(minutes=15), wind_down=30)
    _run_tick(info, bridge)
    assert any(p[0].endswith("/throttle") for p in bridge.posts)
    # …then the parent grants an override: effective curfew jumps 2h out.
    info_ext = _kid(datetime.now() + timedelta(minutes=135), wind_down=30)
    _run_tick(info_ext, bridge)
    unthrottles = [p for p in bridge.posts if p[0].endswith("/unthrottle")]
    assert len(unthrottles) == 2, f"both MACs must be lifted: {bridge.posts}"
    assert "jordan" not in st._winddown_state


def test_winddown_minutes_parses_junk_safely():
    assert st._winddown_minutes({"wind_down_minutes": "abc"}) == 0
    assert st._winddown_minutes({"wind_down_minutes": None}) == 0
    assert st._winddown_minutes({}) == 0
    assert st._winddown_minutes({"wind_down_minutes": 45}) == 45
    assert st._winddown_minutes({"wind_down_minutes": 100000}) == 240  # capped


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"{len(fns)} tests passed")


# ── Kid-facing courtesy notice (2026-06-11): the system warns the person it
#    affects, not just the warden. Sent once per window, only when the child
#    has an opt-in notify_signal in devices.yaml. ─────────────────────────────

def test_winddown_apply_sends_kid_notice_when_configured():
    _reset()
    sent = []

    async def fake_signal(recipient, message):
        sent.append((recipient, message))
        return True

    curfew = datetime.now() + timedelta(minutes=15)
    info = _kid(curfew, wind_down=30)
    info["notify_signal"] = "+15555550123"
    bridge = _Bridge()
    orig = st._send_signal_to
    st._send_signal_to = fake_signal
    try:
        _run_tick(info, bridge)
        assert len(sent) == 1, f"exactly one notice per window: {sent}"
        recipient, message = sent[0]
        assert recipient == "+15555550123"
        assert "ralentit" in message.lower(), message       # FR voice
        assert curfew.strftime("%H:%M") in message, message  # names the curfew
        # Second tick, same window → no second notice.
        _run_tick(info, bridge)
        assert len(sent) == 1
    finally:
        st._send_signal_to = orig


def test_winddown_apply_without_notify_signal_sends_nothing():
    _reset()
    sent = []

    async def fake_signal(recipient, message):
        sent.append((recipient, message))
        return True

    info = _kid(datetime.now() + timedelta(minutes=15), wind_down=30)
    bridge = _Bridge()
    orig = st._send_signal_to
    st._send_signal_to = fake_signal
    try:
        _run_tick(info, bridge)
        assert sent == []
        assert any(p[0].endswith("/throttle") for p in bridge.posts), "throttle still applies"
    finally:
        st._send_signal_to = orig


def test_winddown_notice_failure_never_blocks_the_throttle():
    _reset()

    async def exploding_signal(recipient, message):
        raise RuntimeError("signal-cli down")

    info = _kid(datetime.now() + timedelta(minutes=15), wind_down=30)
    info["notify_signal"] = "+15555550123"
    bridge = _Bridge()
    orig = st._send_signal_to
    st._send_signal_to = exploding_signal
    try:
        _run_tick(info, bridge)  # must not raise
        assert any(p[0].endswith("/throttle") for p in bridge.posts)
        assert "jordan" in st._winddown_state, "window still marked applied"
    finally:
        st._send_signal_to = orig


def test_winddown_notice_prefers_imessage_over_signal():
    """Apple-native family: notify_imessage wins when both are configured."""
    _reset()
    imessages, signals = [], []

    async def fake_imessage(recipient, message):
        imessages.append((recipient, message))
        return True

    async def fake_signal(recipient, message):
        signals.append((recipient, message))
        return True

    curfew = datetime.now() + timedelta(minutes=15)
    info = _kid(curfew, wind_down=30)
    info["notify_imessage"] = "+15555550199"
    info["notify_signal"] = "+15555550123"
    bridge = _Bridge()
    orig_i, orig_s = st._send_imessage_to, st._send_signal_to
    st._send_imessage_to = fake_imessage
    st._send_signal_to = fake_signal
    try:
        _run_tick(info, bridge)
        assert len(imessages) == 1 and signals == [], (imessages, signals)
        recipient, message = imessages[0]
        assert recipient == "+15555550199"
        assert "ralentit" in message.lower() and curfew.strftime("%H:%M") in message
    finally:
        st._send_imessage_to, st._send_signal_to = orig_i, orig_s


def test_imessage_applescript_is_argv_safe():
    """The osascript invocation must pass recipient/message as ARGV (never
    interpolated into the script) — a message containing quotes/backslashes
    must not be able to escape into AppleScript."""
    cmd = st._imessage_osascript_cmd("+15555550199", 'tricky "quoted" \\ message')
    assert cmd[0] == "osascript"
    assert cmd[-2] == "+15555550199"
    assert cmd[-1] == 'tricky "quoted" \\ message'
    script = " ".join(cmd[:-2])
    assert "tricky" not in script, "user data must never appear in the script body"


# ── the midnight boundary (2026-09-12) ────────────────────────────────────
# The tests above build their curfew from datetime.now(), so between roughly
# 23:30 and midnight they wrote a POST-MIDNIGHT curfew — and went red, because
# _winddown_tick only ever looked at today's clock time. That was a real engine
# bug (no wind-down before midnight, and an expire timestamp in the past), not
# test flakiness. These two pin it with a frozen clock so the behaviour is
# checked at every hour of the day, not only near midnight.

class _FrozenNow(datetime):
    """_winddown_tick reads datetime.now() from the module globals, so swapping
    the name in the module is enough to freeze the engine's clock."""
    _frozen = None

    @classmethod
    def now(cls, tz=None):  # noqa: D102 - mirrors datetime.now
        return cls._frozen


def _at(stamp, fn):
    orig = st.datetime
    _FrozenNow._frozen = stamp
    st.datetime = _FrozenNow
    try:
        return fn()
    finally:
        st.datetime = orig


def test_post_midnight_curfew_winds_down_before_midnight():
    _reset()
    sent = []

    async def fake_signal(recipient, message):
        sent.append((recipient, message))
        return True

    info = _kid(datetime(2026, 9, 13, 0, 7), wind_down=30)   # curfew "00:07"
    info["notify_signal"] = "+15555550123"
    bridge = _Bridge()
    orig = st._send_signal_to
    st._send_signal_to = fake_signal
    try:
        _at(datetime(2026, 9, 12, 23, 52), lambda: _run_tick(info, bridge))
    finally:
        st._send_signal_to = orig

    paths = [p for p, _ in bridge.posts]
    assert paths and all(p.endswith("/throttle") for p in paths), bridge.posts
    # the throttle must expire AFTER the curfew it belongs to, never a day behind
    want = int(datetime(2026, 9, 13, 0, 7).timestamp())
    expires = [d["expire"] for _, d in bridge.posts]
    assert all(e >= want for e in expires), (expires, want)
    assert len(sent) == 1, sent
    assert "00:07" in sent[0][1], sent[0][1]


def test_one_wind_down_per_window_across_midnight():
    _reset()
    sent = []

    async def fake_signal(recipient, message):
        sent.append((recipient, message))
        return True

    info = _kid(datetime(2026, 9, 13, 0, 7), wind_down=30)
    info["notify_signal"] = "+15555550123"
    bridge = _Bridge()
    orig = st._send_signal_to
    st._send_signal_to = fake_signal
    try:
        _at(datetime(2026, 9, 12, 23, 52), lambda: _run_tick(info, bridge))
        first = len(bridge.posts)
        _at(datetime(2026, 9, 13, 0, 1), lambda: _run_tick(info, bridge))
    finally:
        st._send_signal_to = orig

    assert first > 0
    assert len(bridge.posts) == first, \
        f"throttle re-applied after midnight — the once-per-window key is not stable: {bridge.posts}"
    assert len(sent) == 1, f"the kid got a second notice at midnight: {sent}"
