"""ActivityConnector protocol — the contract any data source fulfills.

A connector's single job: emit ActivityObservations. It doesn't persist, doesn't
classify groups, doesn't evaluate thresholds. That keeps connectors swappable
(Purple -> Gold -> MSP -> DNS tail -> SNI sniff) without touching downstream
logic.

Shape of an observation:
    mac       — the device that did something
    hostname  — the destination (bare domain if resolved; may be empty if the
                connector only sees app-category flags and not domains)
    category  — the classified category; connectors that do their own
                classification fill this; generic ones leave it None and let
                the recorder classify via category_map.classify()
    seconds   — how many seconds of activity this observation represents.
                1 observation = "I saw this device active on this destination
                for N seconds." Connectors that can't measure duration (pure
                event streams) emit seconds=0 and the aggregator infers.
    bytes_in / bytes_out — optional byte counters for connectors that expose them.

Connectors MAY be called from async contexts. The protocol uses a minimal
async method so both sync and async backends compose cleanly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, Sequence, runtime_checkable


@dataclass(frozen=True)
class ActivityObservation:
    mac: str
    seconds: int
    hostname: str = ""
    category: str | None = None
    bytes_in: int = 0
    bytes_out: int = 0
    source: str = ""  # connector id, e.g. "firewalla-bytedelta", "dns-tail"


@runtime_checkable
class ActivityConnector(Protocol):
    """Any source of screen-time activity data implements this."""

    #: Short stable id stamped into every observation's `source` field.
    connector_id: str

    async def observe(self) -> Sequence[ActivityObservation]:
        """Return observations from the last polling window.

        Must be idempotent to re-calls within the same window; the aggregator
        merges by (minute_bucket, mac, category) primary key.
        """
        ...


class NullConnector:
    """No-op connector for environments without a data source (and for tests).

    Also documents the minimum surface: just `connector_id` + an async observe()
    that returns [].
    """

    connector_id: str = "null"

    def __init__(self, preloaded: Sequence[ActivityObservation] = ()) -> None:
        """Optionally preload fixture observations that observe() will emit once.

        Test pattern:
            conn = NullConnector(preloaded=[
                ActivityObservation(mac="AA:...", seconds=60, hostname="youtube.com"),
            ])
            obs = await conn.observe()  # returns preloaded, then [] thereafter
        """
        self._preloaded: list[ActivityObservation] = list(preloaded)
        self._drained = False

    async def observe(self) -> Sequence[ActivityObservation]:
        if self._drained:
            return ()
        self._drained = True
        return tuple(self._preloaded)
