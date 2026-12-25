"""Links to marketplace searches, for the owner to open while researching a price.

Flipper only writes these addresses and never requests them. The marketplaces' terms do not allow
automated collection of their pages, so a person reads the results and enters what they found.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote, urlencode

from hardware.catalog import UnknownCategoryError, category, title_details
from inventory.details import ItemDetails

MAX_QUERY_LENGTH = 200


@dataclass(frozen=True)
class SearchLink:
    site: str  # the marketplace's name, "eBay"
    label: str  # stands on its own as link text, "eBay sold listings"
    url: str
    shows: Literal["sold", "asking"]  # what sellers got, or only what they ask


def search_name(title: str, details: ItemDetails | None) -> str:
    """Brand, model and capacity, or the title of something without a model."""
    if details is None or not details.model:
        return title[:MAX_QUERY_LENGTH]
    words = [details.brand, details.model]
    try:
        known = title_details(category(details.category), details.attributes)
        # A capacity makes another product of it. A socket or a color does not.
        words += [text for text in known[:1] if text.endswith(("GB", "TB"))]
    except UnknownCategoryError:
        pass
    said, name = set(), []
    for word in " ".join(filter(None, words)).split():
        if word.casefold() not in said:
            said.add(word.casefold())
            name.append(word)
    return " ".join(name)[:MAX_QUERY_LENGTH]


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
