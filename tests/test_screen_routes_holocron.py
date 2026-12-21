"""Holocron-facing screen routes (2026-06-11): compat, app-usage, wind-down.

The Holocron panel must never hold the Firewalla bridge token — these
force-flow routes proxy/assess server-side and the panel consumes plain
loopback JSON (the existing screen_auth_guard covers them like every other
/screen/* route).

  GET  /screen/compat     → {"verdict", "box", "checks": [{name,status,detail,fix}]}
  GET  /screen/app-usage  → {"members": {kid: {"apps": [{app,category,totalMins}]}}}
  POST /screen/winddown   → ruamel-preserving devices.yaml write of
                            wind_down_minutes / wind_down_mbit (0 = off,
                            keys removed)

Bridge canned payloads use the REAL live shapes captured 2026-06-10/11.
"""
import json
from pathlib import Path

import pytest
import yaml
from aiohttp import web


@pytest.fixture
def write_module(patched_module, tmp_path, monkeypatch):
    st = patched_module
    monkeypatch.setattr(st, "YAML_CHANGE_LOG", tmp_path / "devices-yaml-changes.jsonl")
    monkeypatch.setattr(st, "_delayed_kickstart", lambda: None)
    return st


@pytest.fixture
def write_app(write_module):
    application = web.Application()
    write_module.register_screen_routes(application)
    return application


@pytest.fixture
async def client(write_app, aiohttp_client):
    return await aiohttp_client(write_app)


def _yaml(st):
    return yaml.safe_load(Path(st.DEVICES_PATH).read_text())


def _stub_bridge(monkeypatch, st, responses):
    async def fake_get(session, path):
        for frag, resp in responses.items():
            if frag in path:
                return resp
        return None
    monkeypatch.setattr(st, "_bridge_get", fake_get)


_INFO_OK = {
    "box": {"model": "goldpro", "modelDisplay": "Gold Pro", "mode": "router"},
    "capabilities": {"enforcement_ready": True, "box_mode": "router",
                     "router_mode": True, "qos": True, "qos_engine": True},
}


# ── GET /screen/compat ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_compat_all_pass(client, write_module, monkeypatch):
    _stub_bridge(monkeypatch, write_module,
                 {"/info": _INFO_OK, "/policies": {"policies": [], "count": 25}})
    resp = await client.get("/screen/compat")
    assert resp.status == 200
    data = await resp.json()
    assert data["verdict"] == "PASS"
    assert data["box"]["modelDisplay"] == "Gold Pro"
    names = {c["name"]: c["status"] for c in data["checks"]}
    assert names["mode"] == "PASS"
    assert names["qos"] == "PASS"


@pytest.mark.asyncio
async def test_compat_qos_engine_off_warns(client, write_module, monkeypatch):
    info = json.loads(json.dumps(_INFO_OK))
    info["capabilities"]["qos_engine"] = False
    _stub_bridge(monkeypatch, write_module,
                 {"/info": info, "/policies": {"count": 10}})
    data = await (await client.get("/screen/compat")).json()
    names = {c["name"]: c for c in data["checks"]}
    assert names["qos"]["status"] == "WARN"
    assert data["verdict"] == "WARN"


@pytest.mark.asyncio
async def test_compat_bridge_down_is_honest_fail(client, write_module, monkeypatch):
    _stub_bridge(monkeypatch, write_module, {})
    resp = await client.get("/screen/compat")
    assert resp.status == 200  # the panel renders the verdict, not an error wall
    data = await resp.json()
    assert data["verdict"] == "FAIL"
    assert any(c["name"] == "bridge" and c["status"] == "FAIL" for c in data["checks"])


