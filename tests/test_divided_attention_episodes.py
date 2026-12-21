"""Divided attention is counted and announced per EPISODE, not per tick.

The scar (2026-12-11): the engine asked "are two entertainment groups active
right now?" on every activity tick (about every 70 s), and every yes was sent
to the parents as a new "event" and added 1 to the day's counter. The counter
was printed in the text ("41th divided-attention event today"), so no two
notes were alike and Force Flow's repeat suppression never matched. One child
with a game and a chat open produced 662 parent notices in 26 days, 162 of
them in one afternoon. They used up the pager's shared hourly phone budget in
about 12 minutes, and for the rest of each hour other senders' warnings
(swap, drift, the firewall alarm) fell to the dashboard.

The rule these tests pin:

* an episode is one continuous stretch of overlap. A pause shorter than
  ``episode_gap_minutes`` (default 15) does not end it;
* an episode is ONE event: the day's counter moves once, when it opens;
* the parents get one notice when it opens, then one reminder every
  ``remind_every_minutes`` (default 60) while it lasts.

The first half drives the pure step function over a timeline. The second half
runs the REAL _evaluate_and_dispatch_activity on real sqlite; the only mock is
the notify boundary.
"""
from __future__ import annotations

import sqlite3
import time
from dataclasses import replace
from datetime import datetime
from unittest.mock import AsyncMock

import aiohttp
import pytest

from activity.thresholds import (
    DividedAttentionEpisode,
    ThresholdAction,
    divided_attention_step,
    ordinal,
)

LIMITS = {
    "divided_attention": {"min_minutes_simultaneous": 30, "daily_warn_after_events": 2},
}
BOTH = {"gaming", "social"}
T0 = 1_797_000_000.0  # any fixed instant; the step function never reads a clock
TICK = 70             # seconds between activity ticks in production


def _walk(ticks, limits=LIMITS, events=0, episode=None):
    """Feed (seconds_from_T0, groups, minutes_today) ticks through the step
    function the way the engine does. Returns (notices, events, episode) where
    notices is a list of (seconds_from_T0, decision)."""
    notices = []
    for at, groups, minutes in ticks:
        step = divided_attention_step(
            "jordan", limits, groups, minutes, events, episode, T0 + at)
        if step.decision is not None:
            notices.append((at, step.decision))
        if step.new_episode:
            events += 1
        episode = step.episode
    return notices, events, episode


def _steady(start, end, groups=BOTH, minutes=45):
    return [(t, groups, minutes) for t in range(start, end, TICK)]


def _walk_with_outage(ticks, down_from, down_until, limits=LIMITS):
    """Like _walk, but Force Flow takes no notice between the two instants:
    the caller then keeps step.episode_if_unsent and counts nothing, exactly
    as the engine does. Returns (delivered, refused, events)."""
    delivered, refused, events, episode = [], [], 0, None
    for at, groups, minutes in ticks:
        step = divided_attention_step(
            "jordan", limits, groups, minutes, events, episode, T0 + at)
        down = down_from <= at < down_until
        if step.decision is not None:
            (refused if down else delivered).append((at, step))
        if step.decision is not None and down:
            episode = step.episode_if_unsent
            continue
        episode = step.episode
        if step.new_episode:
            events += 1
    return delivered, refused, events


# ── the step function ────────────────────────────────────────────────────

