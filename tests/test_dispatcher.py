"""Unit tests for activity.dispatcher.

Everything is pure: a list of ThresholdDecisions in, three injected callables,
one async call, one list of dispatched decisions out.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from activity import (  # noqa: E402
    ThresholdAction,
    ThresholdDecision,
    dispatch_decisions,
)


def _make_decision(action, member="jordan", group="video_streaming", mins=0, limit=None, mark=None):
    return ThresholdDecision(
        action=action,
        member=member,
        group=group,
        current_minutes=mins,
        limit_minutes=limit,
        nudge_mark_crossed=mark,
        message=f"{member}:{group}:{mins}",
    )


class _Recorder:
    def __init__(self, name):
        self.name = name
        self.calls: list[ThresholdDecision] = []

    async def __call__(self, d):
        self.calls.append(d)


class TestDispatchDecisions:
    def test_empty_list(self):
        result = asyncio.run(dispatch_decisions([]))
        assert result == []

    def test_ok_action_skipped(self):
        nudge, hard, div = _Recorder("n"), _Recorder("h"), _Recorder("d")
        ok = _make_decision(ThresholdAction.OK)
        result = asyncio.run(dispatch_decisions(
            [ok], on_nudge=nudge, on_hard_stop=hard, on_divided_attention=div,
        ))
        assert result == []
        assert nudge.calls == [] and hard.calls == [] and div.calls == []

    def test_nudge_routed_to_nudge_handler(self):
        nudge = _Recorder("nudge")
        d = _make_decision(ThresholdAction.NUDGE, mins=61, mark=60)
        result = asyncio.run(dispatch_decisions([d], on_nudge=nudge))
        assert result == [d]
        assert nudge.calls == [d]

    def test_hard_stop_routed(self):
        hard = _Recorder("hard")
        d = _make_decision(ThresholdAction.HARD_STOP, mins=181, limit=180)
        result = asyncio.run(dispatch_decisions([d], on_hard_stop=hard))
        assert result == [d]
        assert hard.calls == [d]

    def test_divided_attention_routed(self):
        div = _Recorder("div")
        d = _make_decision(ThresholdAction.DIVIDED_ATTENTION, mins=30, limit=30,
                          group="divided_attention")
        result = asyncio.run(dispatch_decisions([d], on_divided_attention=div))
        assert result == [d]
        assert div.calls == [d]

    def test_mixed_batch_routed_correctly(self):
        nudge, hard, div = _Recorder("n"), _Recorder("h"), _Recorder("d")
        decisions = [
            _make_decision(ThresholdAction.NUDGE, group="video_streaming", mins=60, mark=60),
            _make_decision(ThresholdAction.NUDGE, group="gaming", mins=60, mark=60),
            _make_decision(ThresholdAction.HARD_STOP, group="social", mins=60, limit=60),
            _make_decision(ThresholdAction.OK, group="audio"),  # skipped
            _make_decision(ThresholdAction.DIVIDED_ATTENTION, group="divided_attention", mins=30),
        ]
        result = asyncio.run(dispatch_decisions(
            decisions, on_nudge=nudge, on_hard_stop=hard, on_divided_attention=div,
        ))
        assert len(result) == 4  # OK skipped
        assert len(nudge.calls) == 2
        assert len(hard.calls) == 1
        assert len(div.calls) == 1

    def test_missing_handler_is_safe_noop(self):
        """If a caller only cares about nudges, HARD_STOP still gets dispatched
        (and counted) but has no visible side effect."""
        nudge = _Recorder("n")
        decisions = [
            _make_decision(ThresholdAction.NUDGE, mins=60, mark=60),
            _make_decision(ThresholdAction.HARD_STOP, mins=180, limit=180),
        ]
        result = asyncio.run(dispatch_decisions(decisions, on_nudge=nudge))
        # Both dispatched (HARD_STOP with noop handler); nudge handler got one
        assert len(result) == 2
        assert len(nudge.calls) == 1

    def test_handler_exception_propagates(self):
        """If a handler raises, the dispatcher doesn't swallow it — Force Flow
        owns retry/logging policy, not the library."""
        async def boom(_d):
            raise RuntimeError("sonos down")
        d = _make_decision(ThresholdAction.NUDGE, mins=60, mark=60)
        with pytest.raises(RuntimeError, match="sonos down"):
            asyncio.run(dispatch_decisions([d], on_nudge=boom))

    def test_iterable_not_list(self):
        """Dispatcher should accept any Iterable, not just list."""
        nudge = _Recorder("n")

        def gen():
            yield _make_decision(ThresholdAction.NUDGE, mins=60, mark=60)
            yield _make_decision(ThresholdAction.NUDGE, mins=120, mark=120)

        result = asyncio.run(dispatch_decisions(gen(), on_nudge=nudge))
        assert len(result) == 2
        assert len(nudge.calls) == 2

    def test_unknown_action_silently_skipped(self):
        """Forward-compat: if a future threshold evaluator emits an action we
        don't know about, dispatcher shouldn't crash."""
        nudge = _Recorder("n")

        class _FakeAction:
            value = "future_action"

        d = ThresholdDecision(
            action=_FakeAction(),  # type: ignore[arg-type]
            member="jordan",
            group="unknown",
            current_minutes=0,
        )
        result = asyncio.run(dispatch_decisions([d], on_nudge=nudge))
        assert result == []
        assert nudge.calls == []
