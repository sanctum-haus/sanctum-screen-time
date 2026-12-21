"""Tests for FirewallaFlowConnector — content-aware /flows classification.

Contracts-at-the-Boundary: the classification + cross-layer DB tests run against
the GOLDEN FIXTURE captured READ-ONLY from the live bridge
(activity/fixtures/flows_sample.json), so they assert on the SHAPE the box
actually emits — the double-nested {"flows": {"flows": [...]}} envelope and the
real per-flow field schema — not a hand-guessed shape. The DB round-trip feeds
the connector's real output through the real aggregator into a real sqlite, so
"classified" is proven across every layer, not just at the connector boundary.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(_ROOT))

from activity import ActivityConnector, ActivityObservation, SCHEMA_SQL  # noqa: E402
from activity.aggregator import aggregate_minutes, record_batch  # noqa: E402
from activity.category_map import group_for  # noqa: E402
from activity.firewalla_flow_connector import (  # noqa: E402
    FirewallaFlowConnector,
    _extract_flows,
    _flow_id,
)

FIXTURE_PATH = _ROOT / "activity" / "fixtures" / "flows_sample.json"

KID1 = "AA:BB:CC:DD:EE:01"
KID2 = "AA:BB:CC:DD:EE:02"
PARENT = "BB:CC:DD:00:0A:30"


def _load_fixture() -> dict:
    return json.loads(FIXTURE_PATH.read_text())


def _make_fetch(payload):
    """Return an async fetch_flows(mac=None) that always yields `payload`."""
    async def _fetch(mac=None):
        return payload
    return _fetch


def _flow(device, host, duration, dport, ts):
    """Minimal-but-real-shaped flow record for hand-built (non-fixture) cases."""
    return {
        "ltype": "flow", "ts": ts, "fd": "in", "count": 1, "duration": duration,
        "protocol": "tcp", "port": 443, "devicePort": dport,
        "ip": "198.51.100.9", "deviceIP": "192.0.2.9",
        "upload": 1000, "download": 5000, "device": device, "host": host,
        "country": "US",
    }


def _wrap(flows):
    """Wrap a list of flow dicts in the real double-nested bridge envelope."""
    return {"flows": {"count": len(flows), "flows": flows, "nextTs": 0.0}}


# ── _extract_flows: the boundary shape absorber ───────────────────────────────

class TestExtractFlows:
    def test_double_nested_real_shape(self):
        # The shape the live bridge ACTUALLY returns.
        data = _load_fixture()
        flows = _extract_flows(data)
        assert isinstance(flows, list)
        assert len(flows) == 12
        assert flows[0]["host"] == "youtube.com"

    def test_flat_shape_tolerated(self):
        # If the bridge handler is ever corrected to return a real array.
        flows = [_flow(KID1, "youtube.com", 10, 1, 1.0)]
        assert _extract_flows({"flows": flows}) == flows

    def test_none_and_malformed_yield_empty(self):
        assert _extract_flows(None) == []
        assert _extract_flows({}) == []
        assert _extract_flows({"flows": "nonsense"}) == []
        assert _extract_flows({"flows": {"no_inner": 1}}) == []
        assert _extract_flows([1, 2, 3]) == []

    def test_non_dict_rows_dropped(self):
        assert _extract_flows({"flows": {"flows": [{"a": 1}, "junk", None]}}) == [{"a": 1}]


# ── Classification against the golden fixture ─────────────────────────────────

class TestClassification:
    def _observe(self, mac_filter=(KID1, KID2)):
        conn = FirewallaFlowConnector(
            fetch_flows=_make_fetch(_load_fixture()), mac_filter=mac_filter,
        )
        return list(asyncio.run(conn.observe()))

    def test_known_hosts_map_to_expected_categories(self):
        obs = self._observe()
        cats = {o.category for o in obs}
        assert cats == {
            "youtube", "netflix", "tiktok", "twitter",
            "spotify", "whatsapp", "twitch",
        }

    def test_every_observation_is_flow_sourced(self):
        obs = self._observe()
        assert obs and all(o.source == "firewalla-flow" for o in obs)
        assert all(isinstance(o, ActivityObservation) for o in obs)

    def test_groups_resolve_for_each_category(self):
        obs = self._observe()
        groups = {group_for(o.category) for o in obs}
        assert groups == {"video_streaming", "social", "audio", "messaging", "gaming"}

    def test_uncategorized_hosts_dropped(self):
        # api.knock.app + derp21b.tailscale.com classify to None -> not emitted.
        obs = self._observe()
        hosts = {o.hostname for o in obs}
        assert "api.knock.app" not in hosts
        assert "derp21b.tailscale.com" not in hosts

    def test_host_classification_beats_sdk_category_field(self):
        # netflix.com flow carries SDK category="misc_sdk_wrong"; the connector
        # must classify by HOST (netflix -> video_streaming), never trust the box.
        obs = self._observe()
        nf = [o for o in obs if o.hostname == "netflix.com"]
        assert len(nf) == 1
        assert nf[0].category == "netflix"
        assert group_for(nf[0].category) == "video_streaming"

    def test_seconds_clamped_to_sixty(self):
        # netflix.com duration is 70.0 -> a single observation caps at 60.
        obs = self._observe()
        nf = next(o for o in obs if o.hostname == "netflix.com")
        assert nf.seconds == 60

    def test_seconds_rounded_from_fractional_duration(self):
        obs = self._observe()
        spotify = next(o for o in obs if o.hostname == "dealer.spotify.com")
        assert spotify.seconds == 11  # round(10.61)

    def test_bytes_carried_from_flow(self):
        obs = self._observe()
        yt = next(o for o in obs if o.hostname == "youtube.com")
        assert yt.bytes_in == 900000   # download
        assert yt.bytes_out == 20000   # upload


# ── MAC filtering ─────────────────────────────────────────────────────────────

class TestMacFilter:
    def test_parent_device_excluded(self):
        conn = FirewallaFlowConnector(
            fetch_flows=_make_fetch(_load_fixture()), mac_filter=(KID1, KID2),
        )
        obs = list(asyncio.run(conn.observe()))
        assert all(o.mac != PARENT for o in obs)

    def test_filter_to_single_mac(self):
        conn = FirewallaFlowConnector(
            fetch_flows=_make_fetch(_load_fixture()), mac_filter=(KID1,),
        )
        obs = list(asyncio.run(conn.observe()))
        assert {o.mac for o in obs} == {KID1}
        # KID2's spotify/whatsapp/twitch must be gone.
        assert "dealer.spotify.com" not in {o.hostname for o in obs}

    def test_none_filter_tracks_all_tracked_and_parent(self):
        conn = FirewallaFlowConnector(
            fetch_flows=_make_fetch(_load_fixture()), mac_filter=None,
        )
        obs = list(asyncio.run(conn.observe()))
        # Parent youtube now included (host classifies) since no filter.
        assert PARENT in {o.mac for o in obs}

    def test_set_mac_filter_updates_allowlist(self):
        conn = FirewallaFlowConnector(
            fetch_flows=_make_fetch(_load_fixture()), mac_filter=(KID1,),
        )
        conn.set_mac_filter([KID2])
        obs = list(asyncio.run(conn.observe()))
        assert {o.mac for o in obs} == {KID2}


# ── Dedup / cumulative-vs-incremental ─────────────────────────────────────────

class TestDedupAndDeltas:
    def test_no_double_count_across_identical_polls(self):
        conn = FirewallaFlowConnector(
            fetch_flows=_make_fetch(_load_fixture()), mac_filter=(KID1, KID2),
        )
        first = list(asyncio.run(conn.observe()))
        second = list(asyncio.run(conn.observe()))
        assert len(first) == 9
        # Same window, same flows, same durations -> nothing new to count.
        assert second == []

    def test_cumulative_growth_emits_only_the_delta(self):
        # Same flow id, duration grows 10 -> 30 -> 30. Total counted must be 30,
        # NOT 10+30+30=70 (the triangular-overcount the MIN(60) clamp would hide).
        payloads = iter([
            _wrap([_flow(KID1, "youtube.com", 10.0, 50001, 100.0)]),
            _wrap([_flow(KID1, "youtube.com", 30.0, 50001, 100.0)]),
            _wrap([_flow(KID1, "youtube.com", 30.0, 50001, 100.0)]),
        ])
        cur = {"p": None}

        async def fetch(mac=None):
            cur["p"] = next(payloads)
            return cur["p"]

        conn = FirewallaFlowConnector(fetch_flows=fetch, mac_filter=(KID1,))
        totals = []
        for _ in range(3):
            obs = list(asyncio.run(conn.observe()))
            totals.append(sum(o.seconds for o in obs))
        assert totals == [10, 20, 0]
        assert sum(totals) == 30

    def test_counter_reset_treated_as_fresh_flow(self):
        # Duration SHRINKS (synthetic id reused by a brand-new flow) -> count its
        # full new duration, don't emit a negative / zero delta.
        payloads = iter([
            _wrap([_flow(KID1, "youtube.com", 40.0, 50001, 200.0)]),
            _wrap([_flow(KID1, "youtube.com", 12.0, 50001, 200.0)]),
        ])

        async def fetch(mac=None):
            return next(payloads)

        conn = FirewallaFlowConnector(fetch_flows=fetch, mac_filter=(KID1,))
        first = sum(o.seconds for o in asyncio.run(conn.observe()))
        second = sum(o.seconds for o in asyncio.run(conn.observe()))
        assert first == 40
        assert second == 12

    def test_intra_poll_duplicate_rows_counted_once(self):
        # Two byte-for-byte identical flow rows in ONE payload -> one charge.
        dup = _flow(KID1, "youtube.com", 20.0, 50001, 300.0)
        conn = FirewallaFlowConnector(
            fetch_flows=_make_fetch(_wrap([dup, dict(dup)])), mac_filter=(KID1,),
        )
        obs = list(asyncio.run(conn.observe()))
        assert sum(o.seconds for o in obs) == 20


# ── Failure tolerance (fail-closed) ───────────────────────────────────────────

class TestFailureTolerance:
    def test_fetch_exception_yields_empty(self):
        async def boom(mac=None):
            raise RuntimeError("bridge down")

        conn = FirewallaFlowConnector(fetch_flows=boom, mac_filter=(KID1,))
        assert list(asyncio.run(conn.observe())) == []

    def test_empty_and_malformed_payload_yields_empty(self):
        for payload in ({}, None, {"flows": "nope"}, {"flows": {"flows": []}}):
            conn = FirewallaFlowConnector(
                fetch_flows=_make_fetch(payload), mac_filter=(KID1,),
            )
            assert list(asyncio.run(conn.observe())) == []

    def test_flow_missing_device_or_host_skipped(self):
        flows = [
            {"host": "youtube.com", "duration": 10, "devicePort": 1},   # no device
            {"device": KID1, "duration": 10, "devicePort": 2},          # no host
        ]
        conn = FirewallaFlowConnector(
            fetch_flows=_make_fetch(_wrap(flows)), mac_filter=(KID1,),
        )
        assert list(asyncio.run(conn.observe())) == []


# ── Protocol conformance + flow id ────────────────────────────────────────────

def test_implements_activity_connector_protocol():
    conn = FirewallaFlowConnector(fetch_flows=_make_fetch({}), mac_filter=())
    assert isinstance(conn, ActivityConnector)
    assert conn.connector_id == "firewalla-flow"


def test_flow_id_stable_and_discriminating():
    a = _flow(KID1, "youtube.com", 10, 50001, 1.0)
    a_again = _flow(KID1, "youtube.com", 99, 50001, 1.0)  # same identity, grown dur
    b = _flow(KID1, "youtube.com", 10, 50002, 1.0)        # different devicePort
    assert _flow_id(a) == _flow_id(a_again)
    assert _flow_id(a) != _flow_id(b)
    # Missing keys degrade to "" rather than raising.
    assert isinstance(_flow_id({}), str)


# ── Cross-layer contract: fixture -> connector -> aggregator -> sqlite ────────

class TestDbRoundTripContract:
    def _record(self):
        conn = FirewallaFlowConnector(
            fetch_flows=_make_fetch(_load_fixture()), mac_filter=(KID1, KID2),
        )
        obs = list(asyncio.run(conn.observe()))
        db = sqlite3.connect(":memory:")
        db.executescript(SCHEMA_SQL)
        # Pin now_ts so every observation lands in ONE minute bucket and the
        # per-(bucket,mac,category) upsert merge is exercised deterministically.
        record_batch(db, obs, now_ts=1_000_000.0)
        return db

    def test_seconds_persisted_per_category_with_upsert_clamp(self):
        db = self._record()
        rows = dict(db.execute(
            "SELECT category, seconds FROM category_activity"
        ).fetchall())
        assert rows == {
            "youtube": 60,    # 45 + 30 -> MIN(60, 75)
            "netflix": 60,    # round(70) clamped
            "tiktok": 37,     # round(22.26)=22 + 15
            "twitter": 8,
            "spotify": 11,    # round(10.61)
            "whatsapp": 5,
            "twitch": 40,
        }

    def test_parent_and_uncategorized_never_persisted(self):
        db = self._record()
        macs = {r[0] for r in db.execute("SELECT mac FROM category_activity")}
        assert PARENT not in macs
        cats = {r[0] for r in db.execute("SELECT category FROM category_activity")}
        assert "network_active" not in cats  # that is the byte-delta connector's job

    def test_aggregate_minutes_by_group(self):
        db = self._record()
        by_group = aggregate_minutes(
            db, [KID1, KID2], window_seconds=86_400, now_ts=1_000_000.0, by="group",
        )
        # Only video_streaming clears a whole minute (60+60 -> 2 min); the others
        # are sub-minute in this small fixture and floor to 0 — that is the
        # aggregator's documented whole-minute flooring, asserted here honestly.
        assert by_group.get("video_streaming") == 2
