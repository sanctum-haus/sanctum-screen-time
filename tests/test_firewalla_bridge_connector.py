"""Integration tests for FirewallaBridgeConnector — byte-delta baseline.

The connector is mocked against a synthetic /hosts response that mimics
the shape the bridge returns post-Phase 2 flowsummary additions.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from activity import ActivityObservation  # noqa: E402
from activity.firewalla_bridge_connector import FirewallaBridgeConnector  # noqa: E402


def _mac_entry(mac, inb=0, outb=0, include_nested_raw=False, name=""):
    entry = {
        "mac": mac,
        "name": name,
        "ip": "",
        "online": True,
        "policy": {},
        "flowsummary": {"inbytes": inb, "outbytes": outb},
    }
    if include_nested_raw:
        # Legacy /host/:mac shape — flowsummary nested under raw
        entry = {
            "mac": mac,
            "name": name,
            "ip": "",
            "online": True,
            "policy": {},
            "raw": {"flowsummary": {"inbytes": inb, "outbytes": outb}},
        }
    return entry


def _make_fetch(sequence):
    """Return an async fetch callable that yields each dict in `sequence` in turn."""
    state = {"i": 0}

    async def _fetch():
        i = state["i"]
        state["i"] = min(i + 1, len(sequence) - 1)
        return sequence[i]

    return _fetch


class TestFirewallaBridgeConnector:
    def test_first_poll_establishes_baseline_no_emit(self):
        fetch = _make_fetch([
            {"hosts": [_mac_entry("AA:BB:CC:DD:EE:01", inb=1_000_000, outb=500_000)]},
        ])
        conn = FirewallaBridgeConnector(fetch_hosts=fetch, min_bytes_per_poll=100_000)
        result = asyncio.run(conn.observe())
        assert result == []

    def test_second_poll_emits_on_delta(self):
        fetch = _make_fetch([
            {"hosts": [_mac_entry("AA:BB:CC:DD:EE:01", inb=1_000_000, outb=500_000)]},
            {"hosts": [_mac_entry("AA:BB:CC:DD:EE:01", inb=1_300_000, outb=600_000)]},
        ])
        conn = FirewallaBridgeConnector(fetch_hosts=fetch, min_bytes_per_poll=100_000)
        asyncio.run(conn.observe())  # baseline
        result = asyncio.run(conn.observe())
        assert len(result) == 1
        obs = result[0]
        assert obs.mac == "AA:BB:CC:DD:EE:01"
        assert obs.category == "network_active"
        assert obs.bytes_in == 300_000
        assert obs.bytes_out == 100_000
        assert obs.seconds == 60
        assert obs.source == "firewalla-bytedelta"

    def test_below_threshold_suppressed(self):
        fetch = _make_fetch([
            {"hosts": [_mac_entry("AA:BB:CC:DD:EE:01", inb=1_000_000, outb=500_000)]},
            {"hosts": [_mac_entry("AA:BB:CC:DD:EE:01", inb=1_010_000, outb=505_000)]},
        ])
        conn = FirewallaBridgeConnector(fetch_hosts=fetch, min_bytes_per_poll=100_000)
        asyncio.run(conn.observe())
        result = asyncio.run(conn.observe())
        # Delta is 10KB+5KB = 15KB < 100KB threshold
        assert result == []

    def test_counter_reset_skipped(self):
        """Firewalla counter reset (box reboot, SDK re-sync) shouldn't emit a
        huge negative-turned-positive observation."""
        fetch = _make_fetch([
            {"hosts": [_mac_entry("AA:BB:CC:DD:EE:01", inb=9_000_000, outb=9_000_000)]},
            {"hosts": [_mac_entry("AA:BB:CC:DD:EE:01", inb=1_000, outb=500)]},
        ])
        conn = FirewallaBridgeConnector(fetch_hosts=fetch)
        asyncio.run(conn.observe())
        result = asyncio.run(conn.observe())
        assert result == []

    def test_mac_filter_excludes_unrelated(self):
        fetch = _make_fetch([
            {"hosts": [
                _mac_entry("AA:BB:CC:DD:EE:01", inb=1_000_000, outb=0),
                _mac_entry("ZZ:ZZ:ZZ:ZZ:ZZ:ZZ", inb=5_000_000, outb=0),
            ]},
            {"hosts": [
                _mac_entry("AA:BB:CC:DD:EE:01", inb=1_200_000, outb=0),
                _mac_entry("ZZ:ZZ:ZZ:ZZ:ZZ:ZZ", inb=6_000_000, outb=0),
            ]},
        ])
        conn = FirewallaBridgeConnector(
            fetch_hosts=fetch,
            mac_filter=["AA:BB:CC:DD:EE:01"],
            min_bytes_per_poll=100_000,
        )
        asyncio.run(conn.observe())
        result = asyncio.run(conn.observe())
        assert len(result) == 1
        assert result[0].mac == "AA:BB:CC:DD:EE:01"

    def test_nested_raw_shape_supported(self):
        """Per-host endpoint /host/:mac returns flowsummary nested under raw.
        The connector must tolerate both shapes."""
        fetch = _make_fetch([
            {"hosts": [_mac_entry("AA:BB:CC:DD:EE:01", inb=1_000_000, include_nested_raw=True)]},
            {"hosts": [_mac_entry("AA:BB:CC:DD:EE:01", inb=1_500_000, include_nested_raw=True)]},
        ])
        conn = FirewallaBridgeConnector(fetch_hosts=fetch, min_bytes_per_poll=100_000)
        asyncio.run(conn.observe())
        result = asyncio.run(conn.observe())
        assert len(result) == 1
        assert result[0].bytes_in == 500_000

    def test_bridge_unreachable_returns_empty(self):
        async def failing():
            raise RuntimeError("bridge down")
        conn = FirewallaBridgeConnector(fetch_hosts=failing)
        result = asyncio.run(conn.observe())
        assert result == []

    def test_empty_response(self):
        async def empty():
            return {"hosts": []}
        conn = FirewallaBridgeConnector(fetch_hosts=empty)
        assert asyncio.run(conn.observe()) == []

    def test_observation_source_stamped(self):
        fetch = _make_fetch([
            {"hosts": [_mac_entry("AA:BB:CC:DD:EE:01", inb=1_000_000)]},
            {"hosts": [_mac_entry("AA:BB:CC:DD:EE:01", inb=2_000_000)]},
        ])
        conn = FirewallaBridgeConnector(fetch_hosts=fetch, min_bytes_per_poll=100_000)
        asyncio.run(conn.observe())
        result = asyncio.run(conn.observe())
        assert result[0].source == FirewallaBridgeConnector.connector_id

    def test_mac_case_insensitive_filter(self):
        fetch = _make_fetch([
            {"hosts": [_mac_entry("aa:bb:cc:dd:ee:01", inb=1_000_000)]},
            {"hosts": [_mac_entry("aa:bb:cc:dd:ee:01", inb=2_000_000)]},
        ])
        conn = FirewallaBridgeConnector(
            fetch_hosts=fetch,
            mac_filter=["AA:BB:CC:DD:EE:01"],
            min_bytes_per_poll=100_000,
        )
        asyncio.run(conn.observe())
        result = asyncio.run(conn.observe())
        assert len(result) == 1
        assert result[0].mac == "AA:BB:CC:DD:EE:01"

    def test_satisfies_activityconnector_protocol(self):
        """runtime_checkable Protocol instance check."""
        from activity.connectors import ActivityConnector
        async def noop():
            return {"hosts": []}
        conn = FirewallaBridgeConnector(fetch_hosts=noop)
        assert isinstance(conn, ActivityConnector)
