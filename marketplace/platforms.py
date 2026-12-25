"""What each marketplace asks for in a listing: limits, condition names and posting rules.

These facts were looked up on 2026-12-22, and not all of them could be read on the marketplace's own
pages. Each one therefore says how it is known. They help to write a listing, but the marketplace's
own form and rules have the last word.
"""

from __future__ import annotations

from dataclasses import dataclass

from marketplace.channels import channel_label


class UnknownPlatformError(ValueError):
    """A key without a listing format."""


@dataclass(frozen=True)
class Source:
    """A page on which facts about a marketplace can be checked."""

    name: str
    address: str


@dataclass(frozen=True)
class Platform:
    """One listing format.

    A limit of ``None`` means that none is known. ``conditions`` are the choices of the condition
    field in the marketplace's own words, best first, and empty where there is no such field.
    """

    key: str
    label: str
    title_limit: int | None
    body_limit: int | None
    limit_source: str
    tips: tuple[str, ...]
    conditions: tuple[str, ...] = ()
    sources: tuple[Source, ...] = ()


_THIRD_PARTY_LIMITS = Source("limits collected by Sellura", "https://sellura.io/listing-limits")

PLATFORMS: tuple[Platform, ...] = (
    Platform(
        key="ebay",
        label=channel_label("ebay"),
        title_limit=80,
        body_limit=500_000,
        limit_source=(
            "title limit from eBay's developer pages, as shown in search results;"
            " text limit reported by third parties, check the form"
        ),
        tips=(
            "Leave links, contact details and prices out of the text. The price has its own field.",
            "Refurbished conditions are only for sellers whom eBay has approved.",
        ),
        conditions=("New", "Open box", "Used", "For parts or not working"),
        sources=(
            Source(
                "titles on eBay's developer pages",
                "https://developer.ebay.com/api-docs/user-guides/static/trading-user-guide/"
                "listing-title.html",
            ),
            Source(
                "item conditions in eBay's help",
                "https://www.ebay.com/help/selling/listings/creating-managing-listings/"
                "item-conditions-category?id=4765",
            ),
            _THIRD_PARTY_LIMITS,
        ),
    ),
    Platform(
        key="facebook",
        label=channel_label("facebook"),
        title_limit=99,
        body_limit=None,
        limit_source=(
            "title limit reported by third parties as 99 or 100, check the form;"
            " no text limit is published"
        ),
        tips=(
            "There is no condition for open box, untested or broken items, so the text has to say"
            " it.",
        ),
        conditions=("New", "Used - Like New", "Used - Good", "Used - Fair"),
        sources=(_THIRD_PARTY_LIMITS,),
    ),
    Platform(
        key="hardwareswap",
        label=channel_label("hardwareswap"),
        title_limit=None,
        body_limit=None,
        limit_source="no limit known, check the form",
        tips=(
            "These rules were read in search results, not on the rules page itself. Check them"
            " before you post.",
            "Replace XX in the title with your state. [H] is what you have, [W] is what you want.",
            "Every item needs its price in the post. Prices do not belong in the title.",
            "Link a timestamp: a photo of the item with your username and the date written by"
            " hand, at most 7 days old, that also shows any damage.",
            "With fewer than 15 trades, an item over $400 needs a video timestamp.",
            "Shipped sales are paid with PayPal Goods and Services or a PayPal invoice. Cash is"
            " for local sales.",
            "Ship within 5 business days, with tracking.",
            "The text is Markdown. If Reddit shows the asterisks, switch its editor to Markdown.",
        ),
        sources=(
            Source("rules of r/hardwareswap", "https://wiki.hwsmarket.com/doku.php?id=rules"),
        ),
    ),
    Platform(
        key="mercari",
        label=channel_label("mercari"),
        title_limit=80,
        body_limit=1_000,
        limit_source=(
            "title limit from Mercari's own pages, as shown in search results;"
            " text limit reported by third parties, check the form"
        ),
        tips=(
            "There is no condition for parts. Poor is the one that covers parts and repairs.",
            "The text is short. Specifications that do not fit are left out first.",
        ),
        conditions=("New", "Like New", "Good", "Fair", "Poor"),
        sources=(
            Source(
                "item conditions in Mercari's help",
                "https://www.mercari.com/us/help_center/product-info/item-conditions/",
            ),
            _THIRD_PARTY_LIMITS,
        ),
    ),
    Platform(
        key="craigslist",
        label=channel_label("craigslist"),
        title_limit=70,
        body_limit=None,
        limit_source=(
            "title limit reported by third parties, check the form; no text limit is known"
        ),
        tips=(
            "The condition names come from an older Craigslist specification, so check the form.",
        ),
        conditions=("new", "like new", "excellent", "good", "fair", "salvage"),
        sources=(
            Source(
                "Craigslist's bulk posting page",
                "https://www.craigslist.org/about/bulk_posting_interface",
            ),
            _THIRD_PARTY_LIMITS,
        ),
    ),
    Platform(
        key="plain",
        label="Plain text",
        title_limit=None,
        body_limit=None,
        limit_source="no limit, because this text is not for one marketplace",
        tips=("For a message, a forum or any other marketplace. The price is part of the text.",),
    ),
)


def platform(key: str) -> Platform:
    for candidate in PLATFORMS:
        if candidate.key == key:
            return candidate
    raise UnknownPlatformError(f"Unknown listing format: {key}")