class TestOneEpisodeOneEvent:
    def test_first_qualifying_tick_opens_an_episode_and_notifies(self):
        step = divided_attention_step("jordan", LIMITS, BOTH, 45, 0, None, T0)
        assert step.new_episode is True
        assert step.decision is not None
        assert step.decision.action == ThresholdAction.DIVIDED_ATTENTION
        assert step.decision.group == "divided_attention"
        assert step.decision.current_minutes == 45
        assert step.episode == DividedAttentionEpisode(
            started=T0, last_active=T0, last_notified=T0)

    def test_the_next_tick_says_nothing_and_counts_nothing(self):
        first = divided_attention_step("jordan", LIMITS, BOTH, 45, 0, None, T0)
        second = divided_attention_step(
            "jordan", LIMITS, BOTH, 46, 1, first.episode, T0 + TICK)
        assert second.decision is None
        assert second.new_episode is False
        assert second.episode == replace(first.episode, last_active=T0 + TICK)

    def test_fifty_nine_minutes_of_ticks_is_one_notice_and_one_event(self):
        notices, events, episode = _walk(_steady(0, 59 * 60))
        assert [at for at, _ in notices] == [0]
        assert events == 1
        assert episode is not None and episode.started == T0

    def test_the_afternoon_that_sent_162_notices_now_sends_five(self):
        # 2026-12-06 14:26 -> 18:31: 4 h 05 min of unbroken overlap.
        notices, events, _ = _walk(_steady(0, 4 * 3600 + 5 * 60))
        assert len(notices) == 5          # the opening notice + 4 hourly reminders
        assert events == 1                # and it is ONE event


class TestReminders:
    def test_a_reminder_comes_one_hour_after_the_last_notice(self):
        notices, events, _ = _walk(_steady(0, 2 * 3600 + 5 * 60))
        times = [at for at, _ in notices]
        assert times[0] == 0
        assert len(times) == 3
        # Ticks are 70 s apart, so each reminder lands on the first tick at or
        # after the hour, and the next hour is measured from THAT notice.
        assert 3600 <= times[1] < 3600 + TICK
        assert 3600 <= times[2] - times[1] < 3600 + TICK
        assert events == 1

    def test_a_reminder_is_not_a_new_event(self):
        opened = divided_attention_step("jordan", LIMITS, BOTH, 45, 0, None, T0)
        watched = replace(opened.episode, last_active=T0 + 3600 - TICK)   # ticks kept coming
        later = divided_attention_step(
            "jordan", LIMITS, BOTH, 105, 1, watched, T0 + 3600)
        assert later.decision is not None
        assert later.new_episode is False
        assert later.episode == DividedAttentionEpisode(
            started=T0, last_active=T0 + 3600, last_notified=T0 + 3600)

    def test_reminders_can_be_switched_off(self):
        limits = {"divided_attention": {"remind_every_minutes": 0}}
        notices, events, _ = _walk(_steady(0, 6 * 3600), limits=limits)
        assert len(notices) == 1
        assert events == 1

    def test_the_reminder_interval_is_configurable(self):
        limits = {"divided_attention": {"remind_every_minutes": 30}}
        notices, _, _ = _walk(_steady(0, 2 * 3600 + 5 * 60), limits=limits)
        assert len(notices) == 5          # 0, 30, 60, 90, 120 min


