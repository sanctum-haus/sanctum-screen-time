"""Each call in the table of docs/ios-shortcuts.md must stay valid.

A Shortcut on a phone fails silently from the parent's point of view: a renamed
route or a changed body key just stops working, and nobody notices until a
curfew does not lift. These tests pin each documented call to the guide, so the
suite refuses a change that would strand it.

Deliberately NOT asserting 200: several of these handlers talk to the Firewalla
bridge, which conftest pins to an unroutable port, so a working call can answer
502. What must never happen is a rejection that means the guide is WRONG:
404 (route gone), 400 (body shape changed), 405 (method changed), 401/403 (the
documented auth is not enough).
"""
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from aiohttp import web

TOKEN = "parent-secret"
GUIDE_REJECTIONS = (400, 401, 403, 404, 405)

# The table in docs/ios-shortcuts.md: | what | `address` | `text` |
PAGE = Path(__file__).resolve().parents[1] / "docs" / "ios-shortcuts.md"
SHORTCUTS = [("GET", "/screen/status", None)] + [
    ("POST", path, json.loads(body))
    for path, body in re.findall(r"^\|[^|]*\| `(/screen/[^`]+)` \| `(\{[^`]*\})` \|$", PAGE.read_text(encoding="utf-8"), re.MULTILINE)
]

# The page says "01:00", and that is too far away for a test that runs in the morning.
SOON = (datetime.now() + timedelta(hours=2)).strftime("%H:%M")
SHORTCUTS = [(method, path, body | {"until": SOON} if body and "until" in body else body) for method, path, body in SHORTCUTS]


def test_the_page_has_its_table() -> None:
    assert len(SHORTCUTS) >= 7, "the search no longer finds the calls in docs/ios-shortcuts.md"


# Redeeming needs a balance first: the handler answers 400 "Insufficient
# credits" on an empty account, which is correct behaviour, not guide drift.
PREPARE = {"/screen/credit/redeem": ("POST", "/screen/credit",
                                     {"target": "jordan", "reason": "test",
                                      "minutes": 60, "granted_by": "parent"})}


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


def _tailnet_headers():
    """What a Shortcut on a phone actually sends: the token, through the proxy."""
    return {"Authorization": f"Bearer {TOKEN}",
            "X-Forwarded-For": "100.0.0.97",
            "X-Forwarded-Host": "your-mac.your-tailnet.ts.net:4077"}


@pytest.mark.parametrize("method,path,body", SHORTCUTS)
async def test_documented_shortcut_is_accepted_with_the_token(client, method, path, body):
    if path in PREPARE:
        pm, pp, pb = PREPARE[path]
        pre = await client.request(pm, pp, json=pb, headers=_tailnet_headers())
        assert pre.status not in GUIDE_REJECTIONS, f"setup call {pm} {pp} failed: {pre.status}"
    resp = await client.request(method, path, json=body, headers=_tailnet_headers())
    assert resp.status not in GUIDE_REJECTIONS, (
        f"docs/ios-shortcuts.md documents {method} {path} with {body}; "
        f"the engine answered {resp.status}. Update the guide and this list together.")


@pytest.mark.parametrize("method,path,body", SHORTCUTS)
async def test_the_same_shortcut_without_the_token_is_refused(client, method, path, body):
    headers = {k: v for k, v in _tailnet_headers().items() if k != "Authorization"}
    resp = await client.request(method, path, json=body, headers=headers)
    assert resp.status == 401, (
        f"{method} {path} from the tailnet without a token must be 401, got {resp.status}")
