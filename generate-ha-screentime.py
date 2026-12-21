#!/usr/bin/env python3
"""generate-ha-screentime — render the Home Assistant screen-time package from
the family registry in instance.yaml, so no child/parent name is hardcoded.

The shipped artifact is ``ha-screen-time.template.yaml`` (PII-free: child/parent
names are @SLUG@/@NAME@/@PARENT@ placeholders, and the per-child entity blocks
sit inside ``# >>>PER_CHILD:<tag>`` / ``# <<<PER_CHILD:<tag>`` markers). This
tool expands one copy of each per-child block per child and substitutes the
primary child + first guardian into the shared parts, writing the real
``ha-screen-time.yaml`` the operator imports into Home Assistant.

Per-family data is read from instance.yaml (the SoT):
  family.children[].name   -> slug (name.lower(), non-alnum stripped) + display
  family.guardians[0].name -> the granted_by default

Military-grade contract:
  - FAIL-CLOSED: no children configured -> exit non-zero, write nothing (an
    empty screen-time package would silently disable every curfew entity).
  - DETERMINISTIC: same instance.yaml -> byte-identical output (no clocks/rng).
  - REVERSIBLE: writes via temp + atomic rename; --check never writes.

Usage:
  generate-ha-screentime.py [--instance PATH] [--template PATH] [--out PATH] [--check]
    --check : render to memory and exit 1 if it differs from --out (drift), else 0.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
DEFAULT_INSTANCE = Path(os.environ.get("SANCTUM_INSTANCE_FILE", str(Path.home() / ".sanctum/instance.yaml")))
DEFAULT_TEMPLATE = HERE / "ha-screen-time.template.yaml"
DEFAULT_OUT = HERE / "ha-screen-time.yaml"

_PER_CHILD_RE = re.compile(
    r"[ \t]*# >>>PER_CHILD:(?P<tag>\w+)\n(?P<body>.*?)[ \t]*# <<<PER_CHILD:\w+\n",
    re.DOTALL,
)


def slugify(name: str) -> str:
    """Family-member slug: lowercased, non-alphanumerics stripped (matches the
    screen-time registry convention — 'Jordan' -> 'jordan')."""
    return "".join(ch for ch in name.lower() if ch.isalnum())


def _children(inst: dict) -> list[dict]:
    fam = inst.get("family") or {}
    return [c for c in (fam.get("children") or []) if isinstance(c, dict) and c.get("name")]


def _primary_parent_slug(inst: dict) -> str:
    fam = inst.get("family") or {}
    guardians = fam.get("guardians") or fam.get("parents") or []
    for g in guardians:
        if isinstance(g, dict) and g.get("name"):
            return slugify(g["name"])
    return "parent"


def _expand_per_child(template: str, children: list[dict]) -> str:
    """Replace each PER_CHILD region with one rendered copy per child."""

    def repl(m: re.Match) -> str:
        body = m.group("body")
        out = []
        for idx, child in enumerate(children):
            slug = slugify(child["name"])
            piece = (
                body.replace("@SLUG@", slug)
                .replace("@NAME@", child["name"])
                .replace("@IDX@", str(idx))
            )
            out.append(piece)
        return "".join(out)

    return _PER_CHILD_RE.sub(repl, template)


def render(instance_path: Path, template_path: Path) -> str:
    inst = yaml.safe_load(instance_path.read_text(encoding="utf-8")) or {}
    children = _children(inst)
    if not children:
        msg = (
            f"no family.children in {instance_path} — refusing to render an empty "
            "screen-time package (it would silently disable every curfew entity). "
            "Run `sanctum onboard` to register the family first."
        )
        raise SystemExit(msg)

    text = template_path.read_text(encoding="utf-8")
    text = _expand_per_child(text, children)
    # Primary child + first guardian fill the shared parts.
    primary = children[0]
    text = text.replace("@SLUG@", slugify(primary["name"]))
    text = text.replace("@NAME@", primary["name"])
    text = text.replace("@PARENT@", _primary_parent_slug(inst))
    text = text.replace("@IDX@", "0")
    if "@" in re.sub(r"https?://[^\s\"']+", "", text):  # placeholders left? (ignore URLs)
        leftover = sorted(set(re.findall(r"@\w+@", text)))
        if leftover:
            raise SystemExit(f"unrendered placeholders remain: {leftover}")
    return text


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Render the HA screen-time package from instance.yaml")
    ap.add_argument("--instance", type=Path, default=DEFAULT_INSTANCE)
    ap.add_argument("--template", type=Path, default=DEFAULT_TEMPLATE)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--check", action="store_true", help="exit 1 if --out is stale vs a fresh render")
    args = ap.parse_args(argv)

    rendered = render(args.instance, args.template)
    # Validate the rendered YAML parses before we ever write it.
    try:
        yaml.safe_load(rendered)
    except yaml.YAMLError as exc:
        print(f"generate-ha-screentime: rendered YAML is invalid: {exc}", file=sys.stderr)
        return 2

    current = args.out.read_text(encoding="utf-8") if args.out.exists() else None
    if args.check:
        if rendered == current:
            print("generate-ha-screentime: in sync")
            return 0
        print("generate-ha-screentime: DRIFT — rendered output differs from", args.out, file=sys.stderr)
        return 1
    if rendered == current:
        print("generate-ha-screentime: already up to date")
        return 0
    tmp = args.out.with_suffix(args.out.suffix + ".tmp")
    tmp.write_text(rendered, encoding="utf-8")
    tmp.replace(args.out)
    print(f"generate-ha-screentime: wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
