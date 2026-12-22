"""Where the user buys and sells, under stable keys.

Listings and offers store the key. Sales store the label, next to the marketplace names that eBay
imports already use. A key that this list does not know, such as one typed for a local shop, is
shown as it was written.
"""

from __future__ import annotations

CHANNELS: dict[str, str] = {
    "ebay": "eBay",
    "facebook": "Facebook Marketplace",
    "hardwareswap": "r/hardwareswap",
    "mercari": "Mercari",
    "swappa": "Swappa",
    "craigslist": "Craigslist",
    "local": "Local sale",
}
CHANNEL_MAX = 60
# eBay's search names a listing "v1|123456789|0". For the seller of it, it is only "123456789".
_FOUND_ON_EBAY = "v1|"


def channel_label(key: str) -> str:
    """Return the display name for a stored key, or the text itself when it is a custom one."""
    return CHANNELS.get(key, key)


def own_ebay_listing(marketplace: str | None, listing_id: str | None) -> str | None:
    """The identity of the owner's own eBay listing, from the link stored with an item.

    Buying something through the eBay research used to store the seller's listing in the same
    place. Such an item is not linked to anything the owner listed.
    """
    if not listing_id or listing_id.startswith(_FOUND_ON_EBAY):
        return None
    return listing_id if (marketplace or "").casefold() == "ebay" else None


def channel_key(text: str) -> str:
    """Turn a chosen key, a known label, or a custom name into the value to store."""
    cleaned = " ".join(text.split())
    if not cleaned:
        raise ValueError("marketplace is required")
    if len(cleaned) > CHANNEL_MAX:
        raise ValueError(f"marketplace must be at most {CHANNEL_MAX} characters")
    if any(ord(char) < 32 for char in cleaned):
        raise ValueError("marketplace contains characters that cannot be stored")
    folded = cleaned.casefold()
    for key, label in CHANNELS.items():
        if folded in {key, label.casefold()}:
            return key
    return cleaned
