"""Pure functions: convert a physical-activity signal (steps) into earnable
screen-time minutes. No DB, no network, no clock.

Two concerns, kept separate and individually testable:

  * provenance + plausibility filtering of raw step samples — drop hand-entered
    (HKWasUserEntered) and 3rd-party-app samples, keep only the iPhone/Watch
    motion coprocessor (CMPedometer), and reject step counts that cannot
    reconcile with the reported walking distance. This is the spoof surface: a
    kid can type "20000 steps" into Health or install an app that injects them.

  * the capped, monotonic steps -> minutes mapping.

The idempotent "set, not +=" crediting lives at the caller (it needs the ledger),
but these functions give it a clean, deterministic steps_today to map from.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

# Human walking stride bounds (metres per step). Below MIN a "step" covers an
# impossible <30 cm; above MAX it covers >1.2 m, i.e. sprinting/erroneous. A
# sample whose distance/steps falls outside this band is non-physiological and
# is dropped — a spoof that fakes steps rarely also fakes a coherent distance.
MIN_STRIDE_M = 0.30
MAX_STRIDE_M = 1.20

# More than this many steps in a day is not a child walking — almost certainly a
# duplicate import or a spoof. Total accepted steps are clamped to this.
MAX_PLAUSIBLE_STEPS_PER_DAY = 60000

# Provenance allow-list hints. The motion coprocessor surfaces as an iPhone /
# Apple Watch device source; a hand-typed entry or arbitrary bundle id is the
# drop surface.
_DEVICE_SOURCE_HINTS = (
    "iphone", "apple watch", "watch", "motion", "pedometer", "coremotion",
    "cmpedometer", "health", "fitness",
)
# Sources we explicitly distrust even if they slip a hint past the allow-list.
_BLOCKED_SOURCE_HINTS = ("manual", "user entered", "user-entered", "third", "3rd")


@dataclass(frozen=True)
class StepSample:
    steps: int
    distance_m: float = 0.0
    source: str = ""          # e.g. "iPhone", "FitBuddy 3rd-party"
    manual: bool = False      # HKWasUserEntered
    device: str | None = None  # source device string, e.g. "Jordan's iPhone"


def _is_device_motion_source(s: StepSample) -> bool:
    """True iff the sample provenance is a trusted on-device motion source."""
    if s.manual:
        return False
    blob = " ".join(x for x in (s.source, s.device or "") if x).lower()
    if not blob:
        return False
    if any(b in blob for b in _BLOCKED_SOURCE_HINTS):
        return False
    return any(h in blob for h in _DEVICE_SOURCE_HINTS)


def _is_plausible(s: StepSample) -> bool:
    """Steps must be positive, under the daily ceiling, and (when a distance is
    present) reconcile with a human stride length."""
    if s.steps <= 0 or s.steps > MAX_PLAUSIBLE_STEPS_PER_DAY:
        return False
    if s.distance_m and s.distance_m > 0:
        stride = s.distance_m / s.steps
        if stride < MIN_STRIDE_M or stride > MAX_STRIDE_M:
            return False
    return True


def accepted_steps(samples: Iterable[StepSample]) -> int:
    """Sum the steps of samples that pass BOTH provenance and plausibility.

    Exact-duplicate samples (same steps/distance/source/device/manual) are
    de-duped so a connector that re-emits the same sample inside one batch cannot
    double the total. The grand total is clamped to MAX_PLAUSIBLE_STEPS_PER_DAY.
    """
    seen: set[tuple] = set()
    total = 0
    for s in samples:
        key = (s.steps, round(float(s.distance_m or 0.0), 2), s.source,
               s.device, bool(s.manual))
        if key in seen:
            continue
        seen.add(key)
        if not _is_device_motion_source(s):
            continue
        if not _is_plausible(s):
            continue
        total += s.steps
    return min(total, MAX_PLAUSIBLE_STEPS_PER_DAY)


def steps_to_minutes(steps: int, steps_per_minute: int = 1000,
                     cap_minutes: int = 20) -> int:
    """Capped, monotonic steps -> reward-minutes. `steps_per_minute` steps == 1
    earned minute; the result never exceeds `cap_minutes`."""
    if steps <= 0:
        return 0
    return min(int(cap_minutes), steps // max(1, int(steps_per_minute)))


def parse_step_samples(raw) -> list[StepSample]:
    """Coerce a JSON-ish list of dicts (or a single dict) into StepSamples.
    Tolerant: missing fields default; a non-numeric steps/distance is dropped."""
    if isinstance(raw, dict):
        raw = [raw]
    out: list[StepSample] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        try:
            steps = int(item.get("steps", 0))
        except (TypeError, ValueError):
            continue
        try:
            dist = float(item.get("distance_m", item.get("distance", 0)) or 0.0)
        except (TypeError, ValueError):
            dist = 0.0
        out.append(StepSample(
            steps=steps,
            distance_m=dist,
            source=str(item.get("source", "") or ""),
            manual=bool(item.get("manual", False)),
            device=item.get("device"),
        ))
    return out
