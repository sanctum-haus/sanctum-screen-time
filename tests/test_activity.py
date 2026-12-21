"""Pure-Python tests for the activity/ package.

No Firewalla, no network, no Force Flow. Just the library.

Run:  cd screen-time-build && python -m pytest tests/test_activity.py -v
"""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from activity import (  # noqa: E402
    SCHEMA_SQL,
    ActivityObservation,
    NullConnector,
    aggregate_minutes,
    classify,
    divided_attention_now,
    evaluate_thresholds,
    record_observation,
)
from activity.aggregator import member_total_minutes, record_batch  # noqa: E402
from activity.category_map import group_for  # noqa: E402
from activity.thresholds import (  # noqa: E402
    ThresholdAction,
    divided_attention_decision,
)


# ── category_map ──────────────────────────────────────────────────────────

class TestClassify:
    def test_exact_domain(self):
        assert classify("youtube.com") == "youtube"
        assert classify("crunchyroll.com") == "crunchyroll"

    def test_subdomain(self):
        assert classify("m.youtube.com") == "youtube"
        assert classify("r2---sn-n4v7knlr.googlevideo.com") == "youtube"
        assert classify("static.crunchyroll.com") == "crunchyroll"

    def test_trailing_dot(self):
        assert classify("youtube.com.") == "youtube"

    def test_unrelated_rejected(self):
        assert classify("notyoutube.com") is None
        assert classify("example.com") is None

    def test_case_insensitive(self):
        assert classify("YouTube.COM") == "youtube"

    def test_empty_and_none(self):
        assert classify("") is None
        assert classify(None) is None
        assert classify("   ") is None

    def test_group_mapping(self):
        assert group_for("youtube") == "video_streaming"
        assert group_for("crunchyroll") == "video_streaming"
        assert group_for("roblox") == "gaming"
        assert group_for("discord") == "messaging"
        assert group_for(None) is None
        assert group_for("not_a_category") is None


# ── aggregator: write + read round-trip ───────────────────────────────────

@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA_SQL)
    yield conn
    conn.close()


class TestRecordObservation:
    def test_unknown_hostname_ignored(self, db):
        record_observation(db, ActivityObservation(
            mac="AA:BB:CC:DD:EE:FF", seconds=60, hostname="random.example.com",
        ), now_ts=1_000_000)
        rows = db.execute("SELECT COUNT(*) FROM category_activity").fetchone()
        assert rows[0] == 0

    def test_round_trip(self, db):
        record_observation(db, ActivityObservation(
            mac="AA:BB:CC:DD:EE:FF",
            seconds=45,
            hostname="youtu.be",
            bytes_in=100,
            source="test",
        ), now_ts=60 * 100)
        row = db.execute(
            "SELECT minute_bucket, mac, category, seconds, bytes_in, source FROM category_activity"
        ).fetchone()
        assert row == (100, "AA:BB:CC:DD:EE:FF", "youtube", 45, 100, "test")

    def test_seconds_capped_at_60(self, db):
        # Two 40-second observations in the same minute bucket should cap at 60s, not sum to 80s
        now_ts = 60 * 200
        for _ in range(3):
            record_observation(db, ActivityObservation(
                mac="AA:BB:CC:DD:EE:FF", seconds=40, hostname="youtube.com",
            ), now_ts=now_ts)
        row = db.execute(
            "SELECT seconds, bytes_in, bytes_out FROM category_activity"
        ).fetchone()
        assert row[0] == 60  # capped
        # Bytes should NOT cap; they're cumulative
        # (bytes_in is 0 in this test but the behaviour matters for byte-delta connectors)

    def test_bytes_accumulate_across_reemits(self, db):
        now_ts = 60 * 300
        for _ in range(3):
            record_observation(db, ActivityObservation(
                mac="AA:BB:CC:DD:EE:FF", seconds=30, hostname="youtube.com", bytes_in=1000,
            ), now_ts=now_ts)
        row = db.execute(
            "SELECT seconds, bytes_in FROM category_activity"
        ).fetchone()
        assert row == (60, 3000)

    def test_mac_normalized_uppercase(self, db):
        record_observation(db, ActivityObservation(
            mac="aa:bb:cc:dd:ee:ff", seconds=60, hostname="youtube.com",
        ), now_ts=60 * 400)
        row = db.execute("SELECT mac FROM category_activity").fetchone()
        assert row[0] == "AA:BB:CC:DD:EE:FF"

    def test_pre_filled_category_wins(self, db):
        """If a connector did its own classification, we trust it."""
        record_observation(db, ActivityObservation(
            mac="AA:BB:CC:DD:EE:FF", seconds=60, hostname="unclassifiable.example",
            category="youtube",
        ), now_ts=60 * 500)
        row = db.execute("SELECT category FROM category_activity").fetchone()
        assert row == ("youtube",)


