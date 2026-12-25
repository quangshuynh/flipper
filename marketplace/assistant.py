"""Listing titles and texts, written only from what was recorded about an item.

Every sentence is a recorded fact or the user's own words. What is not known is never guessed: it is
left out of the text and reported by :func:`checks`, or, where a marketplace insists on it, kept as
a gap in square brackets. Nothing here is looked up, sent or published. The owner copies the text
into the marketplace by hand.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import chain, pairwise

from hardware.attributes import Value, format_value
from hardware.catalog import CATEGORIES, CategorySpec, category, describe, title_details
from marketplace.platforms import Platform
from utils.wording import capital

_HARDWARESWAP = "hardwareswap"
_PLAIN = "plain"

# How each recorded condition is said in front of the item's name and after it.
_CONDITIONS = {
    "new": ("New", ""),
    "open_box": ("Open box", ""),
    "used_tested": ("Used", "tested and working"),
    "used_untested": ("Used", "not tested"),
    "for_parts": ("", "for parts or not working"),
}
_GRADES = {
    "like_new": "Looks like new.",
    "good": "Good cosmetic condition.",
    "fair": "Fair cosmetic condition.",
    "poor": "Poor cosmetic condition.",
}


@dataclass(frozen=True)
class ListingFacts:
    """Only what a buyer may see.

    Cost, seller, private notes and serial numbers have no field here, so no text that is built from
    these facts can contain them.
    """

    title: str  # the item's own title in inventory
    category: str = "general"
    brand: str = ""
    model: str = ""
    part_number: str = ""
    attributes: Mapping[str, Value] = field(default_factory=dict)
    condition: str | None = None  # new, open_box, used_tested, used_untested or for_parts
    cosmetic_grade: str | None = None  # like_new, good, fair or poor
    condition_notes: str = ""
    defects: str = ""  # one flaw per line; "None" records that there are none
    included: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    warranty: str = ""  # a finished sentence
    description: str = ""  # the user's own words, used as written
    asking_price_cents: int | None = None
    buyer_shipping_cents: int | None = None  # 0 means that the price includes shipping
    photo_count: int = 0
    quantity: int = 1  # units that are sold together, because the price is for all of them

    def __post_init__(self) -> None:
        if self.condition is not None and self.condition not in _CONDITIONS:
            raise ValueError(f"Unknown condition: {self.condition}")
        if self.cosmetic_grade is not None and self.cosmetic_grade not in _GRADES:
            raise ValueError(f"Unknown cosmetic grade: {self.cosmetic_grade}")


@dataclass(frozen=True)
class Check:
    """One thing to look at before posting. Nothing is ever blocked because of it.

    ``severity`` is "required" when the listing would be wrong or incomplete without it, otherwise
    "advice". ``field`` is the part of the form that settles it: details, condition, flaws,
    accessories, warranty, price, photos or text. What to try on the item itself is "test".
    """

    severity: str
    text: str
    field: str


@dataclass(frozen=True)
class PlatformDraft:
    """A text to copy, and what to choose in the marketplace's form."""

    platform: Platform
    title: str
    body: str
    condition_label: str  # the choice to make in the marketplace's form, "" while undecided
    condition_help: str
    placeholders: tuple[str, ...]  # every gap in square brackets that is left to fill in


# --- Titles ---------------------------------------------------------------------------------------

_PARTS_ENDING = "For Parts"
_LONGEST_TITLE = 300  # what Flipper can save, where the marketplace names no limit

# Where a category has no noun of its own, this detail says what the item is.
_TYPE_KEYS = {
    "cooling": "cooler_type",
    "computer": "computer_type",
    "peripheral": "peripheral_type",
    "other_part": "part_type",
}

_SAYS_NOTHING = frozenset({"n/a", "other", "unknown"})
_SMALL_WORDS = frozenset({"a", "and", "for", "from", "in", "of", "on", "or", "the", "to", "with"})
_UNIT_GAP = re.compile(r"(?<=\d)[\s-]+(?=(?:[gt]b|mm|w|hz|rpm|mhz|mt/s|in|inch|cores?)\b)")
_LOWERCASE_WORD = re.compile(r"(?<![\w.'/])[a-z]+(?![\w'/])")
_NUMBER_WORDS = dict(enumerate("two three four five six seven eight nine ten".split(), start=2))


def suggest_title(facts: ListingFacts, platform: Platform) -> str:
    """Brand, model, the details buyers search for, and what the item is, within the limit."""
    before, after = "", ""
    if platform.key == _HARDWARESWAP:
        before, after = "[USA-XX] [H] ", " [W] PayPal, Local Cash"
    if facts.quantity != 1 and not _says_count(_name(facts), facts.quantity):
        before += f"{facts.quantity}x "
    limit = (platform.title_limit or _LONGEST_TITLE) - len(before) - len(after)
    return before + _item_title(facts, limit) + after


def _item_title(facts: ListingFacts, limit: int) -> str:
    name, details, noun = _title_parts(facts)
    for_parts = facts.condition == "for_parts"
    ending = _PARTS_ENDING if for_parts and not _says_for_parts(name) else ""
    while details and len(_joined(name, *details, noun, ending)) > limit:
        details.pop()
    for title in (_joined(name, *details, noun, ending), _joined(name, ending)):
        if len(title) <= limit:
            return title
    title = _cut(name, limit)
    if for_parts and not _says_for_parts(title):
        title = _joined(_cut(name, limit - len(_PARTS_ENDING) - 1), _PARTS_ENDING)
    return title


