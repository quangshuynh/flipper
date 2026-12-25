"""Listing titles, texts and checks, tried on the parts that are sold most and on random records."""

from __future__ import annotations

import random
import re
from dataclasses import replace

import pytest

from hardware.attributes import AttributeKind, AttributeSpec, parse_value
from hardware.catalog import CATEGORIES, CategorySpec
from marketplace.assistant import (
    ListingFacts,
    PlatformDraft,
    checks,
    compose,
    photo_checklist,
    suggest_title,
    text_problems,
    undisclosed,
)
from marketplace.channels import CHANNELS
from marketplace.platforms import PLATFORMS, UnknownPlatformError, platform

EBAY = platform("ebay")
HARDWARESWAP = platform("hardwareswap")
PLAIN = platform("plain")

RTX_4080 = ListingFacts(
    title="RTX 4080 from my old PC",
    category="gpu",
    brand="MSI",
    model="GeForce RTX 4080 Gaming X Trio",
    part_number="912-V511-020",
    attributes={
        "memory_gb": 16,
        "memory_type": "GDDR6X",
        "cooler_style": "Triple fan",
        "length_mm": 337,
        "power_connectors": "12VHPWR",
        "used_for_mining": False,
        "opened_or_repasted": False,
        "stress_tested": True,
    },
    condition="used_tested",
    cosmetic_grade="good",
    condition_notes="Used in my own PC for two years. 3DMark ran for 30 minutes without artifacts.",
    defects="One clip on the fan shroud is broken. The shroud still sits firmly.\n"
    "Light scratch on the backplate, about 2 cm long.",
    included=("Original box", "12V-2x6 or 12VHPWR power adapter"),
    missing=("Support bracket",),
    warranty="Manufacturer warranty until March 14, 2027.",
    asking_price_cents=72_500,
    buyer_shipping_cents=1_500,
    photo_count=8,
)
RYZEN = ListingFacts(
    title="7700X",
    category="cpu",
    brand="AMD",
    model="Ryzen 7 7700X",
    attributes={
        "cores": 8,
        "threads": 16,
        "socket": "AM5",
        "boost_clock_ghz": "5.4",
        "packaging": "Tray or OEM",
        "overclocked": False,
        "stress_tested": True,
        "pins_inspected": True,
    },
    condition="used_tested",
    cosmetic_grade="good",
    condition_notes="Ran at stock settings for a year. Cinebench R23 for 30 minutes, no errors.",
    defects="None",
    missing=("Stock cooler",),
    asking_price_cents=18_000,
    buyer_shipping_cents=0,
    photo_count=4,
)
SAMSUNG_9100 = ListingFacts(
    title="Samsung 2TB",
    category="ssd",
    brand="Samsung",
    model="9100 PRO",
    part_number="MZ-VAP2T0",
    attributes={
        "capacity_gb": 2000,
        "interface": "NVMe PCIe 5.0",
        "form_factor": "M.2 2280",
        "health_percent": 98,
        "data_written_tb": "14",
        "power_on_hours": 1210,
        "securely_erased": True,
    },
    condition="used_tested",
    cosmetic_grade="like_new",
    condition_notes="Read and written in full once more after erasing it, without errors.",
    defects="None",
    included=("Original box",),
    warranty="Manufacturer warranty until January 9, 2030.",
    asking_price_cents=19_999,
    buyer_shipping_cents=500,
    photo_count=5,
)
CRUCIAL_T700 = ListingFacts(
    title="T700 4TB sealed",
    category="ssd",
    brand="Crucial",
    model="T700",
    attributes={"capacity_gb": 4000, "interface": "NVMe PCIe 5.0", "form_factor": "M.2 2280"},
    condition="new",
    included=("Original box",),
    asking_price_cents=34_000,
    buyer_shipping_cents=0,
    photo_count=2,
)
UNTESTED_RYZEN = replace(RYZEN, condition="used_untested", attributes={}, condition_notes="")
KRAKEN = ListingFacts(
    title="NZXT AIO",
    category="cooling",
    brand="NZXT",
    model="Kraken Elite 360",
    attributes={
        "radiator_mm": 360,
        "cooler_type": "AIO liquid cooler",
        "sockets": "AM5, AM4",
        "mounting_complete": False,
        "pump_and_fans_tested": True,
    },
    condition="used_tested",
    cosmetic_grade="good",
    condition_notes="Cooled a Ryzen 7 7700X for a year.",
    defects="none",
    included=("Fan, pump and USB cables",),
    asking_price_cents=14_000,
    buyer_shipping_cents=1_200,
    photo_count=5,
)
GAMING_PC = ListingFacts(
    title="Custom gaming PC",
    category="computer",
    attributes={
        "computer_type": "Desktop tower",
        "cpu": "Ryzen 7 5800X3D",
        "gpu": "GeForce RTX 3080 10 GB",
        "memory_gb": 32,
        "memory_type": "DDR4",
        "storage": "1 TB NVMe SSD, 2 TB hard drive",
        "data_erased": True,
        "locks_removed": True,
    },
    condition="used_tested",
    cosmetic_grade="good",
    condition_notes="Prime95 and 3DMark ran for 30 minutes each without a crash.",
    defects="The front USB-C port does not work.",
    included=("Charger or power cord",),
    asking_price_cents=89_900,
    buyer_shipping_cents=6_000,
    photo_count=6,
)
DEAD_PSU = ListingFacts(
    title="RM750x, dead",
    category="psu",
    brand="Corsair",
    model="RM750x",
    attributes={
        "wattage": 750,
        "efficiency": "80 Plus Gold",
        "modularity": "Fully modular",
        "form_factor": "ATX",
    },
    condition="for_parts",
    cosmetic_grade="fair",
    defects="Shuts off as soon as the PC is under load.",
    included=("Original 24-pin motherboard cable",),
    asking_price_cents=2_500,
    buyer_shipping_cents=1_400,
    photo_count=3,
)

every_platform = pytest.mark.parametrize("marketplace", PLATFORMS, ids=lambda entry: entry.key)
every_item = pytest.mark.parametrize(
    "facts",
    [RTX_4080, RYZEN, SAMSUNG_9100, CRUCIAL_T700, KRAKEN, GAMING_PC, DEAD_PSU],
    ids=["rtx-4080", "ryzen", "samsung-9100", "crucial-t700", "kraken", "gaming-pc", "dead-psu"],
)


