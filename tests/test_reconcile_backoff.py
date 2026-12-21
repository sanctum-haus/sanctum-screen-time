"""Reconciler re-enforce backoff — stop hammering a degraded box.

2026-06-09 night: the Gold Pro's policy API degraded post-reboot (truncated
policy lists, intermittent create failures). The reconciler observed "drift"
on every pass and re-enforced ~50 policy:create calls per MAC every 30s —
a feedback spiral that loads the box API further and keeps the observation
flapping. Contract: a screen that refuses to converge gets exponentially
backed-off re-enforcement (60s → 900s cap), resetting on convergence.

Runs standalone AND under pytest.
"""
import asyncio
from datetime import datetime

import screen_time as st


def _setup_screen(monkey_calls):
    st._config = dict(st._config or {})
    st._config["screens"] = {
        "stub_tv": {
            "macs": ["AA:BB:CC:DD:EE:10"],
            "mode": "services",
            "blocked_services": ["netflix"],
        }
    }
    if not isinstance(st._blocked_screens, dict):
        st._blocked_screens = {}
    st._blocked_screens["stub_tv"] = True
    st._drift_state.pop("stub_tv", None)

    async def fake_observed(session, screen_key):
        return {"AA:BB:CC:DD:EE:10": True}  # allowed → under-enforced drift

    async def fake_block_services(session, mac, services, reason, expire_at=None):
        monkey_calls.append(mac)
        return {"success": True}

    async def fake_notify(session, title, message, severity="warn"):
        return True

    return fake_observed, fake_block_services, fake_notify


def test_reenforce_backs_off_between_passes():
    calls = []
    orig = (st._observed_screen_state, st._block_services, st._notify_parents,
            dict(st._config or {}), dict(st._blocked_screens), st._bridge_circuit_open)
    fake_obs, fake_block, fake_notify = _setup_screen(calls)
    try:
        st._observed_screen_state = fake_obs
        st._block_services = fake_block
        st._notify_parents = fake_notify
        st._bridge_circuit_open = lambda: False

        asyncio.run(st._reconcile_screens(None))
        assert calls == ["AA:BB:CC:DD:EE:10"], f"first pass must re-enforce: {calls}"

        # Immediate second pass: inside the backoff window → NO re-enforce.
        asyncio.run(st._reconcile_screens(None))
        assert calls == ["AA:BB:CC:DD:EE:10"], (
            f"second pass within backoff must skip re-enforce: {calls}")

        # Simulate the backoff window elapsing → re-enforce again, interval grows.
        ds = st._drift_state["stub_tv"]
        ds["next_reenforce"] = datetime.now().timestamp() - 1
        asyncio.run(st._reconcile_screens(None))
        assert len(calls) == 2, f"post-window pass must re-enforce: {calls}"
        assert ds["reenforce_interval"] > 60, "interval must grow exponentially"
    finally:
        (st._observed_screen_state, st._block_services, st._notify_parents,
         st._config, _blocked, st._bridge_circuit_open) = orig
        st._blocked_screens.pop("stub_tv", None)
        st._drift_state.pop("stub_tv", None)


def test_backoff_caps_at_900s():
    calls = []
    orig = (st._observed_screen_state, st._block_services, st._notify_parents,
            dict(st._config or {}), st._bridge_circuit_open)
    fake_obs, fake_block, fake_notify = _setup_screen(calls)
    try:
        st._observed_screen_state = fake_obs
        st._block_services = fake_block
        st._notify_parents = fake_notify
        st._bridge_circuit_open = lambda: False
        for _ in range(8):
            ds = st._drift_state.get("stub_tv")
            if ds:
                ds["next_reenforce"] = 0
            asyncio.run(st._reconcile_screens(None))
        assert st._drift_state["stub_tv"]["reenforce_interval"] <= 900, (
            f"interval must cap at 900s: {st._drift_state['stub_tv']}")
    finally:
        (st._observed_screen_state, st._block_services, st._notify_parents,
         st._config, st._bridge_circuit_open) = orig
        st._blocked_screens.pop("stub_tv", None)
        st._drift_state.pop("stub_tv", None)


if __name__ == "__main__":
    for fn in [test_reenforce_backs_off_between_passes, test_backoff_caps_at_900s]:
        fn()
        print(f"PASS {fn.__name__}")
    print("2 tests passed")
