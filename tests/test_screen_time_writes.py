"""Tests for the write-side devices.yaml mutation endpoints.

Covers:
  POST /screen/study-mode/<child>
  POST /screen/schedule/<target>
  POST /screen/screens/<screen>/macs

Each endpoint exercised for:
  - happy path (200, file actually changed, snapshot exists, audit logged)
  - validation failure (bad MAC, unknown target, bad time, bad date, etc.)
  - idempotence where applicable (add existing MAC = no-op, etc.)

All tests use `tmp_path` via the existing `patched_module` fixture so the
real devices.yaml is never touched. The launchctl kickstart is monkey-patched
to a no-op so the test process isn't killed mid-test.
"""
import json
from pathlib import Path

import pytest
import yaml
from aiohttp import web


# ── App fixture ───────────────────────────────────────────────────────
# patched_module already provisions tmp devices.yaml + loads it. We also
# need to patch:
#   - YAML_CHANGE_LOG → a path under tmp_path (so audit lines don't pollute
#     ~/.sanctum/logs).
#   - _delayed_kickstart → a no-op (otherwise the test process gets killed).

@pytest.fixture
def write_module(patched_module, tmp_path, monkeypatch):
    """patched_module with the kickstart no-op'd and the audit log redirected."""
    st = patched_module
    audit_log = tmp_path / "devices-yaml-changes.jsonl"
    monkeypatch.setattr(st, "YAML_CHANGE_LOG", audit_log)
    monkeypatch.setattr(st, "_delayed_kickstart", lambda: None)
    return st


@pytest.fixture
def write_app(write_module):
    """aiohttp app with screen routes registered."""
    application = web.Application()
    write_module.register_screen_routes(application)
    return application


@pytest.fixture
async def write_client(write_app, aiohttp_client):
    return await aiohttp_client(write_app)


# ── Helper: read the current on-disk devices.yaml ─────────────────────

def _yaml(st):
    return yaml.safe_load(Path(st.DEVICES_PATH).read_text())


def _audit_lines(st):
    if not Path(st.YAML_CHANGE_LOG).exists():
        return []
    return [json.loads(ln) for ln in Path(st.YAML_CHANGE_LOG).read_text().splitlines() if ln.strip()]


# ── The first layer of an entry that had none ────────────────────────


def _set_entry(st, kind, name, entry):
    cfg = _yaml(st)
    cfg[kind][name] = entry
    Path(st.DEVICES_PATH).write_text(yaml.safe_dump(cfg))
    st._load_config()


@pytest.mark.asyncio
@pytest.mark.parametrize("own, weekday", [
    ({"curfew": "20:00", "wake": "06:30"}, {"curfew": "20:00", "wake": "06:30"}),
    ({"curfew": 1200, "wake": 390}, {"curfew": "20:00", "wake": "06:30"}),  # unquoted in YAML 1.1
    ({}, {"curfew": "22:00", "wake": "07:00"}),
    ({"curfew": None}, {"curfew": None, "wake": "07:00"}),
])
@pytest.mark.parametrize("path, body", [
    ("/screen/schedule/sam", {"layer": "friday", "curfew": "22:30", "wake": "08:00"}),
    ("/screen/study-mode/sam", {"enabled": False, "curfew": "19:30", "wake": "07:00", "screens": []}),
])
async def test_the_first_layer_keeps_the_hours_of_the_other_days(
        write_client, write_module, own, weekday, path, body):
    _set_entry(write_module, "family", "sam", {"role": "child", **own})
    info = write_module._cfg("family")["sam"]
    wednesday = write_module.datetime(2026, 7, 15, 20, 30)
    before = write_module._get_effective_schedule(info, wednesday)[:2]

    resp = await write_client.post(path, json=body)
    assert resp.status == 200, await resp.text()
    assert _yaml(write_module)["family"]["sam"]["schedule"]["weekday"] == weekday
    info = write_module._cfg("family")["sam"]
    after = write_module._get_effective_schedule(info, wednesday)[:2]
    assert [write_module._public_clock(v) for v in after] == \
        [write_module._public_clock(v) for v in before]


