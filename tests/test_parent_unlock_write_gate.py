"""Parent unlock gate on interactive /screen/* mutations.

When parent-unlock policy is enabled, browser/Electron-style writers need an
open shared unlock session. Daemons (no Origin/UA) and control-token callers
stay exempt so HA bridges and cron keep working.

Uses asyncio.run for guard tests so we do not require pytest-asyncio.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock

import screen_time as st


class FakeReq:
    def __init__(
        self,
        path="/screen/unblock",
        remote="127.0.0.1",
        token=None,
        method="POST",
        headers=None,
    ):
        self.path = path
        self.remote = remote
        self.method = method
        self.headers = dict(headers or {})
        if token:
            self.headers["Authorization"] = f"Bearer {token}"


def _policy(tmp_path: Path, enabled: bool) -> Path:
    p = tmp_path / "parent-unlock-policy.json"
    p.write_text(json.dumps({"enabled": enabled, "session_ttl_sec": 900}))
    return p


def _state(tmp_path: Path, unlocked_until: float) -> Path:
    s = tmp_path / "parent-unlock-state.json"
    s.write_text(json.dumps({"unlocked_until": unlocked_until, "failures": 0}))
    return s


class TestLooksInteractive:
    def test_origin(self):
        req = FakeReq(headers={"Origin": "http://127.0.0.1:3333"})
        assert st._screen_looks_interactive(req) is True

    def test_electron_ua(self):
        req = FakeReq(headers={"User-Agent": "Mozilla/5.0 Electron/38.0"})
        assert st._screen_looks_interactive(req) is True

    def test_daemon_empty(self):
        req = FakeReq(headers={})
        assert st._screen_looks_interactive(req) is False

    def test_python_urllib_ua(self):
        req = FakeReq(headers={"User-Agent": "Python-urllib/3.14"})
        assert st._screen_looks_interactive(req) is False


class TestParentWriteAllowed:
    def test_disabled_policy_always_allows(self, tmp_path, monkeypatch):
        monkeypatch.setattr(st, "_PARENT_UNLOCK_POLICY", _policy(tmp_path, False))
        monkeypatch.setattr(st, "_PARENT_UNLOCK_STATE", _state(tmp_path, 0))
        req = FakeReq(headers={"Origin": "http://127.0.0.1:3333", "User-Agent": "Electron"})
        assert st._screen_parent_write_allowed(req) is True

    def test_interactive_locked_blocks(self, tmp_path, monkeypatch):
        monkeypatch.setattr(st, "_PARENT_UNLOCK_POLICY", _policy(tmp_path, True))
        monkeypatch.setattr(st, "_PARENT_UNLOCK_STATE", _state(tmp_path, 0))
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE", Path("/nonexistent-xyz"))
        req = FakeReq(headers={"Origin": "http://127.0.0.1:3333", "User-Agent": "Electron"})
        assert st._screen_parent_write_allowed(req) is False

    def test_interactive_unlocked_allows(self, tmp_path, monkeypatch):
        monkeypatch.setattr(st, "_PARENT_UNLOCK_POLICY", _policy(tmp_path, True))
        monkeypatch.setattr(st, "_PARENT_UNLOCK_STATE", _state(tmp_path, time.time() + 600))
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE", Path("/nonexistent-xyz"))
        req = FakeReq(headers={"User-Agent": "Mozilla/5.0 Electron"})
        assert st._screen_parent_write_allowed(req) is True

    def test_daemon_locked_still_allows(self, tmp_path, monkeypatch):
        monkeypatch.setattr(st, "_PARENT_UNLOCK_POLICY", _policy(tmp_path, True))
        monkeypatch.setattr(st, "_PARENT_UNLOCK_STATE", _state(tmp_path, 0))
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE", Path("/nonexistent-xyz"))
        req = FakeReq(headers={})
        assert st._screen_parent_write_allowed(req) is True

    def test_control_token_bypasses_lock(self, tmp_path, monkeypatch):
        monkeypatch.setattr(st, "_PARENT_UNLOCK_POLICY", _policy(tmp_path, True))
        monkeypatch.setattr(st, "_PARENT_UNLOCK_STATE", _state(tmp_path, 0))
        monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "parent-secret")
        req = FakeReq(
            token="parent-secret",
            headers={"Origin": "http://127.0.0.1:3333", "User-Agent": "Electron"},
        )
        assert st._screen_parent_write_allowed(req) is True


class TestScreenAuthGuardParentUnlock:
    def _run(self, req, monkeypatch):
        monkeypatch.setattr(st, "_audit_mutation", AsyncMock())

        async def _go():
            handler = AsyncMock(return_value="OK")
            result = await st.screen_auth_guard(req, handler)
            return result, handler

        return asyncio.run(_go())

    def test_interactive_post_locked_403(self, tmp_path, monkeypatch):
        monkeypatch.setattr(st, "_PARENT_UNLOCK_POLICY", _policy(tmp_path, True))
        monkeypatch.setattr(st, "_PARENT_UNLOCK_STATE", _state(tmp_path, 0))
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE", Path("/nonexistent-xyz"))
        req = FakeReq(
            path="/screen/block",
            remote="127.0.0.1",
            headers={"Origin": "http://127.0.0.1:3333", "User-Agent": "Electron"},
        )
        result, handler = self._run(req, monkeypatch)
        assert getattr(result, "status", None) == 403
        body = json.loads(result.text)
        assert body["error"] == "parent_unlock_required"
        handler.assert_not_awaited()

    def test_daemon_post_locked_passes(self, tmp_path, monkeypatch):
        monkeypatch.setattr(st, "_PARENT_UNLOCK_POLICY", _policy(tmp_path, True))
        monkeypatch.setattr(st, "_PARENT_UNLOCK_STATE", _state(tmp_path, 0))
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE", Path("/nonexistent-xyz"))
        req = FakeReq(path="/screen/reload", remote="127.0.0.1", headers={})
        result, handler = self._run(req, monkeypatch)
        assert result == "OK"
        handler.assert_awaited_once()

    def test_get_not_gated_by_parent_unlock(self, tmp_path, monkeypatch):
        monkeypatch.setattr(st, "_PARENT_UNLOCK_POLICY", _policy(tmp_path, True))
        monkeypatch.setattr(st, "_PARENT_UNLOCK_STATE", _state(tmp_path, 0))
        monkeypatch.delenv("SCREEN_CONTROL_TOKEN", raising=False)
        monkeypatch.setattr(st, "SCREEN_CONTROL_TOKEN_FILE", Path("/nonexistent-xyz"))
        req = FakeReq(
            path="/screen/status",
            remote="127.0.0.1",
            method="GET",
            headers={"User-Agent": "Electron"},
        )
        result, handler = self._run(req, monkeypatch)
        assert result == "OK"
        handler.assert_awaited_once()