def _title_parts(facts: ListingFacts) -> tuple[str, list[str], str]:
    """The name, the details that may be dropped from the end, and the word for the item."""
    spec = category(facts.category)
    shown = _shown(facts, spec)
    name, noun = _name(facts), spec.title_noun
    has_model = bool(_tidy(facts.model))
    if not has_model:
        # The user's own title already says what the item is, so only what it lacks is added.
        noun = ""
        shown.pop(_TYPE_KEYS.get(spec.key, ""), None)
    said, brand = _words(name), _words(facts.brand) - _words(facts.model)
    details: list[str] = []
    for text in title_details(spec, shown):
        for detail in _title_case(text.replace(" Gb/s", "Gb/s")).split(", "):
            previous = _joined(name, *details).split(" ")[-1]
            if previous.isdigit() and re.fullmatch(f"{previous}[a-z]+", "".join(_keys(detail))):
                continue  # "Kraken 360" needs no "360mm" behind it
            fresh = _without_repeats(detail, said, brand)
            if fresh and (has_model or fresh == detail):
                details.append(fresh)
    if noun and _keys(noun)[-1] in said - brand:
        noun = ""
    return name, details, noun


def _without_repeats(detail: str, said: set[str], brand: set[str]) -> str:
    """The detail without the words that the name already has, or "" when little sense is left.

    A number belongs to the word before it and the last word carries the phrase, so repeating
    either one drops the detail: "PCIe 5.0" must not shrink to "5.0", nor "80 Plus Gold" to
    "80 Plus". The brand Cooler Master does not make the word "cooler" a repetition.
    """
    kept = []
    for word, following in pairwise([*detail.split(), ""]):
        repeated = said.intersection(_keys(word))
        if not repeated or (not following and repeated <= brand):
            kept.append(word)
        elif not following or re.fullmatch(r"[\d.]+", following):
            return ""
    return " ".join(kept)


def _name(facts: ListingFacts) -> str:
    """Brand and model, or the item's own title, because a brand alone does not name an item.

    A category without details cannot say what "DeWalt DCD771" is. There the rest of the item's own
    title follows, such as "cordless drill".
    """
    model, title = _tidy(facts.model), _tidy(facts.title)
    if not model:
        return _with_brand(facts.brand, title)
    name = _with_brand(facts.brand, model)
    if category(facts.category).attributes:
        return name
    rest = [word for word in title.split() if not _keys(word) or set(_keys(word)) - _words(name)]
    return _joined(name, " ".join(rest).strip(" -,;:/|"))


def _with_brand(brand: str, text: str) -> str:
    has_brand = f" {' '.join(_keys(brand))} " in f" {' '.join(_keys(text))} "
    return text if has_brand else _joined(brand, text)


def _keys(text: str) -> list[str]:
    """The words of a text in one form, so that "2 TB", "2TB" and "(2tb)" compare as equal."""
    text = _tidy(text).casefold().replace("wi-fi", "wifi")
    text = re.sub(r"(?<=\d) [x×] (?=\d)", "x", text)
    text = _UNIT_GAP.sub("", text)
    text = re.sub(r"\b(ddr\d)-(\d{4,5})\b", r"\1 \2mt/s", text)
    text = re.sub(r"\b(\d{4,5})mhz\b", r"\1mt/s", text)
    words = (word.strip("()[],;:!?\"'").rstrip(".") for word in text.split())
    return [word for word in words if word and word not in _SMALL_WORDS]


def _words(text: str) -> set[str]:
    """Every word in a text, with the parts of hyphenated ones such as "GX-850" as well."""
    keys = _keys(text)
    return {*keys, *(part for key in keys for part in key.split("-") if part)}


def _says_for_parts(text: str) -> bool:
    return _PARTS_ENDING.casefold() in text.casefold()


def _says_count(text: str, count: int) -> bool:
    """Whether a name says how many units there are. "2x16GB" only says what is in one of them."""
    number = _number(count)
    said = (
        rf"(?<![\w.]){count} ?[x×](?! ?\d)",
        rf"(?<!\w)[x×] ?{count}(?![\w.])",
        rf"\b(?:box|bundle|lot|pack|set) of {number}\b",
        rf"\b{number}[ -]?(?:pack|pcs|pieces|units)\b",
        r"\bpair\b" if count == 2 else "",
    )
    return re.search("|".join(filter(None, said)), text, re.IGNORECASE) is not None


def _mentions_count(text: str, count: int) -> bool:
    """Whether a text in other words says it, as in "all 3 are new" or "both work"."""
    both = r"\bboth\b|" if count == 2 else ""
    alone = rf"{both}(?<![\w.$]){_number(count)}(?!\w|[.-]\w)"
    return _says_count(text, count) or re.search(alone, text, re.IGNORECASE) is not None


def _number(count: int) -> str:
    """A pattern for a number in digits or in words."""
    return f"(?:{count}|{_NUMBER_WORDS[count]})" if count in _NUMBER_WORDS else str(count)


def _title_case(text: str) -> str:
    """Capitalize as listing titles do, leaving "mSATA", "GeForce" and "2.5-inch" alone."""
    unchanged = _SMALL_WORDS | {"inch", "x"}
    return _LOWERCASE_WORD.sub(
        lambda match: match[0] if match[0] in unchanged else match[0].title(), text
    )


def _cut(text: str, limit: int) -> str:
    """Shorten to whole words. Only a single word that is too long is cut itself."""
    if len(text) <= limit:
        return text
    words = text[: limit + 1].split(" ")[:-1] or [text[:limit]]
    while len(words) > 1 and words[-1].casefold() in _SMALL_WORDS:
        words.pop()
    return " ".join(words).rstrip(" ,;:-+&/(")


def _tidy(text: str) -> str:
    return " ".join(text.split())


def _joined(*parts: str) -> str:
    return " ".join(part for part in map(_tidy, parts) if part)


def _shown(facts: ListingFacts, spec: CategorySpec) -> dict[str, Value]:
    """The recorded details that tell a buyer something, in catalog order."""
    return {
        attribute.key: value
        for attribute in spec.attributes
        if attribute.buyer_facing
        and (value := facts.attributes.get(attribute.key)) is not None
        and str(value).casefold() not in _SAYS_NOTHING
    }


# --- Text -----------------------------------------------------------------------------------------