@pytest.mark.asyncio
@pytest.mark.parametrize("no_curfew", [False, "off", "No", ""])
async def test_a_curfew_that_is_off_stays_off(write_client, write_module, no_curfew):
    """`curfew: off` is false in YAML. The first layer must not make a text of it that no clock can read."""
    _set_entry(write_module, "family", "sam", {"role": "child", "curfew": no_curfew})
    resp = await write_client.post(
        "/screen/schedule/sam", json={"layer": "friday", "curfew": "22:30", "wake": "08:00"})
    assert resp.status == 200, await resp.text()
    assert _yaml(write_module)["family"]["sam"]["schedule"]["weekday"] == {"curfew": None, "wake": "07:00"}
    assert (await write_client.get("/screen/status")).status == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("empty", [{}, {"schedule": {}}])
@pytest.mark.parametrize("path, body", [
    ("/screen/schedule/test_tv", {"layer": "friday", "curfew": "22:30", "wake": "08:00"}),
    ("/screen/study-mode/sam", {"enabled": True, "curfew": "19:30", "wake": "07:00"}),  # every screen
])
async def test_a_screen_keeps_its_own_hours_under_the_first_layer(
        write_client, write_module, empty, path, body):
    _set_entry(write_module, "family", "sam", {"role": "child"})
    _set_entry(write_module, "screens", "test_tv", {
        "name": "Test TV", "curfew": "20:00", "wake": "06:30", "macs": ["DD:EE:FF:00:0A:30"], **empty})
    resp = await write_client.post(path, json=body)
    assert resp.status == 200, await resp.text()
    assert _yaml(write_module)["screens"]["test_tv"]["schedule"]["weekday"] == \
        {"curfew": "20:00", "wake": "06:30"}


@pytest.mark.asyncio
@pytest.mark.parametrize("layer, curfew, status", [
    ("friday", "00:30", 400), ("saturday", "11:59", 400), ("sunday", "00:30", 400), ("friday", "12:00", 200),
    ("weekend", "00:30", 200), ("weekday", "00:30", 200), ("holiday", "00:30", 200), ("study_mode", "00:30", 200),
])
async def test_a_curfew_after_midnight_goes_with_the_night(write_client, write_module, layer, curfew, status):
    """The row of Saturday counts from midnight to midnight. A curfew at 00:30 in it would close Friday night."""
    before = _yaml(write_module)
    resp = await write_client.post(
        "/screen/schedule/jordan", json={"layer": layer, "curfew": curfew, "wake": "09:00"})
    assert resp.status == status, await resp.text()
    if status == 400:
        assert (await resp.json())["error"] == \
            f"the {layer} row counts for that day alone, so its curfew must be 12:00 or later"
        assert _yaml(write_module) == before


@pytest.mark.asyncio
async def test_the_first_layer_of_a_screen_keeps_its_hours_too(write_client, write_module):
    resp = await write_client.post(
        "/screen/schedule/test_tv", json={"layer": "weekend", "curfew": "23:00", "wake": "09:00"})
    assert resp.status == 200, await resp.text()
    assert _yaml(write_module)["screens"]["test_tv"]["schedule"] == {
        "weekday": {"curfew": "22:00", "wake": "07:00"},
        "weekend": {"curfew": "23:00", "wake": "09:00"},
    }


@pytest.mark.asyncio
async def test_the_week_shows_no_hours_that_the_engine_does_not_use(write_client, write_module):
    """Hours beside a `schedule` without a weekday layer count for nothing."""
    _set_entry(write_module, "family", "sam", {
        "role": "child", "curfew": "20:00", "wake": "06:30",
        "schedule": {"friday": {"curfew": "22:30", "wake": "08:00"}}})
    week = (await (await write_client.get("/screen/schedule?child=sam")).json())["schedules"]["sam"]
    assert week["weekday"] == {}
    assert week["friday"] == {"curfew": "22:30", "wake": "08:00"}


# ── Endpoint 1: POST /screen/study-mode/<child> ──────────────────────


