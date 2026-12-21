#!/usr/bin/env python3
"""Standalone CLI entrypoint for Le Sanctum Screen-Time."""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Sequence

__version__ = "1.0.0"

REPO_ROOT = Path(__file__).resolve().parent


def _resolve_config_dir(raw: str | None) -> Path:
    if raw:
        return Path(raw).expanduser().resolve()
    env_dir = os.environ.get("SANCTUM_SCREEN_TIME_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".sanctum" / "screen-time").resolve()


def _scaffold_examples(config_dir: Path) -> list[str]:
    config_dir.mkdir(parents=True, exist_ok=True)
    created: list[str] = []
    for src_name, dst_name in (
        ("devices.example.yaml", "devices.yaml"),
        ("holidays.example.yaml", "holidays.yaml"),
    ):
        src = REPO_ROOT / src_name
        dst = config_dir / dst_name
        if dst.exists() or not src.is_file():
            continue
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o600)
        created.append(str(dst))
    return created


def _load_screen_time(config_dir: Path):
    os.environ["SANCTUM_SCREEN_TIME_DIR"] = str(config_dir)
    import screen_time as st

    st.DEVICES_PATH = config_dir / "devices.yaml"
    st.HOLIDAYS_PATH = config_dir / "holidays.yaml"
    st.DB_PATH = config_dir / "usage.db"
    st.HEARTBEAT_PATH = config_dir / "heartbeat.json"
    return st


def create_app(config_dir: Path | None = None):
    """Build a standalone aiohttp Application wired with all /screen/* routes."""
    from aiohttp import web

    target_dir = config_dir or _resolve_config_dir(None)
    st = _load_screen_time(target_dir)
    st._load_config()
    st._load_holidays()
    st._init_db()
    app = web.Application()
    st.register_screen_routes(app)
    return app


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sanctum-screen-time",
        description="Local-first family screen-time enforcement daemon (Le Sanctum).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--config-dir",
        help="Directory holding devices.yaml, holidays.yaml, and usage.db "
             "(defaults to $SANCTUM_SCREEN_TIME_DIR or ~/.sanctum/screen-time).",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host for the HTTP control plane (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=4077,
        help="Bind port for the HTTP control plane (default: 4077).",
    )
    parser.add_argument(
        "--init",
        action="store_true",
        help="Copy starter devices.yaml and holidays.yaml into --config-dir without overwriting existing files.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate devices.yaml and holidays.yaml, print a JSON summary, and exit.",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Logging verbosity (default: INFO).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    config_dir = _resolve_config_dir(args.config_dir)

    if args.init:
        created = _scaffold_examples(config_dir)
        print(json.dumps({"config_dir": str(config_dir), "created": created}, indent=2))
        if not args.check:
            return 0

    if args.check:
        devices_path = config_dir / "devices.yaml"
        if not devices_path.is_file():
            print(
                f"ERROR: missing {devices_path}. Run with --init or copy devices.example.yaml.",
                file=sys.stderr,
            )
            return 1
        st = _load_screen_time(config_dir)
        st._load_config()
        st._load_holidays()
        cfg = st._config or {}
        summary = {
            "ok": True,
            "version": __version__,
            "config_dir": str(config_dir),
            "family_members": sorted((cfg.get("family") or {}).keys()),
            "screens": sorted((cfg.get("screens") or {}).keys()),
            "shared_devices": sorted((cfg.get("shared_devices") or {}).keys()),
            "holidays_loaded": len((st._holidays or {}).get("holidays") or []),
            "custom_holidays_loaded": len((st._holidays or {}).get("custom") or []),
        }
        print(json.dumps(summary, indent=2))
        return 0

    from aiohttp import web

    app = create_app(config_dir)
    web.run_app(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
