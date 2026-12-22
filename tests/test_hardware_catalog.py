"""Product catalog: typed answers, spec tables, listing titles and seller checklists."""

import re

import pytest

from hardware.attributes import (
    AttributeKind,
    AttributeSpec,
    AttributeValidationError,
    compact_value,
    format_value,
    input_value,
    parse_value,
)
from hardware.catalog import (
    CATEGORIES,
    CategorySpec,
    UnknownCategoryError,
    category,
    describe,
    parse_attributes,
    title_details,
)

CORES = category("cpu").attribute("cores")
BOOST = category("cpu").attribute("boost_clock_ghz")
CAPACITY = category("ssd").attribute("capacity_gb")
FIRMWARE = category("ssd").attribute("firmware")

every_category = pytest.mark.parametrize("spec", CATEGORIES, ids=lambda spec: spec.key)
every_attribute = pytest.mark.parametrize(
    "attribute",
    [
        pytest.param(attribute, id=f"{spec.key}-{attribute.key}")
        for spec in CATEGORIES
        for attribute in spec.attributes
    ],
)


def _answers(attribute):
    """Answers a person could submit, including both ends of the allowed range."""
    if attribute.kind is AttributeKind.CHOICE:
        return attribute.choices
    if attribute.kind is AttributeKind.YES_NO:
        return ("yes", "no")
    if attribute.kind is AttributeKind.TEXT:
        return (*attribute.suggestions, "Typed by hand, rev. 1.2")
    if attribute.kind is AttributeKind.CAPACITY:
        return ("1", "16 GB", f"{attribute.maximum or 1_000_000} GB")
    limits = (str(attribute.minimum), str(attribute.maximum))
    if attribute.kind is AttributeKind.DECIMAL:
        return (*limits, *attribute.suggestions, "1.25")
    return (*limits, *attribute.suggestions)


# --- One answer at a time ---


@every_attribute
def test_every_offered_answer_is_accepted_and_survives_editing(attribute):
    answers = _answers(attribute)
    assert answers
    for answer in answers:
        value = parse_value(attribute, answer)
        assert value is not None
        if attribute.kind in (AttributeKind.CHOICE, AttributeKind.TEXT):
            assert value == answer
        for shown in (input_value(attribute, value), format_value(attribute, value)):
            again = parse_value(attribute, shown)
            assert (type(again), again) == (type(value), value)


@every_attribute
def test_blank_is_not_recorded_and_unrecorded_shows_as_blank(attribute):
    assert parse_value(attribute, "") is None
    assert parse_value(attribute, " \t\n") is None
    assert input_value(attribute, None) == ""


@pytest.mark.parametrize(
    ("raw", "gigabytes", "shown", "in_title"),
    [
        ("2TB", 2000, "2 TB", "2TB"),
        ("2 TB", 2000, "2 TB", "2TB"),
        ("500 gb", 500, "500 GB", "500GB"),
        ("1.92TB", 1920, "1.92 TB", "1.92TB"),
        (".5 tb", 500, "500 GB", "500GB"),
        ("32", 32, "32 GB", "32GB"),
        ("1000", 1000, "1 TB", "1TB"),
        ("1024", 1024, "1024 GB", "1024GB"),  # 1.024 TB needs a third decimal
    ],
)
def test_capacity_is_whole_gigabytes_however_it_is_typed(raw, gigabytes, shown, in_title):
    value = parse_value(CAPACITY, raw)
    assert value == gigabytes
    assert format_value(CAPACITY, value) == shown
    assert compact_value(CAPACITY, value) == in_title


@pytest.mark.parametrize(
    "raw",
    ["0", "0 TB", "-1 TB", "1.5", "1.9205 TB", "1,000 GB", "1e3", "NaN", "512 MB", "2 TiB", "TB"],
)
def test_capacity_rejects_anything_but_a_positive_whole_number_of_gigabytes(raw):
    with pytest.raises(AttributeValidationError, match="^Capacity must be a size from 1 GB"):
        parse_value(CAPACITY, raw)


