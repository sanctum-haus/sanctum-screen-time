"""On-device Apple Screen Time (FamilyControls + ManagedSettings) contract.

There is no Apple cloud API for a child's Screen Time schedule. The iPhone runs
SanctumScreen as an authorized `.child` device agent:
  1. Polls GET /screen/agent/policy for schedules, curfews, holds, and grants.
  2. Applies ManagedSettings shields offline on DeviceActivityMonitor schedule
     boundaries (no network calls inside DeviceActivityMonitor).
  3. Receives HMAC-authenticated visible APNs alerts (`mutable-content: 1`) in
     SanctumPush (UNNotificationServiceExtension) for instant ad-hoc blocks
     on LTE, always storing an explicit end time on-device (fail-safe expiry
     invariant: never an indefinite lockout if the Mac goes dark).
  4. Reports closed-loop ground truth (`shielded`, `authorization`, `push_id`)
     to POST /screen/agent/beat so GET /screen/apple never fakes green
     (closed-loop canary invariant).

Pure module: zero network or DB I/O.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import datetime
from typing import Any

LIMITATION = (
    "On-device FamilyControls + ManagedSettings shield only. "
    "Does not read or alter Apple's built-in Screen Time schedule."
)

AUTHORIZATIONS = frozenset({"authorized", "denied", "unknown"})
APNS_ENVS = frozenset({"development", "production"})
BEAT_SOURCES = frozenset({"app", "push_ext", "monitor", "bg_refresh"})

_SHIELD = {"lock": "on", "warn": "warn", "allow": "off"}
_HEX_RE = re.compile(r"^[0-9a-fA-F]{64,200}$")
_PUSH_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
_HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

PUSH_ACK_GRACE_SECONDS = 90
STALE_BEAT_SECONDS = 5400


class BeatError(ValueError):
    """The phone's heartbeat failed schema or privacy validation."""


