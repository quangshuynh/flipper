"""The fees that can be chosen for an estimate."""

import pytest

from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfiles
from web.fee_choices import fee_choices, own_fees


@pytest.fixture
def store(tmp_path):
    return InventoryStore(tmp_path / "inventory.db")


def test_published_fees_are_offered_until_they_belong_to_the_owner(store):
    profiles = FeeProfiles(store)
    offered = dict(fee_choices(profiles))
    assert offered["published:ebay_no_store"] == "eBay, no Store (published fees)"
    assert not any(key.isdecimal() for key in offered)

    fields, message = own_fees(
        profiles, {"fee_profile": "published:ebay_no_store"}, lambda form: None, can_change=True
    )
    (own,) = profiles.list()
    assert fields == {"fee_profile": str(own.internal_id)}
    assert message == " eBay, no Store is now one of your fee profiles."
    offered = dict(fee_choices(profiles))
    assert list(offered)[0] == str(own.internal_id)
    assert "published:ebay_no_store" not in offered
    # A profile that is chosen again is no copy, and it needs no message.
    assert own_fees(profiles, fields, lambda form: None, can_change=True) == (fields, "")


def test_nothing_is_copied_for_a_form_that_will_be_refused(store):
    profiles = FeeProfiles(store)
    form = {"fee_profile": "published:ebay_no_store", "tax": "lots"}

    def check(fields):
        assert fields == {"fee_profile": "", "tax": "lots"}
        raise ValueError("tax must be an amount")

    with pytest.raises(ValueError, match="tax must be"):
        own_fees(profiles, form, check, can_change=True)
    kept = own_fees(profiles, form, lambda fields: None, can_change=False)
    assert kept == ({"fee_profile": "", "tax": "lots"}, "")
    assert profiles.list() == []
