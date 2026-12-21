"""The Parachute — cloud-independent block fallback (sanctum-fwblock).

When the vendor bridge cannot apply a rule because Firewalla's cloud is down,
a curfew must still hold. These tests pin the three properties that make the
fallback safe:

  1. It fires ONLY when the bridge is genuinely SDK-down. A healthy-bridge
     failure must NOT reach for the sovereign kernel block.
  2. A successful parachute block reports success so the curfew is not a false
     failure, and records the MAC so the lift can find it.
  3. Unblock clears the sovereign block — otherwise a lingering kernel rule
     keeps a kid offline past wake even after the vendor engine reports clear.
"""
import pytest

import screen_time as st


@pytest.fixture(autouse=True)
def _clear_parachute():
    st._PARACHUTE_MACS.clear()
    yield
    st._PARACHUTE_MACS.clear()


async def test_parachute_fires_when_bridge_sdk_down(monkeypatch):
    calls = {}

    async def fake_post(session, path, *a, **k):
        return None                       # bridge failed to apply

    async def fake_sdk_ready(session):
        return False                      # ...because the cloud is down

    async def fake_ssh(verb, mac, *args):
        calls["ssh"] = (verb, mac, args)
        return True, "BLOCKED 02:00:5e:00:0a:10 — 4 rules live (v4+v6)"

    monkeypatch.setattr(st, "_bridge_post", fake_post)
    monkeypatch.setattr(st, "_bridge_sdk_ready", fake_sdk_ready)
    monkeypatch.setattr(st, "_fwblock_ssh", fake_ssh)

    res = await st._block_mac_inner(None, "02:00:5E:00:0A:10", "curfew")
    assert res is not None and res.get("parachute") is True
    assert calls["ssh"][0] == "block"
    assert "02:00:5e:00:0a:10" in st._PARACHUTE_MACS


async def test_parachute_does_NOT_fire_when_bridge_healthy(monkeypatch):
    """A bridge failure with a HEALTHY SDK is a different problem — the sovereign
    layer must stay out of it, or every transient blip would double-enforce."""
    fired = {"ssh": False}

    async def fake_post(session, path, *a, **k):
        return None

    async def fake_sdk_ready(session):
        return True                       # bridge is fine; failure is elsewhere

    async def fake_ssh(verb, mac, *args):
        fired["ssh"] = True
        return True, "BLOCKED"

    monkeypatch.setattr(st, "_bridge_post", fake_post)
    monkeypatch.setattr(st, "_bridge_sdk_ready", fake_sdk_ready)
    monkeypatch.setattr(st, "_fwblock_ssh", fake_ssh)

    res = await st._block_mac_inner(None, "02:00:5E:00:0A:10", "curfew")
    assert res is None                    # BLOCK FAILED, no parachute
    assert fired["ssh"] is False


async def test_self_mac_never_parachuted(monkeypatch):
    """The enforcement host's own MAC is refused before any bridge or fallback
    path — the parachute must not resurrect a self-block."""
    fired = {"ssh": False}

    async def fake_ssh(verb, mac, *args):
        fired["ssh"] = True
        return True, "BLOCKED"

    monkeypatch.setattr(st, "_fwblock_ssh", fake_ssh)
    self_mac = next(iter(st._SELF_MACS)) if st._SELF_MACS else None
    if not self_mac:
        pytest.skip("no self-MAC configured in this environment")
    res = await st._block_mac_inner(None, self_mac, "curfew")
    assert res is None
    assert fired["ssh"] is False


async def test_unblock_clears_parachute_even_when_bridge_recovered(monkeypatch):
    """The dangerous case: device parachute-blocked during an outage, cloud
    recovers, wake fires with a HEALTHY bridge. The unblock must still reach
    through to clear the kernel rule, or the kid stays offline past wake."""
    st._PARACHUTE_MACS.add("02:00:5e:00:0a:10")
    seen = {}

    async def fake_post(session, path, *a, **k):
        return {"success": True, "verified": True}     # bridge is healthy again

    async def fake_ssh(verb, mac, *args):
        seen["ssh"] = (verb, mac)
        return True, "UNBLOCKED 02:00:5e:00:0a:10 — 0 residual rules in either family"

    monkeypatch.setattr(st, "_bridge_post", fake_post)
    monkeypatch.setattr(st, "_fwblock_ssh", fake_ssh)

    res = await st._unblock_mac_inner(None, "02:00:5E:00:0A:10", "wake")
    assert res is not None                             # bridge unpause succeeded
    assert seen["ssh"] == ("unblock", "02:00:5E:00:0A:10")
    assert "02:00:5e:00:0a:10" not in st._PARACHUTE_MACS


async def test_unblock_skips_ssh_when_nothing_parachuted_and_bridge_ok(monkeypatch):
    """Efficiency + no surprises: a normal unblock of a device we never
    parachute-blocked, with a healthy bridge, must not SSH the box."""
    fired = {"ssh": False}

    async def fake_post(session, path, *a, **k):
        return {"success": True, "verified": True}

    async def fake_ssh(verb, mac, *args):
        fired["ssh"] = True
        return True, ""

    monkeypatch.setattr(st, "_bridge_post", fake_post)
    monkeypatch.setattr(st, "_fwblock_ssh", fake_ssh)

    await st._unblock_mac_inner(None, "AA:BB:CC:DD:EE:01", "wake")
    assert fired["ssh"] is False
