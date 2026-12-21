"""Tests for firewalla_bridge_client.push_rules() — T1.2-b.

Covers:
  - Token resolution: env first, then keychain; empty-string when both miss.
  - MAC grouping: rules with the same MAC collapse into one POST.
  - Endpoint shape: ``/host/<mac>/rules``.
  - Graceful degrade on 404 (older bridge) - returns skipped, no raise.
  - 401/403 raises (real install-time bug, not a soft skip).
  - Token absent - returns skipped, no raise.

Network is fully mocked (no real bridge calls).
"""
from unittest.mock import MagicMock, patch

import pytest

from firewalla_bridge_client import push_rules, _resolve_bridge_token


# --- token resolution --------------------------------------------------------

def test_resolve_bridge_token_prefers_env_over_keychain(monkeypatch):
    monkeypatch.setenv("FIREWALLA_BRIDGE_TOKEN", "env-token")
    # Keychain should not be consulted at all when env is set.
    with patch("firewalla_bridge_client.subprocess.run") as mock_run:
        token = _resolve_bridge_token()
        mock_run.assert_not_called()
    assert token == "env-token"


def test_resolve_bridge_token_returns_empty_when_both_miss(monkeypatch):
    monkeypatch.setenv("FIREWALLA_BRIDGE_TOKEN", "")
    with patch("firewalla_bridge_client.subprocess.run") as mock_run:
        mock_run.side_effect = FileNotFoundError()
        token = _resolve_bridge_token()
    assert token == ""


# --- push_rules: soft skips --------------------------------------------------

def test_push_rules_returns_skipped_when_no_token(monkeypatch):
    monkeypatch.setenv("FIREWALLA_BRIDGE_TOKEN", "")
    # Also prevent keychain fallback success.
    with patch("firewalla_bridge_client.subprocess.run") as mock_run:
        mock_run.side_effect = FileNotFoundError()
        rules = [{"mac": "AA:BB:CC:DD:EE:01", "action": "allow"}]
        result = push_rules(rules)
    assert result["pushed"] == 0
    assert result["skipped"] == 1
    assert "no bridge token" in result["errors"][0]


# --- push_rules: MAC grouping & endpoint shape -------------------------------

def test_push_rules_groups_by_mac(monkeypatch):
    monkeypatch.setenv("FIREWALLA_BRIDGE_TOKEN", "test-token")
    posts = []

    def fake_urlopen(req, timeout=5):
        posts.append(req.full_url)
        m = MagicMock()
        m.status = 200
        m.read = lambda: b"{}"
        m.__enter__ = lambda s: s
        m.__exit__ = lambda s, *a: None
        return m

    with patch(
        "firewalla_bridge_client.urllib.request.urlopen",
        side_effect=fake_urlopen,
    ):
        rules = [
            {"mac": "AA:BB:CC:DD:EE:01", "action": "allow"},
            {"mac": "AA:BB:CC:DD:EE:01", "action": "block"},
            {"mac": "AA:BB:CC:DD:EE:02", "action": "allow"},
        ]
        result = push_rules(rules)

    assert result["pushed"] == 3
    # 2 distinct MACs -> 2 POSTs
    assert len(posts) == 2
    # Endpoint shape: /host/<mac>/rules
    urls = sorted(posts)
    assert urls[0].endswith("/host/AA:BB:CC:DD:EE:01/rules")
    assert urls[1].endswith("/host/AA:BB:CC:DD:EE:02/rules")


# --- push_rules: 404 graceful degrade ----------------------------------------

def test_push_rules_handles_404_as_skip(monkeypatch):
    """Bridge endpoint not implemented yet - must NOT raise, must skip."""
    monkeypatch.setenv("FIREWALLA_BRIDGE_TOKEN", "test-token")
    import urllib.error

    def fake_urlopen(req, timeout=5):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    with patch(
        "firewalla_bridge_client.urllib.request.urlopen",
        side_effect=fake_urlopen,
    ):
        rules = [{"mac": "AA:BB:CC:DD:EE:01", "action": "allow"}]
        result = push_rules(rules)

    assert result["pushed"] == 0
    assert result["skipped"] == 1
    # 404 -> graceful, no raise; single 404 marker logged.
    assert any("404" in e for e in result["errors"])


# --- push_rules: 401 / 403 raise --------------------------------------------

def test_push_rules_raises_on_auth_failure(monkeypatch):
    """401/403 are real install-time bugs - must raise."""
    monkeypatch.setenv("FIREWALLA_BRIDGE_TOKEN", "bad-token")
    import urllib.error

    def fake_urlopen(req, timeout=5):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

    with patch(
        "firewalla_bridge_client.urllib.request.urlopen",
        side_effect=fake_urlopen,
    ):
        rules = [{"mac": "AA:BB:CC:DD:EE:01", "action": "allow"}]
        with pytest.raises(RuntimeError, match="bridge auth failed"):
            push_rules(rules)