def _body(facts: ListingFacts, key: str = "ebay") -> str:
    return compose(facts, platform(key)).body


def _found(facts: ListingFacts, text: str, key: str = "ebay") -> list[str]:
    """Severity and form section of every check with this text, such as "required price"."""
    found = checks(facts, platform(key))
    return [f"{check.severity} {check.field}" for check in found if text in check.text]


def _with(facts: ListingFacts, **attributes: object) -> ListingFacts:
    """The same item with other recorded details. ``None`` removes one."""
    changed = {**facts.attributes, **attributes}
    return replace(facts, attributes={k: v for k, v in changed.items() if v is not None})


# --- Complete drafts ------------------------------------------------------------------------------


def test_complete_draft_for_ebay():
    draft = compose(RTX_4080, EBAY)

    assert draft.title == "MSI GeForce RTX 4080 Gaming X Trio 16GB GDDR6X Graphics Card"
    assert draft.condition_label == "Used"
    assert draft.placeholders == ()
    assert draft.body == (
        "Used MSI GeForce RTX 4080 Gaming X Trio graphics card, stress tested and working."
        " Good cosmetic condition. Never used for mining. Never opened or repasted.\n"
        "\n"
        "Flaws:\n"
        "One clip on the fan shroud is broken. The shroud still sits firmly.\n"
        "Light scratch on the backplate, about 2 cm long.\n"
        "\n"
        "Used in my own PC for two years. 3DMark ran for 30 minutes without artifacts.\n"
        "\n"
        "Included: original box, 12VHPWR power adapter\n"
        "Not included: support bracket\n"
        "\n"
        "Manufacturer warranty until March 14, 2027.\n"
        "\n"
        "Specifications:\n"
        "Video memory: 16 GB GDDR6X\n"
        "Cooler style: Triple fan\n"
        "Length: 337 mm\n"
        "Power connectors: 12VHPWR\n"
        "Part number: 912-V511-020"
    )


def test_complete_draft_for_hardwareswap():
    draft = compose(RYZEN, HARDWARESWAP)

    assert draft.title == (
        "[USA-XX] [H] AMD Ryzen 7 7700X 8-Core AM5 Processor [W] PayPal, Local Cash"
    )
    assert draft.placeholders == ("[USA-XX]", "[timestamp photo link]")
    assert draft.body == (
        "**Timestamp:** [timestamp photo link]\n"
        "\n"
        "**Price:** $180 shipped\n"
        "\n"
        "Used AMD Ryzen 7 7700X processor, stress tested and working. Good cosmetic condition."
        " No known flaws. Never overclocked or used with PBO.\n"
        "\n"
        "Ran at stock settings for a year. Cinebench R23 for 30 minutes, no errors.\n"
        "\n"
        "**Not included:** stock cooler\n"
        "\n"
        "**Specifications**\n"
        "\n"
        "* Cores: 8\n"
        "* Threads: 16\n"
        "* Socket: AM5\n"
        "* Boost clock: 5.4 GHz\n"
        "* Packaging: Tray or OEM"
    )


def test_unknown_facts_are_left_out_of_the_text():
    draft = compose(ListingFacts(title="RTX 3060 Ti"), EBAY)

    assert (draft.title, draft.body) == ("RTX 3060 Ti", "RTX 3060 Ti.")


# --- Titles ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("facts", "title"),
    [
        (SAMSUNG_9100, "Samsung 9100 PRO 2TB NVMe PCIe 5.0 M.2 2280 SSD"),
        (CRUCIAL_T700, "Crucial T700 4TB NVMe PCIe 5.0 M.2 2280 SSD"),
        (KRAKEN, "NZXT Kraken Elite 360 AIO Liquid Cooler"),
        (DEAD_PSU, "Corsair RM750x 750W 80 Plus Gold Fully Modular ATX Power Supply For Parts"),
        (
            GAMING_PC,
            "Custom gaming PC Ryzen 7 5800X3D GeForce RTX 3080 10GB 32GB RAM 1TB NVMe SSD",
        ),
    ],
)
def test_title_says_what_buyers_search_for(facts, title):
    assert suggest_title(facts, EBAY) == title


def test_details_are_dropped_from_the_end_until_the_title_fits():
    titles = [
        suggest_title(RTX_4080, replace(EBAY, title_limit=limit)) for limit in (60, 59, 52, 40, 30)
    ]

    assert titles == [
        "MSI GeForce RTX 4080 Gaming X Trio 16GB GDDR6X Graphics Card",
        "MSI GeForce RTX 4080 Gaming X Trio 16GB Graphics Card",
        "MSI GeForce RTX 4080 Gaming X Trio Graphics Card",
        "MSI GeForce RTX 4080 Gaming X Trio",
        "MSI GeForce RTX 4080 Gaming X",
    ]


def test_for_parts_survives_shortening():
    for limit in range(20, 90):
        title = suggest_title(DEAD_PSU, replace(EBAY, title_limit=limit))

        assert title.startswith("Corsair")
        assert title.endswith(" For Parts")
        assert len(title) <= limit


@pytest.mark.parametrize(
    ("category", "brand", "model", "attributes", "title"),
    [
        ("ssd", "Samsung", "9100 PRO 2 TB", {"capacity_gb": 2000}, "Samsung 9100 PRO 2 TB SSD"),
        (
            "ssd",
            "WD",
            "WD Black SN850X NVMe SSD",
            {"capacity_gb": 2000, "interface": "NVMe PCIe 4.0"},
            "WD Black SN850X NVMe SSD 2TB PCIe 4.0",
        ),
        (
            "cpu",
            "AMD",
            "AMD Ryzen 9 5900X 12-Core Processor",
            {"cores": 12, "socket": "AM4"},
            "AMD Ryzen 9 5900X 12-Core Processor AM4",
        ),
        (
            "ram",
            "Corsair",
            "Vengeance LPX 16GB (2 x 8GB) DDR4-3200",
            {
                "capacity_gb": 16,
                "kit_layout": "2 x 8 GB",
                "memory_type": "DDR4",
                "speed_mts": 3200,
                "cas_latency": 16,
            },
            "Corsair Vengeance LPX 16GB (2 x 8GB) DDR4-3200 CL16 RAM",
        ),
        (
            "psu",
            "Corsair",
            "RM750x 750W",
            {"wattage": 750, "efficiency": "80 Plus Gold"},
            "Corsair RM750x 750W 80 Plus Gold Power Supply",
        ),
        # The brand is no reason to leave out what the item is.
        (
            "cooling",
            "Cooler Master",
            "MasterLiquid ML360L",
            {"radiator_mm": 360, "cooler_type": "AIO liquid cooler"},
            "Cooler Master MasterLiquid ML360L 360mm AIO Liquid Cooler",
        ),
    ],
)
def test_title_does_not_repeat_words_of_the_brand_or_model(
    category, brand, model, attributes, title
):
    facts = ListingFacts("Any title", category, brand, model, attributes=attributes)

    assert suggest_title(facts, EBAY) == title