def _parse_hhmm(value: str | None) -> tuple[int, int] | None:
    if not value or not isinstance(value, str):
        return None
    m = _HHMM_RE.match(value.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _iso(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat()
    if isinstance(val, str) and val.strip():
        return val.strip()
    return None


def build_schedules(curfew_at: str | None, wake_at: str | None) -> list[dict[str, Any]]:
    """Structured repeating schedule entries the iPhone installs into DeviceActivityCenter."""
    c = _parse_hhmm(curfew_at)
    w = _parse_hhmm(wake_at)
    if c is None or w is None or c == w:
        return []
    return [
        {
            "id": "curfew",
            "start_hour": c[0],
            "start_minute": c[1],
            "end_hour": w[0],
            "end_minute": w[1],
            "repeats": True,
            "action": "lock",
        }
    ]


def directive(
    mode: str,
    grant_until: Any,
    *,
    hold_kind: str | None = None,
    hold_expires_at: Any = None,
    curfew_at: str | None = None,
    wake_at: str | None = None,
    reason: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Extra directive fields added to GET /screen/agent/policy (ignored by PC agents)."""
    grant_iso = _iso(grant_until)
    hold_exp_iso = _iso(hold_expires_at)
    next_transition = hold_exp_iso if mode == "lock" and hold_exp_iso else grant_iso
    resolved_reason = reason
    if not resolved_reason:
        if hold_kind:
            resolved_reason = f"hold:{hold_kind}"
        elif mode == "lock":
            resolved_reason = "curfew"
        elif grant_iso:
            resolved_reason = "override"
        else:
            resolved_reason = "open"
    ts = int((now or datetime.now()).timestamp())
    return {
        "shield": _SHIELD[mode],
        "grant_until": grant_iso,
        "hold_kind": hold_kind,
        "hold_expires_at": hold_exp_iso,
        "next_transition_at": next_transition,
        "reason": resolved_reason,
        "policy_version": ts,
        "schedules": build_schedules(curfew_at, wake_at),
        "apple": {
            "enforcement": "on_device",
            "clears_system_downtime": False,
            "limit": LIMITATION,
        },
    }


def parse_beat(body: Any) -> dict[str, Any]:
    """Validate and extract Apple-specific fields from POST /screen/agent/beat.

    Privacy invariant: app names / bundle IDs are never accepted in any field.
    Returns a normalized dict with keys:
      shielded, authorization, apns_token, apns_env, push_id,
      schedule_count, source, app_version
    """
    if not isinstance(body, dict):
        raise BeatError("body must be a JSON object")

    if "shielded" not in body or body.get("shielded") is None:
        shielded = None
    elif isinstance(body["shielded"], bool):
        shielded = body["shielded"]
    else:
        raise BeatError("shielded must be a boolean")

    if "authorization" not in body or body.get("authorization") is None:
        authorization = None
    else:
        authorization = body.get("authorization")
        if authorization not in AUTHORIZATIONS:
            raise BeatError("authorization must be authorized, denied, or unknown")

    if "apns_token" not in body or body.get("apns_token") is None:
        apns_token = None
    else:
        raw_tok = body.get("apns_token")
        if not isinstance(raw_tok, str) or not _HEX_RE.match(raw_tok.strip()):
            raise BeatError("apns_token must be 64-200 hex characters")
        apns_token = raw_tok.strip().lower()

    if "apns_env" not in body or body.get("apns_env") is None:
        apns_env = None
    else:
        apns_env = body.get("apns_env")
        if apns_env not in APNS_ENVS:
            raise BeatError("apns_env must be development or production")

    if "push_id" not in body or body.get("push_id") is None:
        push_id = None
    else:
        raw_pid = body.get("push_id")
        if not isinstance(raw_pid, str) or not _PUSH_ID_RE.match(raw_pid):
            raise BeatError("push_id must match [A-Za-z0-9_-]{1,64}")
        push_id = raw_pid

    if "schedule_count" not in body or body.get("schedule_count") is None:
        schedule_count = None
    else:
        sc = body.get("schedule_count")
        if isinstance(sc, bool) or not isinstance(sc, int) or not 0 <= sc <= 64:
            raise BeatError("schedule_count must be an integer 0..64")
        schedule_count = sc

    if "source" not in body or body.get("source") is None:
        source = None
    else:
        source = body.get("source")
        if source not in BEAT_SOURCES:
            raise BeatError("source must be app, push_ext, monitor, or bg_refresh")

    if "app_version" not in body or body.get("app_version") is None:
        app_version = None
    else:
        av = body.get("app_version")
        if not isinstance(av, str) or not _VERSION_RE.match(av):
            raise BeatError("app_version must match [A-Za-z0-9._-]{1,32}")
        app_version = av

    return {
        "shielded": shielded,
        "authorization": authorization,
        "apns_token": apns_token,
        "apns_env": apns_env,
        "push_id": push_id,
        "schedule_count": schedule_count,
        "source": source,
        "app_version": app_version,
    }


def canonical_push_message(
    *,
    push_id: str,
    action: str,
    expires_at: str | None,
    ts: int,
    reason: str | None,
) -> bytes:
    """Canonical signing string shared identically by this program and SanctumPush (Swift)."""
    return f"{push_id}|{action}|{expires_at or ''}|{int(ts)}|{reason or ''}".encode("utf-8")


def sign_push_directive(
    token_sha256: str,
    *,
    push_id: str,
    action: str,
    expires_at: str | None,
    ts: int,
    reason: str | None = None,
) -> str:
    """HMAC-SHA256 hex digest keyed by the device's lowercase token_sha256.

    Server never stores the plaintext agent_token; iOS computes SHA-256 of its
    Keychain agent_token and checks this exact HMAC in constant time.
    """
    key = token_sha256.strip().lower().encode("utf-8")
    msg = canonical_push_message(
        push_id=push_id,
        action=action,
        expires_at=expires_at,
        ts=ts,
        reason=reason,
    )
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def verify_push_directive(
    agent_token: str,
    *,
    push_id: str,
    action: str,
    expires_at: str | None,
    ts: int,
    reason: str | None,
    signature_hex: str,
) -> bool:
    """Reference verifier matching SanctumPush's Swift CryptoKit check."""
    token_sha256 = hashlib.sha256(agent_token.encode("utf-8")).hexdigest()
    expected = sign_push_directive(
        token_sha256,
        push_id=push_id,
        action=action,
        expires_at=expires_at,
        ts=ts,
        reason=reason,
    )
    return hmac.compare_digest(expected, (signature_hex or "").strip().lower())


def assess_canary(
    state: dict[str, Any],
    expected_shield: str,
    now: datetime,
    *,
    push_ack_grace_s: int = PUSH_ACK_GRACE_SECONDS,
    stale_after_s: int = STALE_BEAT_SECONDS,
) -> dict[str, Any]:
    """Closed-loop canary verdict for one paired iOS device (closed-loop canary invariant).

    Never reports confirmed unless authorization is 'authorized', reported
    shield state matches expected_shield, and no pushed directive is overdue
    for confirmation.
    """
    auth = state.get("authorization")
    shielded = state.get("shielded")
    reported_at = state.get("reported_at") or state.get("last_seen")
    last_push_id = state.get("last_push_id")
    last_push_sent_at = state.get("last_push_sent_at")
    last_push_acked_id = state.get("last_push_acked_id")

    if auth == "denied":
        return {
            "status": "revoked",
            "needs_escalation": True,
            "detail": "FamilyControls authorization was revoked on the device.",
        }

    # Check pending push confirmation first when a push was sent and not yet acked.
    if last_push_id and last_push_id != last_push_acked_id and last_push_sent_at:
        try:
            sent_dt = datetime.fromisoformat(last_push_sent_at)
            age_s = max(0.0, (now - sent_dt).total_seconds())
            if age_s <= push_ack_grace_s:
                return {
                    "status": "push_pending",
                    "needs_escalation": False,
                    "detail": f"Waiting for push {last_push_id} confirmation ({int(age_s)}s).",
                }
            return {
                "status": "unconfirmed",
                "needs_escalation": True,
                "detail": (
                    f"Push {last_push_id} unconfirmed after {int(age_s)}s; "
                    "app may be force-quit or offline."
                ),
            }
        except (ValueError, TypeError):
            pass

    if not reported_at or shielded is None:
        return {
            "status": "unconfirmed",
            "needs_escalation": expected_shield == "on",
            "detail": "Device paired but has not reported shield state yet.",
        }

    age_s = None
    try:
        rep_dt = datetime.fromisoformat(reported_at)
        age_s = max(0.0, (now - rep_dt).total_seconds())
    except (ValueError, TypeError):
        age_s = None

    want_shielded = expected_shield == "on"
    if shielded != want_shielded:
        return {
            "status": "drift",
            "needs_escalation": True,
            "detail": (
                f"Expected shield={'on' if want_shielded else 'off'} "
                f"but phone last reported shielded={shielded}."
            ),
        }

    if age_s is not None and age_s > stale_after_s:
        return {
            "status": "stale",
            "needs_escalation": want_shielded,
            "detail": f"Last beat was {int(age_s // 60)}m ago.",
        }

    if auth != "authorized":
        return {
            "status": "unconfirmed",
            "needs_escalation": want_shielded,
            "detail": f"Authorization is {auth or 'unknown'} (expected authorized).",
        }

    return {
        "status": "confirmed",
        "needs_escalation": False,
        "detail": "Shield matches policy and authorization is active.",
    }
