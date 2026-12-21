"""Contract assertion for the Sanctum Firewalla bridge.

The bridge wraps the node-firewalla SDK (P2P-encrypted, FWGroup-based) — NOT
the MSP REST API. This test asserts the actual contract pilots will rely on:

  GET /hosts
  Authorization: Bearer ${FIREWALLA_BRIDGE_TOKEN}

  → 200 OK
  → {"hosts": [...], "count": N}
  → every host has mac + name (or hostname)
  → count >= 1 (household has at least one device)

If this test fails, the bridge is silently broken from a pilot UX standpoint
even if /health reports sdkReady — pilots cannot enforce schedules without
real host data flowing.

Uses stdlib urllib (no new test deps).
"""
import json
import os
import urllib.error
import urllib.request

import pytest

BRIDGE_URL = os.environ.get("FIREWALLA_BRIDGE_URL", "http://localhost:1984")
BRIDGE_TOKEN = os.environ.get("FIREWALLA_BRIDGE_TOKEN", "")


def _get(path, token, timeout=10):
    req = urllib.request.Request(
        f"{BRIDGE_URL}{path}",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode())


@pytest.fixture(scope="module")
def token():
    if not BRIDGE_TOKEN:
        pytest.skip(
            "FIREWALLA_BRIDGE_TOKEN not in env — "
            "export it from macOS Keychain or sops before running this test"
        )
    return BRIDGE_TOKEN


def test_hosts_endpoint_returns_envelope_with_count_and_list(token):
    status, data = _get("/hosts", token)
    assert status == 200, f"expected 200, got {status}"
    assert "hosts" in data, f"response missing hosts key: {list(data.keys())}"
    assert "count" in data, f"response missing count key: {list(data.keys())}"
    assert isinstance(data["hosts"], list), "hosts must be a list"
    assert data["count"] == len(data["hosts"]), "count must equal len(hosts)"


def test_every_host_has_mac_and_shape(token):
    """Contract: every host has a non-empty MAC and the expected key shape.

    Names may legitimately be empty for transient devices (random-MAC iOS
    privacy address, brand-new joins). We assert key presence, not value
    populated-ness.
    """
    _, data = _get("/hosts", token)
    assert data["count"] >= 1, "household must have at least one device"
    required_keys = {"mac", "ip", "name", "online", "policy"}
    for h in data["hosts"]:
        mac = h.get("mac")
        assert mac, f"every host needs a non-empty MAC; offender: {h}"
        missing = required_keys - set(h.keys())
        assert not missing, f"host mac={mac} missing keys: {missing}"


def test_majority_of_online_hosts_have_names(token):
    """Quality signal: most ONLINE hosts should have names. Empty-name allowed
    for offline/transient, but a Firewalla with majority-blank online devices
    is misconfigured.
    """
    _, data = _get("/hosts", token)
    online_hosts = [h for h in data["hosts"] if h.get("online")]
    if not online_hosts:
        pytest.skip("no online hosts to evaluate")
    named = [h for h in online_hosts if h.get("name") or h.get("hostname")]
    ratio = len(named) / len(online_hosts)
    assert ratio >= 0.8, (
        f"only {len(named)}/{len(online_hosts)} ({ratio:.0%}) online hosts have names; "
        "expected ≥80%. Firewalla device naming may be misconfigured."
    )


def test_health_endpoint_does_not_lie_about_sdk_state(token):
    """Bridge /health must reflect real SDK state, not just sdkReady flag."""
    status, health = _get("/health", token, timeout=5)
    assert status == 200
    assert health["status"] == "ok"
    assert health["sdkReady"] is True
    # consecutive_fails resets on success — if non-zero, bridge is degraded.
    consec = health.get("discovery", {}).get("consecutive_fails", 0)
    assert consec == 0, f"discovery has {consec} consecutive fails — bridge is degraded"