@pytest.mark.parametrize(
    ("facts", "title"),
    [
        (ListingFacts("RTX 3060 Ti, pulled from a PC"), "RTX 3060 Ti, pulled from a PC"),
        # A brand alone does not name an item.
        (ListingFacts("OptiPlex 7050 Micro", brand="Dell"), "Dell OptiPlex 7050 Micro"),
        # Outside the hardware categories only the item's own title says what "DCD771" is.
        (
            ListingFacts("DeWalt DCD771 cordless drill", brand="DeWalt", model="DCD771"),
            "DeWalt DCD771 cordless drill",
        ),
        (
            ListingFacts("RM750x for parts", "psu", "Corsair", condition="for_parts"),
            "Corsair RM750x for parts",
        ),
    ],
)
def test_title_falls_back_on_the_items_own_title(facts, title):
    assert suggest_title(facts, EBAY) == title


FANS = ListingFacts(
    title="Arctic P14 PWM PST",
    condition="new",
    asking_price_cents=3_900,
    buyer_shipping_cents=600,
    quantity=3,
)


@pytest.mark.parametrize(
    ("title", "quantity", "suggested"),
    [
        ("Arctic P14 PWM PST", 3, "3x Arctic P14 PWM PST"),
        ("Arctic P14 PWM PST", 1, "Arctic P14 PWM PST"),
        # The item's own title may say it already.
        *(
            (title, 3, title)
            for title in (
                "3x Arctic P14",
                "3 x Arctic P14",
                "Arctic P14 x3",
                "Lot of 3 Arctic P14",
                "Arctic P14, set of three",
                "Arctic P14 3-pack",
                "Arctic P14 (3 pcs)",
            )
        ),
        ("Pair of Arctic P14", 2, "Pair of Arctic P14"),
        # These numbers say something else.
        ("Corsair Vengeance 2x16GB", 2, "2x Corsair Vengeance 2x16GB"),
        ("Corsair Vengeance 2 x 16 GB", 2, "2x Corsair Vengeance 2 x 16 GB"),
        ("AMD Ryzen 3 3100", 3, "3x AMD Ryzen 3 3100"),
        ("Arctic P14 13 pcs", 3, "3x Arctic P14 13 pcs"),
    ],
)
def test_title_says_how_many_units_there_are(title, quantity, suggested):
    assert suggest_title(replace(FANS, title=title, quantity=quantity), EBAY) == suggested


def test_number_of_units_survives_shortening():
    assert suggest_title(FANS, HARDWARESWAP) == (
        "[USA-XX] [H] 3x Arctic P14 PWM PST [W] PayPal, Local Cash"
    )
    for limit in range(20, 90):
        title = suggest_title(replace(RTX_4080, quantity=12), replace(EBAY, title_limit=limit))
        assert title.startswith("12x MSI GeForce")
        assert len(title) <= limit


def test_long_title_is_cut_between_words():
    facts = ListingFacts(
        "Lot of eleven assorted laptop chargers from Dell, Lenovo and HP, all with the"
    )

    assert suggest_title(facts, replace(EBAY, title_limit=60)) == (
        "Lot of eleven assorted laptop chargers from Dell, Lenovo"
    )
    assert suggest_title(ListingFacts("A" * 130), EBAY) == "A" * 80
    assert _found(facts, "The title had to be cut", "craigslist") == ["advice text"]
    assert _found(facts, "The title had to be cut", "facebook") == []


# --- What the text says ---------------------------------------------------------------------------


@pytest.mark.parametrize("condition", [None, "new", "open_box", "used_untested", "for_parts"])
@pytest.mark.parametrize("spec", CATEGORIES, ids=lambda spec: spec.key)
def test_only_a_tested_item_is_called_tested(spec, condition):
    facts = ListingFacts(
        title="Item",
        category=spec.key,
        brand="Maker",
        model="M1",
        attributes={
            attribute.key: True
            for attribute in spec.attributes
            if attribute.kind is AttributeKind.YES_NO
        },
        condition=condition,
    )

    for marketplace in PLATFORMS:
        draft = compose(facts, marketplace)
        text = f"{draft.title}\n{draft.body}\n{draft.condition_label}".casefold()
        claims = re.sub(r"not tested|not working", "", text)
        assert not re.search(r"\b(?:tested|works|working)\b", claims)
        assert ("not tested" in text) is (condition == "used_untested")


@pytest.mark.parametrize(
    ("facts", "sentence"),
    [
        (_with(RYZEN, stress_tested=None), "Used AMD Ryzen 7 7700X processor, tested and working."),
        (
            _with(RYZEN, stress_tested=False),
            "Used AMD Ryzen 7 7700X processor, tested and working. Not stress tested.",
        ),
        (UNTESTED_RYZEN, "Used AMD Ryzen 7 7700X processor, not tested."),
        (KRAKEN, "Used NZXT Kraken Elite 360 AIO liquid cooler, pump and fans tested and working."),
        (SAMSUNG_9100, "Used Samsung 9100 PRO 2 TB SSD, tested and working."),
        (replace(SAMSUNG_9100, model="9100 PRO 2TB SSD"), "Used Samsung 9100 PRO 2TB SSD, tested"),
        (CRUCIAL_T700, "New Crucial T700 4 TB SSD."),
        (DEAD_PSU, "Corsair RM750x power supply, for parts or not working."),
        # The item's own title may already say a part of it.
        (GAMING_PC, "Custom gaming PC. Used, tested and working."),
        (replace(GAMING_PC, title="Used gaming PC"), "Used gaming PC. Tested and working."),
        (ListingFacts("Untested PC", condition="used_untested"), "Untested PC. Used."),
        (ListingFacts("PSU for parts", condition="for_parts"), "PSU for parts."),
    ],
)
def test_text_starts_with_what_it_is_and_whether_it_works(facts, sentence):
    assert _body(facts).startswith(sentence)


