"""Thin client wrapper around the Sanctum Firewalla bridge (port :1984).

T1.2-b ships the real implementation: ``push_rules`` POSTs rules to the
bridge's per-MAC endpoint with Bearer auth, grouped by MAC.

Bridge contract (per T1.1 investigation)::

    POST /host/<mac>/rules    Authorization: Bearer <token>
    Content-Type: application/json
    body: {"rules": [<rule>, ...], "tag": "<tag>"}

Authentication: ``FIREWALLA_BRIDGE_TOKEN`` env var first, then macOS
Keychain (``security find-generic-password -s firewalla-bridge-token -w``).
Never 1Password — per 2026-05-12 directive.

Graceful degrade: if the bridge is reachable but the rule endpoint
returns 404 (older bridges installed manually pre-T1.2-b), we treat
those rules as **skipped** rather than raising. Pilot installs must
never fail because the bridge cannot yet accept rules.

Hard errors:
  - 401 / 403 from the bridge -> ``RuntimeError`` (token is bad; an
    install-time bug).
  - Token absent (env + keychain miss) -> return ``skipped=len(rules)``
    with a single ``errors`` entry. install.sh is responsible for
    provisioning the token before this call.
"""
import json
import logging
import os
import subprocess
import urllib.error
import urllib.request
from typing import Any, Dict, List, Tuple

log = logging.getLogger("force-flow.screen-time.firewalla-baseline")

DEFAULT_BRIDGE_URL = "http://localhost:1984"


def _bridge_url() -> str:
    return os.environ.get("SANCTUM_FIREWALLA_BRIDGE_URL", DEFAULT_BRIDGE_URL)


def _resolve_bridge_token() -> str:
    """Look up the bridge token - env first, then macOS Keychain.

    Returns the empty string if neither source has a token. Callers
    treat empty-string as a soft failure (skip + warn), not a raise.
    """
    env_token = os.environ.get("FIREWALLA_BRIDGE_TOKEN", "")
    if env_token:
        return env_token
    try:
        out = subprocess.run(
            [
                "security", "find-generic-password",
                "-s", "firewalla-bridge-token", "-w",
            ],
            check=True, capture_output=True, text=True, timeout=5,
        )
        return out.stdout.strip()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
        return ""


def _post(
    url: str, token: str, payload: Dict[str, Any], timeout: int = 5,
) -> Tuple[int, str]:
    """POST JSON with Bearer auth. Returns ``(status_code, body)``.

    ``urllib.error.HTTPError`` is caught and converted to a tuple so the
    caller treats 4xx as a status to inspect rather than an exception
    to handle inline. Transport errors (DNS, refused, timeout) are
    re-raised to the caller - those are different from HTTP errors.
    """
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, (e.read().decode() if e.fp else "")


def push_rules(rules: List[Dict[str, Any]], tag: str = "sanctum-baseline") -> Dict[str, Any]:
    """Push static rules to the bridge, grouped by MAC.

    Returns a summary dict::

        {
            "pushed":  int,     # rules successfully POSTed
            "skipped": int,     # rules skipped (no token / 404 / transport err)
            "errors":  [str],   # human-readable error strings
        }

    The bridge groups rule sets by MAC, so we batch one POST per MAC
    even if multiple rules share that MAC.

    Pilot install must NEVER fail because the bridge can not accept
    rules yet - endpoint-404 and token-missing are soft skips. Bridge
    auth failure (401/403) IS a real bug and is raised so install.sh
    can surface it.
    """
    bridge = _bridge_url()
    token = _resolve_bridge_token()
    if not token:
        return {
            "pushed": 0,
            "skipped": len(rules),
            "errors": [
                "no bridge token in env or Keychain "
                "(firewalla-bridge-token); rules logged-only. "
                "install.sh provisions the token before this runs.",
            ],
        }

    # Group rules by MAC - the bridge's endpoint is per-MAC.
    by_mac: Dict[str, List[Dict[str, Any]]] = {}
    for r in rules:
        mac = r.get("mac")
        if not mac:
            continue
        by_mac.setdefault(mac, []).append(r)

    pushed, skipped, errors = 0, 0, []
    for mac, group in by_mac.items():
        url = bridge + "/host/" + mac + "/rules"
        payload = {"rules": group, "tag": tag}
        try:
            code, _body = _post(url, token, payload)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            errors.append(mac + ": transport error: " + str(e))
            skipped += len(group)
            continue
        if code in (200, 201, 204):
            pushed += len(group)
        elif code == 404:
            # Bridge endpoint not implemented (older bridge); graceful
            # degrade. Log a single 404 marker - don't spam per-MAC.
            skipped += len(group)
            if not any("404" in e for e in errors):
                errors.append(
                    "bridge /host/<mac>/rules returned 404 - endpoint "
                    "not implemented; rules skipped. Pilot can still "
                    "enforce via Firewalla's own UI."
                )
        elif code in (401, 403):
            raise RuntimeError(
                "bridge auth failed (HTTP " + str(code) + ") - "
                "token in env/Keychain is rejected by bridge. "
                "Check firewalla-bridge-token."
            )
        else:
            errors.append(mac + ": HTTP " + str(code))
            skipped += len(group)

    log.info(
        "push_rules: bridge=%s tag=%s pushed=%d skipped=%d errors=%d",
        bridge, tag, pushed, skipped, len(errors),
    )
    return {"pushed": pushed, "skipped": skipped, "errors": errors}
