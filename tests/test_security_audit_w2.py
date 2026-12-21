"""Regression suite for Carbon-grade security audit (W2-S03, W2-S04, W2-S05, W2-S07)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiohttp import web

import nintendo_parental
import psn_family
import screen_time as st_raw
import xbox_family


def load_pager_module():
    pager_path = (
        Path(__file__).resolve().parent.parent
        / "tools"
        / "liveness-pager"
        / "screen_liveness_pager.py"
    )
    spec = importlib.util.spec_from_file_location("screen_liveness_pager_w2", pager_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def st(patched_module, monkeypatch):
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "parent-secret-w2")
    patched_module._auth_fail_log.clear()
    patched_module._auth_lockouts.clear()
    return patched_module


@pytest.fixture
async def client(st, aiohttp_client):
    app = web.Application()
    st.register_screen_routes(app)
    return await aiohttp_client(app)


# ── W2-S03: Cross-Origin Loopback CSRF + DNS-Rebinding + Parent-Unlock Hardening ──


@pytest.mark.asyncio
async def test_w2_s03_cross_origin_browser_csrf_blocked_on_loopback(client, st):
    """A malicious website visited on the host Mac cannot POST to 127.0.0.1:4077."""
    for bad_headers in [
        {"Origin": "https://evil.example"},
        {"Origin": "http://192.168.1.99:8080"},
        {"Origin": "null", "Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "cross-site"},
    ]:
        resp = await client.post(
            "/screen/unblock", json={"target": "jordan"}, headers=bad_headers
        )
        assert resp.status == 403, f"must block CSRF headers={bad_headers}"
        body = await resp.json()
        assert body["error"] == "cross_origin_forbidden"
    # Loopback peer itself must NEVER be locked out by cross-origin attempts
    assert "127.0.0.1" not in st._auth_lockouts


@pytest.mark.asyncio
async def test_w2_s03_dns_rebinding_host_header_blocked_on_loopback(client):
    """DNS-rebinding (Host: evil.com hitting 127.0.0.1) is rejected for both GET and POST."""
    r_get = await client.get("/screen/status", headers={"Host": "rebind.attacker.com:4077"})
    assert r_get.status == 403
    assert (await r_get.json())["error"] == "invalid_host_header"

    r_post = await client.post(
        "/screen/unblock",
        json={"target": "jordan"},
        headers={"Host": "rebind.attacker.com"},
    )
    assert r_post.status == 403
    assert (await r_post.json())["error"] == "invalid_host_header"


@pytest.mark.asyncio
async def test_w2_s03_trusted_local_origins_and_bearer_token_still_allowed(client, st, tmp_path, monkeypatch):
    """Holocron/Vite loopback origins, Electron file://, and Bearer-token callers still pass."""
    p = tmp_path / "policy.json"
    p.write_text(json.dumps({"enabled": False}))
    monkeypatch.setattr(st, "_PARENT_UNLOCK_POLICY", p)

    for ok_headers in [
        {},
        {"Origin": "http://127.0.0.1:3333"},
        {"Origin": "http://localhost:3333"},
        {"Origin": "file://"},
        {"Origin": "app://holocron"},
        {"Origin": "https://remote.example", "Authorization": "Bearer parent-secret-w2"},
    ]:
        r = await client.get("/screen/status", headers=ok_headers)
        assert r.status == 200, f"expected 200 for {ok_headers}"


def test_w2_s03_parent_unlock_policy_fails_closed_on_corruption_or_symlink_or_world_writable(tmp_path, monkeypatch):
    """Missing policy file = disabled (False); existing corrupt/symlink/0666 policy = fail-CLOSED (True)."""
    missing = tmp_path / "absent.json"
    monkeypatch.setattr(st_raw, "_PARENT_UNLOCK_POLICY", missing)
    assert st_raw._parent_unlock_enabled() is False

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not-valid-json")
    monkeypatch.setattr(st_raw, "_PARENT_UNLOCK_POLICY", corrupt)
    assert st_raw._parent_unlock_enabled() is True

    disabled_real = tmp_path / "real.json"
    disabled_real.write_text(json.dumps({"enabled": False}))
    link = tmp_path / "link.json"
    link.symlink_to(disabled_real)
    monkeypatch.setattr(st_raw, "_PARENT_UNLOCK_POLICY", link)
    assert st_raw._parent_unlock_enabled() is True

    world_writable = tmp_path / "ww.json"
    world_writable.write_text(json.dumps({"enabled": False}))
    os.chmod(world_writable, 0o666)
    monkeypatch.setattr(st_raw, "_PARENT_UNLOCK_POLICY", world_writable)
    assert st_raw._parent_unlock_enabled() is True


