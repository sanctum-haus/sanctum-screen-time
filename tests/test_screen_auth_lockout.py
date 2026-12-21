"""The auth lockout throttles GUESSING — not clients, and never a valid token.

Council 2026-09-13, Decision 2. The lockout was: 6 failed auths in 60 s from one
caller ⇒ 300 s during which even a CORRECT token was refused, and a request with
no Authorization header counted as a failure exactly like a wrong one.

That cost a real outage rather than a theoretical one: nine call sites in the
parent PWA sent no token, so ordinary tab-switching would have locked the
parent's own phone — and its iOS Shortcuts — out of enforcement control for five
minutes, on the one device that has to work under pressure.

Two changes, and the evidence that made them safe:
  * a request presenting NO credential does not feed the limiter. To guess you
    must offer a value, and anything offered still counts. Verified first that
    the token is read ONLY from the Authorization header (no query-param or
    cookie path) and that the 401 body is byte-identical for "no header" and
    "wrong token", so the distinction hands an attacker no oracle. The same
    guard already draws this line for a valid-but-out-of-scope agent token:
    "not a brute-force guess", deliberately never feeds the limiter.
  * a lockout never refuses a VALID token. Counting and refusing are two knobs.

What is deliberately NOT weakened: wrong tokens still trip the lockout, and a
locked-out caller presenting wrong credentials still gets 429.
"""
import pytest
from aiohttp import web

pytestmark = pytest.mark.asyncio

TOKEN = "parent-secret"
# a forwarded caller is remote, so the limiter applies to it
FWD = {"X-Forwarded-For": "100.0.0.9"}


@pytest.fixture
def st(patched_module, monkeypatch):
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", TOKEN)
    patched_module._auth_fail_log.clear()
    patched_module._auth_lockouts.clear()
    return patched_module


@pytest.fixture
async def client(st, aiohttp_client):
    app = web.Application(middlewares=[st.screen_auth_guard])
    st.register_screen_routes(app)
    return await aiohttp_client(app)


def _hdr(token=None, extra=None):
    h = dict(FWD)
    if token is not None:
        h["Authorization"] = f"Bearer {token}"
    if extra:
        h.update(extra)
    return h


async def test_tokenless_requests_never_trip_the_lockout(client, st):
    """The PWA-bug case: a client that forgot the header cannot lock its owner out."""
    for _ in range(12):
        r = await client.get("/screen/status", headers=_hdr())
        assert r.status == 401, "a tokenless forwarded caller must be 401, never 429"
    assert not st._auth_lockouts, "no lockout may exist from credential-less requests"


async def test_wrong_tokens_still_trip_the_lockout(client, st):
    """The defence that must not weaken: guessing is still throttled."""
    codes = [(await client.get("/screen/status", headers=_hdr("wrong"))).status
             for _ in range(7)]
    assert 429 in codes, f"six wrong tokens in 60s must trip the lockout, got {codes}"
    assert st._auth_lockouts, "a lockout must be recorded"


async def test_an_empty_bearer_is_a_presented_credential(client, st):
    """`Authorization: Bearer ` offers a value (the empty one) — it counts."""
    for _ in range(7):
        await client.get("/screen/status", headers={**FWD, "Authorization": "Bearer "})
    assert st._auth_lockouts, "an empty Bearer must still feed the limiter"


async def test_a_non_bearer_scheme_is_a_presented_credential(client, st):
    for _ in range(7):
        await client.get("/screen/status", headers={**FWD, "Authorization": "Basic Zm9v"})
    assert st._auth_lockouts, "a non-Bearer credential must still feed the limiter"


async def test_a_valid_token_is_never_refused_during_a_lockout(client, st):
    """Policy invariant: counting and refusing are two knobs."""
    for _ in range(7):
        await client.get("/screen/status", headers=_hdr("wrong"))
    assert st._auth_lockouts, "precondition: the caller is locked out"
    r = await client.get("/screen/status", headers=_hdr(TOKEN))
    assert r.status == 200, "a correct token must work even while that IP is locked out"


async def test_a_wrong_token_is_still_refused_during_a_lockout(client, st):
    for _ in range(7):
        await client.get("/screen/status", headers=_hdr("wrong"))
    r = await client.get("/screen/status", headers=_hdr("still-wrong"))
    assert r.status == 429, "wrong credentials stay locked out"


async def test_no_response_oracle_between_absent_and_wrong(client):
    """If these differed, an attacker could probe without paying the counter."""
    a = await client.get("/screen/status", headers=_hdr())
    b = await client.get("/screen/status", headers=_hdr("wrong"))
    assert a.status == b.status == 401
    assert await a.json() == await b.json()


async def test_the_token_is_only_read_from_the_authorization_header(client):
    """A query-param or cookie path would turn the discriminator into a bypass."""
    r = await client.get(f"/screen/status?token={TOKEN}", headers=_hdr())
    assert r.status == 401, "a token in the query string must not authorize"
    r = await client.get("/screen/status", headers={**FWD, "Cookie": f"token={TOKEN}"})
    assert r.status == 401, "a token in a cookie must not authorize"


async def test_onbox_loopback_is_never_rate_limited(client, st):
    """Genuine on-box callers (writer, failsafe, HA bridge) bypass all of this."""
    for _ in range(12):
        assert (await client.get("/screen/status")).status == 200
    assert not st._auth_lockouts