# Answers about this one unit, not about the product: a sentence for yes and one for no. Where one
# is missing, the seller still has something to do, and ``checks`` says so.
_HISTORY = {
    "overclocked": (
        "Has been overclocked or used with PBO.",
        "Never overclocked or used with PBO.",
    ),
    "delidded": ("Has been delidded.", "Never delidded."),
    "used_for_mining": ("Was used for mining.", "Never used for mining."),
    "opened_or_repasted": ("Has been opened or repasted.", "Never opened or repasted."),
    "boots_to_bios": ("Boots to the BIOS.", "Does not boot to the BIOS."),
    "securely_erased": ("Securely erased.", ""),
    "data_erased": ("Personal data erased.", ""),
    "locks_removed": (
        "Account and BIOS locks removed.",
        "Account or BIOS locks have not been removed.",
    ),
}
# Only an item that is sold as tested may mention a test: how the first sentence says that it was
# done, and a sentence that says that it was not.
_TESTS = {
    "stress_tested": ("stress tested and working", "Not stress tested."),
    "memory_tested": ("memory tested and working", "Not run through a memory test."),
    "load_tested": ("tested under load and working", "Not tested under load."),
    "pump_and_fans_tested": ("pump and fans tested and working", "Pump and fans not tested."),
}
_WITHOUT_PUMP = ("Air cooler", "Case fan", "Fan kit")
# Whether a set is complete: a sentence for yes, and what to list as not included for no.
_COMPLETENESS = {
    "cables_complete": ("All original cables are included.", "some of the original cables"),
    "mounting_complete": ("All mounting hardware is included.", "some of the mounting hardware"),
}
# Figures that show the state of this unit. Buyers look for them before the specifications.
_READINGS = frozenset(
    {
        "health_percent",
        "smart_status",
        "data_written_tb",
        "power_on_hours",
        "reallocated_sectors",
        "battery_health_percent",
        "dead_pixels",
    }
)
# Recorded details that can be flaws, and how the user's own list would mention them.
_FLAW_WORDS = {
    "boots_to_bios": r"\b(?:boot|post\b)",
    "locks_removed": r"\block",
    "smart_status": r"\bsmart\b",
    "reallocated_sectors": r"\bsector",
    "dead_pixels": r"\bpixel",
}
_NO_FLAWS = re.compile(
    r"n/a|nothing|no|none(?: known)?"
    r"|(no(?: known| visible)? (?:damage|defects?|flaws?|issues?|problems?))"
)
# What a suggested accessory leaves open, the type of the computer settles.
_POWERED_BY = {
    "Laptop": "charger",
    "Desktop tower": "power cord",
    "Small form factor": "power cord",
    "Workstation": "power cord",
    "Server": "power cord",
}
_EITHER_NAME = re.compile(r"(\S*\d\S*) or (\S*\d\S*)")  # "AM4 or AM5", "12V-2x6 or 12VHPWR"
_BULLET = re.compile(r"(?:[-–*•·]|\d+[.)])\s+")


def compose(facts: ListingFacts, platform: Platform) -> PlatformDraft:
    """Write a complete draft for one marketplace."""
    title = suggest_title(facts, platform)
    body, _ = _fitted_body(facts, platform)
    label, explanation = _condition_choice(facts, platform)
    return PlatformDraft(platform, title, body, label, explanation, _gaps(title, body))


def _fitted_body(facts: ListingFacts, platform: Platform) -> tuple[str, tuple[str, ...]]:
    """The text, and the names of the specifications that were left out to stay within the limit.

    Only specifications give way, the last ones first. When that is not enough, the user's own words
    are too long, and only the user can shorten those.
    """
    rows = _specifications(facts)
    kept = len(rows)
    body = _body(facts, platform, rows)
    while kept and platform.body_limit is not None and len(body) > platform.body_limit:
        kept -= 1
        body = _body(facts, platform, rows[:kept])
    return body, tuple(label for label, _ in rows[kept:])


def _body(facts: ListingFacts, platform: Platform, rows: Sequence[tuple[str, str]]) -> str:
    spec = category(facts.category)
    shown = _shown(facts, spec)
    markdown = platform.key == _HARDWARESWAP
    flaw_facts = _flaw_facts(facts, shown)
    flaws = [*_own_flaws(facts), *flaw_facts.values()]
    shown = {key: value for key, value in shown.items() if key not in flaw_facts}
    readings = {key: value for key, value in shown.items() if key in _READINGS}
    if readings.get("dead_pixels") == 0:
        del readings["dead_pixels"]  # the first paragraph says that there are none

    blocks = []
    if markdown:
        blocks.append(_labeled("Timestamp", "[timestamp photo link]", markdown))
        blocks.append(_labeled("Price", _price(facts, gaps=True), markdown))
    blocks.append(_prose(_opening(facts, spec, shown, flaws), markdown))
    blocks.append(_listed("Faults" if facts.condition == "for_parts" else "Flaws", flaws, markdown))
    blocks.append(_table("", describe(spec, readings), markdown))
    blocks += [_prose(text, markdown) for text in _own_words(facts, flaws)]
    blocks.append(_accessories(facts, spec, shown, markdown))
    blocks.append(_prose(facts.warranty, markdown))
    blocks.append(_table("Specifications", rows, markdown))
    if platform.key == _PLAIN and facts.asking_price_cents is not None:
        blocks.append(_labeled("Price", _price(facts, gaps=False), markdown))
    return "\n\n".join(filter(None, blocks))


