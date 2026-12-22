"""Links to marketplace searches, for the owner to open while researching a price.

Flipper only writes these addresses and never requests them. The marketplaces' terms do not allow
automated collection of their pages, so a person reads the results and enters what they found.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote, urlencode

MAX_QUERY_LENGTH = 200


@dataclass(frozen=True)
class SearchLink:
    site: str  # the marketplace's name, "eBay"
    label: str  # stands on its own as link text, "eBay sold listings"
    url: str
    shows: Literal["sold", "asking"]  # what sellers got, or only what they ask


def search_links(query: str) -> tuple[SearchLink, ...]:
    """Return the links, sold listings first because only a sale shows what an item is worth."""
    text = " ".join(query.split())
    if not text:
        raise ValueError("Enter what to search for.")
    if len(text) > MAX_QUERY_LENGTH:
        raise ValueError(f"Search text must be at most {MAX_QUERY_LENGTH} characters.")
    ebay = "https://www.ebay.com/sch/i.html"
    return (
        SearchLink(
            "eBay",
            "eBay sold listings",
            _address(ebay, _nkw=text, LH_Sold="1", LH_Complete="1"),
            "sold",
        ),
        SearchLink("eBay", "eBay active listings", _address(ebay, _nkw=text), "asking"),
        SearchLink(
            "Facebook Marketplace",
            "Facebook Marketplace listings",
            _address("https://www.facebook.com/marketplace/search/", query=text),
            "asking",
        ),
        SearchLink(
            "Mercari",
            "Mercari listings",
            _address("https://www.mercari.com/search/", keyword=text),
            "asking",
        ),
        SearchLink(
            "r/hardwareswap",
            "r/hardwareswap posts, newest first",
            _address(
                "https://www.reddit.com/r/hardwareswap/search/",
                q=text,
                restrict_sr="1",  # stay inside this subreddit
                sort="new",
            ),
            "asking",
        ),
        SearchLink(
            "Swappa", "Swappa listings", _address("https://swappa.com/search", q=text), "asking"
        ),
    )


def _address(page: str, **parameters: str) -> str:
    # quote writes a space as %20. The default, "+", means a space only to form decoders.
    return f"{page}?{urlencode(parameters, quote_via=quote)}"
