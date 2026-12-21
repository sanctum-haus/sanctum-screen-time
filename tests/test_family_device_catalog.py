"""Family-device recognition catalog (2026-07-18): OUI + hostname coverage
for the devices a normal family owns, and the 'tv' category's parity with
gaming/streaming in the auto-assign path."""
import re

import pytest

import screen_time as st


@pytest.fixture
def oui_config(patched_module, monkeypatch):
    st = patched_module
    cats = {
        "gaming": ["2C:54:91", "00:D9:D1", "04:03:D6", "C8:3F:26"],
        "valve": ["2C:A1:F2"],
        "streaming": ["B0:A7:37", "44:0F:B4", "54:60:09"],
        "tv": ["90:48:6C"],
    }
    monkeypatch.setattr(st, "_cfg", lambda k, d=None: (
        cats if k == "oui_categories" else ({} if d is None else d)))
    monkeypatch.setattr(st, "_config", {"infrastructure_prefixes": []})
    return st


@pytest.mark.parametrize("mac,expect_cat,expect_mfr", [
    ("2C:54:91:00:0A:12", "gaming", "Microsoft Xbox"),
    ("00:D9:D1:00:0A:10", "gaming", "Sony PlayStation"),
    ("04:03:D6:00:0A:30", "gaming", "Nintendo"),
    ("B0:A7:37:00:0A:10", "streaming", "Roku"),
    ("44:0F:B4:00:0A:10", "streaming", "Google"),
    ("90:48:6C:00:0A:10", "tv", "TCL"),
])
def test_oui_catalog(oui_config, mac, expect_cat, expect_mfr):
    cat, mfr = oui_config._classify_mac(mac)
    assert (cat, mfr) == (expect_cat, expect_mfr)


@pytest.mark.parametrize("hostname,expect_cat", [
    ("XboxOne", "gaming"),
    ("PS5-FE3A2A", "gaming"),
    ("steamdeck", "gaming"),
    ("amazon-8e4059421", "streaming"),
    ("Chromecast-Kitchen", "streaming"),
    ("LGwebOSTV", "tv"),
    ("hisense-bedroom", "tv"),
    ("Quest3-jordan", "vr"),
    # "RealityDevice" is Apple Vision Pro's DEFAULT name, not a Meta Quest.
    # Classifying it "vr" once enrolled the haus AVP — a parent's device —
    # under the wrong mental model (2026-08-04), so _classify_mac deliberately
    # excludes it from the quest/oculus/vive branch and returns apple_device.
    # This expectation predated that decision.
    ("RealityDevice", "apple_device"),
    ("LAPTOP-ROGStrix", "computer"),
    ("Taylors-iPad", "apple_device"),
    ("Pixel-9-Pro-XL", "android_device"),
])
def test_hostname_hints(oui_config, hostname, expect_cat):
    cat, _ = oui_config._classify_mac("F6:00:00:00:0A:10", hostname)
    assert cat == expect_cat, f"{hostname} -> {cat}"


def test_tv_included_in_auto_assign_source():
    """The auto-assign gate must treat smart-TV panels like consoles.

    Was a count of a repeated source literal; that broke the moment the gate
    was hoisted into a single `_screen_class` variable feeding all three
    discovery branches (NIC-sibling adoption, 2026-07-25) — a refactor that
    strengthened the very invariant the test guards. Assert the gate itself
    instead: whatever spelling it uses, every self-streaming category must be
    in it and no personal-device category may be."""
    import inspect
    src = inspect.getsource(st)
    gate = re.search(r'_screen_class\s*=\s*category in \(([^)]*)\)', src)
    assert gate, "discovery must gate auto-assign on a category tuple"
    cats = {c.strip().strip('"\'') for c in gate.group(1).split(",") if c.strip()}
    assert {"gaming", "valve", "streaming", "tv"} <= cats
    assert not cats & {"apple_device", "android_device", "computer", "unknown"}