class TestAggregate:
    def _seed(self, db, macs_cats_minutes, start_bucket=1_000_000):
        """macs_cats_minutes = [(mac, category, minutes_of_activity_seconds_each)]"""
        for mac, cat, mins in macs_cats_minutes:
            for i in range(mins):
                record_observation(db, ActivityObservation(
                    mac=mac, seconds=60, category=cat, hostname="placeholder",
                ), now_ts=(start_bucket + i) * 60)

    def test_minutes_by_category(self, db):
        self._seed(db, [
            ("AA:BB:CC:DD:EE:F1", "youtube", 30),
            ("AA:BB:CC:DD:EE:F1", "crunchyroll", 15),
            ("AA:BB:CC:DD:EE:F2", "roblox", 10),
        ])
        # Query for both of Jordan's MACs, 1 day window
        totals = aggregate_minutes(
            db,
            macs=["AA:BB:CC:DD:EE:F1", "AA:BB:CC:DD:EE:F2"],
            window_seconds=86400,
            now_ts=(1_000_000 + 30) * 60 + 1,
        )
        assert totals == {"youtube": 30, "crunchyroll": 15, "roblox": 10}

    def test_minutes_by_group(self, db):
        self._seed(db, [
            ("AA:BB:CC:DD:EE:F1", "youtube", 30),
            ("AA:BB:CC:DD:EE:F1", "crunchyroll", 15),
            ("AA:BB:CC:DD:EE:F2", "roblox", 10),
        ])
        totals = aggregate_minutes(
            db,
            macs=["AA:BB:CC:DD:EE:F1", "AA:BB:CC:DD:EE:F2"],
            window_seconds=86400,
            now_ts=(1_000_000 + 30) * 60 + 1,
            by="group",
        )
        assert totals == {"video_streaming": 45, "gaming": 10}

    def test_window_filters_old_rows(self, db):
        self._seed(db, [("AA:BB:CC:DD:EE:F1", "youtube", 60)], start_bucket=1_000_000)
        # Query with a window that ends BEFORE the seeded data
        far_future = (1_000_000 + 10_000) * 60
        totals = aggregate_minutes(
            db,
            macs=["AA:BB:CC:DD:EE:F1"],
            window_seconds=3600,  # 1 hour window
            now_ts=far_future,
        )
        assert totals == {}


class TestDividedAttention:
    def test_single_category_not_divided(self, db):
        now_ts = 60 * 5000
        record_observation(db, ActivityObservation(
            mac="AA:BB:CC:DD:EE:F1", seconds=60, hostname="youtube.com",
        ), now_ts=now_ts)
        out = divided_attention_now(
            db,
            macs=["AA:BB:CC:DD:EE:F1", "AA:BB:CC:DD:EE:F2"],
            lookback_seconds=300,
            now_ts=now_ts + 60,
        )
        assert out == {"AA:BB:CC:DD:EE:F1": {"youtube"}}

    def test_two_macs_two_categories(self, db):
        """Jordan's phone on YouTube + TV on Crunchyroll → union has 2 categories."""
        now_ts = 60 * 6000
        record_observation(db, ActivityObservation(
            mac="PHONE:AA", seconds=60, hostname="youtube.com",
        ), now_ts=now_ts)
        record_observation(db, ActivityObservation(
            mac="TV:BB", seconds=60, hostname="crunchyroll.com",
        ), now_ts=now_ts)
        out = divided_attention_now(
            db,
            macs=["PHONE:AA", "TV:BB"],
            lookback_seconds=300,
            now_ts=now_ts + 30,
        )
        all_cats = set().union(*out.values())
        assert all_cats == {"youtube", "crunchyroll"}

    def test_member_total(self, db):
        now_ts = 60 * 7000
        for i in range(20):
            record_observation(db, ActivityObservation(
                mac="AA:BB:CC:DD:EE:F1", seconds=60, hostname="youtube.com",
            ), now_ts=(7000 + i) * 60)
        total = member_total_minutes(
            db, ["AA:BB:CC:DD:EE:F1"], window_seconds=86400, now_ts=(7000 + 21) * 60,
        )
        assert total == 20


