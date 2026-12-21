#!/usr/bin/env python3
"""Off-box liveness pager for the sanctum-screen-time enforcer.

WHY OFF-BOX
    The screen-time daemon runs on the Mac Mini (haus) inside Force Flow.
    The headline known-bypass (docs/ENFORCEMENT-MODEL.md) is: "power off the
    Mac -> the curfew silently stops, with no signal." A pager that runs ON the
    Mini dies with it, so this script MUST run on an always-on host that is NOT
    the Mini (Firewalla Gold Pro, the VM, a Pi, a second Mac). See README.md.

WHAT IT DOES
    Polls the Mini's UNAUTHENTICATED  GET :4077/screen/liveness  probe and pages
    the parent when the enforcement loop's heartbeat is stale OR the Mini is
    unreachable -- a powered-off Mac cannot answer, and that silence IS the
    alarm.

PURE STDLIB
    No third-party deps, so it drops onto whatever host without a venv.

NOTIFY  (reuse, do not invent)
    Reuses the Force Flow /notify schema. HONEST CAVEAT: Force Flow lives on the
    Mini too, so routing the page through the Mini's own /notify only covers the
    "loop wedged but the process/Mini is still up" case. For the fully-powered-
    off-Mini case, point NOTIFY_URL at an OFF-MINI sink (an off-box Force Flow, a
    webhook). Which sink, and which host runs this pager, is a Dan infra
    decision -- see README.md "Host & notify-sink choice".

CONFIG (env)
    SCREEN_LIVENESS_URL       liveness probe URL   (default: haus tailnet :4077)
    NOTIFY_URL                Force Flow /notify    (default: haus tailnet :4077)
    STALE_AFTER_SECONDS       page if heartbeat older than this (default 600)
    REALERT_COOLDOWN_SECONDS  min gap between pages while down (default 1800)
    HTTP_TIMEOUT_SECONDS      per-request timeout   (default 8)
    STATE_PATH                cooldown state file   (default ~/.sanctum/...)

EXIT CODES
    0  healthy, or page sent/suppressed successfully
    1  a page was needed but the notify send FAILED (surface via cron/launchd)
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional

DEFAULT_LIVENESS_URL = "http://127.0.0.1:4077/screen/liveness"  # ip-allow: stable MagicDNS anchor; override via SCREEN_LIVENESS_URL (off-box hosts may lack the sanctum resolver)
DEFAULT_NOTIFY_URL = "http://127.0.0.1:4077/notify"  # ip-allow: stable MagicDNS anchor; override via NOTIFY_URL
DEFAULT_STALE_AFTER_S = 600.0       # ~20 missed 30s ticks; past any slow tick
DEFAULT_REALERT_COOLDOWN_S = 1800.0  # re-page at most every 30 min while down
DEFAULT_HTTP_TIMEOUT_S = 8.0
DEFAULT_STATE_PATH = os.path.expanduser(
    "~/.sanctum/screen-time/liveness-pager-state.json")


@dataclass
class Probe:
    """Outcome of one attempt to read the Mini's liveness probe."""
    reachable: bool
    parse_ok: bool
    age_seconds: Optional[float]  # heartbeat age (s); None == unknown/no last_tick
    detail: str
    # False when the enforcer is ticking but cannot reach the Firewalla. None
    # when the probe body predates the field (older build) — treated as OK so a
    # rollback cannot page forever; the enforcer side defaults it to False.
    enforcement_ready: Optional[bool] = None


@dataclass
class Decision:
    alert: bool
    state: str            # "OK" | "STALE" | "DOWN" | "UNKNOWN"
    reason: str
    suppressed_by_cooldown: bool = False


# ── Pure decision core (unit-tested) ──────────────────────────────────────────
def decide(probe: Probe, *, stale_after_s: float, now_ts: float,
           last_alert_ts: Optional[float], realert_cooldown_s: float) -> Decision:
    """The staleness/alert decision. No I/O — this is what the tests pin.

    DOWN      Mini unreachable (powered off / network gone / port closed).
    UNKNOWN   reachable but the probe body could not be parsed.
    STALE     reachable + parsed, but heartbeat age > stale_after_s (or no tick).
    DISARMED  fresh heartbeat, but the enforcer cannot reach the Firewalla.
    OK        reachable + parsed + fresh + able to act.

    All non-OK states warrant a page; to avoid spamming while the Mini stays
    down, a page is suppressed if the last one was < cooldown ago.

    DISARMED exists because a fresh heartbeat was never proof of enforcement.
    On 2026-08-09 a restart left the enforcer unable to read its bridge token;
    it ticked perfectly for 10.5 hours while every block and unblock was a
    no-op. Two wake sweeps failed, 13 devices stayed blocked ~14h, and that
    night's curfew would not have fired. This probe reported OK throughout —
    it was measuring the wrong thing. A liveness check that cannot distinguish
    "running" from "able to act" is decoration on exactly the night it matters.
    """
    if not probe.reachable:
        state, reason, want = "DOWN", f"unreachable: {probe.detail}", True
    elif not probe.parse_ok:
        state, reason, want = "UNKNOWN", f"unparseable body: {probe.detail}", True
    elif probe.age_seconds is None:
        state, reason, want = "STALE", "heartbeat has no last_tick", True
    elif probe.age_seconds > stale_after_s:
        state, reason, want = ("STALE",
                               f"heartbeat {probe.age_seconds:.0f}s old "
                               f"(> {stale_after_s:.0f}s)", True)
    elif probe.enforcement_ready is False:
        state, reason, want = ("DISARMED",
                               "heartbeat fresh but enforcement cannot reach "
                               "the Firewalla (no bridge token) — curfew is a "
                               "no-op", True)
    else:
        state, reason, want = "OK", f"heartbeat {probe.age_seconds:.0f}s old", False

    if not want:
        return Decision(alert=False, state=state, reason=reason)
    if last_alert_ts is not None and (now_ts - last_alert_ts) < realert_cooldown_s:
        return Decision(alert=False, state=state, reason=reason,
                        suppressed_by_cooldown=True)
    return Decision(alert=True, state=state, reason=reason)