class TestWhereAnEpisodeEnds:
    def test_a_short_pause_does_not_end_it(self):
        ticks = (_steady(0, 20 * 60)
                 + [(t, {"gaming"}, 45) for t in range(20 * 60, 30 * 60, TICK)]  # 10 min pause
                 + _steady(30 * 60, 50 * 60))
        notices, events, _ = _walk(ticks)
        assert len(notices) == 1
        assert events == 1

    def test_a_pause_of_the_full_gap_ends_it_and_the_next_overlap_is_a_new_event(self):
        ticks = (_steady(0, 20 * 60)
                 + [(t, {"gaming"}, 45) for t in range(20 * 60, 40 * 60, TICK)]  # 20 min pause
                 + _steady(40 * 60, 50 * 60))
        notices, events, _ = _walk(ticks)
        assert len(notices) == 2
        assert events == 2

    def test_the_gap_is_measured_from_the_last_active_tick(self):
        opened = divided_attention_step("jordan", LIMITS, BOTH, 45, 0, None, T0)
        # 14 min 59 s after the last active tick: still the same episode.
        inside = divided_attention_step(
            "jordan", LIMITS, set(), 45, 1, opened.episode, T0 + 15 * 60 - 1)
        assert inside.episode == opened.episode
        # 15 min: over.
        over = divided_attention_step(
            "jordan", LIMITS, set(), 45, 1, opened.episode, T0 + 15 * 60)
        assert over.episode is None
        assert over.decision is None and over.new_episode is False

    def test_a_stale_episode_is_not_resumed_when_no_tick_saw_the_pause(self):
        # The engine may skip a member for a while (no MACs, an exception in an
        # earlier step). An episode last seen 3 h ago must not swallow a new one.
        opened = divided_attention_step("jordan", LIMITS, BOTH, 45, 0, None, T0)
        later = divided_attention_step(
            "jordan", LIMITS, BOTH, 90, 1, opened.episode, T0 + 3 * 3600)
        assert later.new_episode is True
        assert later.decision is not None
        assert later.episode.started == T0 + 3 * 3600

    def test_the_gap_is_configurable(self):
        limits = {"divided_attention": {"episode_gap_minutes": 5}}
        ticks = (_steady(0, 10 * 60)
                 + [(t, set(), 45) for t in range(10 * 60, 17 * 60, TICK)]      # 7 min pause
                 + _steady(17 * 60, 25 * 60))
        notices, events, _ = _walk(ticks, limits=limits)
        assert len(notices) == 2 and events == 2

    def test_a_gap_shorter_than_the_tick_does_not_reopen_the_episode_every_tick(self):
        # The flood this module exists to prevent: with a 1 min gap and 70 s
        # ticks, "last seen longer ago than the gap" is true on EVERY tick.
        limits = {"divided_attention": {"episode_gap_minutes": 1}}
        notices, events, _ = _walk(_steady(0, 59 * 60), limits=limits)
        assert len(notices) == 1 and events == 1
        limits = {"divided_attention": {"episode_gap_minutes": 0}}
        notices, events, _ = _walk(_steady(0, 59 * 60), limits=limits)
        assert len(notices) == 1 and events == 1

    def test_a_pause_does_not_reset_the_reminder_clock(self):
        # Overlap for 50 min, a 10 min pause, overlap again: the reminder is due
        # 60 min after the opening notice, not 60 min after the pause.
        ticks = (_steady(0, 50 * 60)
                 + [(t, {"social"}, 80) for t in range(50 * 60, 60 * 60, TICK)]
                 + _steady(60 * 60, 70 * 60, minutes=80))
        notices, events, _ = _walk(ticks)
        assert len(notices) == 2 and events == 1
        assert 3600 <= notices[1][0] < 3600 + TICK


class TestWhatDoesNotCount:
    def test_under_the_minimum_overlap_nothing_opens(self):
        step = divided_attention_step("jordan", LIMITS, BOTH, 29, 0, None, T0)
        assert step.decision is None and step.episode is None
        assert step.new_episode is False

    def test_a_single_group_opens_nothing(self):
        step = divided_attention_step("jordan", LIMITS, {"gaming"}, 300, 0, None, T0)
        assert step.decision is None and step.episode is None

    def test_no_limits_means_the_defaults(self):
        step = divided_attention_step("jordan", {}, BOTH, 30, 0, None, T0)
        assert step.new_episode is True          # default minimum is 30 min
        step = divided_attention_step("jordan", None, BOTH, 29, 0, None, T0)
        assert step.new_episode is False

    def test_negative_settings_are_read_as_zero(self):
        limits = {"divided_attention": {"episode_gap_minutes": -5, "remind_every_minutes": -1}}
        opened = divided_attention_step("jordan", limits, BOTH, 45, 0, None, T0)
        # gap 0: the first tick without overlap ends the episode
        ended = divided_attention_step("jordan", limits, set(), 45, 1, opened.episode, T0 + TICK)
        assert ended.episode is None
        # reminders off
        notices, _, _ = _walk(_steady(0, 3 * 3600), limits=limits)
        assert len(notices) == 1