@pytest.mark.parametrize(
    ("raw", "stored", "shown", "in_title"),
    [
        ("5.40", "5.4", "5.4 GHz", "5.4GHz"),
        ("5.000", "5", "5 GHz", "5GHz"),
        ("05.125", "5.125", "5.125 GHz", "5.125GHz"),
        (".8", "0.8", "0.8 GHz", "0.8GHz"),
        ("0", "0", "0 GHz", "0GHz"),
        ("5.4 ghz", "5.4", "5.4 GHz", "5.4GHz"),  # pasted from a spec page with its unit
    ],
)
def test_decimals_are_stored_in_one_canonical_form(raw, stored, shown, in_title):
    value = parse_value(BOOST, raw)
    assert value == stored
    assert format_value(BOOST, value) == shown
    assert compact_value(BOOST, value) == in_title


@pytest.mark.parametrize("attribute", [CORES, BOOST], ids=["integer", "decimal"])
@pytest.mark.parametrize(
    "raw", ["-1", "+8", "1e0", "NaN", "Infinity", "1,000", "1 0", "0x8", "\u0668", "9" * 5000]
)
def test_numbers_reject_signs_exponents_separators_and_other_scripts(attribute, raw):
    with pytest.raises(AttributeValidationError, match=f"^{attribute.label} must be a .*number"):
        parse_value(attribute, raw)


@pytest.mark.parametrize(
    ("category_key", "key", "raw", "message"),
    [
        ("cpu", "cores", "0", "Cores must be a whole number from 1 to 256"),
        ("cpu", "cores", "257", "Cores must be a whole number from 1 to 256"),
        ("cpu", "cores", "8.5", "Cores must be a whole number from 1 to 256"),
        ("ssd", "health_percent", "101", "Drive health must be a whole number from 0 to 100%"),
        (
            "cpu",
            "boost_clock_ghz",
            "5.4321",
            "Boost clock must be a number from 0 to 10 GHz, with at most 3 decimals",
        ),
        (
            "ssd",
            "capacity_gb",
            "2 PB",
            "Capacity must be a size from 1 GB to 1000 TB, in whole GB",
        ),
        ("gpu", "used_for_mining", "maybe", "Used for mining must be yes or no"),
        ("hdd", "recording", "PMR", "Recording method must be one of: CMR, SMR"),
        ("ssd", "firmware", "x" * 121, "Firmware version must be at most 120 characters"),
        ("ssd", "firmware", "4B2\x00QEXM7", "Firmware version must not contain control characters"),
        ("ssd", "firmware", "4B2\ud800", "Firmware version must not contain control characters"),
    ],
)
def test_errors_name_the_field_and_what_it_accepts(category_key, key, raw, message):
    with pytest.raises(AttributeValidationError) as caught:
        parse_value(category(category_key).attribute(key), raw)
    assert str(caught.value) == message


def test_pasted_text_is_tidied_before_it_is_read():
    assert parse_value(FIRMWARE, "  4B2QEXM7 \r\n (June\tbuild) ") == "4B2QEXM7 (June build)"
    assert parse_value(FIRMWARE, "x" * 120) == "x" * 120
    # Copied web text can carry marks nobody can see, which must not make "8" unreadable.
    assert parse_value(CORES, "\u200e8\u200b") == 8
    assert parse_value(FIRMWARE, "\ufeff\u200b") is None


def test_choices_are_stored_as_offered_whatever_the_case():
    interface = category("ssd").attribute("interface")
    assert parse_value(interface, " nvme  PCIE 5.0 ") == "NVMe PCIe 5.0"


# --- Whole categories ---


@pytest.mark.parametrize(
    "key",
    [
        *("cpu", "gpu", "motherboard", "ram", "ssd", "hdd", "cooling", "psu", "case"),
        *("computer", "peripheral", "other_part", "general"),
    ],
)
def test_stored_category_keys_stay_available(key):
    assert category(key).key == key


def test_unknown_category_and_attribute_are_errors():
    with pytest.raises(UnknownCategoryError, match="toaster"):
        category("toaster")
    with pytest.raises(KeyError):
        category("cpu").attribute("toast_slots")


