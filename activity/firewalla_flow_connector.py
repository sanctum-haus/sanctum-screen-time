"""FirewallaFlowConnector — content-aware categories from the box flow log.

Where FirewallaBridgeConnector only sees *byte volume* per MAC ("Jordan moved
traffic this minute"), this connector reads the bridge's ``/flows`` endpoint and
attributes that traffic to a *category* via the destination hostname. It is the
connector that graduates the "network_active" catch-all into youtube / netflix /
tiktok / spotify / discord and friends.

Council PIVOT (2026-06-27): the content source is ``/flows`` (the real flow
log), NOT ``appTimeUsage`` (which the box only populates for a curated app list
and reports as cumulative totals that double-count).

Contracts-at-the-Boundary, sub-rule 1 — test against the captured shape, not a
guess. The bridge ``/flows`` handler does::

    const flows = await sendGet("flows", value);          // SDK returns an OBJECT
    return sendJSON(res, 200, { flows: flows || [], count: (flows||[]).length });

``sendGet("flows", ...)`` returns ``{count, flows:[...], nextTs}`` (an object),
so ``(flows||[]).length`` is ``undefined`` and the real wire shape is
DOUBLE-NESTED::

    {"flows": {"count": N, "flows": [ {flow}, ... ], "nextTs": ...}}

``_extract_flows`` absorbs that, and also tolerates a flat ``{"flows": [...]}``
shape in case the bridge handler is ever corrected — so a future bridge change
cannot silently zero out the feed.

Cumulative-vs-incremental: a flow record carries a fixed-ish ``duration`` and a
stable identity (device + ts + 4-tuple). The same record reappears in the rolling
window across consecutive polls; naively emitting ``min(60, duration)`` every
poll would triangular-overcount it. We instead dedupe by a synthetic flow id and
emit only the *increment* of duration counted since we last saw that id — first
sight emits ``min(60, duration)``, a re-sight at the same duration emits nothing,
and a grown duration emits just the delta. Bytes are likewise only counted on the
incremental emit. Per-id state is pruned to the current window each poll so memory
stays bounded.

Fail-closed: an unreachable / malformed feed yields ``[]`` (no observations,
never a phantom that could grant time). The injected ``fetch_flows`` is expected
to ride the ISOLATED feed bridge path so a feed outage can never trip the
enforcement breaker.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Iterable, Sequence

from .category_map import classify
from .connectors import ActivityObservation


def _extract_flows(data: Any) -> list[dict]:
    """Pull the flow array out of whatever the bridge returned.

    Handles, in order:
      * ``None`` / non-dict             -> []
      * ``{"flows": [ ... ]}``          -> that list      (flat / future-fixed)
      * ``{"flows": {"flows": [...]}}`` -> the inner list (current double-nest)
    Anything else -> [].
    """
    if not isinstance(data, dict):
        return []
    flows = data.get("flows")
    if isinstance(flows, list):
        return [f for f in flows if isinstance(f, dict)]
    if isinstance(flows, dict):
        inner = flows.get("flows")
        if isinstance(inner, list):
            return [f for f in inner if isinstance(f, dict)]
    return []


def _flow_id(f: dict) -> str:
    """Stable identity for a flow record across polls.

    devicePort (the device's ephemeral source port) plus ts make this all but
    unique per connection; device + remote ip/port + protocol disambiguate the
    rare collision. Built from string-coerced fields so a missing key degrades
    to "" rather than raising.
    """
    return "|".join(str(f.get(k, "")) for k in (
        "device", "ts", "deviceIP", "ip", "devicePort", "port", "protocol",
    ))


class FirewallaFlowConnector:
    """ActivityConnector that classifies per-MAC activity by destination host.

    Args:
        fetch_flows: async callable ``fetch_flows(mac=None) -> dict``. Returns the
            raw bridge ``/flows`` response. Injected so the connector stays
            transport-agnostic and so tests feed a golden fixture. Called once per
            ``observe()`` with ``mac=None`` (fetch the whole recent window, filter
            locally) — one feed round-trip per poll regardless of how many MACs
            are tracked.
        mac_filter: optional iterable of MACs to attribute. None = all. Force Flow
            passes the kids' + shared-device set (least-surveillance).
        poll_seconds: wall-clock seconds between polls; reserved for callers that
            want it stamped. The per-flow duration drives `seconds`, capped at 60.
    """

    connector_id: str = "firewalla-flow"

    def __init__(
        self,
        fetch_flows: Callable[..., Awaitable[Any]],
        mac_filter: Iterable[str] | None = None,
        poll_seconds: int = 60,
    ) -> None:
        self._fetch_flows = fetch_flows
        self._mac_filter: set[str] | None = (
            {m.upper() for m in mac_filter} if mac_filter is not None else None
        )
        self._poll_seconds = max(1, int(poll_seconds))
        #: flow_id -> duration (seconds) already counted. Pruned to the current
        #: window each poll so it stays bounded to the /flows page size.
        self._counted: dict[str, float] = {}

    def set_mac_filter(self, macs: Iterable[str] | None) -> None:
        """Update the MAC allowlist (e.g. when devices.yaml reloads)."""
        self._mac_filter = {m.upper() for m in macs} if macs is not None else None

    async def observe(self) -> Sequence[ActivityObservation]:
        try:
            data = await self._fetch_flows(None)
        except Exception:
            # Feed unreachable — not this connector's job to alert; the feed
            # breaker / drift-sentinel cover persistent outages. Fail-closed.
            return []

        flows = _extract_flows(data)
        out: list[ActivityObservation] = []
        seen_now: dict[str, float] = {}

        for f in flows:
            mac = str(f.get("device") or "").upper()
            if not mac:
                continue
            if self._mac_filter is not None and mac not in self._mac_filter:
                continue

            host = str(f.get("host") or "")
            category = classify(host)
            if category is None:
                # Unknown host — leave it to the byte-delta catch-all so we never
                # double-count, and never invent a category from the SDK field.
                continue

            try:
                duration = float(f.get("duration") or 0.0)
            except (TypeError, ValueError):
                duration = 0.0
            if duration < 0:
                duration = 0.0

            fid = _flow_id(f)
            # Dedupe within AND across polls: an id seen earlier this poll (dup
            # row) or in a prior poll only contributes its duration increment.
            prev = seen_now.get(fid, self._counted.get(fid, 0.0))
            # Counter-reset guard: a smaller duration than last seen means a new
            # record reused our synthetic id; treat its full duration as delta.
            delta = duration - prev if duration >= prev else duration
            seen_now[fid] = max(duration, seen_now.get(fid, 0.0))
            if delta <= 0:
                continue

            secs = min(60, int(round(delta)))
            if secs <= 0:
                # Sub-half-second increment — not screen time; we already recorded
                # the new high-water duration so it will not re-accrue.
                continue

            try:
                bytes_in = max(0, int(f.get("download") or 0))
            except (TypeError, ValueError):
                bytes_in = 0
            try:
                bytes_out = max(0, int(f.get("upload") or 0))
            except (TypeError, ValueError):
                bytes_out = 0

            out.append(ActivityObservation(
                mac=mac,
                seconds=secs,
                hostname=host,
                category=category,
                bytes_in=bytes_in,
                bytes_out=bytes_out,
                source=self.connector_id,
            ))

        # Prune per-id state to the current window: ids that aged out of the
        # /flows page can never reappear, so forgetting them bounds memory while
        # preserving cross-poll dedupe for ids still in the window.
        self._counted = seen_now
        return out
