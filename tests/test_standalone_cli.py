"""Standalone packaging and CLI smoke tests for sanctum-screen-time."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

import cli
import screen_time as st


@pytest.fixture(autouse=True)
def _restore_screen_time_paths(monkeypatch):
    """Keep CLI tests hermetic without reloading screen_time."""
    monkeypatch.setattr(st, "DEVICES_PATH", st.DEVICES_PATH)
    monkeypatch.setattr(st, "HOLIDAYS_PATH", st.HOLIDAYS_PATH)
    monkeypatch.setattr(st, "DB_PATH", st.DB_PATH)
    monkeypatch.setattr(st, "HEARTBEAT_PATH", st.HEARTBEAT_PATH)
    monkeypatch.setattr(st, "_config", dict(st._config or {}))
    monkeypatch.setattr(st, "_holidays", dict(st._holidays or {}))


def test_cli_init_and_check_with_example_configs(tmp_path: Path, capsys) -> None:
    rc_init = cli.main(["--config-dir", str(tmp_path), "--init"])
    assert rc_init == 0
    out_init = json.loads(capsys.readouterr().out)
    assert (tmp_path / "devices.yaml").is_file()
    assert (tmp_path / "holidays.yaml").is_file()
    assert len(out_init["created"]) == 2

    # Second --init never overwrites existing files.
    rc_again = cli.main(["--config-dir", str(tmp_path), "--init"])
    assert rc_again == 0
    out_again = json.loads(capsys.readouterr().out)
    assert out_again["created"] == []

    # --check validates the scaffolded YAML cleanly.
    rc_check = cli.main(["--config-dir", str(tmp_path), "--check"])
    assert rc_check == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["ok"] is True
    assert "kid1" in summary["family_members"]
    assert "living_room_tv" in summary["screens"]
    assert summary["holidays_loaded"] >= 1


def test_cli_check_fails_when_devices_yaml_missing(tmp_path: Path, capsys) -> None:
    rc = cli.main(["--config-dir", str(tmp_path), "--check"])
    assert rc == 1
    assert "missing" in capsys.readouterr().err.lower()


@pytest.mark.asyncio
async def test_standalone_create_app_serves_liveness_and_holidays(tmp_path: Path) -> None:
    cli.main(["--config-dir", str(tmp_path), "--init"])
    app = cli.create_app(tmp_path)
    # Remove background polling loops for fast hermetic HTTP route check.
    app.on_startup.clear()
    async with TestClient(TestServer(app)) as client:
        r_live = await client.get("/screen/liveness")
        assert r_live.status == 200
        body = await r_live.json()
        assert "enforcement_ready" in body

        r_hol = await client.get("/screen/holidays")
        assert r_hol.status == 200
        hol = await r_hol.json()
        assert isinstance(hol.get("holidays"), list)
        assert len(hol["holidays"]) >= 1