class TestANoticeThatCouldNotBeHandedOver:
    def test_an_opening_that_was_refused_leaves_nothing_open(self):
        step = divided_attention_step("jordan", LIMITS, BOTH, 45, 0, None, T0)
        assert step.new_episode is True
        assert step.episode is not None
        assert step.episode_if_unsent is None

    def test_a_refused_reminder_keeps_the_episode_seen_and_the_reminder_due(self):
        ep = DividedAttentionEpisode(T0, T0 + 3570, T0)
        step = divided_attention_step("jordan", LIMITS, BOTH, 90, 1, ep, T0 + 3640)
        assert step.decision is not None and step.new_episode is False
        assert step.episode == DividedAttentionEpisode(T0, T0 + 3640, T0 + 3640)
        assert step.episode_if_unsent == DividedAttentionEpisode(T0, T0 + 3640, T0)

    def test_a_tick_without_a_notice_keeps_the_same_thing_either_way(self):
        ep = DividedAttentionEpisode(T0, T0, T0)
        quiet = divided_attention_step("jordan", LIMITS, BOTH, 45, 1, ep, T0 + 70)
        assert quiet.decision is None and quiet.episode_if_unsent == quiet.episode
        paused = divided_attention_step("jordan", LIMITS, {"gaming"}, 45, 1, ep, T0 + 70)
        assert paused.decision is None and paused.episode_if_unsent == paused.episode == ep

    def test_force_flow_down_for_20_minutes_does_not_make_a_second_episode(self):
        # The reminder at one hour falls in an outage that lasts longer than
        # the unseen limit (15 min). It is retried on every tick, goes out once
        # when Force Flow is back, and it is still the SAME episode.
        delivered, refused, events = _walk_with_outage(
            _steady(0, 2 * 3600), down_from=3600, down_until=3600 + 20 * 60)
        assert events == 1
        assert len(refused) >= 15                         # one try per tick while it was down
        assert all(not step.new_episode for _, step in refused)
        assert [(at, step.new_episode) for at, step in delivered] == [(0, True), (4830, False)]
        assert "80 min in a row" in delivered[1][1].decision.message

    def test_an_opening_refused_for_a_while_is_counted_once_when_it_gets_through(self):
        delivered, refused, events = _walk_with_outage(
            _steady(0, 1800), down_from=0, down_until=600)
        assert events == 1
        assert len(refused) == 9 and all(step.new_episode for _, step in refused)
        assert [at for at, _ in delivered] == [630]


class TestDefaults:
    """With no divided_attention block at all."""

    def test_29_minutes_of_overlap_is_not_enough_and_30_is(self):
        assert divided_attention_step("jordan", {}, BOTH, 29, 0, None, T0).decision is None
        assert divided_attention_step("jordan", {}, BOTH, 30, 0, None, T0).new_episode is True

    def test_the_third_episode_of_a_day_says_so(self):
        second = divided_attention_step("jordan", {}, BOTH, 45, 1, None, T0).decision.message
        third = divided_attention_step("jordan", {}, BOTH, 45, 2, None, T0).decision.message
        assert "time today," not in second
        assert third.startswith("jordan: 3rd time today, ")


BAD_VALUES = [None, "", "abc", "15.5", [], {}, True, False, float("nan"), float("inf")]


