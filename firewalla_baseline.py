"""Generate static Firewalla rules that survive sanctum-firewalla outages.

Why this exists (fail-closed baseline rules):

If the dynamic Sanctum bridge crashes mid-pilot, the household network must
still enforce "no Switch after 8pm". Sanctum's bridge writes a *baseline*
of static rules to Firewalla at install time, then layers dynamic
enforcement (ad-hoc unblocks, homework credits, etc.) on top.

Firewalla evaluates these baseline rules independently of the bridge —
so if the bridge dies, the baseline keeps enforcing. **Default-deny
outside the allow window**, because a crashed enforcer must fail closed,
not open.

Rules layout per device:
  1. Allow rule for the device's category during the schedule window.
  2. Block rule for the device's category outside the schedule window
     (the default-deny that survives a bridge outage).

Schema (input dicts — typically yaml.safe_load() of the source files):

    devices_yaml = {
      "devices": [
        {"mac": "AA:BB:...", "name": "kid-switch", "category": "gaming"},
        ...
      ]
    }

    schedule_yaml = {
      "schedules": {
        "gaming": {
          "weekday_window": ["16:00", "20:00"],
          "weekend_window": ["10:00", "21:00"],
        },
        ...
      }
    }

Devices whose category has no matching schedule emit no baseline rules
(no schedule = no baseline enforcement; their access remains governed
by dynamic enforcement only).
"""
from typing import Any, Dict, List


def generate_baseline_rules(
    devices_yaml: Dict[str, Any],
    schedule_yaml: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Build the paired allow/block baseline ruleset.

    Returns a list of rule dicts. Callers push these to Firewalla via
    ``firewalla_bridge_client.push_rules(rules, tag="sanctum-baseline")``
    so they can be enumerated + removed on ``sanctum uninstall``.
    """
    rules: List[Dict[str, Any]] = []
    schedules = (schedule_yaml or {}).get("schedules", {}) or {}
    for device in (devices_yaml or {}).get("devices", []) or []:
        mac = device.get("mac")
        category = device.get("category")
        if not mac or not category:
            continue
        sched = schedules.get(category)
        if not sched:
            # No schedule for this category = no baseline enforcement.
            # Access remains entirely under dynamic enforcement.
            continue
        scope = "category:" + category
        rules.append(
            {
                "mac": mac,
                "action": "allow",
                "time_window": {
                    "weekday": sched.get("weekday_window"),
                    "weekend": sched.get("weekend_window"),
                },
                "scope": scope,
            }
        )
        rules.append(
            {
                "mac": mac,
                "action": "block",
                "time_window": "outside_allow",
                "scope": scope,
            }
        )
    return rules


def generate_baseline_rules_from_family(
    family_yaml: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """Generate baseline rules from the production family.<child>.schedule schema.

    T1.2-a adapter: production ``devices.yaml`` uses a per-kid schedule shape
    rather than the spec's per-category windows. Each kid's schedule is
    (wake, curfew) per day-type. The allow window is ``[wake, curfew]``;
    outside that window devices are default-deny (block).

    Parent devices are skipped — no baseline enforcement on parent gear.

    Schema::

        family:
          <child_id>:
            role: "kid" | "parent" | ...
            schedule:               # only consulted when role: kid
              weekday: {curfew: "HH:MM", wake: "HH:MM"}
              weekend: {curfew: "HH:MM", wake: "HH:MM"}
            devices:
              - name: ..., mac: AA:BB:...

    Returns the same allow/block rule shape as ``generate_baseline_rules()``;
    ``scope`` is ``child:<child_id>`` rather than ``category:<cat>``.
    Incomplete schedules (missing wake or curfew on either day-type) fail
    safe to zero rules for that child rather than emitting half-defined
    windows.
    """
    rules: List[Dict[str, Any]] = []
    for child_id, child in (family_yaml.get("family") or {}).items():
        if not isinstance(child, dict):
            continue
        if child.get("role") != "kid":
            continue
        sched = child.get("schedule") or {}
        weekday = sched.get("weekday") or {}
        weekend = sched.get("weekend") or {}
        weekday_window = [weekday.get("wake"), weekday.get("curfew")]
        weekend_window = [weekend.get("wake"), weekend.get("curfew")]
        if None in weekday_window or None in weekend_window:
            # Incomplete schedule for a kid — fail-safe to zero rules.
            # A half-defined window would emit an allow that defaults
            # to None..None and would silently swallow enforcement.
            continue
        for d in child.get("devices", []) or []:
            mac = d.get("mac")
            if not mac:
                continue
            scope = "child:" + child_id
            rules.append(
                {
                    "mac": mac,
                    "action": "allow",
                    "time_window": {
                        "weekday": weekday_window,
                        "weekend": weekend_window,
                    },
                    "scope": scope,
                }
            )
            rules.append(
                {
                    "mac": mac,
                    "action": "block",
                    "time_window": "outside_allow",
                    "scope": scope,
                }
            )
    return rules