@pytest.mark.asyncio
async def test_study_mode_happy_path(write_client, write_module):
    """Setting study_mode with all keys writes both family + screens entries."""
    resp = await write_client.post(
        "/screen/study-mode/jordan",
        json={
            "enabled": True,
            "curfew": "20:00",
            "wake": "07:00",
            "until": "2026-06-25",
            "screens": ["test_appletv"],
        },
    )
    assert resp.status == 200, await resp.text()
    body = await resp.json()
    assert body["ok"] is True
    assert "jordan" in body["applied_to"]
    assert "test_appletv" in body["applied_to"]
    assert body["snapshot_path"].endswith(".yaml") is False  # has .bak-... suffix
    assert "bak-study-mode" in body["snapshot_path"]

    # File actually changed:
    cfg = _yaml(write_module)
    fam_sm = cfg["family"]["jordan"]["schedule"]["study_mode"]
    assert fam_sm == {
        "enabled": True, "curfew": "20:00", "wake": "07:00", "until": "2026-06-25",
    }
    scr_sm = cfg["screens"]["test_appletv"]["schedule"]["study_mode"]
    assert scr_sm == {
        "enabled": True, "curfew": "20:00", "wake": "07:00", "until": "2026-06-25",
    }

    # Audit log written:
    lines = _audit_lines(write_module)
    assert len(lines) == 1
    assert lines[0]["op"] == "study-mode"

    # Snapshot file exists at the path returned:
    assert Path(body["snapshot_path"]).exists()


@pytest.mark.asyncio
async def test_study_mode_without_a_list_locks_every_screen_of_this_home(write_client, write_module):
    """No home has the same screens as another one, so the default is what stands in
    the file. An empty list means: only the child."""
    screens = sorted(_yaml(write_module)["screens"])
    assert screens
    resp = await write_client.post(
        "/screen/study-mode/jordan", json={"enabled": True, "curfew": "20:00", "wake": "07:00"})
    assert resp.status == 200, await resp.text()
    assert sorted((await resp.json())["applied_to"]) == sorted(["jordan", *screens])
    cfg = _yaml(write_module)
    assert all(cfg["screens"][s]["schedule"]["study_mode"]["enabled"] is True for s in screens)

    resp = await write_client.post(
        "/screen/study-mode/jordan", json={"enabled": False, "screens": []})
    assert resp.status == 200, await resp.text()
    assert (await resp.json())["applied_to"] == ["jordan"]


@pytest.mark.asyncio
async def test_write_takes_effect_in_memory_without_restart(write_client, write_module):
    """The engine's live config must reflect a write at once, without a restart
    (the kickstart is a no-op in this fixture)."""
    before = (write_module._cfg("family")["jordan"].get("schedule") or {}).get("study_mode")
    resp = await write_client.post(
        "/screen/study-mode/jordan",
        json={"enabled": True, "curfew": "19:45", "wake": "07:00",
              "until": "2026-12-31", "screens": ["test_appletv"]},
    )
    assert resp.status == 200, await resp.text()
    live = write_module._cfg("family")["jordan"]["schedule"]["study_mode"]
    assert live != before
    assert live["curfew"] == "19:45"


@pytest.mark.asyncio
async def test_study_mode_partial_update_preserves_existing_keys(write_client, write_module):
    """Sending only {enabled: False} preserves curfew/wake/until from before."""
    # Seed with full block first.
    await write_client.post(
        "/screen/study-mode/jordan",
        json={
            "enabled": True, "curfew": "20:00", "wake": "07:00",
            "until": "2026-06-25", "screens": ["test_appletv"],
        },
    )
    # Now flip only `enabled`.
    resp = await write_client.post(
        "/screen/study-mode/jordan",
        json={"enabled": False, "screens": ["test_appletv"]},
    )
    assert resp.status == 200, await resp.text()

    cfg = _yaml(write_module)
    sm = cfg["family"]["jordan"]["schedule"]["study_mode"]
    assert sm["enabled"] is False
    assert sm["curfew"] == "20:00"   # preserved
    assert sm["wake"] == "07:00"     # preserved
    assert sm["until"] == "2026-06-25"  # preserved


@pytest.mark.asyncio
async def test_study_mode_unknown_child(write_client, write_module):
    resp = await write_client.post(
        "/screen/study-mode/nonexistent_kid",
        json={"enabled": True, "screens": ["test_appletv"]},
    )
    assert resp.status == 400
    body = await resp.json()
    assert "unknown child" in body["error"]
    # File NOT touched:
    cfg = _yaml(write_module)
    assert "nonexistent_kid" not in cfg["family"]