@pytest.mark.parametrize(
    ("answer", "sentence"),
    [(True, "Was used for mining."), (False, "Never used for mining."), (None, "")],
)
def test_history_is_told_only_as_far_as_it_is_recorded(answer, sentence):
    body = _body(_with(RTX_4080, used_for_mining=answer))

    assert sentence in body
    assert body.count("mining") == bool(sentence)


def test_several_units_are_offered_as_one_lot_for_one_price():
    lot = "Lot of 3, sold together for one price."

    assert _body(FANS) == f"{lot} Arctic P14 PWM PST. New."
    assert _body(replace(FANS, quantity=1)) == "Arctic P14 PWM PST. New."
    assert _body(replace(RYZEN, quantity=3)).startswith(f"{lot} Used AMD Ryzen 7 7700X processor")
    assert f"$39 plus $6 shipping\n\n{lot} Arctic" in _body(FANS, "hardwareswap")


def test_known_zero_is_not_an_unknown_figure():
    monitor = ListingFacts("U2723QE", "peripheral", condition="used_tested")

    flawless = _body(_with(monitor, dead_pixels=0))
    assert "No dead or stuck pixels." in flawless
    assert flawless.count("pixels") == 1
    assert "pixels" not in _body(monitor)


def test_figures_of_this_unit_stand_before_the_specifications():
    body = _body(SAMSUNG_9100)

    figures = "Drive health: 98%\nData written: 14 TB\nPower-on time: 1210 hours\n"
    assert body.index(figures) < body.index("Specifications")
    assert "Capacity" not in body  # the first sentence has it


@every_item
@every_platform
def test_flaws_stand_before_the_specifications_and_are_said_once(facts, marketplace):
    body = compose(facts, marketplace).body

    for flaw in facts.defects.splitlines():
        if flaw.casefold() != "none":
            assert body.count(flaw) == 1
            assert body.index(flaw) < body.index("Specifications")


def test_line_that_repeats_a_flaw_is_left_out_of_the_notes():
    facts = replace(
        RYZEN,
        defects="Small scratch on the lid.",
        condition_notes="- small scratch on the lid\nRan at stock settings.",
        description="Ran at stock settings.\nFrom a home without smoke.",
    )

    assert "\n\nRan at stock settings.\n\nFrom a home without smoke.\n\n" in _body(facts)
    assert _body(facts).casefold().count("small scratch") == 1


@pytest.mark.parametrize(
    ("category", "attributes", "defects", "flaws"),
    [
        (
            "hdd",
            {"smart_status": "SMART warning", "reallocated_sectors": 8},
            "",
            "Flaws:\nDrive health: SMART warning.\n8 reallocated sectors.",
        ),
        ("peripheral", {"dead_pixels": 1}, "", "Flaws: 1 dead or stuck pixel."),
        (
            "computer",
            {"locks_removed": False},
            "None",
            "Flaws: Account or BIOS locks have not been removed.",
        ),
        (
            "motherboard",
            {"boots_to_bios": False},
            "Bent pin in the socket",
            "Flaws:\nBent pin in the socket\nDoes not boot to the BIOS",
        ),
        # The user's own words already say it.
        (
            "motherboard",
            {"boots_to_bios": False},
            "No POST, red light",
            "Flaws: No POST, red light",
        ),
    ],
)
def test_recorded_problems_are_listed_as_flaws(category, attributes, defects, flaws):
    facts = ListingFacts(
        "Item", category, attributes=attributes, condition="used_tested", defects=defects
    )

    body = _body(facts)
    assert f"\n\n{flaws}" in body
    assert "No known flaws" not in body
    assert "boot to the BIOS" not in body.replace(flaws, "")


@pytest.mark.parametrize(
    ("defects", "sentence"),
    [
        ("None", "No known flaws."),
        ("no visible damage.", "No visible damage."),
        ("n/a", "No known"),
    ],
)
def test_absence_of_flaws_is_said_only_when_it_is_recorded(defects, sentence):
    recorded = replace(RYZEN, defects=defects)
    unknown = replace(RYZEN, defects="")

    assert sentence in _body(recorded)
    assert "Flaws" not in _body(recorded)
    assert "flaws" not in _body(unknown).casefold()
    assert sentence not in _body(replace(DEAD_PSU, defects=defects))  # it is sold as broken
    assert _found(unknown, "No flaws are recorded.") == ["advice flaws"]


def test_own_words_are_used_as_written():
    own_words = "It ran in my editing PC.\n\n- quiet\n- never above 70 C\n\nAsk me anything!"

    assert f"\n\n{own_words}\n\n" in _body(replace(RTX_4080, description=own_words))


def test_accessories_are_as_exact_as_the_record():
    unclear = _with(RTX_4080, power_connectors=None)

    assert "Included: power cord\n" in _body(GAMING_PC)
    assert "Included: charger\n" in _body(_with(GAMING_PC, computer_type="Laptop"))
    assert "Not included: some of the mounting hardware\n" in _body(KRAKEN)
    assert "original box, 12V-2x6 or 12VHPWR power adapter\n" in _body(unclear)
    assert _found(unclear, "Say exactly which one is included") == ["advice accessories"]
    assert _found(RTX_4080, "Say exactly which one is included") == []


def test_missing_retail_box_is_not_offered_as_packaging():
    boxed = _with(RYZEN, packaging="Retail box")

    assert "Packaging: Retail box" in _body(boxed)
    assert "Packaging" not in _body(replace(boxed, missing=("Retail box",)))
    assert "Packaging: Tray or OEM" in _body(replace(RYZEN, missing=("Retail box",)))


