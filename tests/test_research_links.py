"""Search links must open the right page, say honestly what it shows, and survive any query."""

from urllib.parse import parse_qs, urlsplit

import pytest

from research.links import search_links


def _requests(query):
    """What each link asks its marketplace for, decoded the way the marketplace decodes it."""
    requests = []
    for link in search_links(query):
        page, _, parameters = link.url.partition("?")
        sent = {name: value for name, [value] in parse_qs(parameters, strict_parsing=True).items()}
        requests.append((link.shows, page, sent))
    return requests


def test_links_open_each_search_and_only_the_sold_filter_claims_sales():
    assert _requests("RTX 3080") == [
        (
            "sold",
            "https://www.ebay.com/sch/i.html",
            {"_nkw": "RTX 3080", "LH_Sold": "1", "LH_Complete": "1"},
        ),
        ("asking", "https://www.ebay.com/sch/i.html", {"_nkw": "RTX 3080"}),
        ("asking", "https://www.facebook.com/marketplace/search/", {"query": "RTX 3080"}),
        ("asking", "https://www.mercari.com/search/", {"keyword": "RTX 3080"}),
        (
            "asking",
            "https://www.reddit.com/r/hardwareswap/search/",
            {"q": "RTX 3080", "restrict_sr": "1", "sort": "new"},
        ),
        ("asking", "https://swappa.com/search", {"q": "RTX 3080"}),
    ]


def test_every_link_can_be_told_apart_by_its_label():
    links = search_links("RTX 3080")
    assert len({link.label for link in links}) == len(links)
    assert all(link.site in link.label for link in links)


@pytest.mark.parametrize(
    "query",
    [
        "Ryzen 7 & Radeon",  # unescaped, "&" would start another parameter
        "build #4",  # unescaped, "#" would cut the rest of the search off
        '27" monitor',
        "DDR5 +EXPO",  # unescaped, "+" would arrive as a space
        "100% working",
        "a=b?c/d;e",
        "Kühler für AM5 内存 🖥️",
    ],
)
def test_every_character_of_the_query_reaches_the_marketplace(query):
    for link in search_links(query):
        parts = urlsplit(link.url)
        assert [query] in parse_qs(parts.query, strict_parsing=True).values()
        assert parts.fragment == ""
        assert link.url.isascii()
        assert not set(link.url) & set(' "<>')


def test_query_whitespace_is_collapsed():
    assert search_links("  RTX\t3080 \n FE ") == search_links("RTX 3080 FE")


@pytest.mark.parametrize("query", ["", "   ", "\n\t"])
def test_a_blank_query_is_refused(query):
    with pytest.raises(ValueError, match="what to search for"):
        search_links(query)


def test_query_length_is_limited_after_whitespace_is_collapsed():
    longest = "x" * 200
    assert search_links(f"   {longest}   ") == search_links(longest)
    with pytest.raises(ValueError, match="200 characters"):
        search_links(longest + "x")
