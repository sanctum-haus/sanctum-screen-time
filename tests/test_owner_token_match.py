"""An owner is found by whole words.

A name can stand inside another word. A plain text search would then give the
device of one person to somebody else, and with it a curfew.
"""
import pytest


@pytest.fixture
def owners(patched_module, monkeypatch):
    st = patched_module
    st._config = {
        "family": {
            "jordan": {"role": "child", "personal_devices": [
                {"name": "Jordan's iPhone", "mac": "02:00:00:00:0A:10"},
                {"name": "Jordan's MacBook Air", "mac": "02:00:00:00:0A:28"}]},
            "morgan": {"role": "parent", "personal_devices": [
                {"name": "Morgan's iPad Pro M4 (private)", "mac": "02:00:00:00:0A:29"}]},
        },
        "screens": {}, "shared_devices": {},
    }
    monkeypatch.setattr(st, "_aliases_for_mac", lambda m: [])
    return st


def test_every_form_of_a_name_finds_its_owner(owners):
    assert owners._find_owner_by_hostname("Morgan's iPhone")[0] == "morgan"
    assert owners._find_owner_by_hostname("Morgan’s iPhone")[0] == "morgan"
    assert owners._find_owner_by_hostname("Morgans-iPhone")[0] == "morgan"


def test_a_label_is_not_found_inside_a_longer_name(owners):
    owners._config["family"]["jordan"]["personal_devices"].append(
        {"name": "Glenmorgan's iPhone", "mac": "02:00:00:00:0A:2A"})
    assert owners._find_owner_by_hostname("Morgan's iPhone")[0] == "morgan"


def test_jordan_forms_still_match_jordan(owners):
    for h in ("Jordan's iPhone", "Jordans-iPhone", "Jordan’s iPhone", "JordansiPad",
              "Jordans-Macbook-Air", "Jordan's MacBook Air"):
        assert owners._find_owner_by_hostname(h)[0] == "jordan", h


def test_label_match_returns_the_enrolled_mac(owners):
    assert owners._find_owner_by_hostname("Jordans-iPhone") == ("jordan", "02:00:00:00:0A:10")


def test_name_buried_in_another_word_is_not_an_owner(owners):
    assert owners._find_owner_by_hostname("Glenmorgans-iPhone") == (None, None)
    assert owners._find_owner_by_hostname("Bjordans-iPad") == (None, None)


def test_generic_names_still_resolve_to_nobody(owners):
    assert owners._find_owner_by_hostname("iPhone") == (None, None)