def test_keys_are_unique_snake_case_identifiers():
    snake_case = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)*")
    key_groups = [[spec.key for spec in CATEGORIES]]
    key_groups += [[attribute.key for attribute in spec.attributes] for spec in CATEGORIES]
    for keys in key_groups:
        assert len(set(keys)) == len(keys)
        assert all(snake_case.fullmatch(key) for key in keys)


@every_category
def test_category_is_usable_as_a_form_and_as_checklists(spec):
    assert len(spec.attributes) <= 14
    assert len(spec.accessories) <= 8
    assert 4 <= len(spec.photos) <= 7
    assert 3 <= len(spec.checks) <= 6
    if spec.serial_hint:
        assert any("serial number" in photo for photo in spec.photos)
    text = [spec.label, spec.short_label, spec.title_noun, spec.serial_hint]
    text += [*spec.accessories, *spec.photos, *spec.checks]
    for attribute in spec.attributes:
        text += [attribute.label, attribute.hint, *attribute.choices, *attribute.suggestions]
        assert bool(attribute.choices) == (attribute.kind is AttributeKind.CHOICE)
        if attribute.kind in (AttributeKind.INTEGER, AttributeKind.DECIMAL):
            assert None not in (attribute.minimum, attribute.maximum)
        elif attribute.kind is not AttributeKind.TEXT:
            assert not attribute.suggestions
    assert not [words for words in text if "\u2014" in words or words != words.strip()]


def test_checks_warn_about_the_two_mistakes_that_hurt_a_buyer_or_the_seller():
    assert any("not interchangeable" in check for check in category("psu").checks)
    for key in ("ssd", "hdd", "computer"):
        assert category(key).checks[0].startswith("Erase all")


def test_no_and_zero_are_recorded_but_blank_is_not():
    cooling = category("cooling")
    values = parse_attributes(
        cooling, {"rgb": "no", "fans_included": "0", "height_mm": "", "color": "  "}
    )
    assert values == {"fans_included": 0, "rgb": False}
    assert describe(cooling, values) == (("Fans included", "0"), ("RGB lighting", "No"))


def test_a_form_reports_every_problem_at_once():
    with pytest.raises(AttributeValidationError) as caught:
        parse_attributes(
            category("cpu"), {"tdp_watts": "hot", "cores": "0", "socket": "AM5", "vram": ""}
        )
    assert str(caught.value) == (
        "Vram is not a detail of Processor (CPU). "
        "Cores must be a whole number from 1 to 256. "
        "TDP must be a whole number from 1 to 1000 W"
    )


def test_description_follows_the_catalog_and_can_hide_internal_checks():
    cpu = category("cpu")
    values = parse_attributes(
        cpu, {"pins_inspected": "yes", "boost_clock_ghz": "5.40", "cores": "8", "socket": "AM5"}
    )
    buyer_facing = (("Cores", "8"), ("Socket", "AM5"), ("Boost clock", "5.4 GHz"))
    assert describe(cpu, values, buyer_facing_only=True) == buyer_facing
    assert describe(cpu, values) == (*buyer_facing, ("Pins or pads inspected", "Yes"))


def test_details_the_catalog_no_longer_knows_are_shown_last_and_never_to_buyers():
    ram = category("ram")
    stored = {"heat_spreader_height": 44, "memory_type": "DDR6", "returned": True, "rgb": False}
    assert describe(ram, stored) == (
        ("Memory type", "DDR6"),
        ("RGB lighting", "No"),
        ("Heat spreader height", "44"),
        ("Returned", "Yes"),
    )
    assert describe(ram, stored, buyer_facing_only=True) == (
        ("Memory type", "DDR6"),
        ("RGB lighting", "No"),
    )
    assert title_details(ram, stored) == ("DDR6",)


