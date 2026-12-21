"""Owner matching is token-bounded (2026-09-27 review).

"dan's iphone" is a raw substring of "jordan's iphone", so the old
_find_owner_by_hostname handed Dan's correctly-named phone to JORDAN — an adult
device on a child's curfew, the incident class of that night. Columbo now writes
"Dan's iPhone" onto Dan's rotated MACs, so this path is reachable whenever
force-flow first-discovers such a MAC.
"""
import pytest


@pytest.fixture
def owners(patched_module, monkeypatch):
    st = patched_module
    st._config = {
        "family": {
            "jordan": {"role": "child", "personal_devices": [
                {"name": "Jordan's iPhone", "mac": "12:2F:E8:00:0A:10"},
                {"name": "Jordan's MacBook Air", "mac": "6E:C2:5B:00:0A:10"}]},
            "dan": {"role": "parent", "personal_devices": [
                {"name": "Dan's iPad Pro M4 (private)", "mac": "4E:5D:5E:00:0A:10"}]},
        },
        "screens": {}, "shared_devices": {},
    }
    monkeypatch.setattr(st, "_aliases_for_mac", lambda m: [])
    return st


def test_dans_iphone_is_not_jordans(owners):
    assert owners._find_owner_by_hostname("Dan's iPhone")[0] == "dan"
    assert owners._find_owner_by_hostname("Dan’s iPhone")[0] == "dan"
    assert owners._find_owner_by_hostname("Dans-iPhone")[0] == "dan"


def test_jordan_forms_still_match_jordan(owners):
    for h in ("Jordan's iPhone", "Jordans-iPhone", "Jordan’s iPhone", "JordansiPad",
              "Jordans-Macbook-Air", "Jordan's MacBook Air"):
        assert owners._find_owner_by_hostname(h)[0] == "jordan", h


def test_label_match_returns_the_enrolled_mac(owners):
    assert owners._find_owner_by_hostname("Jordans-iPhone") == ("jordan", "12:2F:E8:00:0A:10")


def test_name_buried_in_another_word_is_not_an_owner(owners):
    assert owners._find_owner_by_hostname("Sheridans-iPhone") == (None, None)
    assert owners._find_owner_by_hostname("Brandans-iPad") == (None, None)


def test_generic_names_still_resolve_to_nobody(owners):
    assert owners._find_owner_by_hostname("iPhone") == (None, None)