@pytest.mark.asyncio
async def test_study_mode_bad_time_format(write_client, write_module):
    resp = await write_client.post(
        "/screen/study-mode/jordan",
        json={"curfew": "8pm", "screens": ["test_appletv"]},
    )
    assert resp.status == 400
    body = await resp.json()
    assert "HH:MM" in body["error"]


@pytest.mark.asyncio
async def test_study_mode_bad_date(write_client, write_module):
    resp = await write_client.post(
        "/screen/study-mode/jordan",
        json={"until": "2026-13-99", "screens": ["test_appletv"]},
    )
    assert resp.status == 400
    body = await resp.json()
    assert "YYYY-MM-DD" in body["error"]


@pytest.mark.asyncio
async def test_study_mode_unknown_screen_rejected(write_client, write_module):
    resp = await write_client.post(
        "/screen/study-mode/jordan",
        json={"enabled": True, "screens": ["does_not_exist"]},
    )
    assert resp.status == 400
    body = await resp.json()
    assert "unknown screen" in body["error"]
    assert "does_not_exist" in body["unknown"]


@pytest.mark.asyncio
async def test_study_mode_until_null_clears_key(write_client, write_module):
    """Sending {until: null} deletes the until key (= 'no expiry' lockdown)."""
    # Seed with a full block.
    await write_client.post(
        "/screen/study-mode/jordan",
        json={"enabled": True, "until": "2026-06-25", "curfew": "20:00",
              "wake": "07:00", "screens": ["test_appletv"]},
    )
    # Now clear the expiry.
    resp = await write_client.post(
        "/screen/study-mode/jordan",
        json={"until": None, "screens": ["test_appletv"]},
    )
    assert resp.status == 200, await resp.text()
    cfg = _yaml(write_module)
    sm = cfg["family"]["jordan"]["schedule"]["study_mode"]
    assert "until" not in sm
    # Other fields preserved:
    assert sm["enabled"] is True
    assert sm["curfew"] == "20:00"


@pytest.mark.asyncio
async def test_study_mode_empty_body_rejected(write_client, write_module):
    resp = await write_client.post(
        "/screen/study-mode/jordan",
        json={"screens": ["test_appletv"]},
    )
    assert resp.status == 400
    body = await resp.json()
    assert "no updatable fields" in body["error"]


# ── Endpoint 2: POST /screen/schedule/<target> ───────────────────────


@pytest.mark.asyncio
async def test_schedule_write_child_weekday_happy_path(write_client, write_module):
    resp = await write_client.post(
        "/screen/schedule/jordan",
        json={"layer": "weekday", "curfew": "21:00", "wake": "06:45"},
    )
    assert resp.status == 200, await resp.text()
    body = await resp.json()
    assert body["ok"] is True
    assert body["target"] == "jordan"
    assert body["layer"] == "weekday"
    assert body["before"] == {"curfew": "21:30", "wake": "07:00"}
    assert body["after"] == {"curfew": "21:00", "wake": "06:45"}

    cfg = _yaml(write_module)
    assert cfg["family"]["jordan"]["schedule"]["weekday"] == {
        "curfew": "21:00", "wake": "06:45",
    }
    # Weekend layer untouched:
    assert cfg["family"]["jordan"]["schedule"]["weekend"]["curfew"] == "23:00"


@pytest.mark.asyncio
async def test_schedule_write_screen_target(write_client, write_module):
    """Target can be a screen id, not just a child name."""
    resp = await write_client.post(
        "/screen/schedule/test_appletv",
        json={"layer": "weekend", "curfew": "23:45", "wake": "10:00"},
    )
    assert resp.status == 200
    cfg = _yaml(write_module)
    assert cfg["screens"]["test_appletv"]["schedule"]["weekend"] == {
        "curfew": "23:45", "wake": "10:00",
    }


@pytest.mark.asyncio
async def test_schedule_write_study_mode_preserves_enabled_until(write_client, write_module):
    """Updating study_mode layer with only curfew/wake preserves enabled/until."""
    # Seed study_mode first with all fields.
    await write_client.post(
        "/screen/study-mode/jordan",
        json={"enabled": True, "until": "2026-06-25", "curfew": "20:00",
              "wake": "07:00", "screens": ["test_appletv"]},
    )
    # Now use /screen/schedule to retime study_mode itself.
    resp = await write_client.post(
        "/screen/schedule/jordan",
        json={"layer": "study_mode", "curfew": "19:30", "wake": "06:30"},
    )
    assert resp.status == 200, await resp.text()
    cfg = _yaml(write_module)
    sm = cfg["family"]["jordan"]["schedule"]["study_mode"]
    assert sm["curfew"] == "19:30"
    assert sm["wake"] == "06:30"
    assert sm["enabled"] is True     # preserved
    assert sm["until"] == "2026-06-25"  # preserved


