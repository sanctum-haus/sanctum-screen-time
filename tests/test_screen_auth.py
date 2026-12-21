"""Auth gate on the /screen/* control plane — the LAN-kid bypass fix.

THE BUG THIS CLOSED: the only middleware (loopback_guard) covered POST /notify,
so every /screen/* curfew-control route was open to anything the engine read as
a local caller — which included a kid's phone on the home Wi-Fi.

TODAY: force_flow binds 127.0.0.1:4077 only, and off-box callers arrive through
a proxy that terminates on that loopback (Tailscale Serve on :4077, the
pq-terminator on :4078). A loopback socket peer is therefore no longer proof of
an on-box caller, so this gate requires a GENUINE on-box caller or the parent
control token, and a loopback peer carrying a forwarding header counts as
remote. Fail-closed: no token configured means no remote access at all.
"""

import pytest
from unittest.mock import AsyncMock

import screen_time as st


class FakeReq:
    def __init__(self, path="/screen/unblock", remote="192.168.2.5", token=None, method="POST"):
        self.path = path
        self.remote = remote
        self.method = method
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}


class TestIsLoopbackPeer:
    def test_ipv4_loopback(self):
        assert st._is_loopback_peer("127.0.0.1") is True

    def test_ipv6_loopback(self):
        assert st._is_loopback_peer("::1") is True

    def test_lan_peer(self):
        assert st._is_loopback_peer("192.168.2.5") is False

    def test_foreign_tailscale_peer(self, monkeypatch):
        # With no self-IPs declared, a tailnet peer is NOT self → gated.
        monkeypatch.setattr(st, "_SELF_IPS", frozenset())
        assert st._is_loopback_peer("100.0.0.42") is False

    def test_none(self):
        assert st._is_loopback_peer(None) is False


class TestSelfIpExemption:
    """A process ON this box may call force-flow via the host's own LAN/TS/bridge
    IP (not 127.0.0.1) — e.g. a cron/sentinel using the resolver, or after a
    Bell<->Orbi switch. That source IP is self and must be exempt; an off-box
    peer can't forge the host's own IP as its TCP source."""

    def test_self_lan_ip_is_exempt(self, monkeypatch):
        monkeypatch.setattr(st, "_SELF_IPS", frozenset({"192.0.2.10", "100.0.0.118"}))
        assert st._is_loopback_peer("192.0.2.10") is True

    def test_self_tailscale_ip_is_exempt(self, monkeypatch):
        monkeypatch.setattr(st, "_SELF_IPS", frozenset({"192.0.2.10", "100.0.0.118"}))
        assert st._is_loopback_peer("100.0.0.118") is True

    def test_self_v4_mapped_is_exempt(self, monkeypatch):
        monkeypatch.setattr(st, "_SELF_IPS", frozenset({"192.0.2.10"}))
        assert st._is_loopback_peer("::ffff:192.0.2.10") is True

    def test_foreign_lan_ip_still_gated(self, monkeypatch):
        monkeypatch.setattr(st, "_SELF_IPS", frozenset({"192.0.2.10"}))
        assert st._is_loopback_peer("192.0.2.99") is False  # a real LAN device

    def test_empty_self_ips_falls_back_to_loopback_only(self, monkeypatch):
        monkeypatch.setattr(st, "_SELF_IPS", frozenset())
        assert st._is_loopback_peer("192.0.2.10") is False
        assert st._is_loopback_peer("127.0.0.1") is True


class TestControlToken:
    def test_env_override(self, monkeypatch):
        monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "envtok")
        assert st._get_screen_control_token() == "envtok"

    def test_file_fallback(self, tmp_path, monkeypatch):
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        f = tmp_path / "tok"
        f.write_text("filetok\n")
        monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE", f)
        assert st._get_screen_control_token() == "filetok"

    def test_empty_when_none(self, tmp_path, monkeypatch):
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE", tmp_path / "nope")
        assert st._get_screen_control_token() == ""


class TestRequestAuthorized:
    def _no_token(self, monkeypatch):
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE", st.Path("/nonexistent-xyz"))

    def test_loopback_no_token(self, monkeypatch):
        self._no_token(monkeypatch)
        assert st._screen_request_authorized(FakeReq(remote="127.0.0.1")) is True

    def test_lan_no_token_configured(self, monkeypatch):
        self._no_token(monkeypatch)
        assert st._screen_request_authorized(FakeReq(remote="192.168.2.5")) is False

    def test_lan_correct_token(self, monkeypatch):
        monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
        assert st._screen_request_authorized(FakeReq(remote="192.168.2.5", token="secret")) is True

    def test_lan_wrong_token(self, monkeypatch):
        monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
        assert st._screen_request_authorized(FakeReq(remote="192.168.2.5", token="wrong")) is False

    def test_lan_token_configured_missing_header(self, monkeypatch):
        monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
        assert st._screen_request_authorized(FakeReq(remote="192.168.2.5")) is False


@pytest.mark.asyncio
class TestScreenAuthGuard:
    async def _run(self, req):
        handler = AsyncMock(return_value="OK")
        result = await st.screen_auth_guard(req, handler)
        return result, handler

    async def test_lan_mutation_no_token_401(self, monkeypatch):
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE", st.Path("/nonexistent-xyz"))
        result, handler = await self._run(FakeReq(path="/screen/unblock", remote="192.168.2.5"))
        assert result.status == 401
        handler.assert_not_awaited()

    async def test_lan_read_no_token_401(self, monkeypatch):
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE", st.Path("/nonexistent-xyz"))
        result, handler = await self._run(FakeReq(path="/screen/status", remote="192.168.2.5", method="GET"))
        assert result.status == 401
        handler.assert_not_awaited()

    async def test_loopback_passes(self, monkeypatch):
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        result, handler = await self._run(FakeReq(path="/screen/unblock", remote="127.0.0.1"))
        assert result == "OK"
        handler.assert_awaited_once()

    async def test_lan_with_token_passes(self, monkeypatch):
        monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "secret")
        result, handler = await self._run(FakeReq(path="/screen/unblock", remote="192.168.2.5", token="secret"))
        assert result == "OK"
        handler.assert_awaited_once()

    async def test_non_screen_path_passes_through(self, monkeypatch):
        # /notify is force_flow's own loopback_guard's concern; we gate only /screen/*.
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        result, handler = await self._run(FakeReq(path="/notify", remote="192.168.2.5"))
        assert result == "OK"
        handler.assert_awaited_once()


def test_middleware_installed_by_register():
    from aiohttp import web

    app = web.Application()
    st.register_screen_routes(app)
    assert st.screen_auth_guard in app.middlewares


class TestLoopbackTightening:
    def test_whole_127_8_block(self):
        assert st._is_loopback_peer("127.0.0.5") is True

    def test_crafted_string_not_accepted(self):
        assert st._is_loopback_peer("::1abc") is False

    def test_v4_mapped_loopback(self):
        assert st._is_loopback_peer("::ffff:127.0.0.1") is True

    def test_lan_still_rejected(self):
        assert st._is_loopback_peer("192.168.2.5") is False


def test_non_utf8_token_file_is_empty_not_crash(tmp_path, monkeypatch):
    monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
    f = tmp_path / "tok"
    f.write_bytes(b"\xff\xfe\x00bad")
    monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE", f)
    assert st._get_screen_control_token() == ""