# ── I/O ───────────────────────────────────────────────────────────────────────
def probe_liveness(url: str, timeout: float) -> Probe:
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:  # answered, but with an error status
        return Probe(False, False, None, f"HTTP {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        return Probe(False, False, None, str(getattr(e, "reason", e)))
    try:
        data = json.loads(raw)
    except (ValueError, TypeError) as e:
        return Probe(True, False, None, str(e))
    age = data.get("age_seconds")
    if age is not None:
        try:
            age = float(age)
        except (TypeError, ValueError):
            age = None
    ready = data.get("enforcement_ready")
    return Probe(True, True, age, "ok",
                 enforcement_ready=ready if isinstance(ready, bool) else None)


def load_state(path: str) -> dict:
    try:
        if os.path.islink(path):
            return {}
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: str, state: dict) -> None:
    try:
        if os.path.islink(path):
            raise OSError(f"refusing symlinked state file: {path}")
        parent = os.path.dirname(path) or "."
        os.makedirs(parent, mode=0o700, exist_ok=True)
        import tempfile
        fd, tmp = tempfile.mkstemp(prefix=".pager-state.", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(state, f)
            os.chmod(tmp, 0o600)
            if os.path.islink(path):
                raise OSError(f"symlink appeared at {path}")
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as e:
        print(f"WARN: could not persist state to {path}: {e}", file=sys.stderr)


def send_alert(notify_url: str, decision: Decision, timeout: float,
               source: str = "screen-liveness-pager") -> bool:
    payload = {
        "source": source,
        "severity": "critical",
        "title": f"Screen-time enforcer {decision.state}",
        "message": (f"Off-box liveness pager: enforcement {decision.state}. "
                    f"{decision.reason}. Curfew may be silently OFF — "
                    f"check the Mini / Force Flow."),
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        notify_url, data=data,
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return 200 <= resp.status < 300


def main(argv=None) -> int:
    url = os.environ.get("SCREEN_LIVENESS_URL", DEFAULT_LIVENESS_URL)
    notify_url = os.environ.get("NOTIFY_URL", DEFAULT_NOTIFY_URL)
    stale_after = float(os.environ.get("STALE_AFTER_SECONDS", DEFAULT_STALE_AFTER_S))
    cooldown = float(os.environ.get("REALERT_COOLDOWN_SECONDS",
                                    DEFAULT_REALERT_COOLDOWN_S))
    timeout = float(os.environ.get("HTTP_TIMEOUT_SECONDS", DEFAULT_HTTP_TIMEOUT_S))
    state_path = os.environ.get("STATE_PATH", DEFAULT_STATE_PATH)

    now_ts = time.time()
    probe = probe_liveness(url, timeout)
    state = load_state(state_path)
    decision = decide(probe, stale_after_s=stale_after, now_ts=now_ts,
                      last_alert_ts=state.get("last_alert_ts"),
                      realert_cooldown_s=cooldown)

    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    print(f"[{stamp}] state={decision.state} alert={decision.alert} "
          f"suppressed={decision.suppressed_by_cooldown} :: {decision.reason}")

    if decision.alert:
        try:
            ok = send_alert(notify_url, decision, timeout)
        except Exception as e:  # noqa: BLE001 — notify path must never crash silently
            print(f"[{stamp}] ALERT SEND FAILED: {e}", file=sys.stderr)
            return 1
        if not ok:
            print(f"[{stamp}] ALERT SEND returned non-2xx", file=sys.stderr)
            return 1
        state["last_alert_ts"] = now_ts
        save_state(state_path, state)
    elif decision.state == "OK" and state.get("last_alert_ts") is not None:
        # Recovered: clear the cooldown so the NEXT outage pages immediately.
        state["last_alert_ts"] = None
        save_state(state_path, state)

    return 0


if __name__ == "__main__":
    sys.exit(main())