def _opening(
    facts: ListingFacts, spec: CategorySpec, shown: Mapping[str, Value], flaws: Sequence[str]
) -> str:
    """What it is, whether it works, how it looks and what it has been through."""
    is_new = facts.condition == "new"
    before, after = _CONDITIONS.get(facts.condition or "", ("", ""))
    test = next((key for key in _TESTS if key in shown), None)
    untested = ""
    if test and facts.condition == "used_tested":
        yes, no = _TESTS[test]
        if shown.get("cooler_type") in _WITHOUT_PUMP:
            yes, no = after, "Fans not tested."
        after, untested = (yes, "") if shown[test] else (after, no)
    if _tidy(facts.model):
        name = _joined(before, _full_name(facts, spec, shown))
        sentences = [", ".join(filter(None, (name, after)))]
    else:
        title = _name(facts)  # the user's own words, which may say some of it already
        state = ", ".join(text for text in (before, after) if text and not _says(title, text))
        sentences = [title, capital(state)]
    if facts.quantity != 1:
        sentences.insert(0, f"Lot of {facts.quantity}, sold together for one price")
    sentences.append(untested)
    if facts.cosmetic_grade and not (is_new and facts.cosmetic_grade == "like_new"):
        sentences.append(_GRADES[facts.cosmetic_grade])
    if not flaws and facts.condition not in ("new", "for_parts"):
        sentences.append(_no_flaws(facts.defects))
    for key, (yes, no) in _HISTORY.items():
        if key == "boots_to_bios" and facts.condition == "used_untested":
            continue  # "yes" contradicts the condition, and ``checks`` asks which one is wrong
        if shown.get(key) is True:
            sentences.append(yes)
        elif shown.get(key) is False and not is_new and key not in _FLAW_WORDS:
            sentences.append(no)  # flaws have their own list, and a new item has no history
    if shown.get("dead_pixels") == 0:
        sentences.append("No dead or stuck pixels.")
    return " ".join(
        text if text.endswith((".", "!", "?")) else f"{text}." for text in filter(None, sentences)
    )


def _full_name(facts: ListingFacts, spec: CategorySpec, shown: Mapping[str, Value]) -> str:
    """Brand, model, capacity and what it is, as in "Samsung 9100 PRO 2 TB SSD"."""
    said = _words(facts.model)
    capacity = kind = ""
    if "capacity_gb" in shown:
        capacity = format_value(spec.attribute("capacity_gb"), shown["capacity_gb"])
        capacity = "" if said.issuperset(_keys(capacity)) else capacity
    noun = spec.title_noun or str(shown.get(_TYPE_KEYS.get(spec.key, ""), ""))
    if not said.issuperset(_keys(noun)[-1:]):
        kind = " ".join(map(_mid_sentence, noun.split()))
        kind += " PC" if noun in ("All-in-one", "Small form factor") else ""
    return _joined(_name(facts), capacity, kind)


def _says(title: str, text: str) -> bool:
    """Whether the user's own title already contains a condition, in any order of words."""
    title = title.casefold().replace("untested", "not tested")
    if _says_for_parts(text) and _says_for_parts(title):
        return True
    return _words(text) <= _words(title)


def _own_flaws(facts: ListingFacts) -> list[str]:
    if _no_flaws(facts.defects):
        return []
    return [_without_bullet(line) for line in facts.defects.splitlines() if _line_key(line)]


def _no_flaws(defects: str) -> str:
    """The sentence for a record that there are no flaws. Empty if it says anything else."""
    match = _NO_FLAWS.fullmatch(_line_key(defects))
    return f"{(match[1] or 'no known flaws').capitalize()}." if match else ""


def _flaw_facts(facts: ListingFacts, shown: Mapping[str, Value]) -> dict[str, str]:
    """Recorded details that are flaws, unless the user's own list already names them."""
    found: dict[str, str] = {}
    for key in ("boots_to_bios", "locks_removed"):
        if shown.get(key) is False:
            found[key] = _HISTORY[key][1].rstrip(".")
    if shown.get("smart_status") in ("SMART warning", "SMART failed"):
        found["smart_status"] = f"Drive health: {shown['smart_status']}"
    if count := shown.get("reallocated_sectors"):
        found["reallocated_sectors"] = f"{count} reallocated sector{'' if count == 1 else 's'}"
    if count := shown.get("dead_pixels"):
        found["dead_pixels"] = f"{count} dead or stuck pixel{'' if count == 1 else 's'}"
    own = _own_flaws(facts)
    period = "." if all(line.endswith(".") for line in own) else ""
    return {
        key: text + period
        for key, text in found.items()
        if not re.search(_FLAW_WORDS[key], " ".join(own).casefold())
    }


def _own_words(facts: ListingFacts, flaws: Iterable[str]) -> list[str]:
    """The condition notes and the description as written, without a line that was already said."""
    said = {_line_key(line) for line in (facts.title, *flaws)} - {""}
    texts = []
    for text in (facts.condition_notes, facts.description):
        lines = [line.rstrip() for line in text.splitlines() if _line_key(line) not in said]
        said |= {_line_key(line) for line in lines} - {""}
        texts.append(re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip())
    return texts


def _accessories(
    facts: ListingFacts, spec: CategorySpec, shown: Mapping[str, Value], markdown: bool
) -> str:
    included = [_accessory(item, spec, shown) for item in facts.included]
    missing = [_accessory(item, spec, shown) for item in _missing(facts)]
    complete = [yes for key, (yes, _) in _COMPLETENESS.items() if shown.get(key) is True]
    if not missing:  # the user's own list is more exact than "some of the original cables"
        missing = [part for key, (_, part) in _COMPLETENESS.items() if shown.get(key) is False]
    lists = [
        _labeled(label, ("; " if "," in "".join(items) else ", ").join(items), markdown)
        for label, items in (("Included", included), ("Not included", missing))
        if items
    ]
    return ("\n\n" if markdown else "\n").join([*lists, *complete])


def _missing(facts: ListingFacts) -> list[str]:
    """The missing parts, without a "None" that says that nothing is missing."""
    return [item for item in facts.missing if not _NO_FLAWS.fullmatch(_line_key(item))]


def _accessory(item: str, spec: CategorySpec, shown: Mapping[str, Value]) -> str:
    """One accessory inside a sentence, as exact as the recorded details allow."""
    text = _tidy(item)
    if text in spec.accessories:
        recorded = " ".join(map(str, shown.values())).casefold()

        def settle(match: re.Match[str]) -> str:
            known = [name for name in match.groups() if name.casefold() in recorded]
            return known[0] if len(known) == 1 else match[0]

        text = _EITHER_NAME.sub(settle, text.split(", if ")[0])
        if text == "Charger or power cord":
            text = _POWERED_BY.get(str(shown.get("computer_type")), text)
    return _mid_sentence(text)