# --- Marketplaces ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("price", "shipping", "text", "gaps"),
    [
        (18_000, 0, "$180 shipped", ()),
        (129_999, 1_500, "$1,299.99 plus $15 shipping", ()),
        (18_000, None, "$180 [shipped or plus shipping]", ("[shipped or plus shipping]",)),
        (None, 0, "[price] shipped", ("[price]",)),
    ],
)
def test_hardwareswap_post_has_the_price_and_who_pays_for_shipping(price, shipping, text, gaps):
    facts = replace(RYZEN, asking_price_cents=price, buyer_shipping_cents=shipping)
    draft = compose(facts, HARDWARESWAP)

    assert f"\n\n**Price:** {text}\n\n" in draft.body
    assert draft.placeholders == ("[USA-XX]", "[timestamp photo link]", *gaps)
    assert "$" not in draft.title


def test_own_words_cannot_turn_into_markdown():
    facts = replace(
        RYZEN, condition_notes="", description="#1 *seller* of some_part_number\n- one\n- two\nEnd"
    )

    assert "\\#1 \\*seller\\* of some_part_number\n\n* one\n* two\n\nEnd" in (
        compose(facts, HARDWARESWAP).body
    )


@every_item
@every_platform
def test_only_hardwareswap_gets_markdown_and_gaps(facts, marketplace):
    draft = compose(facts, marketplace)
    has_markdown = bool(re.search(r"\*\*|^\* |\\", draft.body, re.MULTILINE))

    assert has_markdown is (marketplace is HARDWARESWAP)
    assert bool(draft.placeholders) is (marketplace is HARDWARESWAP)


@every_item
def test_price_is_in_the_text_only_where_the_marketplace_has_no_field_for_it(facts):
    with_price = [entry.key for entry in PLATFORMS if "$" in compose(facts, entry).body]

    assert with_price == ["hardwareswap", "plain"]


def test_specifications_give_way_to_the_users_own_words_on_mercari():
    facts = replace(RTX_4080, description="I am the first owner and have the receipt. " * 10)
    body = _body(facts, "mercari")

    assert 1_000 - len("\nPower connectors: 12VHPWR") < len(body) <= 1_000
    assert facts.description.strip() in body
    assert body.endswith("Cooler style: Triple fan\nLength: 337 mm")
    assert _found(facts, "characters: Power connectors, Part number.", "mercari") == ["advice text"]


def test_own_words_that_are_too_long_are_kept_and_reported():
    facts = replace(RTX_4080, description="I am the first owner and have the receipt. " * 40)
    body = _body(facts, "mercari")

    assert facts.description.strip() in body
    assert _found(facts, f"The text has {len(body):,} characters", "mercari") == ["required text"]


@pytest.mark.parametrize(
    ("key", "condition", "grade", "label"),
    [
        ("ebay", "new", None, "New"),
        ("ebay", "open_box", None, "Open box"),
        ("ebay", "used_tested", "poor", "Used"),
        ("ebay", "for_parts", None, "For parts or not working"),
        ("facebook", "used_tested", "like_new", "Used - Like New"),
        ("facebook", "used_untested", "poor", "Used - Fair"),
        ("facebook", "for_parts", "good", "Used - Fair"),
        ("mercari", "used_tested", "good", "Good"),
        ("mercari", "for_parts", "good", "Poor"),
        ("craigslist", "open_box", "like_new", "like new"),
        ("craigslist", "for_parts", None, "salvage"),
        ("plain", "used_untested", None, "Used, not tested"),
    ],
)
def test_condition_is_named_as_the_marketplace_names_it(key, condition, grade, label):
    draft = compose(ListingFacts("Item", condition=condition, cosmetic_grade=grade), platform(key))

    assert draft.condition_label == label
    assert not draft.platform.conditions or label in draft.platform.conditions


@pytest.mark.parametrize("key", ["facebook", "mercari", "craigslist"])
def test_grade_that_is_not_recorded_is_asked_for_instead_of_guessed(key):
    facts = replace(RYZEN, cosmetic_grade=None)
    draft = compose(facts, platform(key))

    assert draft.condition_label == ""
    assert all(name in draft.condition_help for name in draft.platform.conditions)
    assert _found(facts, "Record a cosmetic grade", key) == ["required condition"]
    assert _found(facts, "Record a cosmetic grade", "ebay") == []


def test_ebay_condition_of_an_untested_item_is_left_to_the_seller():
    draft = compose(UNTESTED_RYZEN, EBAY)

    assert draft.condition_label == ""
    assert '"Used" and "For parts or not working"' in draft.condition_help


def test_marketplaces_are_the_channels_that_listings_are_recorded_under():
    keys = [entry.key for entry in PLATFORMS]

    assert set(keys) - CHANNELS.keys() == {"plain"}
    assert len(set(keys)) == len(keys)


def test_unknown_marketplace_is_refused():
    with pytest.raises(UnknownPlatformError, match="etsy"):
        platform("etsy")


# --- Checks ---------------------------------------------------------------------------------------


@every_item
@every_platform
def test_complete_record_leaves_nothing_required(facts, marketplace):
    assert [check for check in checks(facts, marketplace) if check.severity == "required"] == []


@every_platform
def test_bare_record_is_told_what_is_missing(marketplace):
    found = checks(ListingFacts("Ryzen 7 7700X", "cpu"), marketplace)
    required = {check.field for check in found if check.severity == "required"}
    severities = [check.severity for check in found]

    assert required == {"condition", "price"}
    assert {"accessories", "details", "photos", "warranty"} <= {check.field for check in found}
    assert severities == sorted(severities, reverse=True)  # "required" comes before "advice"


