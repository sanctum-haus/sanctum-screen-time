"""Dispatcher — route ThresholdDecisions to injected action callables.

Kept deliberately thin: one async function that reads each decision's
`action` and calls the matching callable. Force Flow owns the callables
and the side effects (Sonos TTS, auto-override, parent notification).
The library owns neither.

Testing this module is straightforward because every handler is injected.
No monkey-patches, no mocks, just three dummy async functions.
"""

from __future__ import annotations

from typing import Awaitable, Callable, Iterable

from .thresholds import ThresholdAction, ThresholdDecision


ActionCallable = Callable[[ThresholdDecision], Awaitable[None]]


async def _default_noop(_d: ThresholdDecision) -> None:
    return None


async def dispatch_decisions(
    decisions: Iterable[ThresholdDecision],
    *,
    on_nudge: ActionCallable | None = None,
    on_hard_stop: ActionCallable | None = None,
    on_divided_attention: ActionCallable | None = None,
) -> list[ThresholdDecision]:
    """Route every decision to its matching callable; return the list of
    decisions that actually got dispatched (i.e. the ones whose action has
    a non-None handler).

    OK-actioned decisions are skipped silently — "nothing to do" is a
    valid outcome and shouldn't call any handler.
    """
    nudge = on_nudge or _default_noop
    hard_stop = on_hard_stop or _default_noop
    divided = on_divided_attention or _default_noop

    dispatched: list[ThresholdDecision] = []
    for d in decisions:
        if d.action == ThresholdAction.OK:
            continue
        if d.action == ThresholdAction.NUDGE:
            await nudge(d)
        elif d.action == ThresholdAction.HARD_STOP:
            await hard_stop(d)
        elif d.action == ThresholdAction.DIVIDED_ATTENTION:
            await divided(d)
        else:
            # Unknown action — don't crash; skip.
            continue
        dispatched.append(d)
    return dispatched