class TestASettingThatIsNotANumber:
    """These settings are read on the tick that carries every child's hard
    stops. A null or a typo in one of them must fall back to the default, never
    raise."""

    @pytest.mark.parametrize("key", [
        "min_minutes_simultaneous", "daily_warn_after_events",
        "episode_gap_minutes", "remind_every_minutes"])
    @pytest.mark.parametrize("bad", BAD_VALUES, ids=repr)
    def test_it_behaves_as_if_the_setting_were_absent(self, key, bad):
        ep_reminder_due = DividedAttentionEpisode(T0, T0 + 3530, T0)
        ep_paused = DividedAttentionEpisode(T0, T0, T0)
        probes = [
            (BOTH, 45, 0, None, T0),                          # opens
            (BOTH, 29, 0, None, T0),                          # under the default 30 min
            (BOTH, 45, 2, None, T0),                          # default count of 2 reached
            (BOTH, 90, 1, ep_reminder_due, T0 + 3600),        # default 60 min reminder
            (BOTH, 90, 1, ep_reminder_due, T0 + 3590),        # not yet
            ({"gaming"}, 45, 1, ep_paused, T0 + 15 * 60),     # default 15 min gap ends it
            ({"gaming"}, 45, 1, ep_paused, T0 + 15 * 60 - 1), # not yet
        ]
        for groups, minutes, events, episode, now in probes:
            got = divided_attention_step(
                "jordan", {"divided_attention": {key: bad}}, groups, minutes, events, episode, now)
            want = divided_attention_step("jordan", {}, groups, minutes, events, episode, now)
            assert got == want, (key, bad, groups, minutes, events, now)

    @pytest.mark.parametrize("block", [None, "yes", 30, [], True], ids=repr)
    def test_a_divided_attention_block_that_is_not_a_mapping(self, block):
        got = divided_attention_step("jordan", {"divided_attention": block}, BOTH, 45, 0, None, T0)
        assert got == divided_attention_step("jordan", {}, BOTH, 45, 0, None, T0)
        assert got.new_episode is True

    @pytest.mark.parametrize("limits", [None, [], "x"], ids=repr)
    def test_limits_that_are_not_a_mapping(self, limits):
        assert divided_attention_step("jordan", limits, BOTH, 45, 0, None, T0).new_episode is True

    def test_a_number_written_as_text_still_counts(self):
        step = divided_attention_step(
            "jordan", {"divided_attention": {"min_minutes_simultaneous": "50"}}, BOTH, 45, 0, None, T0)
        assert step.decision is None


class TestWording:
    def test_the_first_episodes_of_the_day_are_stated_plainly(self):
        step = divided_attention_step("jordan", LIMITS, BOTH, 45, 0, None, T0)
        assert step.decision.message == "jordan: gaming + social at the same time (45 min today)"
        step = divided_attention_step("jordan", LIMITS, BOTH, 45, 1, None, T0)
        assert step.decision.message == "jordan: gaming + social at the same time (45 min today)"

    def test_past_the_daily_count_the_notice_says_which_time_it_is(self):
        # daily_warn_after_events: 2 -> the 3rd episode of the day is the first to say so.
        step = divided_attention_step("jordan", LIMITS, BOTH, 57, 2, None, T0)
        assert step.decision.message == (
            "jordan: 3rd time today, gaming + social at the same time (57 min today)")

    def test_group_names_are_sorted_and_read_as_words(self):
        step = divided_attention_step(
            "jordan", LIMITS, {"video_streaming", "social", "gaming"}, 45, 0, None, T0)
        assert "gaming + social + video streaming at the same time" in step.decision.message

    def test_a_reminder_says_how_long_this_episode_has_lasted(self):
        opened = divided_attention_step("jordan", LIMITS, BOTH, 45, 0, None, T0)
        watched = replace(opened.episode, last_active=T0 + 61 * 60 - TICK)
        later = divided_attention_step(
            "jordan", LIMITS, BOTH, 106, 1, watched, T0 + 61 * 60)
        assert later.decision.message == (
            "jordan: still gaming + social at the same time, 61 min in a row (106 min today)")

    def test_the_second_reminder_counts_from_the_start_of_the_episode(self):
        notices, _, _ = _walk(_steady(0, 2 * 3600 + 5 * 60))
        assert "60 min in a row" in notices[1][1].message      # the tick at 3640 s
        assert "121 min in a row" in notices[2][1].message     # the tick at 7280 s, not "60" again

    def test_no_notice_carries_a_per_tick_counter(self):
        # The old text changed on every tick, which is what defeated the pager's
        # repeat suppression. Two openings with the same facts read the same.
        a = divided_attention_step("jordan", LIMITS, BOTH, 45, 0, None, T0)
        b = divided_attention_step("jordan", LIMITS, BOTH, 45, 0, None, T0 + 999)
        assert a.decision.message == b.decision.message

    @pytest.mark.parametrize("n,word", [
        (1, "1st"), (2, "2nd"), (3, "3rd"), (4, "4th"), (10, "10th"),
        (11, "11th"), (12, "12th"), (13, "13th"), (21, "21st"), (22, "22nd"),
        (23, "23rd"), (41, "41st"), (101, "101st"), (111, "111th"), (112, "112th"),
    ])
    def test_ordinals(self, n, word):
        assert ordinal(n) == word


