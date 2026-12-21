"""Zero-dependency APNs HTTP/2 ES256 push sender for SanctumScreen.

Sends visible, Time-Sensitive `mutable-content: 1` APNs alerts carrying a
compact HMAC-SHA256 authenticated directive so SanctumPush
(UNNotificationServiceExtension) can enforce or lift ManagedSettings shields on
LTE immediately, with an explicit on-device expiry schedule.

Uses macOS native `/usr/bin/openssl` for ES256 `.p8` JWT signing and
`/usr/bin/curl --http2` for APNs HTTP/2 delivery — zero pip dependencies inside
the `sanctum` daemon runtime.

Fail-soft by design: missing credentials, bad perms, or Apple network hiccups
never block or roll back Firewalla enforcement.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import apple_screen

log = logging.getLogger("force-flow.screen-time.apple-push")

DEFAULT_CONFIG_PATH = Path.home() / ".sanctum" / "secrets" / "apns-screen-time.json"
APNS_HOSTS = {
    "development": "https://api.sandbox.push.apple.com:443",
    "production": "https://api.push.apple.com:443",
}
JWT_TTL_SECONDS = 45 * 60  # Apple allows 20-60 min; refresh at 45 min
PUSH_TIMEOUT_SECONDS = 12

# Test/injection seams (overridden by conftest.py so tests never touch Apple)
APNS_DISABLED = False
_jwt_cache: dict[str, Any] = {"token": None, "issued_at": 0.0, "key_id": None}


@dataclass(frozen=True)
class ApnsConfig:
    team_id: str
    key_id: str
    key_path: Path
    bundle_id: str
    default_env: str = "development"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _der_ecdsa_to_raw_rs(der: bytes, size: int = 32) -> bytes:
    """Convert ASN.1 DER ECDSA signature (SEQUENCE { INTEGER r, INTEGER s })
    to IEEE P1363 fixed-width r||s bytes required by JWS ES256 (RFC 7515)."""
    if len(der) < 8 or der[0] != 0x30:
        raise ValueError("invalid DER ECDSA signature header")
    idx = 2
    if der[1] & 0x80:
        len_bytes = der[1] & 0x7F
        idx = 2 + len_bytes
    if idx >= len(der) or der[idx] != 0x02:
        raise ValueError("missing DER INTEGER r")
    r_len = der[idx + 1]
    r_start = idx + 2
    r_bytes = der[r_start : r_start + r_len]
    idx = r_start + r_len
    if idx + 2 > len(der) or der[idx] != 0x02:
        raise ValueError("missing DER INTEGER s")
    s_len = der[idx + 1]
    s_start = idx + 2
    s_bytes = der[s_start : s_start + s_len]
    r_int = int.from_bytes(r_bytes, "big")
    s_int = int.from_bytes(s_bytes, "big")
    return r_int.to_bytes(size, "big") + s_int.to_bytes(size, "big")


def _is_world_readable(path: Path) -> bool:
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return True
    return bool(mode & 0o004)


def load_config(path: Path | None = None) -> tuple[ApnsConfig | None, str | None]:
    """Load APNs config safely. Refuses world-readable config or .p8 key."""
    if APNS_DISABLED:
        return None, "disabled"
    cfg_path = path or Path(os.environ.get("SANCTUM_APNS_CONFIG", str(DEFAULT_CONFIG_PATH)))
    if not cfg_path.is_file():
        return None, "no_credentials"
    if _is_world_readable(cfg_path):
        return None, "secret_world_readable"
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, "secret_unreadable"
    if not isinstance(raw, dict):
        return None, "secret_unreadable"
    team_id = str(raw.get("team_id") or "").strip()
    key_id = str(raw.get("key_id") or "").strip()
    bundle_id = str(raw.get("bundle_id") or "fyi.sanctum.screen").strip()
    default_env = str(raw.get("default_env") or "development").strip().lower()
    key_path_s = str(raw.get("key_path") or "").strip()
    if not (team_id and key_id and key_path_s):
        return None, "secret_missing_fields"
    if default_env not in APNS_HOSTS:
        default_env = "development"
    key_path = Path(key_path_s).expanduser()
    if not key_path.is_file():
        return None, "key_missing"
    if _is_world_readable(key_path):
        return None, "key_world_readable"
    return ApnsConfig(
        team_id=team_id,
        key_id=key_id,
        key_path=key_path,
        bundle_id=bundle_id,
        default_env=default_env,
    ), None


def _openssl_bin() -> str:
    for candidate in ("/usr/bin/openssl", "/opt/homebrew/bin/openssl"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return "openssl"


def make_apns_jwt(
    cfg: ApnsConfig,
    *,
    now_ts: float | None = None,
    sign_fn: Callable[[bytes, Path], bytes] | None = None,
) -> str:
    """Create or reuse a cached ES256 provider JWT for Apple APNs."""
    now = time.time() if now_ts is None else float(now_ts)
    if (
        sign_fn is None
        and _jwt_cache["token"]
        and _jwt_cache["key_id"] == cfg.key_id
        and (now - _jwt_cache["issued_at"]) < JWT_TTL_SECONDS
    ):
        return _jwt_cache["token"]

    header = _b64url(json.dumps({"alg": "ES256", "kid": cfg.key_id}, separators=(",", ":")).encode("utf-8"))
    claims = _b64url(json.dumps({"iss": cfg.team_id, "iat": int(now)}, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header}.{claims}".encode("ascii")

    if sign_fn is not None:
        raw_sig = sign_fn(signing_input, cfg.key_path)
    else:
        proc = subprocess.run(
            [_openssl_bin(), "dgst", "-sha256", "-sign", str(cfg.key_path)],
            input=signing_input,
            capture_output=True,
            timeout=5,
        )
        if proc.returncode != 0 or not proc.stdout:
            raise RuntimeError(f"openssl ES256 signing failed (rc={proc.returncode})")
        raw_sig = _der_ecdsa_to_raw_rs(proc.stdout)

    jwt = f"{header}.{claims}.{_b64url(raw_sig)}"
    if sign_fn is None:
        _jwt_cache["token"] = jwt
        _jwt_cache["issued_at"] = now
        _jwt_cache["key_id"] = cfg.key_id
    return jwt


def build_apns_payload(
    *,
    token_sha256: str,
    action: str,
    expires_at: str | None,
    reason: str | None,
    push_id: str | None = None,
    ts: int | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build visible mutable-content APNs payload carrying HMAC-signed directive."""
    pid = push_id or f"p-{secrets.token_hex(6)}"
    now_i = int(time.time()) if ts is None else int(ts)
    resolved_reason = reason or action
    sig = apple_screen.sign_push_directive(
        token_sha256,
        push_id=pid,
        action=action,
        expires_at=expires_at,
        ts=now_i,
        reason=resolved_reason,
    )
    until_hhmm = ""
    if expires_at and "T" in expires_at:
        until_hhmm = expires_at.split("T", 1)[1][:5]
    if action == "lock":
        title = "Sanctum Pause"
        body = f"Screens paused until {until_hhmm}." if until_hhmm else "Screens paused."
    else:
        title = "Sanctum Open"
        body = f"Screens open until {until_hhmm}." if until_hhmm else "Screens are open."

    payload = {
        "aps": {
            "alert": {"title": title, "body": body},
            "sound": "default",
            "mutable-content": 1,
            "interruption-level": "time-sensitive",
        },
        "sanctum": {
            "v": 1,
            "push_id": pid,
            "action": action,
            "expires_at": expires_at,
            "ts": now_i,
            "reason": resolved_reason,
            "hmac": sig,
        },
    }
    return pid, payload