def _specifications(facts: ListingFacts) -> list[tuple[str, str]]:
    """What the product is, without anything that the rest of the text already says."""
    spec = category(facts.category)
    shown = _shown(facts, spec)
    for key in (*_HISTORY, *_TESTS, *_COMPLETENESS, *_READINGS):
        shown.pop(key, None)
    if _tidy(facts.model):  # the first sentence says what it is
        shown.pop("capacity_gb", None)
        shown.pop(_TYPE_KEYS.get(spec.key, ""), None)
    if shown.get("packaging") == "Retail box" and any(
        "box" in _words(item) for item in (*facts.included, *facts.missing)
    ):
        del shown["packaging"]  # already listed, or it would claim a box that is missing
    memory_type = str(shown.pop("memory_type", "")) if "memory_gb" in shown else ""
    rows = [
        (label, _joined(text, memory_type) if key == "memory_gb" else text)
        for key, value in shown.items()
        for label, text in describe(spec, {key: value})
    ]
    part_number = _tidy(facts.part_number)
    if part_number and not _words(part_number) <= _words(_name(facts)):
        rows.append(("Part number", part_number))
    return rows


def _price(facts: ListingFacts, *, gaps: bool) -> str:
    """The price and whether it covers shipping, with gaps where both have to be said."""
    price = "[price]" if facts.asking_price_cents is None else _dollars(facts.asking_price_cents)
    if facts.buyer_shipping_cents is None:
        return f"{price} [shipped or plus shipping]" if gaps else price
    if facts.buyer_shipping_cents == 0:
        return f"{price} shipped"
    return f"{price} plus {_dollars(facts.buyer_shipping_cents)} shipping"


def _dollars(cents: int) -> str:
    dollars, rest = divmod(cents, 100)
    return f"${dollars:,}.{rest:02d}" if rest else f"${dollars:,}"


def _lines(rows: Iterable[tuple[str, str]]) -> list[str]:
    return [f"{label}: {text}" for label, text in rows]


def _without_bullet(line: str) -> str:
    text = _tidy(line)
    match = _BULLET.match(text)
    return text[match.end() :] if match else text


def _line_key(line: str) -> str:
    """What a line says, for comparing. Empty for a blank line or a mere row of dashes."""
    return _without_bullet(line).casefold().rstrip(".! ") if re.search(r"\w", line) else ""


def _ordinary_words() -> frozenset[str]:
    """First words from the catalog that lose their capital letter inside a sentence."""
    phrases: list[str] = []
    for spec in CATEGORIES:
        phrases += [*spec.accessories, *spec.title_noun.split()]
        if spec.key in _TYPE_KEYS:
            kind = spec.attribute(_TYPE_KEYS[spec.key])
            phrases += [*kind.choices, *kind.suggestions]
    words = {phrase.split()[0] for phrase in phrases} - {"Intel", "Threadripper"}
    return frozenset(word for word in words if word[0].isupper() and word[1:].islower())


_ORDINARY_WORDS = _ordinary_words()


def _mid_sentence(phrase: str) -> str:
    is_ordinary = phrase.split(" ")[0] in _ORDINARY_WORDS
    return phrase[0].lower() + phrase[1:] if is_ordinary else phrase


# --- Plain text and Markdown ----------------------------------------------------------------------


def _labeled(label: str, text: str, markdown: bool) -> str:
    return f"**{label}:** {_escaped(text)}" if markdown else f"{label}: {text}"


def _listed(heading: str, lines: Sequence[str], markdown: bool) -> str:
    """Lines under a heading. A single line goes behind it, and without lines there is neither."""
    if not lines:
        return ""
    if heading and len(lines) == 1:
        return _labeled(heading, lines[0], markdown)
    if markdown:
        lines = [f"* {_escaped(line)}" for line in lines]
        heading = f"**{heading}**\n" if heading else ""
    elif heading:
        heading = f"{heading}:"
    return "\n".join(filter(None, (heading, *lines)))


def _table(heading: str, rows: Sequence[tuple[str, str]], markdown: bool) -> str:
    """Labels and values under a heading. A single one needs no heading."""
    if len(rows) == 1:
        return _labeled(*rows[0], markdown)
    return _listed(heading, _lines(rows), markdown)


def _prose(text: str, markdown: bool) -> str:
    """Recorded text. Reddit runs single lines together, so there each one is a paragraph."""
    if not markdown:
        return text.strip()
    result = ""
    for previous, line in pairwise(["", *filter(None, map(_tidy, text.splitlines()))]):
        in_list = _BULLET.match(previous) and _BULLET.match(line)
        result += ("\n" if in_list else "\n\n") + _markdown_line(line)
    return result.strip()


def _markdown_line(line: str) -> str:
    match = _BULLET.match(line)
    if not match:
        return _escaped(line)
    marker = match[0] if match[0][0].isdigit() else "* "
    return marker + _escaped(line[match.end() :])


def _escaped(text: str) -> str:
    """Keep characters in recorded text from being read as Markdown."""
    text = re.sub(r"[\\`*^]|~(?=~)|(?<!\w)_|_(?!\w)", r"\\\g<0>", text)
    return re.sub(r"^(?:[#>]|[+-](?=\s))", r"\\\g<0>", text)


# --- Condition names ------------------------------------------------------------------------------

# What each marketplace calls a condition that does not depend on how the item looks.
_CONDITION_NAMES = {
    "ebay": {
        "new": "New",
        "open_box": "Open box",
        "used_tested": "Used",
        "for_parts": "For parts or not working",
    },
    "facebook": {"new": "New", "for_parts": "Used - Fair"},
    "mercari": {"new": "New", "for_parts": "Poor"},
    "craigslist": {"new": "new", "for_parts": "salvage"},
}
# For the rest, these marketplaces ask for a grade.
_GRADE_NAMES = {
    "facebook": {
        "like_new": "Used - Like New",
        "good": "Used - Good",
        "fair": "Used - Fair",
        "poor": "Used - Fair",
    },
    "mercari": {"like_new": "Like New", "good": "Good", "fair": "Fair", "poor": "Poor"},
    "craigslist": {"like_new": "like new", "good": "good", "fair": "fair", "poor": "fair"},
}
_PARTS_HELP = {
    "facebook": (
        "There is no choice for parts, and this is the lowest one. The title and the text say that"
        " it is for parts."
    ),
    "mercari": 'There is no choice for parts. "Poor" is the one that covers parts and repair.',
}