# ── the real engine path ─────────────────────────────────────────────────

JORDAN_PHONE = "AA:BB:CC:DD:EE:01"


def _seed(st, category, minutes, mac=JORDAN_PHONE, active_now=True):
    """`minutes` of activity for `category` today, the last of it right now.

    The totals are seeded FORWARD from local midnight (see the scar in
    test_content_caps_shadow.py: seeding backwards from now puts rows in
    yesterday during the first hour of a day). One more row at the current
    minute makes the category "active in the last 5 minutes" at any time of day.
    """
    db = sqlite3.connect(str(st.DB_PATH))
    try:
        base = int(datetime.now().replace(hour=0, minute=0, second=0,
                                          microsecond=0).timestamp() // 60)
        buckets = [base + i for i in range(minutes)]
        if active_now:
            buckets.append(int(time.time() // 60))
        db.executemany(
            "INSERT OR REPLACE INTO category_activity "
            "(minute_bucket, mac, category, seconds, bytes_in, bytes_out, source) "
            "VALUES (?,?,?,?,?,?,?)",
            [(b, mac, category, 60, 0, 0, "firewalla-flow") for b in set(buckets)])
        db.commit()
    finally:
        db.close()


def _stop(st, category, mac=JORDAN_PHONE):
    """Make `category` not active in the last 5 minutes, keeping the day's total."""
    db = sqlite3.connect(str(st.DB_PATH))
    try:
        db.execute(
            "DELETE FROM category_activity WHERE mac=? AND category=? AND minute_bucket >= ?",
            (mac, category, int(time.time() // 60) - 6))
        db.commit()
    finally:
        db.close()


def _engine(st, monkeypatch):
    st._config["family"]["jordan"]["activity_limits"] = dict(LIMITS)
    notify = AsyncMock()
    monkeypatch.setattr(st, "_notify_parents", notify)
    monkeypatch.setattr(st, "_block_services", AsyncMock(return_value={"ok": True}))
    monkeypatch.setattr(st, "_send_imessage_to", AsyncMock())
    monkeypatch.setattr(st, "_sonos_warning", AsyncMock())
    today = datetime.now().strftime("%Y-%m-%d")
    st._activity_reset_state_for(today)
    return notify, today


def _divided_notices(notify):
    return [c for c in notify.call_args_list if c.args[1].startswith("Divided attention")]


async def _tick(st, times=1):
    async with aiohttp.ClientSession() as session:
        for _ in range(times):
            summary = await st._evaluate_and_dispatch_activity(session)
    return summary


async def test_engine_twenty_ticks_of_overlap_send_one_notice(patched_module, monkeypatch):
    st = patched_module
    notify, today = _engine(st, monkeypatch)
    assert st._activity_group_for("roblox") == "gaming"
    assert st._activity_group_for("tiktok") == "social"
    _seed(st, "roblox", 40)
    _seed(st, "tiktok", 35)

    await _tick(st, times=20)

    sent = _divided_notices(notify)
    assert len(sent) == 1, [c.args for c in sent]
    assert sent[0].args[1] == "Divided attention: Jordan"
    assert sent[0].args[2].startswith("jordan: gaming + social at the same time (")
    assert sent[0].kwargs.get("severity") == "warn"
    assert st._activity_divided_events[today] == {"jordan": 1}
    assert "jordan" in st._activity_divided_episode


async def test_engine_summary_lists_the_notice_only_on_the_tick_that_sent_it(patched_module, monkeypatch):
    st = patched_module
    _engine(st, monkeypatch)
    _seed(st, "roblox", 40)
    _seed(st, "tiktok", 35)

    first = await _tick(st)
    second = await _tick(st)

    assert [d["action"] for d in first["jordan"]] == ["divided_attention"]
    assert second["jordan"] == []


async def test_engine_reminds_after_an_hour_without_counting_a_new_event(patched_module, monkeypatch):
    st = patched_module
    notify, today = _engine(st, monkeypatch)
    _seed(st, "roblox", 40)
    _seed(st, "tiktok", 35)
    await _tick(st, times=3)
    # One hour passes with the overlap still on.
    ep = st._activity_divided_episode["jordan"]
    st._activity_divided_episode["jordan"] = replace(
        ep, started=ep.started - 3601, last_notified=ep.last_notified - 3601)

    await _tick(st, times=3)

    sent = _divided_notices(notify)
    assert len(sent) == 2
    assert sent[1].args[2].startswith("jordan: still gaming + social at the same time, 60 min in a row")
    assert st._activity_divided_events[today] == {"jordan": 1}


async def test_engine_a_new_overlap_after_the_gap_is_a_second_event(patched_module, monkeypatch):
    st = patched_module
    notify, today = _engine(st, monkeypatch)
    _seed(st, "roblox", 40)
    _seed(st, "tiktok", 35)
    await _tick(st, times=3)
    # The chat app goes quiet: the episode stays open inside the gap...
    _stop(st, "tiktok")
    await _tick(st)
    assert "jordan" in st._activity_divided_episode
    # ...and closes once the gap has passed.
    ep = st._activity_divided_episode["jordan"]
    st._activity_divided_episode["jordan"] = replace(ep, last_active=ep.last_active - 15 * 60)
    await _tick(st)
    assert "jordan" not in st._activity_divided_episode
    assert len(_divided_notices(notify)) == 1

    _seed(st, "tiktok", 35)          # back on both
    await _tick(st, times=3)

    assert len(_divided_notices(notify)) == 2
    assert st._activity_divided_events[today] == {"jordan": 2}


async def test_engine_third_episode_of_the_day_says_so(patched_module, monkeypatch):
    st = patched_module
    notify, today = _engine(st, monkeypatch)
    st._activity_divided_events[today]["jordan"] = 2
    _seed(st, "roblox", 40)
    _seed(st, "tiktok", 35)

    await _tick(st, times=2)

    sent = _divided_notices(notify)
    assert len(sent) == 1
    assert sent[0].args[2].startswith("jordan: 3rd time today, gaming + social at the same time (")
    assert st._activity_divided_events[today] == {"jordan": 3}


async def test_engine_a_notice_force_flow_never_took_is_tried_again(patched_module, monkeypatch):
    st = patched_module
    notify, today = _engine(st, monkeypatch)
    # What the real _notify_parents returns when Force Flow is down or
    # restarting: it logs and returns False. It never raises.
    notify.return_value = False
    _seed(st, "roblox", 40)
    _seed(st, "tiktok", 35)

    await _tick(st, times=2)
    # Nothing was announced, so nothing is remembered as announced, and each
    # tick asks again.
    assert len(_divided_notices(notify)) == 2
    assert st._activity_divided_events[today] == {}
    assert st._activity_divided_episode == {}

    notify.return_value = True
    await _tick(st, times=3)
    assert len(_divided_notices(notify)) == 3      # two refused tries + the one that went out
    assert st._activity_divided_events[today] == {"jordan": 1}
    assert "jordan" in st._activity_divided_episode


async def test_engine_a_reminder_force_flow_never_took_is_tried_again(patched_module, monkeypatch):
    st = patched_module
    notify, today = _engine(st, monkeypatch)
    _seed(st, "roblox", 40)
    _seed(st, "tiktok", 35)
    await _tick(st)
    ep = st._activity_divided_episode["jordan"]
    st._activity_divided_episode["jordan"] = replace(
        ep, started=ep.started - 3601, last_notified=ep.last_notified - 3601)

    notify.return_value = False
    await _tick(st, times=2)
    assert len(_divided_notices(notify)) == 3      # the opening + two refused reminders
    notify.return_value = True
    await _tick(st, times=2)
    assert len(_divided_notices(notify)) == 4      # the reminder went out once, then quiet
    assert st._activity_divided_events[today] == {"jordan": 1}


async def test_engine_a_refused_notice_does_not_disturb_the_nudges(patched_module, monkeypatch):
    # The notice is the last thing dispatched on a tick. Refusing it must not
    # lose the nudge mark recorded on the same tick (the nudge would be spoken
    # again 70 s later).
    st = patched_module
    notify, today = _engine(st, monkeypatch)
    st._config["family"]["jordan"]["activity_limits"]["gaming"] = {
        "daily_minutes": 120, "nudge_at": [30], "hard_stop_at": 120}
    notify.return_value = False
    _seed(st, "roblox", 40)
    _seed(st, "tiktok", 35)

    first = await _tick(st)
    second = await _tick(st)

    assert [d["action"] for d in first["jordan"]] == ["nudge", "divided_attention"]
    assert st._activity_nudge_marks[today]["jordan"] == {"gaming": 30}
    assert [d["action"] for d in second["jordan"]] == ["divided_attention"]   # no second nudge


async def test_engine_an_episode_that_runs_past_midnight_is_not_announced_again(patched_module, monkeypatch):
    st = patched_module
    notify, today = _engine(st, monkeypatch)
    _seed(st, "roblox", 40)
    _seed(st, "tiktok", 35)
    await _tick(st)
    assert st._activity_divided_events[today] == {"jordan": 1}

    # Midnight: every per-day counter is evicted. (The next tick evicts this
    # made-up day in turn, which leaves the real day empty: a new day.)
    st._activity_reset_state_for("2099-01-01")
    assert st._activity_divided_events == {"2099-01-01": {}}
    assert "jordan" in st._activity_divided_episode      # the episode is not per day

    await _tick(st, times=3)

    assert len(_divided_notices(notify)) == 1            # still the one from before midnight
    assert st._activity_divided_events[today] == {}      # counted on the day it began, not again


async def test_engine_a_refused_reminder_still_records_that_the_overlap_was_seen(patched_module, monkeypatch):
    # Force Flow down for longer than the unseen limit while an episode lasts:
    # the episode must stay ONE episode. So a refused reminder moves
    # last_active forward and leaves the reminder due.
    st = patched_module
    notify, today = _engine(st, monkeypatch)
    _seed(st, "roblox", 40)
    _seed(st, "tiktok", 35)
    await _tick(st)
    ep = st._activity_divided_episode["jordan"]
    aged = replace(ep, started=ep.started - 3700, last_active=ep.last_active - 70,
                   last_notified=ep.last_notified - 3700)
    st._activity_divided_episode["jordan"] = aged

    notify.return_value = False
    await _tick(st)

    kept = st._activity_divided_episode["jordan"]
    assert kept.started == aged.started
    assert kept.last_notified == aged.last_notified      # the reminder is still due
    assert kept.last_active > aged.last_active + 60      # but the overlap was seen just now
    assert st._activity_divided_events[today] == {"jordan": 1}


class _Req:
    def __init__(self, query):
        self.query = query
        self.remote = "127.0.0.1"
        self.headers = {}


async def test_dry_run_previews_without_touching_the_episode(patched_module, monkeypatch):
    import json
    st = patched_module
    notify, today = _engine(st, monkeypatch)
    _seed(st, "roblox", 40)
    _seed(st, "tiktok", 35)

    resp = await st.handle_screen_activity_evaluate(_Req({"dry_run": "1"}))
    body = json.loads(resp.body)
    assert body["dry_run"] is True
    assert [d["action"] for d in body["by_member"]["jordan"]] == ["divided_attention"]
    # A preview announces nothing and remembers nothing.
    assert _divided_notices(notify) == []
    assert st._activity_divided_events[today] == {}
    assert st._activity_divided_episode == {}

    # Once the real tick has announced it, the preview stops listing it.
    await _tick(st)
    resp = await st.handle_screen_activity_evaluate(_Req({"dry_run": "1"}))
    assert json.loads(resp.body)["by_member"]["jordan"] == []