@pytest.mark.asyncio
async def test_schedule_write_unknown_target(write_client, write_module):
    resp = await write_client.post(
        "/screen/schedule/ghost",
        json={"layer": "weekday", "curfew": "21:00", "wake": "07:00"},
    )
    assert resp.status == 400
    body = await resp.json()
    assert "unknown target" in body["error"]


@pytest.mark.asyncio
async def test_schedule_write_bad_layer(write_client, write_module):
    resp = await write_client.post(
        "/screen/schedule/jordan",
        json={"layer": "monday", "curfew": "21:00", "wake": "07:00"},
    )
    assert resp.status == 400
    body = await resp.json()
    assert "layer must be one of" in body["error"]


@pytest.mark.asyncio
async def test_schedule_write_bad_time(write_client, write_module):
    resp = await write_client.post(
        "/screen/schedule/jordan",
        json={"layer": "weekday", "curfew": "25:99", "wake": "07:00"},
    )
    assert resp.status == 400
    body = await resp.json()
    assert "HH:MM" in body["error"]


# ── Endpoint 3: POST /screen/screens/<screen>/macs ───────────────────


@pytest.mark.asyncio
async def test_macs_add_happy_path(write_client, write_module):
    """Adding a new MAC appends it to the existing list."""
    resp = await write_client.post(
        "/screen/screens/test_appletv/macs",
        json={"add": ["EE:FF:00:00:0A:10"]},
    )
    assert resp.status == 200, await resp.text()
    body = await resp.json()
    assert body["ok"] is True
    assert "EE:FF:00:00:0A:10" in body["after"]
    # Pre-existing MACs still there:
    assert "DD:EE:FF:00:0A:31" in body["after"]
    assert "DD:EE:FF:00:0A:32" in body["after"]

    cfg = _yaml(write_module)
    assert "EE:FF:00:00:0A:10" in [m.upper() for m in cfg["screens"]["test_appletv"]["macs"]]


@pytest.mark.asyncio
async def test_macs_add_lowercase_normalized_to_upper(write_client, write_module):
    """Lowercase MAC input is uppercased before write."""
    resp = await write_client.post(
        "/screen/screens/test_appletv/macs",
        json={"add": ["aa:bb:cc:dd:ee:ff"]},
    )
    assert resp.status == 200, await resp.text()
    cfg = _yaml(write_module)
    macs = cfg["screens"]["test_appletv"]["macs"]
    assert "AA:BB:CC:DD:EE:FF" in macs
    assert "aa:bb:cc:dd:ee:ff" not in macs


@pytest.mark.asyncio
async def test_macs_remove_happy_path(write_client, write_module):
    resp = await write_client.post(
        "/screen/screens/test_appletv/macs",
        json={"remove": ["DD:EE:FF:00:0A:31"]},
    )
    assert resp.status == 200
    body = await resp.json()
    assert "DD:EE:FF:00:0A:31" not in body["after"]
    assert "DD:EE:FF:00:0A:32" in body["after"]


@pytest.mark.asyncio
async def test_macs_set_replaces_full_list(write_client, write_module):
    resp = await write_client.post(
        "/screen/screens/test_appletv/macs",
        json={"set": ["11:22:33:00:0A:10", "AA:BB:CC:DD:EE:FF"]},
    )
    assert resp.status == 200
    body = await resp.json()
    assert body["after"] == ["11:22:33:00:0A:10", "AA:BB:CC:DD:EE:FF"]
    # Original MACs gone:
    assert "DD:EE:FF:00:0A:31" not in body["after"]


@pytest.mark.asyncio
async def test_macs_add_idempotent(write_client, write_module):
    """Adding an already-present MAC is a no-op (list unchanged)."""
    resp = await write_client.post(
        "/screen/screens/test_appletv/macs",
        json={"add": ["DD:EE:FF:00:0A:31"]},
    )
    assert resp.status == 200
    body = await resp.json()
    # Count didn't grow:
    assert len(body["after"]) == len(body["before"])
    assert sorted([m.upper() for m in body["after"]]) == sorted([m.upper() for m in body["before"]])