def _condition_choice(facts: ListingFacts, platform: Platform) -> tuple[str, str]:
    """What to choose in the marketplace's condition field, and what to know about it."""
    condition, grade = facts.condition, facts.cosmetic_grade
    if platform.key == _PLAIN:
        words = ", ".join(filter(None, _CONDITIONS.get(condition or "", ())))
        return capital(words), ""
    if not platform.conditions:
        return "", f"{platform.label} has no condition field, so the text has to say it."
    choices = f"{platform.label} offers: {', '.join(platform.conditions)}."
    if condition is None:
        return "", f"{choices} Record the condition of the item to choose one."
    if platform.key == "ebay" and condition == "used_untested":
        return "", (
            'Choose between "Used" and "For parts or not working". Buyers expect a used item to'
            ' work, so choose "For parts or not working" unless you can test it first.'
        )
    if name := _CONDITION_NAMES[platform.key].get(condition):
        return name, _PARTS_HELP.get(platform.key, "") if condition == "for_parts" else ""
    if grade is None:
        return "", f"{choices} How the item looks decides, so record its cosmetic grade."
    note = (
        "There is no choice for open box or untested items, so this goes by the cosmetic grade."
        " The text says what it is."
    )
    return _GRADE_NAMES[platform.key][grade], "" if condition == "used_tested" else note


# --- Checks before posting ------------------------------------------------------------------------

# Title details that only some types of an item have. The graphics card of a computer is never
# asked for, because blank means that the processor's own graphics are used.
_ONLY_FOR = {
    "radiator_mm": ("AIO liquid cooler",),
    "screen_size_in": ("Laptop", "All-in-one", "Monitor"),
    "resolution": ("Monitor",),
    "refresh_rate_hz": ("Monitor",),
    "panel_type": ("Monitor",),
    "gpu": (),
}
_TESTED: dict[str, Value] = dict.fromkeys((*_TESTS, "boots_to_bios"), True)
_USED: dict[str, Value] = dict.fromkeys(
    ("overclocked", "delidded", "used_for_mining", "opened_or_repasted"), True
)
# What the item form calls a condition, and the answers that cannot be true together with it.
_RULED_OUT: dict[str, tuple[str, dict[str, Value]]] = {
    "new": ("New", {**_USED, **_TESTED}),
    "used_tested": (
        "Used, tested working",
        {"boots_to_bios": False, "smart_status": "SMART failed"},
    ),
    "used_untested": ("Used, not tested", _TESTED),
}
_UNUSED_READINGS = {"health_percent": 100, "data_written_tb": "0", "power_on_hours": 0}
_VIDEO_TIMESTAMP_OVER_CENTS = 40_000
_WORKS = re.compile(r"\b(?:tested|works|working)\b", re.IGNORECASE)
_NEGATION = re.compile(r"\b(?:not|never|no|cannot|without|if|whether)\b|n't\b", re.IGNORECASE)


def checks(facts: ListingFacts, platform: Platform) -> tuple[Check, ...]:
    """What is missing, contradictory or worth another look, the required ones first."""
    found = chain(
        _condition_checks(facts, platform),
        _contradictions(facts),
        _detail_checks(facts),
        _accessory_checks(facts),
        _offer_checks(facts, platform),
        _text_checks(facts, platform),
        _reminders(facts),
    )
    return tuple(sorted(found, key=lambda check: check.severity != "required"))


def _required(part: str, text: str) -> Check:
    return Check("required", text, part)


def _advice(part: str, text: str) -> Check:
    return Check("advice", text, part)


def _condition_checks(facts: ListingFacts, platform: Platform) -> Iterator[Check]:
    condition, grade = facts.condition, facts.cosmetic_grade
    has_notes = bool(facts.condition_notes.strip())
    has_flaws, says_none = _has_flaws(facts), bool(_no_flaws(facts.defects))
    if condition is None:
        yield _required(
            "condition", "Choose a condition. Until then the text does not say whether it works."
        )
    elif condition == "for_parts" and not has_flaws and (says_none or not has_notes):
        yield _required("flaws", "Describe what is wrong with it, and what still works.")
    elif condition == "used_untested":
        otherwise = "." if has_notes else ", or say in the condition notes why you could not."
        yield _advice(
            "condition", f"The text says that it is not tested. Test it if you can{otherwise}"
        )
    elif condition == "used_tested" and not has_notes:
        yield _advice(
            "condition", "Add condition notes: what you tested, for how long, and any signs of use."
        )
    if condition not in ("open_box", "used_tested", "used_untested"):
        return
    if grade is None and platform.key in _GRADE_NAMES:
        yield _required(
            "condition", f"Record a cosmetic grade, because {platform.label} asks for one."
        )
    if has_flaws and grade == "like_new":
        yield _advice(
            "condition", "It is recorded as like new, but with a flaw. Check that both are right."
        )
    elif not has_flaws and grade in ("fair", "poor"):
        yield _advice(
            "flaws", f"The cosmetic grade is {grade}. Describe the wear that a buyer will see."
        )
    elif not has_flaws and not says_none:
        yield _advice(
            "flaws", "No flaws are recorded. Describe them, or enter None if you found none."
        )


def _has_flaws(facts: ListingFacts) -> bool:
    return bool(_own_flaws(facts) or _flaw_facts(facts, _shown(facts, category(facts.category))))