@pytest.mark.parametrize(
    ("change", "text"),
    [
        ({"defects": "Scratch"}, "a flaw"),
        ({"missing": ("Heatsink",)}, "missing parts"),
        ({"cosmetic_grade": "fair"}, "the cosmetic grade fair"),
        ({"attributes": {"power_on_hours": 1210}}, "Power-on time: 1210 hours"),
        ({"attributes": {"health_percent": 98}}, "Drive health: 98%"),
        ({"category": "cpu", "attributes": {"stress_tested": True}}, "Stress tested: Yes"),
        ({"category": "gpu", "attributes": {"used_for_mining": True}}, "Used for mining: Yes"),
    ],
)
def test_new_item_with_signs_of_use_is_a_contradiction(change, text):
    facts = replace(CRUCIAL_T700, **change)

    assert _found(facts, f'The condition is "New", but this is recorded too: {text}.') == [
        "required condition"
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"attributes": {"health_percent": 100, "data_written_tb": "0", "power_on_hours": 0}},
        {"cosmetic_grade": "like_new", "defects": "None", "missing": ("none",)},
    ],
)
def test_new_item_without_signs_of_use_is_fine(change):
    facts = replace(CRUCIAL_T700, **change)

    assert _found(facts, "Correct one of them") == []
    assert "like new" not in _body(facts).casefold()


@pytest.mark.parametrize(
    ("category", "condition", "attributes", "text"),
    [
        ("cpu", "used_untested", {"stress_tested": True}, "Stress tested: Yes"),
        ("motherboard", "used_untested", {"boots_to_bios": True}, "Boots to BIOS: Yes"),
        ("motherboard", "used_tested", {"boots_to_bios": False}, "Boots to BIOS: No"),
        ("hdd", "used_tested", {"smart_status": "SMART failed"}, "Drive health: SMART failed"),
    ],
)
def test_record_that_contradicts_its_condition_is_reported(category, condition, attributes, text):
    facts = ListingFacts("Item", category, condition=condition, attributes=attributes)

    assert _found(facts, f"but this is recorded too: {text}.") == ["required condition"]


@pytest.mark.parametrize(
    ("facts", "check", "text"),
    [
        (replace(RYZEN, asking_price_cents=None), "required price", "Set an asking price."),
        (replace(RYZEN, photo_count=0), "advice photos", "Take photos of this very item"),
        (_with(GAMING_PC, locks_removed=False), "required details", "Remove the account and BIOS"),
        (
            replace(RYZEN, included=("Stock Cooler",)),
            "required accessories",
            '"Stock Cooler" is listed as included and as missing.',
        ),
        (replace(DEAD_PSU, defects="None"), "required flaws", "Describe what is wrong"),
        (replace(RYZEN, description="Text me: 555-867-5309"), "required text", "a phone number"),
        (UNTESTED_RYZEN, "advice condition", "The text says that it is not tested."),
        (
            replace(UNTESTED_RYZEN, condition_notes="Tested, runs fine."),
            "advice text",
            "your own words mention testing or working",
        ),
        (replace(RYZEN, condition_notes=""), "advice condition", "Add condition notes"),
        (replace(RYZEN, cosmetic_grade="poor"), "advice flaws", "Describe the wear"),
        (replace(RTX_4080, cosmetic_grade="like_new"), "advice condition", "but with a flaw"),
        (replace(RYZEN, missing=()), "advice accessories", "Nothing is recorded as included"),
        (replace(RTX_4080, warranty=""), "advice warranty", "No warranty is recorded."),
        (replace(RYZEN, model=""), "advice details", "Add the model"),
        (_with(RYZEN, socket=None), "advice details", "Not recorded: Socket."),
        (_with(SAMSUNG_9100, health_percent=None), "advice test", "Record health"),
    ],
)
def test_checks_say_what_to_fix_and_where(facts, check, text):
    assert _found(facts, text) == [check]
    assert _found(SAMSUNG_9100, text) == []  # its record is complete


def test_only_details_that_the_type_can_have_are_asked_for():
    desktop = _with(GAMING_PC, gpu=None, memory_gb=None)  # the processor may have its own graphics
    laptop = _with(desktop, computer_type="Laptop")

    assert _found(desktop, "Not recorded: Memory.") == ["advice details"]
    assert _found(laptop, "Not recorded: Memory, Screen size.") == ["advice details"]


def test_checks_know_what_each_marketplace_insists_on():
    without_shipping = replace(RYZEN, buyer_shipping_cents=None)

    assert _found(without_shipping, "includes shipping", "ebay") == []
    assert _found(without_shipping, "includes shipping", "hardwareswap") == ["required price"]
    assert _found(RYZEN, "video timestamp", "hardwareswap") == []
    assert _found(RTX_4080, "video timestamp", "hardwareswap") == ["advice photos"]
    assert _found(RTX_4080, "video timestamp", "ebay") == []
    exactly_400 = replace(RTX_4080, asking_price_cents=40_000)
    assert _found(exactly_400, "video timestamp", "hardwareswap") == []


def test_untested_item_may_say_that_it_could_not_be_tested():
    notes = "I have no AM5 board, so I could not test whether it works. It is not tested."

    assert _found(replace(UNTESTED_RYZEN, condition_notes=notes), "mention testing") == []


@pytest.mark.parametrize(
    ("facts", "key"),
    [
        (SAMSUNG_9100, "securely_erased"),
        (ListingFacts("NAS drive", "hdd", condition="for_parts"), "securely_erased"),
        (GAMING_PC, "data_erased"),
    ],
)
def test_drive_has_to_be_erased_until_that_is_recorded(facts, key):
    for answer in (None, False):
        assert _found(_with(facts, **{key: answer}), "Erase all") == ["required details"]
    assert _found(_with(facts, **{key: True}), "Erase all") == []


def test_computer_without_a_drive_has_nothing_to_erase():
    assert _found(_with(GAMING_PC, data_erased=None, storage="No drive"), "Erase") == []


# --- Photos ---------------------------------------------------------------------------------------


def test_photo_list_starts_with_what_the_marketplace_and_buyers_insist_on():
    timestamp, flaws, *others = photo_checklist(RTX_4080, HARDWARESWAP)

    assert timestamp.startswith("Timestamp:")
    assert flaws == "Every visible flaw, close up"
    assert photo_checklist(RTX_4080, EBAY) == (flaws, *others)
    assert flaws not in photo_checklist(RYZEN, EBAY)


def test_several_units_are_photographed_together():
    lot = replace(RTX_4080, quantity=2)

    assert photo_checklist(lot, HARDWARESWAP)[1:3] == (
        "Every visible flaw, close up",
        "All units together in one photo",
    )
    assert len(photo_checklist(lot, EBAY)) == len(photo_checklist(RTX_4080, EBAY)) + 1