@pytest.mark.asyncio
async def test_macs_remove_idempotent(write_client, write_module):
    """Removing a MAC that's not there is a no-op."""
    resp = await write_client.post(
        "/screen/screens/test_appletv/macs",
        json={"remove": ["99:99:99:00:0A:10"]},
    )
    assert resp.status == 200
    body = await resp.json()
    assert body["after"] == body["before"]


@pytest.mark.asyncio
async def test_macs_invalid_format(write_client, write_module):
    resp = await write_client.post(
        "/screen/screens/test_appletv/macs",
        json={"add": ["not-a-mac", "AA:BB"]},
    )
    assert resp.status == 400
    body = await resp.json()
    assert body["error"] == "invalid MAC format"
    assert "not-a-mac" in body["invalid"]
    assert "AA:BB" in body["invalid"]


@pytest.mark.asyncio
async def test_macs_unknown_screen(write_client, write_module):
    resp = await write_client.post(
        "/screen/screens/ghost_tv/macs",
        json={"add": ["AA:BB:CC:DD:EE:FF"]},
    )
    assert resp.status == 400
    body = await resp.json()
    assert "unknown screen" in body["error"]


@pytest.mark.asyncio
async def test_macs_must_have_exactly_one_action(write_client, write_module):
    """add + remove in the same call is rejected."""
    resp = await write_client.post(
        "/screen/screens/test_appletv/macs",
        json={"add": ["AA:BB:CC:DD:EE:FF"], "remove": ["DD:EE:FF:00:0A:31"]},
    )
    assert resp.status == 400
    body = await resp.json()
    assert "exactly one of" in body["error"]

    # And neither = also rejected.
    resp = await write_client.post(
        "/screen/screens/test_appletv/macs",
        json={"comment": "nothing"},
    )
    assert resp.status == 400


# ── Cross-cutting: safety helper invariants ───────────────────────────


@pytest.mark.asyncio
async def test_snapshot_created_on_every_write(write_client, write_module):
    """Two successful writes => two snapshots on disk."""
    devices_dir = Path(write_module.DEVICES_PATH).parent
    before_baks = sorted(devices_dir.glob("devices.yaml.bak-*"))

    await write_client.post(
        "/screen/schedule/jordan",
        json={"layer": "weekday", "curfew": "21:00", "wake": "07:00"},
    )
    await write_client.post(
        "/screen/screens/test_appletv/macs",
        json={"add": ["AA:BB:CC:DD:EE:01"]},
    )

    after_baks = sorted(devices_dir.glob("devices.yaml.bak-*"))
    assert len(after_baks) == len(before_baks) + 2


@pytest.mark.asyncio
async def test_audit_log_appended_jsonl(write_client, write_module):
    """Each successful write appends one valid JSON line."""
    await write_client.post(
        "/screen/schedule/jordan",
        json={"layer": "weekday", "curfew": "21:15", "wake": "07:15"},
    )
    await write_client.post(
        "/screen/screens/test_appletv/macs",
        json={"add": ["AA:BB:CC:DD:EE:02"]},
    )
    lines = _audit_lines(write_module)
    assert len(lines) == 2
    assert lines[0]["op"] == "schedule-weekday"
    assert lines[1]["op"] == "macs-add"
    for ln in lines:
        assert "ts" in ln
        assert "summary" in ln
        assert "snapshot" in ln


@pytest.mark.asyncio
async def test_failed_write_does_not_log_or_kickstart(write_client, write_module):
    """A 400 validation failure should NOT snapshot, NOT audit-log."""
    devices_dir = Path(write_module.DEVICES_PATH).parent
    before_baks = sorted(devices_dir.glob("devices.yaml.bak-*"))

    resp = await write_client.post(
        "/screen/study-mode/jordan",
        json={"curfew": "totally-broken", "screens": ["test_appletv"]},
    )
    assert resp.status == 400

    after_baks = sorted(devices_dir.glob("devices.yaml.bak-*"))
    assert len(after_baks) == len(before_baks)
    assert _audit_lines(write_module) == []