def test_w2_s03_parent_unlock_state_rejects_inf_far_future_world_writable_and_symlink(tmp_path, monkeypatch):
    """unlocked_until=inf / year-2099 / symlink / world-writable state cannot grant eternal unlock."""
    valid = tmp_path / "valid.json"
    valid.write_text(json.dumps({"unlocked_until": time.time() + 600}))
    os.chmod(valid, 0o600)
    monkeypatch.setattr(st_raw, "_PARENT_UNLOCK_STATE", valid)
    assert st_raw._parent_unlock_session_open() is True

    # Far-future (> 24h) rejected
    far = tmp_path / "far.json"
    far.write_text(json.dumps({"unlocked_until": time.time() + 365 * 86400}))
    os.chmod(far, 0o600)
    monkeypatch.setattr(st_raw, "_PARENT_UNLOCK_STATE", far)
    assert st_raw._parent_unlock_session_open() is False

    # Infinity rejected
    inf_file = tmp_path / "inf.json"
    inf_file.write_text('{"unlocked_until": 1e309}')
    os.chmod(inf_file, 0o600)
    monkeypatch.setattr(st_raw, "_PARENT_UNLOCK_STATE", inf_file)
    assert st_raw._parent_unlock_session_open() is False

    # Symlink rejected
    link = tmp_path / "state-link.json"
    link.symlink_to(valid)
    monkeypatch.setattr(st_raw, "_PARENT_UNLOCK_STATE", link)
    assert st_raw._parent_unlock_session_open() is False

    # World-writable rejected
    os.chmod(valid, 0o666)
    monkeypatch.setattr(st_raw, "_PARENT_UNLOCK_STATE", valid)
    assert st_raw._parent_unlock_session_open() is False


# ── W2-S04: PWA XSS & Auth Wrapper Enforcement ──


def test_w2_s04_pwa_escape_html_escapes_quotes_and_no_bare_fetch_remains():
    pwa_index = (Path(__file__).resolve().parent.parent / "pwa" / "index.html").read_text(encoding="utf-8")
    assert "&quot;" in pwa_index and "&#39;" in pwa_index, "escapeHtml must escape quotes for attribute contexts"
    assert "fetch(`/host/" not in pwa_index, "toggleDevice must not use unauthenticated bare fetch()"
    assert "data-screen-key=" in pwa_index, "screen key must use data attribute instead of inline JS string interpolation"


# ── W2-S05: MAC Validation on /screen/assign + /screen/guest/*, 0600 DB/State, & Symlink Refusal ──


@pytest.mark.asyncio
async def test_w2_s05_assign_and_guest_endpoints_validate_mac(client, st):
    for bad_mac in ["not-a-mac", "AA:BB:CC", "AA:BB:CC:DD:EE:GG", "11:22:33:00:0A:10;rm"]:
        r1 = await client.post(
            "/screen/assign",
            json={"mac": bad_mac, "category": "shared", "name": "Test"},
        )
        assert r1.status == 400, f"/screen/assign must 400 on {bad_mac}"
        r2 = await client.post(
            "/screen/assign",
            json={"mac": bad_mac, "category": "infrastructure"},
        )
        assert r2.status == 400
        r3 = await client.post("/screen/guest/approve", json={"mac": bad_mac})
        assert r3.status == 400
        r4 = await client.post("/screen/guest/remove", json={"mac": bad_mac})
        assert r4.status == 400

    # Valid lowercase MAC is normalized to uppercase
    r_ok = await client.post(
        "/screen/assign",
        json={"mac": "aa:bb:cc:dd:ee:99", "category": "shared", "name": "Test\x00Box"},
    )
    assert r_ok.status == 200
    body = await r_ok.json()
    assert body["mac"] == "AA:BB:CC:DD:EE:99"