def _contradictions(facts: ListingFacts) -> Iterator[Check]:
    """Recorded facts that cannot all be true."""
    spec = category(facts.category)
    shown = _shown(facts, spec)
    condition, ruled_out = _RULED_OUT.get(facts.condition or "", ("", {}))
    against = {key: value for key, value in shown.items() if ruled_out.get(key) == value}
    signs = []
    if facts.condition == "new":
        if _has_flaws(facts):
            signs.append("a flaw")
        if _missing(facts):
            signs.append("missing parts")
        if facts.cosmetic_grade not in (None, "like_new"):
            signs.append(f"the cosmetic grade {facts.cosmetic_grade}")
        against |= {
            key: shown[key]
            for key, unused in _UNUSED_READINGS.items()
            if shown.get(key, unused) != unused
        }
    signs += _lines(describe(spec, against))
    if signs:
        yield _required(
            "condition",
            f'The condition is "{condition}", but this is recorded too: {"; ".join(signs)}.'
            " Correct one of them.",
        )
    missing = {_line_key(item) for item in facts.missing}
    for item in facts.included:
        if _line_key(item) in missing:
            yield _required("accessories", f'"{item}" is listed as included and as missing.')


def _detail_checks(facts: ListingFacts) -> Iterator[Check]:
    spec = category(facts.category)
    shown = _shown(facts, spec)
    if shown.get("locks_removed") is False:
        yield _required(
            "details", "Remove the account and BIOS locks. A buyer cannot use a locked computer."
        )
    tests = [spec.attribute(key).label for key in _TESTS if shown.get(key) is True]
    if tests and facts.condition in ("open_box", "for_parts"):
        yield _advice(
            "condition",
            f'The text leaves out "{tests[0]}". Only an item with the condition "Used, tested'
            ' working" is described as tested.',
        )
    if spec.key == "general":
        return
    lacking = [
        name for name, text in (("brand", facts.brand), ("model", facts.model)) if not text.strip()
    ]
    is_custom_build = spec.key == "computer" and "cpu" in shown and not facts.brand.strip()
    if lacking and not is_custom_build:
        yield _advice(
            "details",
            f"Add the {' and '.join(lacking)}, because buyers search by brand and model.",
        )
    kind = shown.get(_TYPE_KEYS.get(spec.key, ""))
    unknown = [
        attribute.label
        for attribute in spec.attributes
        if attribute.title_format
        and facts.attributes.get(attribute.key) is None
        and (attribute.key not in _ONLY_FOR or kind in _ONLY_FOR[attribute.key])
    ]
    if unknown:
        yield _advice(
            "details",
            f"Not recorded: {', '.join(unknown)}. These belong in the title, so add what you know.",
        )
    if facts.condition != "for_parts" and not facts.warranty.strip():
        yield _advice("warranty", "No warranty is recorded. Say whether any is left.")


def _accessory_checks(facts: ListingFacts) -> Iterator[Check]:
    if not facts.included and not facts.missing:
        yield _advice(
            "accessories", "Nothing is recorded as included or missing. List what comes with it."
        )
    spec = category(facts.category)
    texts = [_accessory(item, spec, _shown(facts, spec)) for item in facts.included]
    if vague := [f'"{text}"' for text in texts if " or " in text]:
        yield _advice("accessories", f"Say exactly which one is included: {', '.join(vague)}.")


def _offer_checks(facts: ListingFacts, platform: Platform) -> Iterator[Check]:
    if facts.asking_price_cents is None:
        yield _required("price", "Set an asking price.")
    if facts.buyer_shipping_cents is None and platform.key in (_HARDWARESWAP, _PLAIN):
        severity = "required" if platform.key == _HARDWARESWAP else "advice"
        yield Check(severity, "Say whether the price includes shipping.", "price")
    if facts.photo_count == 0:
        # Only advice, because photos on a phone never have to pass through Flipper.
        yield _advice("photos", "Take photos of this very item, with every flaw close up.")
    is_expensive = (facts.asking_price_cents or 0) > _VIDEO_TIMESTAMP_OVER_CENTS
    if platform.key == _HARDWARESWAP and is_expensive:
        yield _advice(
            "photos",
            "The price is over $400. With fewer than 15 trades you need a video timestamp.",
        )


def _text_checks(facts: ListingFacts, platform: Platform) -> Iterator[Check]:
    title = suggest_title(facts, platform)
    body, left_out = _fitted_body(facts, platform)
    for problem in chain(_over_limits(title, body, platform), _misplaced(title, body, platform)):
        yield _required("text", problem)
    if _name(facts) not in title:
        yield _advice("text", "The title had to be cut. Check that it still says what the item is.")
    if left_out:
        yield _advice(
            "text",
            f"Left out because {platform.label} takes only {platform.body_limit:,} characters:"
            f" {', '.join(left_out)}.",
        )
    own_words = "\n".join((_name(facts), facts.condition_notes, facts.description))
    if facts.condition == "used_untested" and _claims_to_work(own_words):
        yield _advice(
            "text",
            "The item is not tested, but your own words mention testing or working. Make sure that"
            " they do not promise more than you know.",
        )


def _claims_to_work(text: str) -> bool:
    """Whether a text says "tested" or "works" without a "not" or the like shortly before."""
    return any(
        not _NEGATION.search(text, max(match.start() - 30, 0), match.start())
        for match in _WORKS.finditer(text)
    )


def _reminders(facts: ListingFacts) -> Iterator[Check]:
    """The catalog's reminders, without what is recorded as done or cannot be done."""
    if facts.condition == "new":
        return  # testing or erasing it would mean opening it
    spec = category(facts.category)
    shown = _shown(facts, spec)
    keys = {attribute.key for attribute in spec.attributes}
    readings, data_keys = keys & _READINGS, keys & {"securely_erased", "data_erased"}
    done: tuple[str, ...] = ()
    if facts.condition == "for_parts":
        done = ("Boot", "Record", "Run")
    elif any(shown.get(key) for key in _TESTS):
        done = ("Record", "Run")
    elif readings and readings <= shown.keys():
        done = ("Record",)
    if any(shown.get(key) for key in data_keys) or shown.get("storage") == "No drive":
        done += ("Erase",)
    if "module_format" in shown or "recording" in shown:
        done += ("Say",)
    for text in spec.checks:
        verb = text.split(" ")[0]
        if verb not in done:
            must = verb == "Erase" and data_keys
            yield Check("required", f"{text}.", "details") if must else _advice("test", f"{text}.")