@pytest.mark.parametrize(
    ("brand_and_model", "category_key", "answers", "title"),
    [
        (
            "Samsung 9100 PRO",
            "ssd",
            {
                "form_factor": "M.2 2280",
                "interface": "NVMe PCIe 5.0",
                "capacity_gb": "2 TB",
                "health_percent": "98",
                "power_on_hours": "1200",
                "heatsink": "yes",
            },
            "Samsung 9100 PRO 2TB NVMe PCIe 5.0 M.2 2280 SSD",
        ),
        (
            "AMD Ryzen 7 7700X",
            "cpu",
            {"cores": "8", "threads": "16", "socket": "AM5", "stress_tested": "yes"},
            "AMD Ryzen 7 7700X 8-Core AM5 Processor",
        ),
        (
            "NZXT Kraken",
            "cooling",
            {"cooler_type": "AIO liquid cooler", "radiator_mm": "360", "fan_size_mm": "120"},
            "NZXT Kraken 360mm AIO liquid cooler",
        ),
        (
            "Corsair Vengeance",
            "ram",
            {
                "capacity_gb": "32",
                "kit_layout": "2 x 16 GB",
                "memory_type": "DDR5",
                "speed_mts": "6000",
                "cas_latency": "30",
                "module_format": "Desktop DIMM",
                "ecc": "no",
            },
            "Corsair Vengeance 32GB (2x16GB) DDR5 6000MT/s CL30 Desktop DIMM RAM",
        ),
        (
            "LG 27GP850",
            "peripheral",
            {
                "peripheral_type": "Monitor",
                "screen_size_in": "27",
                "resolution": "2560 x 1440",
                "refresh_rate_hz": "165",
                "dead_pixels": "0",
            },
            "LG 27GP850 Monitor 27in 2560x1440 165Hz",
        ),
        (  # Answers that would tell a buyer nothing are left out.
            "Generic",
            "psu",
            {"wattage": "500", "efficiency": "Not rated", "form_factor": "Other"},
            "Generic 500W Power Supply",
        ),
        (
            "Dell OptiPlex 7090",
            "computer",
            {
                "computer_type": "Mini PC",
                "cpu": "Core i5-10500T",
                "gpu": "none",
                "memory_gb": "16",
                "storage": "512 GB NVMe SSD",
                "battery_health_percent": "",
                "data_erased": "yes",
            },
            "Dell OptiPlex 7090 Mini PC Core i5-10500T 16GB RAM 512GB NVMe SSD",
        ),
    ],
)
def test_listing_title_details(brand_and_model, category_key, answers, title):
    spec = category(category_key)
    details = title_details(spec, parse_attributes(spec, answers))
    assert " ".join((brand_and_model, *details, spec.title_noun)).strip() == title


@every_category
def test_titles_never_contain_yes_no_answers_health_or_hours(spec):
    for attribute in spec.attributes:
        if attribute.title_format:
            assert attribute.kind is not AttributeKind.YES_NO
            assert not re.search("health|smart|hours|written|sectors", attribute.key)
            assert attribute.title_format.format(value="X") != attribute.title_format


def test_a_new_category_needs_nothing_but_its_specification():
    keycaps = CategorySpec(
        key="keycaps",
        label="Keycap set",
        short_label="Keycaps",
        title_noun="Keycap Set",
        attributes=(
            AttributeSpec("profile", "Profile", title_format="{value}"),
            AttributeSpec("keys", "Keys", AttributeKind.INTEGER, title_format="{value}-Key"),
            AttributeSpec("wall_mm", "Wall thickness", AttributeKind.DECIMAL, "mm", maximum=5),
            AttributeSpec("shine_free", "Free of shine", AttributeKind.YES_NO),
        ),
    )
    values = parse_attributes(
        keycaps, {"profile": "Cherry", "keys": "104", "wall_mm": "1.50", "shine_free": "yes"}
    )
    assert values == {"profile": "Cherry", "keys": 104, "wall_mm": "1.5", "shine_free": True}
    assert describe(keycaps, values)[2:] == (("Wall thickness", "1.5 mm"), ("Free of shine", "Yes"))
    assert title_details(keycaps, values) == ("Cherry", "104-Key")
    with pytest.raises(AttributeValidationError, match="Keys must be a whole number from 0 to"):
        parse_attributes(keycaps, {"keys": "-1"})