def test_w2_s05_console_secret_loaders_refuse_symlinks(tmp_path, monkeypatch):
    """Symlinked token/session files in state dir must be refused and never read."""
    real_secret = tmp_path / "real_secret.json"
    real_secret.write_text(json.dumps({
        "session_token": "secret-tok",
        "refresh_token": "secret-ref",
        "tokens": {"access": "secret"},
    }))
    os.chmod(real_secret, 0o600)

    for mod in (nintendo_parental, psn_family, xbox_family):
        link = tmp_path / f"{mod.__name__}-link.json"
        link.symlink_to(real_secret)
        assert mod._secret_mode_ok(link) is False
        monkeypatch.setattr(mod, "TOKEN_PATH", link)
        store, err = mod._load_store()
        assert store is None
        assert err == "secret_symlink_refused"

    # Pending session / npsso candidates also refuse symlinks
    cand_real = tmp_path / "cand_real"
    cand_real.write_text("my-secret-cookie\n")
    os.chmod(cand_real, 0o600)
    cand_link = tmp_path / "cand_link"
    cand_link.symlink_to(cand_real)

    monkeypatch.setattr(nintendo_parental, "SESSION_CANDIDATES", (cand_link,))
    assert nintendo_parental._pending_session() == (cand_link, None)
    monkeypatch.setattr(psn_family, "NPSSO_CANDIDATES", (cand_link,))
    assert psn_family._pending_npsso() == (cand_link, None)
    monkeypatch.setattr(xbox_family, "SESSION_CANDIDATES", (cand_link,))
    assert xbox_family._pending_session() == (cand_link, None)


def test_w2_s05_db_heartbeat_yaml_log_and_pager_state_enforce_0600_and_refuse_symlinks(st, tmp_path, monkeypatch):
    # DB_PATH created 0600 and refuses symlinks
    db_mode = os.stat(st.DB_PATH).st_mode & 0o777
    assert db_mode == 0o600

    victim = tmp_path / "victim.txt"
    victim.write_text("precious")

    hb_link = tmp_path / "hb_link.json"
    hb_link.symlink_to(victim)
    monkeypatch.setattr(st, "HEARTBEAT_PATH", hb_link)
    st._emit_heartbeat()
    assert victim.read_text() == "precious"

    hb_real = tmp_path / "hb_real.json"
    monkeypatch.setattr(st, "HEARTBEAT_PATH", hb_real)
    st._emit_heartbeat()
    assert (os.stat(hb_real).st_mode & 0o777) == 0o600

    # Pager state refuses symlinks and writes 0600
    pager = load_pager_module()
    pager_link = tmp_path / "pager_link.json"
    pager_link.symlink_to(victim)
    pager.save_state(str(pager_link), {"last_alert_ts": 123.0})
    assert victim.read_text() == "precious"
    assert pager.load_state(str(pager_link)) == {}

    pager_real = tmp_path / "pager_real.json"
    pager.save_state(str(pager_real), {"last_alert_ts": 123.0})
    assert (os.stat(pager_real).st_mode & 0o777) == 0o600
    assert pager.load_state(str(pager_real)) == {"last_alert_ts": 123.0}


# ── W2-S07: Subprocess Lifecycle & _cancel_loop Cleanup ──


@pytest.mark.asyncio
async def test_w2_s07_cancel_loop_cancels_parachute_selftest_and_reaps_subprocess(st, monkeypatch):
    """_cancel_loop awaits parachute_selftest_task and _fwblock_ssh kills/waits child on cancel."""
    killed = {"called": False, "waited": False}

    class FakeProc:
        returncode = None

        async def communicate(self):
            await asyncio.sleep(60)
            return b"", b""

        def kill(self):
            killed["called"] = True
            self.returncode = -9

        async def wait(self):
            killed["waited"] = True
            return -9

    async def fake_exec(*_args, **_kwargs):
        return FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(st, "FWBLOCK_ENABLED", True)
    monkeypatch.setattr(st, "FWBLOCK_BOX_IP", "192.168.1.1")
    monkeypatch.setattr(st, "_supervise_screen_time_loop", AsyncMock())
    monkeypatch.setattr(st.psn_family, "poll_forever", AsyncMock())
    monkeypatch.setattr(st.nintendo_parental, "poll_forever", AsyncMock())
    monkeypatch.setattr(st.xbox_family, "poll_forever", AsyncMock())

    app = web.Application()
    await st._start_loop(app)
    await asyncio.sleep(0.02)  # let _parachute_selftest enter communicate()
    await st._cancel_loop(app)

    assert app["parachute_selftest_task"].done()
    assert killed == {"called": True, "waited": True}
