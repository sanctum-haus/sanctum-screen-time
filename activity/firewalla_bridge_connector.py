"""FirewallaBridgeConnector — byte-delta baseline that works on any Firewalla.

Polls the bridge's /hosts endpoint (universally available on Purple, Gold,
Gold Pro). Tracks per-MAC flowsummary byte totals between polls. When a
device's delta exceeds `min_bytes_per_poll` it emits a "network_active"
observation — i.e. "this MAC moved real traffic in this window."

This connector cannot tell YouTube from Crunchyroll. It's the honest baseline:
"Jordan was on the network actively for 4h today." Once a richer connector
(FirewallaFlowConnector on Gold Pro, FirewallaMspConnector on MSP) is wired
in, it graduates that traffic into specific categories while this one keeps
recording the catch-all "network_active" bucket for any MACs the richer path
doesn't identify.

First poll establishes the baseline and emits nothing. This avoids the
"entire month of bytes on startup" false positive.
"""

from __future__ import annotations

from typing import Callable, Iterable

from .connectors import ActivityConnector, ActivityObservation


class FirewallaBridgeConnector:
    """ActivityConnector that infers per-MAC activity from byte-delta.

    Args:
        fetch_hosts: async callable returning the raw /hosts response dict.
            Injected so tests can pass a mock and so the connector stays
            transport-agnostic (aiohttp, requests, whatever the caller has).
        mac_filter: optional iterable of MACs to track. If None, tracks all.
            Force Flow will typically pass the kids' + shared-device MAC set
            so we don't store bytes on parent laptops.
        min_bytes_per_poll: below this delta we treat the minute as idle.
            Default 100KB — catches active browsing/streaming, ignores
            background DNS/keepalive.
        poll_seconds: the wall-clock seconds between polls, stamped into the
            `seconds` field of emitted observations. 60 by default.
    """

    connector_id: str = "firewalla-bytedelta"

    def __init__(
        self,
        fetch_hosts: Callable,
        mac_filter: Iterable[str] | None = None,
        min_bytes_per_poll: int = 100_000,
        poll_seconds: int = 60,
    ) -> None:
        self._fetch_hosts = fetch_hosts
        self._mac_filter: set[str] | None = (
            {m.upper() for m in mac_filter} if mac_filter is not None else None
        )
        self._min_bytes = max(1, int(min_bytes_per_poll))
        self._poll_seconds = max(1, int(poll_seconds))
        #: per-MAC last-seen (inbytes, outbytes). None-entry means we haven't
        #: seen this MAC yet; first poll establishes the baseline, no emit.
        self._last_bytes: dict[str, tuple[int, int]] = {}

    def set_mac_filter(self, macs: Iterable[str] | None) -> None:
        """Update the MAC allowlist. Useful when devices.yaml reloads."""
        self._mac_filter = {m.upper() for m in macs} if macs is not None else None

    async def observe(self) -> list[ActivityObservation]:
        try:
            data = await self._fetch_hosts()
        except Exception:
            # Bridge unreachable — not this connector's job to alert; the
            # drift-sentinel catches persistent bridge outages separately.
            return []

        hosts = (data or {}).get("hosts") or []
        out: list[ActivityObservation] = []

        for h in hosts:
            mac = (h.get("mac") or "").upper()
            if not mac:
                continue
            if self._mac_filter is not None and mac not in self._mac_filter:
                continue

            # /hosts exposes a flat flowsummary field per device (inbytes,
            # outbytes). /host/:mac nests the same info under `raw`. Support
            # both so the connector works whether the caller uses the list
            # or per-host endpoint.
            flowsummary = (
                (h.get("flowsummary") or {})
                or ((h.get("raw") or {}).get("flowsummary") or {})
            )
            inb = int(flowsummary.get("inbytes") or 0)
            outb = int(flowsummary.get("outbytes") or 0)

            last = self._last_bytes.get(mac)
            self._last_bytes[mac] = (inb, outb)

            if last is None:
                # First observation establishes the baseline; no emit.
                continue
            last_in, last_out = last
            # Firewalla counters can reset (box reboot, SDK re-sync). Treat
            # a decrease as "counter reset" and skip the emit that tick.
            delta_in = inb - last_in if inb >= last_in else 0
            delta_out = outb - last_out if outb >= last_out else 0
            delta = delta_in + delta_out
            if delta < self._min_bytes:
                continue

            out.append(ActivityObservation(
                mac=mac,
                seconds=self._poll_seconds,
                hostname="",
                category="network_active",
                bytes_in=delta_in,
                bytes_out=delta_out,
                source=self.connector_id,
            ))

        return out
