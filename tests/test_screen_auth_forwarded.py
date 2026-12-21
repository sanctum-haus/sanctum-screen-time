"""Tailnet callers arrive through Tailscale Serve looking like loopback.

Found 2026-09-12: haus's `tailscale serve` forwarded tailnet :4077 to
127.0.0.1:4077, so every tailnet device reached this guard with socket peer
127.0.0.1 and was authorized with no token — a no-token GET from the MBP read
/screen/status (the family roster). Tailscale's HTTP Serve proxy still
connects from loopback but adds X-Forwarded-For / X-Forwarded-Host (observed
empirically). A loopback peer carrying any forwarding header is therefore a
REMOTE caller: token required, rate-limited on its own client IP, audited as
itself. Forging the header only makes a local caller stricter, never looser.
"""
import sqlite3

import pytest
from aiohttp import web

pytestmark = pytest.mark.asyncio

TOKEN = "parent-secret"
TAILNET = "100.0.0.97"
FWD = {"X-Forwarded-For": TAILNET, "X-Forwarded-Host": "haus.haus.tailnet.ts.net:4077"}


@pytest.fixture
def st(patched_module, monkeypatch):
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", TOKEN)
    monkeypatch.setattr(patched_module, "_auth_fail_log", {})
    monkeypatch.setattr(patched_module, "_auth_lockouts", {})
    return patched_module


@pytest.fixture
async def client(st, aiohttp_client):
    app = web.Application()
    st.register_screen_routes(app)
    return await aiohttp_client(app)


async def test_onbox_loopback_without_token_still_allowed(client):
    assert (await client.get("/screen/status")).status == 200


async def test_forwarded_tailnet_read_requires_token(client):
    assert (await client.get("/screen/status", headers=FWD)).status == 401


async def test_forwarded_tailnet_write_requires_token(client):
    resp = await client.post("/screen/unblock", json={"target": "jordan"}, headers=FWD)
    assert resp.status == 401


async def test_forwarded_with_parent_token_allowed(client):
    headers = dict(FWD, Authorization=f"Bearer {TOKEN}")
    assert (await client.get("/screen/status", headers=headers)).status == 200


@pytest.mark.parametrize("header", [
    {"X-Forwarded-For": TAILNET},
    {"X-Forwarded-Host": "haus.haus.tailnet.ts.net:4077"},
    {"Forwarded": f"for={TAILNET}"},
])
async def test_any_forwarding_header_marks_the_caller_remote(client, header):
    assert (await client.get("/screen/status", headers=header)).status == 401


async def test_liveness_stays_open_through_the_proxy(client):
    assert (await client.get("/screen/liveness", headers=FWD)).status == 200


async def test_lockout_keys_on_the_forwarded_client_not_loopback(client, st):
    bad = dict(FWD, Authorization="Bearer wrong")
    for _ in range(st.AUTH_FAIL_MAX + 1):
        await client.get("/screen/status", headers=bad)
    # A wrong token from the locked-out caller is still refused...
    assert (await client.get("/screen/status", headers=bad)).status == 429
    # ...but a VALID token from that same caller is now let through (council
    # 2026-09-13, Decision 2: a lockout throttles wrong credentials, not right
    # ones). The keying assertions below are what this test is really about.
    good = dict(FWD, Authorization=f"Bearer {TOKEN}")
    assert (await client.get("/screen/status", headers=good)).status == 200
    other = {"X-Forwarded-For": "100.0.0.9", "Authorization": f"Bearer {TOKEN}"}
    assert (await client.get("/screen/status", headers=other)).status == 200
    assert (await client.get("/screen/status")).status == 200  # on-box never limited
    assert TAILNET in st._auth_lockouts
    assert "127.0.0.1" not in st._auth_lockouts


async def test_audit_names_the_tailnet_caller(client, st):
    await client.post("/screen/unblock", json={"target": "jordan"}, headers=FWD)
    db = sqlite3.connect(str(st.DB_PATH))
    rows = db.execute(
        "SELECT actor, status FROM audit_log WHERE path = '/screen/unblock'").fetchall()
    db.close()
    assert rows == [(f"forwarded:{TAILNET}", 401)]
