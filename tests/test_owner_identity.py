"""Bare generic hostnames must never resolve to a guessed device owner.

Scar (2026-08-09): Dan's iPad rotated its Private Wi-Fi Address and
re-joined broadcasting the bare hostname "iPad" (no owner name — iOS hides
it once Private Wi-Fi Address / Limit IP Address Tracking is on).
`_find_owner_by_hostname` matched it by substring against Jordan's
"Jordan's iPad Pro" label — the first family member checked, since
`family` is walked in devices.yaml order — and auto-wrote the MAC into
Jordan's personal_devices. Dan's iPad silently inherited Jordan's curfew.

Contract pinned here: a hostname that folds to a bare Apple device-type
word (_GENERIC_APPLE_HOSTNAMES) resolves to (None, None) no matter which
family member is checked first or what labels exist, in either direction
(as the live hostname, or as a previously-stored placeholder label like
"iPad (private)"). Distinguishing hostnames ("Jordan's iPad Pro", a
family member's own name) must keep matching — this is a precision fix,
not a ban on hostname-based identity.

Runs standalone (`python3 test_owner_identity.py`) AND under pytest.
"""
import screen_time as st

_FAMILY = {
    "jordan": {
        "role": "child",
        "personal_devices": [
            {"name": "Jordan's iPhone", "mac": "14:35:B7:00:0A:10"},
            {"name": "Jordan's iPad Pro", "mac": "32:0F:C9:00:0A:10"},
            {"name": "iPad (private)", "mac": "DE:41:C6:00:0A:10"},
        ],
    },
    "dan": {
        "role": "parent",
        "personal_devices": [
            {"name": "Dan's iPhone", "mac": "C4:C1:7D:00:0A:10"},
        ],
    },
}


def _with_family(fn):
    """Run fn with st._config['family'] swapped to _FAMILY, then restore."""
    orig = dict(st._config)
    try:
        st._config = {"family": _FAMILY}
        fn()
    finally:
        st._config = orig


def test_bare_generic_hostname_resolves_to_no_owner():
    """The exact scar: a bare "iPad" must not fall to Jordan (checked first)
    just because his device label contains the substring "ipad"."""
    def scenario():
        owner, mac = st._find_owner_by_hostname("iPad")
        assert (owner, mac) == (None, None), (
            f"bare 'iPad' must resolve to no owner, got owner={owner!r} mac={mac!r}")
    _with_family(scenario)


def test_bare_generic_hostname_variants_resolve_to_no_owner():
    def scenario():
        for hn in ("iPhone", "iPad (private)", "MacBook Pro", "Watch"):
            owner, mac = st._find_owner_by_hostname(hn)
            assert (owner, mac) == (None, None), f"{hn!r} must resolve to no owner, got {(owner, mac)!r}"
    _with_family(scenario)


def test_stored_generic_placeholder_label_cannot_claim_a_new_device():
    """A previously auto-added "iPad (private)" placeholder (Jordan's own,
    legitimately ambiguous) must not let a DIFFERENT new bare hostname match
    it either — same bug from the other direction."""
    def scenario():
        owner, mac = st._find_owner_by_hostname("iPad (private)")
        assert (owner, mac) == (None, None)
    _with_family(scenario)


def test_distinguishing_hostname_still_matches_its_owner():
    """The fix must not break real identity matching."""
    def scenario():
        owner, mac = st._find_owner_by_hostname("Jordan's iPad Pro")
        assert owner == "jordan" and mac == "32:0F:C9:00:0A:10"
    _with_family(scenario)


def test_sanitized_possessive_hostname_still_matches_its_owner():
    """DHCP commonly sanitizes "Jordan's iPhone" -> "Jordans-iPhone"
    (apostrophe dropped, hyphen for the space). The member-name substring
    check is deliberately left loose (not word-bounded) to keep matching
    this — the common case, not an edge case. See the comment in
    _find_owner_by_hostname for the known, accepted tradeoff."""
    def scenario():
        owner, _ = st._find_owner_by_hostname("Jordans-iPhone")
        assert owner == "jordan", f"sanitized possessive hostname must still resolve, got {owner!r}"
    _with_family(scenario)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"{len(fns)} tests passed")