def send_push_sync(
    *,
    apns_token: str,
    token_sha256: str,
    action: str,
    expires_at: str | None = None,
    reason: str | None = None,
    apns_env: str | None = None,
    push_id: str | None = None,
    cfg: ApnsConfig | None = None,
    curl_runner: Callable[..., tuple[int, str, str]] | None = None,
    sign_fn: Callable[[bytes, Path], bytes] | None = None,
) -> dict[str, Any]:
    """Send one APNs HTTP/2 alert push. Never raises."""
    if cfg is None:
        cfg, err = load_config()
        if err or cfg is None:
            return {"status": "skipped", "reason": err or "no_credentials"}

    env_name = (apns_env or cfg.default_env).lower()
    if env_name not in APNS_HOSTS:
        env_name = cfg.default_env
    if not apns_token or not apple_screen._HEX_RE.match(apns_token):
        return {"status": "skipped", "reason": "no_apns_token"}

    pid, payload = build_apns_payload(
        token_sha256=token_sha256,
        action=action,
        expires_at=expires_at,
        reason=reason,
        push_id=push_id,
    )
    try:
        jwt = make_apns_jwt(cfg, sign_fn=sign_fn)
    except Exception as exc:
        log.warning("APNs JWT signing failed: %s", type(exc).__name__)
        return {"status": "failed", "reason": "jwt_failed", "push_id": pid}

    url = f"{APNS_HOSTS[env_name]}/3/device/{apns_token.lower()}"
    exp_ts = int(time.time()) + 600
    body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    argv = [
        "/usr/bin/curl",
        "-sS",
        "--http2",
        "--max-time",
        str(PUSH_TIMEOUT_SECONDS),
        "-X",
        "POST",
        "-w",
        "\n%{http_code}",
        "-H",
        f"authorization: bearer {jwt}",
        "-H",
        f"apns-topic: {cfg.bundle_id}",
        "-H",
        "apns-push-type: alert",
        "-H",
        "apns-priority: 10",
        "-H",
        f"apns-expiration: {exp_ts}",
        "-H",
        "apns-collapse-id: sanctum-policy",
        "-H",
        "content-type: application/json",
        "--data-binary",
        "@-",
        url,
    ]
    try:
        if curl_runner is not None:
            rc, stdout, stderr = curl_runner(argv, body_bytes)
        else:
            proc = subprocess.run(
                argv,
                input=body_bytes,
                capture_output=True,
                timeout=PUSH_TIMEOUT_SECONDS + 3,
            )
            rc = proc.returncode
            stdout = (proc.stdout or b"").decode("utf-8", errors="replace")
            stderr = (proc.stderr or b"").decode("utf-8", errors="replace")
    except Exception as exc:
        log.warning("APNs curl failed: %s", type(exc).__name__)
        return {"status": "failed", "reason": "transport_error", "push_id": pid}

    lines = stdout.rstrip("\n").rsplit("\n", 1)
    http_code = 0
    resp_body = ""
    if len(lines) == 2 and lines[1].isdigit():
        resp_body, http_code = lines[0], int(lines[1])
    elif len(lines) == 1 and lines[0].isdigit():
        http_code = int(lines[0])
    else:
        resp_body = stdout[:200]

    if rc == 0 and http_code == 200:
        return {
            "status": "sent",
            "push_id": pid,
            "http_status": 200,
            "apns_env": env_name,
        }

    apns_reason = "http_error"
    try:
        parsed = json.loads(resp_body) if resp_body else {}
        if isinstance(parsed, dict) and parsed.get("reason"):
            apns_reason = str(parsed["reason"])[:64]
    except json.JSONDecodeError:
        pass
    log.warning(
        "APNs push failed (rc=%s http=%s reason=%s env=%s)",
        rc, http_code, apns_reason, env_name,
    )
    return {
        "status": "failed",
        "push_id": pid,
        "http_status": http_code,
        "reason": apns_reason,
        "apns_env": env_name,
    }


async def send_push(**kwargs: Any) -> dict[str, Any]:
    """Async wrapper running curl off the aiohttp event loop."""
    return await asyncio.to_thread(send_push_sync, **kwargs)