def test_accessories_are_photographed_once():
    everything = "Everything included, laid out together"

    assert photo_checklist(RTX_4080, EBAY).count(everything) == 1
    assert photo_checklist(replace(RTX_4080, included=()), EBAY).count(everything) == 0
    assert photo_checklist(SAMSUNG_9100, EBAY).count(everything) == 1  # the catalog asks for it


# --- Edited text ----------------------------------------------------------------------------------


@every_item
@every_platform
def test_unedited_draft_has_only_its_gaps_left_to_fix(facts, marketplace):
    draft = compose(facts, marketplace)

    assert text_problems(draft.title, draft.body, marketplace) == tuple(
        f"Fill in or delete {gap}." for gap in draft.placeholders
    )


@pytest.mark.parametrize("tags", ["[USA-WA] [H]", "[USA-WA][H]"])
def test_finished_hardwareswap_post_has_no_problems(tags):
    draft = compose(RYZEN, HARDWARESWAP)
    title = draft.title.replace("[USA-XX] [H]", tags)
    body = draft.body.replace(
        "[timestamp photo link]", "[timestamp](https://imgur.example/a/ryzen)"
    )

    assert text_problems(title, body, HARDWARESWAP) == ()


@pytest.mark.parametrize(
    ("key", "title", "body", "problem"),
    [
        ("ebay", "", "Text", "The title is empty."),
        ("ebay", "Title", " \n", "The text is empty."),
        (
            "ebay",
            "T" * 81,
            "Text",
            "The title has 81 characters, 1 more than the 80 that eBay takes.",
        ),
        ("ebay", "Title", "See [photo 3 or 4].", "Fill in or delete [photo 3 or 4]."),
        (
            "ebay",
            "Title",
            "Write to me@example.com",
            "The text contains an email address. Leave it out on eBay.",
        ),
        (
            "ebay",
            "Title",
            "Call (555) 867-5309",
            "The text contains a phone number. Leave it out on eBay.",
        ),
        ("ebay", "Title", "More on example.com", "The text contains a link. Leave it out on eBay."),
        ("ebay", "Title", "Asking $150", "The text contains a price. Leave it out on eBay."),
        ("ebay", "Title", "Paid 1,250 USD", "The text contains a price. Leave it out on eBay."),
        (
            "hardwareswap",
            "[USA-WA] [H] [W] PayPal",
            "$180 shipped",
            "The title has to look like this, with your state:"
            " [USA-ST] [H] what you have [W] what you want.",
        ),
        (
            "hardwareswap",
            "[USA-WA] [H] Ryzen 7 7700X $180 [W] PayPal",
            "$180 shipped",
            "Move the price from the title to the text.",
        ),
        (
            "hardwareswap",
            "[USA-WA] [H] Ryzen 7 7700X [W] PayPal",
            "Works well.",
            "Say in the text what the item costs.",
        ),
    ],
)
def test_problems_in_edited_text(key, title, body, problem):
    assert text_problems(title, body, platform(key)) == (problem,)


@pytest.mark.parametrize(
    "text",
    [
        "100-100000591WOF",
        "912-V511-020",
        "Driver 566.36, BIOS 7C91vAH, 3-pin and 4-pin fans",
        "Tested at 240 Hz, 1440p and 2160p. See photo 3.",
    ],
)
def test_ordinary_text_is_not_mistaken_for_contact_details(text):
    assert text_problems("Title", text, EBAY) == ()


@every_platform
@pytest.mark.parametrize("facts", (RTX_4080, RYZEN, SAMSUNG_9100, GAMING_PC, DEAD_PSU))
def test_written_text_discloses_everything(facts, marketplace):
    draft = compose(facts, marketplace)
    assert undisclosed(facts, draft.title, draft.body) == ()


def test_edited_text_that_drops_a_flaw_is_noticed():
    only_one = "RTX 4080 with a light scratch on the backplate. Works well."
    assert undisclosed(RTX_4080, "RTX 4080", only_one) == (
        "The text does not mention this flaw: One clip on the fan shroud is broken. The shroud"
        " still sits firmly.",
    )
    assert len(undisclosed(RTX_4080, "RTX 4080", "Works well.")) == 2


@pytest.mark.parametrize(
    ("key", "sentence", "enough"),
    [
        ("used_for_mining", "Was used for mining.", "It mined for a year."),
        ("opened_or_repasted", "Has been opened or repasted.", "I replaced the thermal paste."),
        ("overclocked", "Has been overclocked or used with PBO.", "Ran with PBO on."),
    ],
)
def test_edited_text_that_drops_the_past_of_an_item_is_noticed(key, sentence, enough):
    category = "cpu" if key == "overclocked" else "gpu"
    facts = ListingFacts("Part", category, attributes={key: True}, condition="used_tested")
    text = "Was used for two years. Works well."

    assert undisclosed(facts, "Part", text) == (f"The text does not say this: {sentence}",)
    assert undisclosed(facts, "Part", f"{text} {enough}") == ()
    assert undisclosed(replace(facts, attributes={key: False}), "Part", text) == ()


@pytest.mark.parametrize(
    ("quantity", "enough"),
    [
        (3, "3x Arctic P14"),
        (3, "Selling three fans together."),
        (3, "All 3 are new."),
        (3, "The price is for the 3-pack."),
        (2, "Both are new."),
        (2, "One pair, never opened."),
        (12, "Box of 12."),
    ],
)
def test_edited_text_that_drops_the_number_of_units_is_noticed(quantity, enough):
    lot = replace(FANS, quantity=quantity)
    problem = f"This is a lot of {quantity}, but the text does not say so."
    other_numbers = "Runs at 0.3 sone, 30 cm and 2x15 cm cable, 3-pin or 4-pin, 3.5 mm wide, $3."

    assert undisclosed(lot, "Arctic P14 PWM PST", "New.") == (problem,)
    assert undisclosed(lot, "Arctic P14 PWM PST", other_numbers) == (problem,)
    assert undisclosed(lot, "Arctic P14 PWM PST", enough) == ()
    assert undisclosed(replace(lot, quantity=1), "Arctic P14 PWM PST", "New.") == ()


