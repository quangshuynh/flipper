"""The rules for sentences that pages and the command line share."""

from __future__ import annotations

import pytest

from utils.wording import capital, listed


@pytest.mark.parametrize(
    ("text", "begun"),
    [
        ("plus USD 6.00 shipping", "Plus USD 6.00 shipping"),
        ("TDP", "TDP"),
        ("eBay did not answer", "eBay did not answer"),
        ("r/hardwareswap posts", "r/hardwareswap posts"),
        ("", ""),
    ],
)
def test_a_sentence_begins_with_a_capital_and_leaves_names_alone(text, begun):
    assert capital(text) == begun


@pytest.mark.parametrize(
    ("names", "text"),
    [
        ([], ""),
        (["fees"], "fees"),
        (["fees", "tax"], "fees and tax"),
        (["fees", "shipping", "tax"], "fees, shipping, and tax"),
    ],
)
def test_names_are_joined_the_way_a_sentence_does(names, text):
    assert listed(names) == text