# --- Photos ---------------------------------------------------------------------------------------


def photo_checklist(facts: ListingFacts, platform: Platform) -> tuple[str, ...]:
    """Which photos to take, the ones that the marketplace or a buyer insists on first."""
    photos = list(category(facts.category).photos)
    if facts.quantity != 1:
        photos.insert(0, "All units together in one photo")
    if _has_flaws(facts):
        photos.insert(0, "Every visible flaw, close up")
    if platform.key == _HARDWARESWAP:
        photos.insert(
            0,
            "Timestamp: the item next to a handwritten note with your username and the date, at"
            " most 7 days old when you post",
        )
    if facts.included and not any("laid out" in photo for photo in photos):
        photos.append("Everything included, laid out together")
    return tuple(photos)


# --- Edited text ----------------------------------------------------------------------------------

# Gaps are written in lower case, which tells them apart from tags such as [H] and [USA-CA].
_GAP = re.compile(r"\[USA-XX\]|\[[^\[\]\n]*[a-z][^\[\]\n]*\](?!\()")
_HARDWARESWAP_TITLE = re.compile(r"\[USA-[A-Z]{2}\]\s*\[H\]\s*\S.*\[W\]\s*\S.*")
_PRICE = re.compile(r"\$ ?\d|\b\d[\d,.]* ?(?:USD|dollars|bucks)\b", re.IGNORECASE)
_FOR_PARTS = re.compile(
    r"\b(?:for|as) parts\b|\bnot working\b|\bbroken\b|\bfaulty\b", re.IGNORECASE
)
_UNTESTED = re.compile(r"\buntested\b|\bnot (?:been )?tested\b|\bcould not test\b", re.IGNORECASE)
# What an item went through that a buyer has to know, and how a text in other words mentions it.
_PAST_WORDS = {
    "overclocked": re.compile(r"overclock|\bpbo\b", re.IGNORECASE),
    "delidded": re.compile(r"delid", re.IGNORECASE),
    "used_for_mining": re.compile(r"\bmin(?:ed|er|ing)\b", re.IGNORECASE),
    "opened_or_repasted": re.compile(r"\bopened\b|repast|thermal paste", re.IGNORECASE),
}
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.\w+")
_LINK = re.compile(r"https?://|\bwww\.|\b[a-z0-9-]+\.(?:com|net|org|io|gg)\b", re.IGNORECASE)
_PHONE = re.compile(r"(?<![\w-])(?:\+?1[ .-]?)?(?:\(\d{3}\) ?|\d{3}[ .-])\d{3}[ .-]\d{4}(?![\w-])")


def text_problems(title: str, body: str, platform: Platform) -> tuple[str, ...]:
    """What to fix in a title and text before posting them, for example after editing them."""
    return (
        *_over_limits(title, body, platform),
        *_misplaced(title, body, platform),
        *(f"Fill in or delete {gap}." for gap in _gaps(title, body)),
    )


def undisclosed(facts: ListingFacts, title: str, body: str) -> tuple[str, ...]:
    """What a buyer has to know about the item that an edited text does not say any more.

    A flaw may be put in other words, so it counts as mentioned when half of its words are there.
    """
    text = f"{title}\n{body}"
    said = _words(text)
    shown = _shown(facts, category(facts.category))
    found = [
        f"The text does not mention this flaw: {flaw.rstrip('.')}."
        for flaw in (*_own_flaws(facts), *_flaw_facts(facts, shown).values())
        if (words := {word for word in _words(flaw) if len(word) > 2})
        and len(words & said) * 2 < len(words)
    ]
    found += [
        f"The text does not say this: {_HISTORY[key][0]}"
        for key, words in _PAST_WORDS.items()
        if shown.get(key) is True and not words.search(text)
    ]
    if facts.condition == "for_parts" and not _FOR_PARTS.search(text):
        found.append("The item is for parts, but the text does not say so.")
    elif facts.condition == "used_untested" and not _UNTESTED.search(text):
        found.append("The item is not tested, but the text does not say so.")
    if facts.quantity != 1 and not _mentions_count(text, facts.quantity):
        found.append(f"This is a lot of {facts.quantity}, but the text does not say so.")
    return tuple(found)


def _over_limits(title: str, body: str, platform: Platform) -> Iterator[str]:
    parts = (("title", title, platform.title_limit), ("text", body, platform.body_limit))
    for name, text, limit in parts:
        if not text.strip():
            yield f"The {name} is empty."
        elif limit is not None and len(text) > limit:
            yield (
                f"The {name} has {len(text):,} characters, {len(text) - limit:,} more than the"
                f" {limit:,} that {platform.label} takes."
            )


def _misplaced(title: str, body: str, platform: Platform) -> Iterator[str]:
    """Content that this marketplace does not want where it is."""
    if platform.key == "ebay":
        text = f"{title}\n{body}"
        unwanted = {
            "an email address": _EMAIL.search(text),
            "a phone number": _PHONE.search(text),
            "a link": _LINK.search(_EMAIL.sub("", text)),
            "a price": _PRICE.search(text),
        }
        for name, found in unwanted.items():
            if found:
                yield f"The text contains {name}. Leave it out on eBay."
    if platform.key == _HARDWARESWAP:
        if title.strip() and not _HARDWARESWAP_TITLE.fullmatch(title.strip()):
            yield (
                "The title has to look like this, with your state:"
                " [USA-ST] [H] what you have [W] what you want."
            )
        if _PRICE.search(title):
            yield "Move the price from the title to the text."
        if body.strip() and not _PRICE.search(body) and "[price]" not in body:
            yield "Say in the text what the item costs."


def _gaps(title: str, body: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(_GAP.findall(f"{title}\n{body}")))