def test_flaw_in_other_words_counts_as_disclosed():
    text = "The front USB-C connector does not work, everything else does."
    assert undisclosed(GAMING_PC, "Gaming PC", text) == ()


@pytest.mark.parametrize(
    ("condition", "problem", "enough"),
    [
        ("for_parts", "The item is for parts, but the text does not say so.", "Sold as parts."),
        ("used_untested", "The item is not tested, but the text does not say so.", "Not tested."),
    ],
)
def test_condition_that_a_buyer_must_know_is_missed(condition, problem, enough):
    facts = replace(RYZEN, condition=condition, attributes={})
    assert undisclosed(facts, "Ryzen 7 7700X", "A processor.") == (problem,)
    assert undisclosed(facts, "Ryzen 7 7700X", enough) == ()
    assert undisclosed(replace(facts, condition="used_tested"), "Ryzen 7 7700X", "") == ()


# --- Private values and random records ------------------------------------------------------------

PRIVATE = {
    "acquisition_cost_cents": "PRIVATE-COST-41250",
    "source": "PRIVATE-SELLER-JOHN",
    "notes": "PRIVATE-NOTE-HAGGLED",
    "serial_number": "PRIVATE-SERIAL-S7XNNS0",
}


@pytest.mark.parametrize("name", PRIVATE)
def test_facts_have_no_place_for_private_values(name):
    with pytest.raises(TypeError, match=name):
        ListingFacts(title="Item", **{name: PRIVATE[name]})


@pytest.mark.parametrize("change", [{"condition": "mint"}, {"cosmetic_grade": "excellent"}])
def test_facts_refuse_a_condition_they_do_not_know(change):
    with pytest.raises(ValueError, match="Unknown"):
        ListingFacts("Item", **change)


def _answer(rng: random.Random, attribute: AttributeSpec) -> str:
    """Something that a person could type into the form."""
    options = attribute.choices or attribute.suggestions
    if options:
        return rng.choice(options)
    match attribute.kind:
        case AttributeKind.YES_NO:
            return rng.choice(("yes", "no"))
        case AttributeKind.CAPACITY:
            return rng.choice(("8 GB", "16 GB", "500 GB", "1 TB"))
        case AttributeKind.TEXT:
            return "Core i5-12500"
    return str(rng.randint(attribute.minimum or 0, attribute.maximum or 100))


def _record(rng: random.Random, spec: CategorySpec) -> ListingFacts:
    """A random record: complete or sparse, sensible or contradictory."""
    share = rng.choice((0.2, 0.6, 1.0))
    parts = ["Original box", "Zip ties", *spec.accessories]
    return ListingFacts(
        title=rng.choice(("Lot from an office", "RTX 3080 for parts", "Used PC, white", "X" * 200)),
        category=spec.key,
        brand=rng.choice(("", "ASUS", "Cooler Master")),
        model=rng.choice(("", "ROG Strix 850W 2 TB", "MasterCase H500 PC Case", "Model " * 20)),
        part_number=rng.choice(("", "MZ-VAP2T0")),
        attributes=PRIVATE
        | {
            attribute.key: parse_value(attribute, _answer(rng, attribute))
            for attribute in spec.attributes
            if rng.random() < share
        },
        condition=rng.choice(
            (None, "new", "open_box", "used_tested", "used_untested", "for_parts")
        ),
        cosmetic_grade=rng.choice((None, "like_new", "good", "fair", "poor")),
        condition_notes=rng.choice(("", "Ran for a year.\n\n- quiet\n- cool")),
        defects=rng.choice(("", "None", "Scratch", "- Scratch\n- Rattling fan")),
        included=tuple(rng.sample(parts, rng.randint(0, 2))),
        missing=tuple(rng.sample(parts, rng.randint(0, 2))),
        warranty=rng.choice(("", "No warranty.")),
        description=rng.choice(("", "Pulled from a working PC.", "One more sentence. " * 60)),
        asking_price_cents=rng.choice((None, 18_000, 129_999)),
        buyer_shipping_cents=rng.choice((None, 0, 1_250)),
        photo_count=rng.choice((0, 5)),
        quantity=rng.choice((1, 1, 2, 12)),
    )


def _all_text(facts: ListingFacts, draft: PlatformDraft) -> str:
    """Everything that Flipper shows about a draft."""
    return "\n".join(
        (
            draft.title,
            draft.body,
            draft.condition_label,
            draft.condition_help,
            *draft.placeholders,
            *(check.text for check in checks(facts, draft.platform)),
            *photo_checklist(facts, draft.platform),
            *text_problems(draft.title, draft.body, draft.platform),
        )
    )


@every_platform
@pytest.mark.parametrize("spec", CATEGORIES, ids=lambda spec: spec.key)
def test_every_category_composes_on_every_platform(spec, marketplace):
    rng = random.Random(f"{spec.key} on {marketplace.key}")
    internal = [attribute.label for attribute in spec.attributes if not attribute.buyer_facing]

    for _ in range(60):
        facts = _record(rng, spec)
        draft = compose(facts, marketplace)
        everything = _all_text(facts, draft)

        assert 0 < len(draft.title) <= (marketplace.title_limit or 300)
        assert facts.condition != "for_parts" or "for parts" in draft.title.casefold()
        assert facts.quantity == 1 or f"{facts.quantity}x " in draft.title
        assert undisclosed(facts, draft.title, draft.body) == ()
        if marketplace.body_limit and len(draft.body) > marketplace.body_limit:
            assert "Specifications" not in draft.body
            assert _found(facts, "The text has", marketplace.key) == ["required text"]
        assert draft.condition_label or draft.condition_help or marketplace is PLAIN
        assert not marketplace.conditions or draft.condition_label in ("", *marketplace.conditions)

        assert "PRIVATE" not in everything
        assert not any(label in f"{draft.title}\n{draft.body}" for label in internal)
        assert "\N{EM DASH}" not in everything
        assert not re.search(r"\b(?:None|True|False|used_\w+|open_box|like_new)\b", draft.title)
        assert not re.search(r" {2}|\.\.| [,.](?!\d)|: *$", draft.body.replace(":\n", "\n"))
        if marketplace is not HARDWARESWAP:
            assert draft.placeholders == ()
            assert "**" not in draft.body