# ── GET /screen/app-usage ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_app_usage_aggregates_per_child(client, write_module, monkeypatch):
    usage = {"appTimeUsage": {
        "youtube": {"category": "av", "totalMins": 252, "uniqueMins": 200, "devices": {}},
        "roblox": {"category": "games", "totalMins": 30, "uniqueMins": 30, "devices": {}},
        "hulu": {"category": "av", "totalMins": 0, "uniqueMins": 0, "devices": {}},
    }}
    _stub_bridge(monkeypatch, write_module, {"/app-usage": usage})
    resp = await client.get("/screen/app-usage?days=7")
    assert resp.status == 200
    data = await resp.json()
    kids = data["members"]
    assert kids, "expected at least one child from the fixture family"
    for member, payload in kids.items():
        apps = payload["apps"]
        assert apps[0]["app"] == "youtube"
        # The stub returns the same payload for EVERY device MAC, so the
        # per-app total is 252 × <device count> — aggregation across a kid's
        # devices is the feature under test.
        assert apps[0]["totalMins"] % 252 == 0 and apps[0]["totalMins"] >= 252
        assert all(a["totalMins"] > 0 for a in apps), "zero-usage apps omitted"


@pytest.mark.asyncio
async def test_app_usage_bridge_down_empty(client, write_module, monkeypatch):
    _stub_bridge(monkeypatch, write_module, {})
    data = await (await client.get("/screen/app-usage")).json()
    assert data["members"] == {} or all(
        not v["apps"] for v in data["members"].values())


# ── POST /screen/winddown ─────────────────────────────────────────────

@pytest.mark.asyncio
async def test_winddown_write_happy_path(client, write_module):
    kid = next(k for k, v in _yaml(write_module)["family"].items()
               if isinstance(v, dict) and v.get("role") == "child")
    resp = await client.post("/screen/winddown",
                             json={"member": kid, "minutes": 30, "mbit": 2})
    assert resp.status == 200, await resp.text()
    data = await resp.json()
    assert data["ok"] is True and data["minutes"] == 30
    on_disk = _yaml(write_module)["family"][kid]
    assert on_disk["wind_down_minutes"] == 30
    assert on_disk["wind_down_mbit"] == 2


@pytest.mark.asyncio
async def test_winddown_zero_removes_keys(client, write_module):
    kid = next(k for k, v in _yaml(write_module)["family"].items()
               if isinstance(v, dict) and v.get("role") == "child")
    await client.post("/screen/winddown", json={"member": kid, "minutes": 30})
    resp = await client.post("/screen/winddown", json={"member": kid, "minutes": 0})
    assert resp.status == 200
    on_disk = _yaml(write_module)["family"][kid]
    assert "wind_down_minutes" not in on_disk
    assert "wind_down_mbit" not in on_disk


@pytest.mark.asyncio
async def test_winddown_validation(client, write_module):
    assert (await client.post("/screen/winddown", json={"member": "nope", "minutes": 30})).status == 400
    kid = next(k for k, v in _yaml(write_module)["family"].items()
               if isinstance(v, dict) and v.get("role") == "child")
    assert (await client.post("/screen/winddown", json={"member": kid, "minutes": "lots"})).status == 400
    assert (await client.post("/screen/winddown", json={"member": kid, "minutes": 999})).status == 400
    assert (await client.post("/screen/winddown", json={"member": kid, "minutes": 30, "mbit": -1})).status == 400
    parent = next((k for k, v in _yaml(write_module)["family"].items()
                   if isinstance(v, dict) and v.get("role") != "child"), None)
    if parent:
        assert (await client.post("/screen/winddown", json={"member": parent, "minutes": 30})).status == 400


# ── /screen/status carries the wind-down fields ───────────────────────

@pytest.mark.asyncio
async def test_status_exposes_winddown_fields(client, write_module):
    kid = next(k for k, v in _yaml(write_module)["family"].items()
               if isinstance(v, dict) and v.get("role") == "child")
    await client.post("/screen/winddown", json={"member": kid, "minutes": 45})
    write_module._load_config()  # the live path reloads via kickstart; tests reload inline
    data = await (await client.get("/screen/status")).json()
    me = next(c for c in data["children"] if c["name"] == kid)
    assert me["wind_down_minutes"] == 45
    assert me["wind_down_mbit"] == 1.0  # default when unset
