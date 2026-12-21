"""Baseline-rule fallback for Firewalla (Sanctum Family Pass T1.2).

Why this exists: if the dynamic Sanctum bridge crashes mid-pilot, baseline
static rules must still enforce. This is the "household network keeps working"
guarantee from the architecture review.

Layout per device with a category schedule:
  1. Allow rule for the device's category during the schedule window.
  2. Block rule for the device's category outside the schedule window.

The block rule is the default-deny that survives a bridge outage — without
it, a crash would default to *exposure*, not enforcement.
"""
import yaml

from firewalla_baseline import generate_baseline_rules

DEVICES_FIXTURE = """
devices:
  - mac: AA:BB:CC:DD:EE:01
    name: kid-switch
    category: gaming
"""

# YAML quotes on the time strings — bare 16:00 parses as base-60.
SCHEDULE_FIXTURE = """
schedules:
  gaming:
    weekday_window: ["16:00", "20:00"]
    weekend_window: ["10:00", "21:00"]
"""


def _rules_for_mac(rules, mac):
    return [r for r in rules if r["mac"] == mac]


def test_baseline_rules_block_outside_schedule_window():
    rules = generate_baseline_rules(
        yaml.safe_load(DEVICES_FIXTURE),
        yaml.safe_load(SCHEDULE_FIXTURE),
    )
    kid_switch_rules = _rules_for_mac(rules, "AA:BB:CC:DD:EE:01")
    assert len(kid_switch_rules) >= 2, "need at least allow-window + default-deny"
    deny = [r for r in kid_switch_rules if r["action"] == "block"]
    assert deny, "must have a default-deny outside schedule window"


def test_baseline_rules_emit_allow_with_schedule_window():
    rules = generate_baseline_rules(
        yaml.safe_load(DEVICES_FIXTURE),
        yaml.safe_load(SCHEDULE_FIXTURE),
    )
    allow = [r for r in rules if r["action"] == "allow"]
    assert allow, "must emit an allow-window rule"
    tw = allow[0]["time_window"]
    assert tw["weekday"] == ["16:00", "20:00"]
    assert tw["weekend"] == ["10:00", "21:00"]


def test_baseline_skips_devices_with_no_category_schedule():
    devices = yaml.safe_load(
        """
        devices:
          - mac: AA:BB:CC:DD:EE:02
            name: kid-laptop
            category: homework
        """
    )
    rules = generate_baseline_rules(devices, yaml.safe_load(SCHEDULE_FIXTURE))
    assert _rules_for_mac(rules, "AA:BB:CC:DD:EE:02") == [], (
        "device with no matching category schedule should emit no baseline "
        "rules (no schedule = no baseline enforcement)"
    )


def test_baseline_rules_carry_category_scope():
    rules = generate_baseline_rules(
        yaml.safe_load(DEVICES_FIXTURE),
        yaml.safe_load(SCHEDULE_FIXTURE),
    )
    for r in _rules_for_mac(rules, "AA:BB:CC:DD:EE:01"):
        assert r["scope"] == "category:gaming"


def test_empty_yaml_inputs_yield_empty_rules():
    assert generate_baseline_rules({}, {}) == []
    assert generate_baseline_rules({"devices": []}, {"schedules": {}}) == []


# --- T1.2-a: production family.<child>.schedule schema adapter ---------------

FAMILY_FIXTURE = """
family:
  alice:
    role: kid
    schedule:
      weekday:
        curfew: "20:00"
        wake: "07:00"
      weekend:
        curfew: "21:00"
        wake: "08:00"
    devices:
      - name: alice-switch
        mac: AA:BB:CC:DD:EE:01
      - name: alice-ipad
        mac: AA:BB:CC:DD:EE:02
  parent_user:
    role: parent
    devices:
      - name: parent-mac
        mac: AA:BB:CC:DD:EE:03
"""


def test_family_schema_emits_allow_block_per_kid_device():
    from firewalla_baseline import generate_baseline_rules_from_family
    family = yaml.safe_load(FAMILY_FIXTURE)
    rules = generate_baseline_rules_from_family(family)
    # 2 kid devices x 2 rules each = 4 rules total. Parent devices skipped.
    kid_macs = {"AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"}
    found_macs = {r["mac"] for r in rules}
    assert found_macs == kid_macs, f"expected only kid MACs, got {found_macs}"
    assert len([r for r in rules if r["action"] == "allow"]) == 2
    assert len([r for r in rules if r["action"] == "block"]) == 2


def test_family_schema_skips_parents():
    from firewalla_baseline import generate_baseline_rules_from_family
    family = yaml.safe_load(FAMILY_FIXTURE)
    rules = generate_baseline_rules_from_family(family)
    parent_mac = "AA:BB:CC:DD:EE:03"
    assert not any(r["mac"] == parent_mac for r in rules), (
        "parent device must NOT have baseline rules"
    )


def test_family_schema_window_is_wake_to_curfew():
    from firewalla_baseline import generate_baseline_rules_from_family
    family = yaml.safe_load(FAMILY_FIXTURE)
    rules = generate_baseline_rules_from_family(family)
    alice_switch_allow = next(
        r for r in rules
        if r["mac"] == "AA:BB:CC:DD:EE:01" and r["action"] == "allow"
    )
    weekday_window = alice_switch_allow["time_window"]["weekday"]
    # window is [wake, curfew] — wake=07:00, curfew=20:00
    assert weekday_window == ["07:00", "20:00"], f"got {weekday_window}"
