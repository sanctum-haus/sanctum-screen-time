"""Weekly digest per-app analytics — the box knows what the kids watched.

`_app_usage_lines` pulls the bridge's /host/:mac/app-usage (the box-native
AppTimeUsage tracker) for every child's personal devices over the report
window and renders FR one-liners for the Rapport hebdo: top-3 apps by
minutes, aggregated across the kid's devices. The canned payloads below use
the REAL live response shape captured from the Gold Pro on 2026-06-10
({appTimeUsage: {app: {category, totalMins, uniqueMins, devices}}}).

Degradation contract: bridge unreachable, missing field, junk minutes, or
all-zero usage → no line, no exception — the digest ships regardless.
"""
import asyncio

import screen_time as st


def _family():
    return {
        "jordan": {
            "role": "child",
            "personal_devices": [
                {"name": "iPhone", "mac": "AA:BB:CC:DD:EE:51"},
                {"name": "iPad", "mac": "AA:BB:CC:DD:EE:52"},
            ],
        },
        "papa": {"role": "parent", "personal_devices": [{"mac": "AA:BB:CC:DD:EE:01"}]},
    }


def _usage(by_app):
    return {"appTimeUsage": {
        app: {"category": "av", "totalMins": mins, "uniqueMins": mins, "devices": {}}
        for app, mins in by_app.items()
    }}


def _run(bridge_responses, family=None):
    async def fake_get(session, path):
        for frag, resp in bridge_responses.items():
            if frag in path:
                return resp
        return None

    orig_get, orig_cfg = st._bridge_get, st._config
    st._bridge_get = fake_get
    st._config = {"family": family or _family()}
    try:
        return asyncio.run(st._app_usage_lines(None, 0, 1))
    finally:
        st._bridge_get, st._config = orig_get, orig_cfg


def test_aggregates_devices_and_formats_top3_french():
    lines = _run({
        "AA:BB:CC:DD:EE:51": _usage({"youtube": 200, "fortnite": 45, "tiktok": 30, "spotify": 10}),
        "AA:BB:CC:DD:EE:52": _usage({"youtube": 52}),
    })
    assert len(lines) == 1, lines
    line = lines[0]
    assert line.startswith("Jordan apps: "), line
    # youtube 252 min across both devices → 4h12, top of the list
    assert "Youtube 4h12" in line, line
    assert "Fortnite" in line and "Tiktok" in line
    assert "Spotify" not in line, f"top-3 only: {line}"


def test_sub_hour_renders_minutes():
    lines = _run({"AA:BB:CC:DD:EE:51": _usage({"roblox": 25})})
    assert "Roblox 25 min" in lines[0], lines


def test_all_zero_usage_yields_no_line():
    lines = _run({"AA:BB:CC:DD:EE:51": _usage({"youtube": 0, "hulu": 0})})
    assert lines == []


def test_bridge_unreachable_yields_no_line_no_raise():
    assert _run({}) == []


def test_junk_minutes_skipped():
    payload = {"appTimeUsage": {"youtube": {"totalMins": "NaNsense"}, "twitch": {"totalMins": 60}}}
    lines = _run({"AA:BB:CC:DD:EE:51": payload})
    assert len(lines) == 1 and "Twitch 1h00" in lines[0], lines


def test_parents_excluded():
    lines = _run({"AA:BB:CC:DD:EE:01": _usage({"youtube": 500})})
    assert lines == []


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"{len(fns)} tests passed")
