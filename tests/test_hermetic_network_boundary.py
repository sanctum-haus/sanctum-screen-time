"""Regression tests proving hermetic tests cannot reach live daemons at the boundary."""
from __future__ import annotations

import importlib.util
import socket
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer


def _blocked_events() -> list[str]:
    return getattr(socket, "_sanctum_hermetic_blocked_events")


def test_raw_socket_connect_to_live_pager_4077_blocked() -> None:
    with pytest.raises(ConnectionRefusedError, match="HERMETIC TEST GUARD"):
        socket.create_connection(("127.0.0.1", 4077), timeout=1)


def test_raw_socket_connect_to_live_bridge_1984_blocked() -> None:
    with pytest.raises(ConnectionRefusedError, match="HERMETIC TEST GUARD"):
        socket.create_connection(("127.0.0.1", 1984), timeout=1)


def test_urllib_post_to_live_pager_4077_blocked() -> None:
    req = urllib.request.Request(
        "http://127.0.0.1:4077/notify",
        data=b'{"title":"test"}',
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with pytest.raises((urllib.error.URLError, ConnectionRefusedError), match="HERMETIC TEST GUARD"):
        urllib.request.urlopen(req, timeout=1)


@pytest.mark.asyncio
async def test_aiohttp_post_to_live_pager_4077_blocked() -> None:
    before = len(_blocked_events())
    async with aiohttp.ClientSession() as session:
        with pytest.raises((aiohttp.ClientError, ConnectionRefusedError)):
            await session.post("http://127.0.0.1:4077/notify", json={"title": "test"})
    new_events = _blocked_events()[before:]
    assert any("4077" in ev for ev in new_events), new_events


def test_curl_subprocess_to_live_pager_4077_blocked() -> None:
    with pytest.raises(PermissionError, match="HERMETIC TEST GUARD"):
        subprocess.run(
            ["curl", "-sf", "--max-time", "2", "-X", "POST", "http://127.0.0.1:4077/notify"],
            check=False,
        )


def test_columbo_phonebook_notify_screen_blocked_at_subprocess_boundary() -> None:
    pb_path = Path(__file__).resolve().parent.parent / "deployed" / "columbo-phonebook.py"
    spec = importlib.util.spec_from_file_location("_pb_boundary_probe", str(pb_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    before = len(_blocked_events())
    # Even calling the unmocked notify_screen() directly must be intercepted at Popen.
    mod.notify_screen("Boundary probe", "must never leave process")
    new_events = _blocked_events()[before:]
    assert any("subprocess.Popen" in ev and "curl" in ev for ev in new_events), new_events


@pytest.mark.asyncio
async def test_loopback_ephemeral_test_server_still_allowed() -> None:
    async def _ping(_req):
        return web.json_response({"ok": True})

    app = web.Application()
    app.router.add_get("/ping", _ping)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/ping")
        assert resp.status == 200
        assert await resp.json() == {"ok": True}