# ── thresholds ────────────────────────────────────────────────────────────

class TestThresholds:
    LIMITS = {
        "video_streaming": {"daily_minutes": 180, "nudge_at": [60, 120], "hard_stop_at": 180},
        "gaming":          {"daily_minutes": 120, "nudge_at": [60, 90],  "hard_stop_at": 120},
        "social":          {"daily_minutes": 60,  "nudge_at": [30, 45],  "hard_stop_at": 60},
        "divided_attention": {"min_minutes_simultaneous": 30, "daily_warn_after_events": 2},
    }

    def test_under_nudge_is_ok(self):
        decisions = evaluate_thresholds("jordan", self.LIMITS, {"video_streaming": 45})
        assert decisions == []

    def test_first_nudge_fires(self):
        decisions = evaluate_thresholds("jordan", self.LIMITS, {"video_streaming": 61})
        assert len(decisions) == 1
        assert decisions[0].action == ThresholdAction.NUDGE
        assert decisions[0].group == "video_streaming"
        assert decisions[0].nudge_mark_crossed == 60

    def test_nudge_does_not_refire_same_mark(self):
        decisions = evaluate_thresholds(
            "jordan", self.LIMITS, {"video_streaming": 65},
            last_nudge_marks={"video_streaming": 60},
        )
        assert decisions == []

    def test_second_nudge_fires(self):
        decisions = evaluate_thresholds(
            "jordan", self.LIMITS, {"video_streaming": 121},
            last_nudge_marks={"video_streaming": 60},
        )
        assert len(decisions) == 1
        assert decisions[0].nudge_mark_crossed == 120

    def test_hard_stop_overrides_nudge(self):
        decisions = evaluate_thresholds(
            "jordan", self.LIMITS, {"video_streaming": 181},
            last_nudge_marks={"video_streaming": 120},
        )
        assert len(decisions) == 1
        assert decisions[0].action == ThresholdAction.HARD_STOP

    def test_multiple_groups_fire_independently(self):
        decisions = evaluate_thresholds(
            "jordan", self.LIMITS,
            {"video_streaming": 65, "gaming": 95, "social": 20},
        )
        actions = {(d.group, d.action) for d in decisions}
        assert ("video_streaming", ThresholdAction.NUDGE) in actions
        assert ("gaming", ThresholdAction.NUDGE) in actions

    def test_divided_attention_under_overlap_suppressed(self):
        decision = divided_attention_decision(
            "jordan", self.LIMITS,
            groups_active_now={"video_streaming", "gaming"},
            minutes_divided_today=15,
            events_today=0,
        )
        assert decision is None

    def test_divided_attention_logs_but_no_escalate(self):
        decision = divided_attention_decision(
            "jordan", self.LIMITS,
            groups_active_now={"video_streaming", "gaming"},
            minutes_divided_today=45,
            events_today=0,
        )
        assert decision is not None
        assert decision.action == ThresholdAction.DIVIDED_ATTENTION
        assert "gaming" in decision.message

    def test_divided_attention_single_group_silent(self):
        decision = divided_attention_decision(
            "jordan", self.LIMITS,
            groups_active_now={"video_streaming"},
            minutes_divided_today=60,
            events_today=0,
        )
        assert decision is None


# ── connectors ────────────────────────────────────────────────────────────

class TestNullConnector:
    def test_emits_preloaded_once(self):
        obs = [
            ActivityObservation(mac="AA:...", seconds=60, hostname="youtube.com"),
        ]
        conn = NullConnector(preloaded=obs)
        first = asyncio.run(conn.observe())
        assert list(first) == obs
        second = asyncio.run(conn.observe())
        assert list(second) == []

    def test_empty_by_default(self):
        conn = NullConnector()
        assert list(asyncio.run(conn.observe())) == []

    def test_has_connector_id(self):
        assert NullConnector().connector_id == "null"
