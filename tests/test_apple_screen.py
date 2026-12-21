"""Apple on-device Screen Time contract, APNs ES256 push, and canary tests."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

import apple_push
import apple_screen
from tests.test_agent_api import FakeReq, _active_curfew, _body, _inactive_curfew, _ok_handler, _pair_and_register


VALID_APNS_TOKEN = "a" * 64


# ── Pure contract: apple_screen.py ────────────────────────────────────


def test_build_schedules_valid_and_invalid():
    assert apple_screen.build_schedules("21:00", "07:00") == [
        {
            "id": "curfew",
            "start_hour": 21,
            "start_minute": 0,
            "end_hour": 7,
            "end_minute": 0,
            "repeats": True,
            "action": "lock",
        }
    ]
    assert apple_screen.build_schedules("21:00", "21:00") == []
    assert apple_screen.build_schedules(None, "07:00") == []
    assert apple_screen.build_schedules("99:99", "07:00") == []


def test_directive_shapes_and_precedence():
    now = datetime(2026, 12, 13, 14, 0, 0)
    exp = datetime(2026, 12, 13, 15, 0, 0)
    d = apple_screen.directive(
        "lock",
        None,
        hold_kind="pause",
        hold_expires_at=exp,
        curfew_at="21:00",
        wake_at="07:00",
        reason="study",
        now=now,
    )
    assert d["shield"] == "on"
    assert d["hold_kind"] == "pause"
    assert d["hold_expires_at"] == exp.isoformat()
    assert d["next_transition_at"] == exp.isoformat()
    assert d["reason"] == "study"
    assert d["policy_version"] == int(now.timestamp())
    assert len(d["schedules"]) == 1
    assert d["apple"]["enforcement"] == "on_device"
    assert d["apple"]["clears_system_downtime"] is False

    grant = datetime(2026, 12, 13, 21, 30, 0)
    d_open = apple_screen.directive("allow", grant, now=now)
    assert d_open["shield"] == "off"
    assert d_open["grant_until"] == grant.isoformat()
    assert d_open["next_transition_at"] == grant.isoformat()
    assert d_open["reason"] == "override"


def test_parse_beat_valid_and_validation_errors():
    parsed = apple_screen.parse_beat(
        {
            "shielded": True,
            "authorization": "authorized",
            "apns_token": VALID_APNS_TOKEN.upper(),
            "apns_env": "development",
            "push_id": "p-abc123_XYZ",
            "schedule_count": 2,
            "source": "push_ext",
            "app_version": "2.0.0-1",
            "foreground_app": "ignored_for_apple_table",
        }
    )
    assert parsed["shielded"] is True
    assert parsed["authorization"] == "authorized"
    assert parsed["apns_token"] == VALID_APNS_TOKEN
    assert parsed["apns_env"] == "development"
    assert parsed["push_id"] == "p-abc123_XYZ"
    assert parsed["schedule_count"] == 2
    assert parsed["source"] == "push_ext"
    assert parsed["app_version"] == "2.0.0-1"

    assert apple_screen.parse_beat({})["shielded"] is None

    for bad in (
        "not-a-dict",
        {"shielded": "yes"},
        {"authorization": "maybe"},
        {"apns_token": "short"},
        {"apns_token": "z" * 64},
        {"apns_env": "staging"},
        {"push_id": "bad/id with spaces"},
        {"schedule_count": True},
        {"schedule_count": -1},
        {"schedule_count": 65},
        {"source": "hack"},
        {"app_version": "bad version!"},
    ):
        with pytest.raises(apple_screen.BeatError):
            apple_screen.parse_beat(bad)


def test_hmac_sign_verify_and_swift_vector_parity():
    # Vector verified byte-for-byte against Swift CryptoKit PushVerifier.
    tok = "tok_test_abc123XYZ"
    sha = hashlib.sha256(tok.encode("utf-8")).hexdigest()
    sig = apple_screen.sign_push_directive(
        sha,
        push_id="p-deadbeef01",
        action="lock",
        expires_at="2026-12-13T15:01:00",
        ts=1797190000,
        reason="pause",
    )
    assert sig == "8fca875110495736ca9d024feee403a164f079cf12f9f097138dcb18d6328e18"
    assert apple_screen.verify_push_directive(
        tok,
        push_id="p-deadbeef01",
        action="lock",
        expires_at="2026-12-13T15:01:00",
        ts=1797190000,
        reason="pause",
        signature_hex=sig,
    )
    # Tamper any field -> rejected
    assert not apple_screen.verify_push_directive(
        tok,
        push_id="p-deadbeef01",
        action="allow",
        expires_at="2026-12-13T15:01:00",
        ts=1797190000,
        reason="pause",
        signature_hex=sig,
    )
    assert not apple_screen.verify_push_directive(
        "wrong-token",
        push_id="p-deadbeef01",
        action="lock",
        expires_at="2026-12-13T15:01:00",
        ts=1797190000,
        reason="pause",
        signature_hex=sig,
    )


def test_assess_canary_all_states():
    now = datetime(2026, 12, 13, 14, 30, 0)
    fresh = (now - timedelta(seconds=20)).isoformat()
    stale = (now - timedelta(hours=3)).isoformat()

    # Revoked always escalates
    v = apple_screen.assess_canary({"authorization": "denied", "shielded": True, "reported_at": fresh}, "on", now)
    assert v["status"] == "revoked" and v["needs_escalation"] is True

    # Pending push inside grace
    v = apple_screen.assess_canary(
        {
            "authorization": "authorized",
            "shielded": False,
            "reported_at": fresh,
            "last_push_id": "p-1",
            "last_push_sent_at": (now - timedelta(seconds=15)).isoformat(),
            "last_push_acked_id": None,
        },
        "on",
        now,
    )
    assert v["status"] == "push_pending" and v["needs_escalation"] is False

    # Overdue unacked push escalates
    v = apple_screen.assess_canary(
        {
            "authorization": "authorized",
            "shielded": False,
            "reported_at": fresh,
            "last_push_id": "p-1",
            "last_push_sent_at": (now - timedelta(seconds=120)).isoformat(),
            "last_push_acked_id": None,
        },
        "on",
        now,
    )
    assert v["status"] == "unconfirmed" and v["needs_escalation"] is True

    # Never reported yet
    v = apple_screen.assess_canary({"authorization": None, "shielded": None}, "on", now)
    assert v["status"] == "unconfirmed" and v["needs_escalation"] is True

    # Drift (expected on, phone says False)
    v = apple_screen.assess_canary(
        {"authorization": "authorized", "shielded": False, "reported_at": fresh},
        "on",
        now,
    )
    assert v["status"] == "drift" and v["needs_escalation"] is True

    # Stale beat
    v = apple_screen.assess_canary(
        {"authorization": "authorized", "shielded": True, "reported_at": stale},
        "on",
        now,
    )
    assert v["status"] == "stale" and v["needs_escalation"] is True

    # Unknown authorization
    v = apple_screen.assess_canary(
        {"authorization": "unknown", "shielded": True, "reported_at": fresh},
        "on",
        now,
    )
    assert v["status"] == "unconfirmed" and v["needs_escalation"] is True

    # Confirmed
    v = apple_screen.assess_canary(
        {
            "authorization": "authorized",
            "shielded": True,
            "reported_at": fresh,
            "last_push_id": "p-1",
            "last_push_sent_at": fresh,
            "last_push_acked_id": "p-1",
        },
        "on",
        now,
    )
    assert v["status"] == "confirmed" and v["needs_escalation"] is False


# ── APNs ES256 pusher: apple_push.py ──────────────────────────────────


def test_apns_config_permissions_and_load(tmp_path, monkeypatch):
    monkeypatch.setattr(apple_push, "APNS_DISABLED", False)
    cfg_path = tmp_path / "apns.json"
    key_path = tmp_path / "AuthKey.p8"
    key_path.write_text("dummy-key", encoding="utf-8")
    cfg_path.write_text(
        json.dumps(
            {
                "team_id": "TEAM123456",
                "key_id": "KEY1234567",
                "bundle_id": "fyi.sanctum.screen",
                "key_path": str(key_path),
            }
        ),
        encoding="utf-8",
    )

    # World-readable config refused
    os.chmod(cfg_path, 0o644)
    os.chmod(key_path, 0o600)
    assert apple_push.load_config(cfg_path) == (None, "secret_world_readable")

    # World-readable key refused
    os.chmod(cfg_path, 0o600)
    os.chmod(key_path, 0o644)
    assert apple_push.load_config(cfg_path) == (None, "key_world_readable")

    # Strict 0600 on both succeeds
    os.chmod(key_path, 0o600)
    cfg, err = apple_push.load_config(cfg_path)
    assert err is None and cfg is not None
    assert cfg.team_id == "TEAM123456"
    assert cfg.key_id == "KEY1234567"
    assert cfg.default_env == "development"


def test_apns_real_openssl_es256_jwt_and_cache(tmp_path):
    key_path = tmp_path / "test_es256.p8"
    proc = subprocess.run(
        ["/usr/bin/openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(key_path)],
        capture_output=True,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    os.chmod(key_path, 0o600)

    cfg = apple_push.ApnsConfig(
        team_id="TEAM123456",
        key_id="KEY1234567",
        key_path=key_path,
        bundle_id="fyi.sanctum.screen",
    )
    jwt1 = apple_push.make_apns_jwt(cfg, now_ts=1700000000)
    parts = jwt1.split(".")
    assert len(parts) == 3
    sig_padded = parts[2] + "=" * (-len(parts[2]) % 4)
    raw_sig = base64.urlsafe_b64decode(sig_padded)
    assert len(raw_sig) == 64  # IEEE P1363 r||s for P-256

    # Cached within TTL
    jwt2 = apple_push.make_apns_jwt(cfg, now_ts=1700000100)
    assert jwt2 == jwt1

    # Rotates after TTL
    jwt3 = apple_push.make_apns_jwt(cfg, now_ts=1700000000 + apple_push.JWT_TTL_SECONDS + 10)
    assert jwt3 != jwt1


def test_build_apns_payload_hmac_verifies_when_reason_none():
    agent_token = "agent-secret-token-001"
    token_sha = hashlib.sha256(agent_token.encode("utf-8")).hexdigest()
    pid, payload = apple_push.build_apns_payload(
        token_sha256=token_sha,
        action="lock",
        expires_at="2026-12-13T15:00:00",
        reason=None,
        push_id="p-test01",
        ts=1797190000,
    )
    assert pid == "p-test01"
    assert payload["aps"]["mutable-content"] == 1
    assert payload["aps"]["interruption-level"] == "time-sensitive"
    s = payload["sanctum"]
    assert apple_screen.verify_push_directive(
        agent_token,
        push_id=s["push_id"],
        action=s["action"],
        expires_at=s["expires_at"],
        ts=s["ts"],
        reason=s["reason"],
        signature_hex=s["hmac"],
    )


def test_send_push_sync_http_outcomes():
    cfg = apple_push.ApnsConfig(
        team_id="T", key_id="K", key_path=Path("/dev/null"), bundle_id="fyi.sanctum.screen"
    )
    fake_sign = lambda _msg, _kp: b"\x11" * 64
    token_sha = "b" * 64

    captured = []

    def ok_curl(argv, body):
        captured.append((argv, json.loads(body.decode("utf-8"))))
        return 0, "\n200", ""

    res = apple_push.send_push_sync(
        apns_token=VALID_APNS_TOKEN,
        token_sha256=token_sha,
        action="lock",
        expires_at="2026-12-13T15:00:00",
        reason="pause",
        apns_env="production",
        cfg=cfg,
        curl_runner=ok_curl,
        sign_fn=fake_sign,
    )
    assert res["status"] == "sent"
    assert res["http_status"] == 200
    assert res["apns_env"] == "production"
    assert f"https://api.push.apple.com:443/3/device/{VALID_APNS_TOKEN}" in captured[0][0]

    bad_res = apple_push.send_push_sync(
        apns_token=VALID_APNS_TOKEN,
        token_sha256=token_sha,
        action="lock",
        expires_at="2026-12-13T15:00:00",
        cfg=cfg,
        curl_runner=lambda _a, _b: (0, '{"reason":"BadDeviceToken"}\n400', ""),
        sign_fn=fake_sign,
    )
    assert bad_res["status"] == "failed"
    assert bad_res["reason"] == "BadDeviceToken"
    assert bad_res["http_status"] == 400

    skip_res = apple_push.send_push_sync(
        apns_token="not-hex",
        token_sha256=token_sha,
        action="lock",
        cfg=cfg,
        sign_fn=fake_sign,
    )
    assert skip_res == {"status": "skipped", "reason": "no_apns_token"}


# ── Engine integration: screen_time.py routes & push hooks ──────────────


async def _register_ios_phone(st, device="jordans-iphone"):
    st._config["family"]["jordan"]["personal_devices"].append(
        {"name": "Jordan's iPhone", "mac": "AA:BB:CC:DD:EE:99"}
    )
    return await _pair_and_register(st, device, platform="ios")


async def test_ios_policy_beat_and_canary_closed_loop(patched_module, monkeypatch):
    st = patched_module
    _inactive_curfew(st, minutes_to_curfew=120)
    token = await _register_ios_phone(st)

    # Initial policy has Apple directive + curfew schedules
    pol_resp = await st.handle_screen_agent_policy(FakeReq(token=token))
    assert pol_resp.status == 200
    pol = _body(pol_resp)
    assert pol["shield"] == "off"
    assert len(pol["schedules"]) == 1
    assert pol["apple"]["clears_system_downtime"] is False

    # Phone posts initial heartbeat with APNs token & authorized status
    beat_resp = await st.handle_screen_agent_beat(
        FakeReq(
            path="/screen/agent/beat",
            method="POST",
            token=token,
            payload={
                "shielded": False,
                "authorization": "authorized",
                "apns_token": VALID_APNS_TOKEN,
                "apns_env": "development",
                "schedule_count": 1,
                "source": "app",
                "app_version": "2.0.0-1",
            },
        )
    )
    assert beat_resp.status == 200

    # GET /screen/apple reports confirmed and NEVER leaks raw APNs or agent tokens
    apple_resp = await st.handle_screen_apple(FakeReq(path="/screen/apple", remote="127.0.0.1"))
    assert apple_resp.status == 200
    apple_body = _body(apple_resp)
    assert VALID_APNS_TOKEN not in apple_resp.text
    assert token not in apple_resp.text
    assert len(apple_body["devices"]) == 1
    dev = apple_body["devices"][0]
    assert dev["device"] == "jordans-iphone"
    assert dev["apns_registered"] is True
    assert dev["canary"]["status"] == "confirmed"
    assert dev["canary"]["needs_escalation"] is False

    # Pause hold triggers push -> canary moves to push_pending -> push_ext ack -> confirmed
    sent_pushes = []

    async def fake_send_push(**kwargs):
        sent_pushes.append(kwargs)
        return {"status": "sent", "push_id": "p-study01", "http_status": 200, "apns_env": "development"}

    monkeypatch.setattr(apple_push, "send_push", fake_send_push)
    st._hold_set("jordan", "pause", "study", "parent", minutes=45)
    push_res = await st._apple_notify_targets(
        ["jordan"], "lock", expires_at=(datetime.now() + timedelta(minutes=45)).isoformat(), reason="study"
    )
    assert len(push_res) == 1 and push_res[0]["status"] == "sent"
    assert sent_pushes[0]["action"] == "lock"

    pending_body = _body(await st.handle_screen_apple(FakeReq(path="/screen/apple", remote="127.0.0.1")))
    assert pending_body["devices"][0]["canary"]["status"] == "push_pending"

    # SanctumPush posts confirmation beat with push_id + shielded=True
    ack_resp = await st.handle_screen_agent_beat(
        FakeReq(
            path="/screen/agent/beat",
            method="POST",
            token=token,
            payload={
                "shielded": True,
                "authorization": "authorized",
                "push_id": "p-study01",
                "schedule_count": 2,
                "source": "push_ext",
            },
        )
    )
    assert ack_resp.status == 200
    confirmed_body = _body(await st.handle_screen_apple(FakeReq(path="/screen/apple", remote="127.0.0.1")))
    assert confirmed_body["devices"][0]["canary"]["status"] == "confirmed"
    assert confirmed_body["devices"][0]["last_source"] == "push_ext"
    assert confirmed_body["devices"][0]["last_push_acked_id"] == "p-study01"


async def test_policy_override_opens_curfew_but_pause_beats_override(patched_module):
    st = patched_module
    _active_curfew(st)
    token = await _register_ios_phone(st)

    # Active curfew -> lock
    assert _body(await st.handle_screen_agent_policy(FakeReq(token=token)))["mode"] == "lock"

    # Member override -> allow with grant_until
    grant = datetime.now() + timedelta(minutes=30)
    st._overrides["jordan"] = grant
    pol = _body(await st.handle_screen_agent_policy(FakeReq(token=token)))
    assert pol["mode"] == "allow"
    assert pol["shield"] == "off"
    assert pol["grant_until"] == grant.isoformat()

    # Active pause hold overrides the grant -> lock
    st._hold_set("jordan", "pause", "study", "parent", minutes=45)
    pol2 = _body(await st.handle_screen_agent_policy(FakeReq(token=token)))
    assert pol2["mode"] == "lock"
    assert pol2["shield"] == "on"
    assert pol2["hold_kind"] == "pause"
    assert pol2["hold_expires_at"] is not None


async def test_apple_routes_parent_gated_and_push_mothma_invariant(patched_module, monkeypatch):
    st = patched_module
    _inactive_curfew(st, minutes_to_curfew=120)
    monkeypatch.setenv("SCREEN_CONTROL_TOKEN", "parent-secret")
    token = await _register_ios_phone(st)

    # Off-box unauthenticated -> 401; agent token -> 403
    for path, method in (("/screen/apple", "GET"), ("/screen/apple/push", "POST")):
        r_noauth = await st.screen_auth_guard(FakeReq(path=path, method=method), _ok_handler())
        assert r_noauth.status == 401
        r_agent = await st.screen_auth_guard(FakeReq(path=path, method=method, token=token), _ok_handler())
        assert r_agent.status == 403

    # Seed APNs token on phone
    await st.handle_screen_agent_beat(
        FakeReq(
            path="/screen/agent/beat",
            method="POST",
            token=token,
            payload={"apns_token": VALID_APNS_TOKEN, "apns_env": "development"},
        )
    )

    seen = []

    async def fake_send_push(**kwargs):
        seen.append(kwargs)
        return {"status": "sent", "push_id": "p-manual01", "http_status": 200, "apns_env": "development"}

    monkeypatch.setattr(apple_push, "send_push", fake_send_push)

    # POST /screen/apple/push with action=lock and no minutes enforces bounded expiry
    resp = await st.handle_screen_apple_push(
        FakeReq(
            path="/screen/apple/push",
            method="POST",
            remote="127.0.0.1",
            payload={"device": "jordans-iphone", "action": "lock", "reason": "force_quit_test"},
        )
    )
    assert resp.status == 200
    body = _body(resp)
    assert body["action"] == "lock"
    assert body["expires_at"] is not None
    assert seen[0]["expires_at"] == body["expires_at"]
    assert seen[0]["reason"] == "force_quit_test"

    # Bad minutes -> 400
    bad = await st.handle_screen_apple_push(
        FakeReq(
            path="/screen/apple/push",
            method="POST",
            remote="127.0.0.1",
            payload={"device": "jordans-iphone", "action": "lock", "minutes": 9999},
        )
    )
    assert bad.status == 400

    # Unpaired iOS target -> 404
    not_ios = await st.handle_screen_apple_push(
        FakeReq(
            path="/screen/apple/push",
            method="POST",
            remote="127.0.0.1",
            payload={"device": "test_tv", "action": "lock"},
        )
    )
    assert not_ios.status == 404


async def test_pause_resume_and_override_invoke_apple_push(patched_module, monkeypatch):
    st = patched_module
    _inactive_curfew(st, minutes_to_curfew=120)
    st._config["family"]["jordan"]["enforce_personal"] = "macpause"
    token = await _register_ios_phone(st)
    await st.handle_screen_agent_beat(
        FakeReq(
            path="/screen/agent/beat",
            method="POST",
            token=token,
            payload={"apns_token": VALID_APNS_TOKEN, "apns_env": "development"},
        )
    )

    pushes = []

    async def fake_send_push(**kwargs):
        pushes.append(kwargs)
        return {"status": "sent", "push_id": f"p-{len(pushes)}", "http_status": 200}

    async def fake_block_macs(_session, macs, _reason):
        return [{"mac": m, "ok": True, "error": None} for m in macs]

    async def fake_unblock_macs(_session, macs, _reason):
        return [{"mac": m, "ok": True, "error": None} for m in macs]

    monkeypatch.setattr(apple_push, "send_push", fake_send_push)
    monkeypatch.setattr(st, "_apply_block_macs", fake_block_macs)
    monkeypatch.setattr(st, "_apply_unblock_macs", fake_unblock_macs)
    monkeypatch.setattr(st, "_block_services", AsyncMock(return_value={"ok": True}))
    monkeypatch.setattr(st, "_unblock_services", AsyncMock(return_value=True))

    # Block Jordan -> push lock
    r_blk = await st.handle_screen_block(
        FakeReq(path="/screen/block", method="POST", remote="127.0.0.1", payload={"target": "jordan", "minutes": 30})
    )
    assert r_blk.status == 200
    assert pushes[-1]["action"] == "lock"
    assert pushes[-1]["expires_at"] is not None

    # Unblock Jordan -> push allow
    r_unblk = await st.handle_screen_unblock(
        FakeReq(path="/screen/unblock", method="POST", remote="127.0.0.1", payload={"target": "jordan"})
    )
    assert r_unblk.status == 200
    assert pushes[-1]["action"] == "allow"

    # Pause kids -> push lock; Resume kids -> push allow
    r_pause = await st.handle_screen_pause(
        FakeReq(path="/screen/pause", method="POST", remote="127.0.0.1", payload={"who": "kids", "duration_minutes": 45, "reason": "study"})
    )
    assert r_pause.status == 200
    assert pushes[-1]["action"] == "lock"
    assert pushes[-1]["expires_at"] is not None

    r_resume = await st.handle_screen_resume(
        FakeReq(path="/screen/resume", method="POST", remote="127.0.0.1", payload={"who": "kids"})
    )
    assert r_resume.status == 200
    assert pushes[-1]["action"] == "allow"

    # Override Jordan -> push allow with expires_at
    r_ovr = await st.handle_screen_override(
        FakeReq(path="/screen/override", method="POST", remote="127.0.0.1", payload={"target": "jordan", "minutes": 20})
    )
    assert r_ovr.status == 200
    assert pushes[-1]["action"] == "allow"
    assert pushes[-1]["expires_at"] is not None
