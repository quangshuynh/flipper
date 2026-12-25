"""How words are put into sentences, for the pages and the command line alike."""

from __future__ import annotations

from collections.abc import Sequence

# Names that begin with a small letter, at the beginning of a sentence too: eBay, r/hardwareswap.
_SMALL_NAMES = ("eBay", "r/")


def capital(text: str) -> str:
    """Begin a sentence with text that also stands in the middle of one.

    Unlike ``str.capitalize`` it leaves the rest of the text alone, so USD does not become usd.
    """
    return text if text.startswith(_SMALL_NAMES) else f"{text[:1].upper()}{text[1:]}"


def listed(names: Sequence[str]) -> str:
    """Join names the way a sentence does, for example ``fees, shipping, and tax``."""
    if len(names) < 2:
        return "".join(names)
    *most, last = names
    return f"{', '.join(most)}{',' if len(most) > 1 else ''} and {last}"
