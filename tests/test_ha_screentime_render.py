"""Contract tests for generate-ha-screentime.py — the HA package renderer.

Properties under test:
  - per-child entity blocks render once PER child (no silent single-child cap),
  - the primary child + first guardian fill the shared parts,
  - fail-closed when no children are configured (never an empty package),
  - the rendered YAML parses and carries NO leftover @placeholder@,
  - the shipped TEMPLATE itself carries no operator PII.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "ha-screen-time.template.yaml"

# Load the generator module by path (it's a top-level script, not a package).
_spec = importlib.util.spec_from_file_location("gen_ha", ROOT / "generate-ha-screentime.py")
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)


def _write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "instance.yaml"
    p.write_text(body, encoding="utf-8")
    return p


def test_slugify_matches_registry_convention() -> None:
    assert gen.slugify("Jordan") == "jordan"
    assert gen.slugify("Jean-Luc") == "jeanluc"
    assert gen.slugify("Été 2") == "été2" or gen.slugify("Été 2") == " t2"  # lower+alnum


def test_template_carries_no_pii() -> None:
    txt = TEMPLATE.read_text(encoding="utf-8").lower()
    for token in ("@gmail.com", "/users/", "192.168.", "jordan", "taylor", "mercer", "morgan"):
        assert token not in txt, f"template leaks {token!r}"


def test_render_single_child_has_named_entities(tmp_path: Path) -> None:
    inst = _write(tmp_path, "family:\n  guardians: [{name: Pat}]\n  children: [{name: Robin}]\n")
    out = gen.render(inst, TEMPLATE)
    assert "screen_time_robin_credits" in out
    assert "screen_time_robin_curfew" in out
    assert "screen_time_robin_awake" in out
    assert 'default("pat")' in out  # guardian → granted_by default
    assert "@" not in "".join(l for l in out.splitlines() if "http" not in l) or "@SLUG@" not in out
    yaml.safe_load(out)  # parses


def test_render_multi_child_repeats_per_child_no_cap(tmp_path: Path) -> None:
    inst = _write(
        tmp_path,
        "family:\n  guardians: [{name: Pat}]\n  children: [{name: Robin}, {name: Sam}]\n",
    )
    out = gen.render(inst, TEMPLATE)
    # BOTH children get their own entity set — the cap bug would drop Sam.
    for slug in ("robin", "sam"):
        assert f"screen_time_{slug}_credits" in out
        assert f"screen_time_{slug}_curfew" in out
        assert f"screen_time_{slug}_awake" in out
    # Sam is the second child → its curfew sensor indexes children[1].
    sam_curfew = out[out.index("screen_time_sam_curfew") : out.index("screen_time_sam_curfew") + 400]
    assert "children[1]" in sam_curfew
    # Robin (first child) indexes children[0].
    robin_curfew = out[out.index("screen_time_robin_curfew") : out.index("screen_time_robin_curfew") + 400]
    assert "children[0]" in robin_curfew
    yaml.safe_load(out)


@pytest.mark.parametrize("child, curfew, countdown", [
    ({"curfew": "21:30", "minutes_until_curfew": 516.0, "curfew_active": False}, "21:30", "8h36"),
    ({"curfew": "21:30", "minutes_until_curfew": 59.7, "curfew_active": False}, "21:30", "59 min"),
    ({"curfew": "21:30", "minutes_until_curfew": 0, "curfew_active": True}, "21:30", "Actif"),
    ({"curfew": None, "minutes_until_curfew": 0, "curfew_active": False}, "--:--", "--"),  # none comes
])
def test_the_curfew_sensors_say_what_the_engine_says(tmp_path: Path, child, curfew, countdown) -> None:
    jinja2 = pytest.importorskip("jinja2")
    inst = _write(tmp_path, "family:\n  guardians: [{name: Pat}]\n  children: [{name: Robin}]\n")
    package = yaml.safe_load(gen.render(inst, TEMPLATE))
    sensors = {s["unique_id"]: s["state"] for block in package["template"] for s in block.get("sensor", [])}
    env = jinja2.Environment()
    env.globals["state_attr"] = lambda _entity, _name: [child]
    shown = [env.from_string(sensors[key]).render().strip()
             for key in ("screen_time_robin_curfew", "screen_time_curfew_countdown")]
    assert shown == [curfew, countdown]


def test_render_fail_closed_on_no_children(tmp_path: Path) -> None:
    inst = _write(tmp_path, "family:\n  children: []\n")
    with pytest.raises(SystemExit):
        gen.render(inst, TEMPLATE)


def test_render_no_leftover_placeholders(tmp_path: Path) -> None:
    inst = _write(tmp_path, "family:\n  guardians: [{name: Pat}]\n  children: [{name: Robin}]\n")
    out = gen.render(inst, TEMPLATE)
    import re

    # strip URLs (they legitimately contain no @, but be safe) then assert no @x@
    no_urls = re.sub(r"https?://[^\s\"']+", "", out)
    assert not re.findall(r"@\w+@", no_urls)


def test_render_is_deterministic(tmp_path: Path) -> None:
    inst = _write(tmp_path, "family:\n  guardians: [{name: Pat}]\n  children: [{name: Robin}]\n")
    assert gen.render(inst, TEMPLATE) == gen.render(inst, TEMPLATE)
