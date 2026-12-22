"""What Flipper records about each kind of product.

This catalog is data. The entry form, the spec table, listing titles and the accessory, photo and
check lists are all built from it, so supporting another kind of product means adding one
``CategorySpec`` to ``CATEGORIES`` and nothing else.

Category keys, attribute keys and the text of a choice are stored with every item. Add new ones
freely, but never rename, reword or reuse one that has been released.

Nothing here describes a particular item. Ranges only catch typing slips, suggestions are
shortcuts, and the lists are reminders of what to look at, not claims about what was found.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from hardware.attributes import (
    AttributeKind,
    AttributeSpec,
    AttributeValidationError,
    Value,
    compact_value,
    format_value,
    parse_value,
)

# Answers that are worth recording but tell a buyer nothing in a listing title.
_LEFT_OUT_OF_TITLES = frozenset({"n/a", "none", "not rated", "other", "unknown"})


class UnknownCategoryError(ValueError):
    """A category key that is not in the catalog."""


@dataclass(frozen=True)
class CategorySpec:
    """One kind of product.

    The order of ``attributes`` is the order of the form, the spec table and the listing title.
    ``title_noun`` ends a listing title. It is empty where a recorded type, such as "Laptop" or
    "Air cooler", already says what the item is.
    """

    key: str
    label: str
    short_label: str
    title_noun: str
    attributes: tuple[AttributeSpec, ...] = ()
    accessories: tuple[str, ...] = ()
    photos: tuple[str, ...] = ()  # most useful first
    checks: tuple[str, ...] = ()
    serial_hint: str = ""

    def attribute(self, key: str) -> AttributeSpec:
        for attribute in self.attributes:
            if attribute.key == key:
                return attribute
        raise KeyError(key)


def category(key: str) -> CategorySpec:
    for spec in CATEGORIES:
        if spec.key == key:
            return spec
    raise UnknownCategoryError(f"Unknown item category: {key}")


def parse_attributes(spec: CategorySpec, raw: Mapping[str, str]) -> dict[str, Value]:
    """Read a submitted form into the answers that were recorded, in catalog order.

    All problems are raised together, because a page without scripts costs a reload per attempt.
    """
    known = {attribute.key for attribute in spec.attributes}
    problems = [
        f"{_label_from_key(key)} is not a detail of {spec.label}" for key in raw if key not in known
    ]
    values: dict[str, Value] = {}
    for attribute in spec.attributes:
        try:
            value = parse_value(attribute, raw.get(attribute.key, ""))
        except AttributeValidationError as error:
            problems.append(str(error))
        else:
            if value is not None:
                values[attribute.key] = value
    if problems:
        raise AttributeValidationError(". ".join(problems))
    return values


def describe(
    spec: CategorySpec, values: Mapping[str, Value], *, buyer_facing_only: bool = False
) -> tuple[tuple[str, str], ...]:
    """Label and text of every recorded detail, in catalog order.

    Details that the catalog no longer knows come last, so that nothing recorded disappears. They
    are withheld from buyers, because nothing says any more whether they were internal.
    """
    rows = [
        (attribute.label, format_value(attribute, values[attribute.key]))
        for attribute in spec.attributes
        if values.get(attribute.key) is not None
        and (attribute.buyer_facing or not buyer_facing_only)
    ]
    if not buyer_facing_only:
        known = {attribute.key for attribute in spec.attributes}
        for key, value in values.items():
            if key not in known and value is not None:
                retired = AttributeSpec(key, _label_from_key(key))
                rows.append((retired.label, format_value(retired, value)))
    return tuple(rows)


def title_details(spec: CategorySpec, values: Mapping[str, Value]) -> tuple[str, ...]:
    """The parts of a listing title that follow the brand and model, in catalog order."""
    return tuple(
        attribute.title_format.format(value=compact_value(attribute, values[attribute.key]))
        for attribute in spec.attributes
        if attribute.title_format
        and values.get(attribute.key) is not None
        and str(values[attribute.key]).casefold() not in _LEFT_OUT_OF_TITLES
    )


def _label_from_key(key: str) -> str:
    return key.replace("_", " ").capitalize()


# Newest first within each maker.
_SOCKETS = (
    "AM5",
    "AM4",
    "LGA1851",
    "LGA1700",
    "LGA1200",
    "LGA1151",
    "LGA1150",
    "LGA2066",
    "LGA2011-3",
    "sTR5",
    "sTRX4",
    "TR4",
)
_COLORS = ("Black", "White", "Silver", "Gray")
_RGB = AttributeSpec("rgb", "RGB lighting", AttributeKind.YES_NO)
_CAPACITY = AttributeSpec(
    "capacity_gb",
    "Capacity",
    AttributeKind.CAPACITY,
    hint="Include the unit, for example 500 GB or 2 TB.",
    title_format="{value}",
)
_POWER_ON_HOURS = AttributeSpec(
    "power_on_hours",
    "Power-on time",
    AttributeKind.INTEGER,
    "hours",
    minimum=0,
    maximum=300_000,
    hint="Listed with the SMART data, for example in CrystalDiskInfo.",
)
_EVERYTHING_INCLUDED = "Everything included, laid out together"
_WEAR = "Scratches, dents and other wear close up"


CATEGORIES: tuple[CategorySpec, ...] = (
    CategorySpec(
        key="cpu",
        label="Processor (CPU)",
        short_label="CPU",
        title_noun="Processor",
        attributes=(
            AttributeSpec(
                "cores",
                "Cores",
                AttributeKind.INTEGER,
                minimum=1,
                maximum=256,
                hint="Count performance and efficiency cores together.",
                title_format="{value}-Core",
            ),
            AttributeSpec("threads", "Threads", AttributeKind.INTEGER, minimum=1, maximum=512),
            AttributeSpec("socket", "Socket", suggestions=_SOCKETS, title_format="{value}"),
            AttributeSpec(
                "base_clock_ghz",
                "Base clock",
                AttributeKind.DECIMAL,
                "GHz",
                minimum=0,
                maximum=10,
            ),
            AttributeSpec(
                "boost_clock_ghz",
                "Boost clock",
                AttributeKind.DECIMAL,
                "GHz",
                minimum=0,
                maximum=10,
                hint="The highest boost figure on the maker's spec page.",
            ),
            AttributeSpec(
                "tdp_watts",
                "TDP",
                AttributeKind.INTEGER,
                "W",
                minimum=1,
                maximum=1000,
                hint="Intel lists it as processor base power.",
            ),
            AttributeSpec(
                "integrated_graphics",
                "Integrated graphics",
                AttributeKind.YES_NO,
                hint="Intel models ending in F have none. On AM4, look for a G in the name.",
            ),
            AttributeSpec(
                "packaging",
                "Packaging",
                AttributeKind.CHOICE,
                choices=("Retail box", "Tray or OEM"),
                hint="Tray chips were sold without a box, often without a maker's warranty.",
            ),
            AttributeSpec(
                "overclocked",
                "Overclocked or used with PBO",
                AttributeKind.YES_NO,
                hint="PBO is AMD's Precision Boost Overdrive. Leave blank if you do not know.",
            ),
            AttributeSpec(
                "delidded",
                "Delidded",
                AttributeKind.YES_NO,
                hint="Yes if the metal lid was ever removed, even if it was refitted.",
            ),
            AttributeSpec(
                "stress_tested",
                "Stress tested",
                AttributeKind.YES_NO,
                hint="For example 30 minutes of Cinebench or OCCT at stock settings.",
            ),
            AttributeSpec(
                "pins_inspected",
                "Pins or pads inspected",
                AttributeKind.YES_NO,
                hint="AM4 chips have pins. AM5 and Intel chips have flat pads.",
                buyer_facing=False,
            ),
        ),
        accessories=(
            "Retail box",
            "Protective clamshell or tray",
            "Stock cooler",
            "Threadripper torque tool and cooler bracket",
            "Case sticker",
            "Manual",
        ),
        photos=(
            "Top of the chip with the model readable, serial number and square code covered",
            "Pins or pads, straight on and in focus",
            "AM4 pins from a low angle along two sides, to show that they are straight",
            "Corners and edges of the chip",
            "CPU-Z or BIOS screen with the chip running",
            "Stock cooler and its base, if it is included",
            _EVERYTHING_INCLUDED,
        ),
        checks=(
            "Boot with it and compare the model in CPU-Z or the BIOS with the marking on the chip",
            "Run a 30 minute all-core load and record the highest temperature and any error",
            "Test memory in every channel, because damaged pins or pads can disable one",
            "Look at the pins or pads under a bright light and disclose any that were bent",
            "Disclose overclocking, delidding or an unknown history",
            "Do not list a chip marked Intel Confidential as retail: it is an engineering sample",
        ),
        serial_hint="On the retail box label, and in small print or a square code on the chip.",
    ),
    CategorySpec(
        key="gpu",
        label="Graphics card (GPU)",
        short_label="GPU",
        title_noun="Graphics Card",
        attributes=(
            AttributeSpec(
                "memory_gb",
                "Video memory",
                AttributeKind.CAPACITY,
                maximum=1000,
                title_format="{value}",
            ),
            AttributeSpec(
                "memory_type",
                "Memory type",
                suggestions=("GDDR7", "GDDR6X", "GDDR6", "GDDR5X", "GDDR5", "HBM2"),
                title_format="{value}",
            ),
            AttributeSpec(
                "cooler_style",
                "Cooler style",
                AttributeKind.CHOICE,
                choices=(
                    "Single fan",
                    "Dual fan",
                    "Triple fan",
                    "Blower",
                    "Passive",
                    "Hybrid liquid cooler",
                    "Water block",
                    "Other",
                ),
            ),
            AttributeSpec(
                "low_profile",
                "Low profile",
                AttributeKind.YES_NO,
                hint="A half-height card for slim cases.",
            ),
            AttributeSpec(
                "length_mm",
                "Length",
                AttributeKind.INTEGER,
                "mm",
                minimum=50,
                maximum=500,
                hint="From the bracket to the far end of the cooler.",
            ),
            AttributeSpec(
                "width_slots",
                "Width in slots",
                AttributeKind.DECIMAL,
                suggestions=("1", "2", "2.5", "3", "3.5"),
                minimum=1,
                maximum=6,
                hint="How many case slots it covers.",
            ),
            AttributeSpec(
                "power_connectors",
                "Power connectors",
                suggestions=(
                    "12V-2x6",
                    "12VHPWR",
                    "1 x 6-pin",
                    "1 x 8-pin",
                    "2 x 8-pin",
                    "3 x 8-pin",
                    "None",
                ),
                hint="Enter None if the slot alone powers it.",
            ),
            AttributeSpec(
                "display_outputs",
                "Display outputs",
                suggestions=(
                    "3 x DisplayPort, 1 x HDMI",
                    "2 x DisplayPort, 2 x HDMI",
                    "4 x Mini DisplayPort",
                    "None",
                ),
                hint="Add versions if you know them, for example 3 x DisplayPort 1.4a.",
            ),
            AttributeSpec(
                "used_for_mining",
                "Used for mining",
                AttributeKind.YES_NO,
                hint="Choose No only if you are sure. Blank means that you do not know.",
            ),
            AttributeSpec(
                "opened_or_repasted",
                "Opened or repasted",
                AttributeKind.YES_NO,
                hint="Cooler removed, or thermal paste or pads replaced.",
            ),
            AttributeSpec(
                "stress_tested",
                "Stress tested",
                AttributeKind.YES_NO,
                hint="For example 15 minutes of 3DMark, FurMark or a demanding game.",
            ),
        ),
        accessories=(
            "Original box",
            "Antistatic bag",
            "12V-2x6 or 12VHPWR power adapter",
            "Support bracket or stand",
            "Low-profile bracket",
            "Original cooler, if a water block is fitted",
            "Port and slot covers",
            "Manual",
        ),
        photos=(
            "Front of the card with all fans",
            "Back of the card, with the serial number and barcodes covered",
            "Power connector close up, to show clean pins and no melting",
            "Display outputs and bracket",
            "PCIe contacts close up",
            "Fans and fins close up, to show dust and wear",
            "GPU-Z and temperatures on screen during a load test",
        ),
        checks=(
            "Record temperatures and any artifacts during a 15 minute GPU load",
            "Connect a monitor to every display output",
            "Check that each fan spins, and listen for rattling or grinding",
            "Compare the model and memory size in GPU-Z with the label on the card",
            "Inspect the power connector for melted plastic, discoloration or bent pins",
            "Disclose mining, repasting, a modified BIOS or an unknown history",
        ),
        serial_hint="On a barcode sticker on the back or edge of the card, and on the box.",
    ),
    CategorySpec(
        key="motherboard",
        label="Motherboard",
        short_label="Motherboard",
        title_noun="Motherboard",
        attributes=(
            AttributeSpec("socket", "Socket", suggestions=_SOCKETS, title_format="{value}"),
            AttributeSpec(
                "chipset",
                "Chipset",
                suggestions=(
                    "X870E",
                    "X870",
                    "B850",
                    "X670E",
                    "B650E",
                    "B650",
                    "X570",
                    "B550",
                    "B450",
                    "Z890",
                    "B860",
                    "Z790",
                    "B760",
                    "Z690",
                ),
            ),
            AttributeSpec(
                "form_factor",
                "Form factor",
                AttributeKind.CHOICE,
                choices=("ATX", "Micro-ATX", "Mini-ITX", "E-ATX", "Proprietary", "Other"),
                hint="Many Dell, HP and Lenovo boards are proprietary and need their own case.",
                title_format="{value}",
            ),
            AttributeSpec(
                "memory_type",
                "Memory type",
                AttributeKind.CHOICE,
                choices=("DDR5", "DDR4", "DDR3", "Other"),
                title_format="{value}",
            ),
            AttributeSpec(
                "memory_slots", "Memory slots", AttributeKind.INTEGER, minimum=0, maximum=64
            ),
            AttributeSpec(
                "m2_slots",
                "M.2 slots",
                AttributeKind.INTEGER,
                minimum=0,
                maximum=16,
                hint="Count the slots for SSDs, not the one for the Wi-Fi card.",
            ),
            AttributeSpec("wifi", "Built-in Wi-Fi", AttributeKind.YES_NO),
            AttributeSpec(
                "bios_version",
                "BIOS version",
                hint="Shown on the BIOS main screen. Newer CPUs can need a newer version.",
            ),
            AttributeSpec(
                "boots_to_bios",
                "Boots to BIOS",
                AttributeKind.YES_NO,
                hint="Tested with a CPU and memory installed.",
            ),
            AttributeSpec(
                "socket_pins_inspected",
                "Socket pins inspected",
                AttributeKind.YES_NO,
                hint="AM5 and Intel sockets have fine pins. Check them under a bright light.",
                buyer_facing=False,
            ),
        ),
        accessories=(
            "Original box",
            "I/O shield",
            "Plastic socket cover",
            "Wi-Fi antennas",
            "M.2 screws and standoffs",
            "SATA cables",
            "AM4 or AM5 cooler brackets and screws",
            "Manual",
        ),
        photos=(
            "Whole board from above",
            "CPU socket close up, lit from the side so that every pin shows",
            "Rear ports",
            "Back of the board",
            "Memory, PCIe and M.2 slots close up",
            "Model name and revision on the board, with the serial number covered",
            "BIOS screen with the CPU, memory and BIOS version",
        ),
        checks=(
            "Look for bent or missing socket pins under a bright light, from more than one angle",
            "Boot to the BIOS and test every memory slot",
            "Test the M.2, PCIe, SATA, USB, network and audio ports, and list any left untested",
            "Clear BIOS passwords and load the default settings",
            "Look for swollen capacitors, burn marks and deep scratches on both sides",
            "Fit the plastic socket cover before packing an AM5 or Intel board",
        ),
        serial_hint="On a barcode sticker on the board, often on a connector, and on the box.",
    ),
    CategorySpec(
        key="ram",
        label="Memory (RAM)",
        short_label="RAM",
        title_noun="RAM",
        attributes=(
            AttributeSpec(
                "capacity_gb",
                "Total capacity",
                AttributeKind.CAPACITY,
                maximum=16_000,
                hint="All modules together.",
                title_format="{value}",
            ),
            AttributeSpec(
                "kit_layout",
                "Kit layout",
                suggestions=(
                    "1 x 8 GB",
                    "1 x 16 GB",
                    "1 x 32 GB",
                    "2 x 8 GB",
                    "2 x 16 GB",
                    "2 x 24 GB",
                    "2 x 32 GB",
                    "2 x 48 GB",
                    "2 x 64 GB",
                    "4 x 8 GB",
                    "4 x 16 GB",
                ),
                hint="Number of modules and the size of each.",
                title_format="({value})",
            ),
            AttributeSpec(
                "memory_type",
                "Memory type",
                AttributeKind.CHOICE,
                choices=("DDR5", "DDR4", "DDR3", "DDR2", "Other"),
                title_format="{value}",
            ),
            AttributeSpec(
                "speed_mts",
                "Speed",
                AttributeKind.INTEGER,
                "MT/s",
                suggestions=(
                    "1600",
                    "2400",
                    "2666",
                    "3200",
                    "3600",
                    "4800",
                    "5200",
                    "5600",
                    "6000",
                    "6400",
                    "7200",
                    "8000",
                ),
                minimum=100,
                maximum=20_000,
                hint="The number in DDR5-6000. Shops often call it MHz.",
                title_format="{value}",
            ),
            AttributeSpec(
                "cas_latency",
                "CAS latency",
                AttributeKind.INTEGER,
                suggestions=("16", "18", "28", "30", "32", "36", "38", "40"),
                minimum=1,
                maximum=100,
                hint="The number after CL, for example 30.",
                title_format="CL{value}",
            ),
            AttributeSpec(
                "module_format",
                "Module format",
                AttributeKind.CHOICE,
                choices=(
                    "Desktop DIMM",
                    "Laptop SO-DIMM",
                    "Server RDIMM",
                    "Server LRDIMM",
                    "CAMM2",
                ),
                title_format="{value}",
            ),
            AttributeSpec(
                "timings", "Timings", hint="As printed on the label, for example 30-36-36-76."
            ),
            AttributeSpec(
                "voltage",
                "Voltage",
                AttributeKind.DECIMAL,
                "V",
                suggestions=("1.1", "1.2", "1.25", "1.35", "1.4", "1.5"),
                minimum=0,
                maximum=5,
                hint="At the rated speed, as printed on the label.",
            ),
            AttributeSpec(
                "profile",
                "Overclocking profile",
                AttributeKind.CHOICE,
                choices=("XMP", "EXPO", "XMP and EXPO", "None"),
                hint="XMP is Intel's memory profile and EXPO is AMD's.",
            ),
            AttributeSpec(
                "ecc",
                "ECC",
                AttributeKind.YES_NO,
                hint="The on-die ECC inside every DDR5 chip does not count.",
            ),
            _RGB,
            AttributeSpec(
                "memory_tested",
                "Memory tested",
                AttributeKind.YES_NO,
                hint="For example one full pass of MemTest86 without errors.",
            ),
        ),
        accessories=(
            "Retail packaging",
            "Protective clamshell or antistatic bag",
            "Memory cooling fan",
            "Light-only filler modules",
        ),
        photos=(
            "Label of every module with the part number readable, serial number covered",
            "Front of all modules side by side",
            "Back of all modules side by side",
            "Gold contacts close up",
            "MemTest86 result on screen",
            "BIOS or CPU-Z screen with the capacity and speed",
        ),
        checks=(
            "Run at least one full pass of MemTest86 and record the result",
            "Turn on the XMP or EXPO profile and confirm the rated speed, or say it was not tested",
            "Compare the part numbers of all modules and disclose a mixed kit",
            "Say whether it is desktop, laptop or server memory, because they do not interchange",
            "Look for scratched contacts, missing chips and loose heat spreaders",
        ),
        serial_hint="On the label of each module. Some brands print only a batch code.",
    ),
    CategorySpec(
        key="ssd",
        label="Solid state drive (SSD)",
        short_label="SSD",
        title_noun="SSD",
        attributes=(
            _CAPACITY,
            AttributeSpec(
                "interface",
                "Interface",
                AttributeKind.CHOICE,
                choices=(
                    "NVMe PCIe 3.0",
                    "NVMe PCIe 4.0",
                    "NVMe PCIe 5.0",
                    "SATA 6 Gb/s",
                    "SAS",
                    "Other",
                ),
                hint="An M.2 drive can be NVMe or SATA. Check the label or the spec page.",
                title_format="{value}",
            ),
            AttributeSpec(
                "form_factor",
                "Form factor",
                AttributeKind.CHOICE,
                choices=(
                    "M.2 2280",
                    "M.2 2230",
                    "M.2 2242",
                    "M.2 22110",
                    "2.5-inch",
                    "mSATA",
                    "U.2",
                    "U.3",
                    "Add-in card",
                    "Other",
                ),
                hint="M.2 sizes give width and length: 2280 is 22 mm wide and 80 mm long.",
                title_format="{value}",
            ),
            AttributeSpec(
                "heatsink",
                "Heatsink attached",
                AttributeKind.YES_NO,
                hint="It may not fit in a laptop or under a motherboard's heatsink.",
            ),
            AttributeSpec(
                "health_percent",
                "Drive health",
                AttributeKind.INTEGER,
                "%",
                minimum=0,
                maximum=100,
                hint="From CrystalDiskInfo, or 100 minus Percentage Used in the SMART data.",
            ),
            AttributeSpec(
                "data_written_tb",
                "Data written",
                AttributeKind.DECIMAL,
                "TB",
                minimum=0,
                maximum=100_000,
                hint="Total host writes. If your tool shows GB, divide by 1000.",
            ),
            _POWER_ON_HOURS,
            AttributeSpec("firmware", "Firmware version"),
            AttributeSpec(
                "securely_erased",
                "Securely erased",
                AttributeKind.YES_NO,
                hint="Use the maker's tool or the BIOS secure erase, not a quick format.",
            ),
        ),
        accessories=(
            "Original box",
            "M.2 screw",
            "Heatsink",
            "2.5-inch mounting bracket and screws",
            "SATA data cable",
            "USB enclosure or adapter",
            "Manual",
        ),
        photos=(
            "Label with the model and capacity readable, serial number and barcodes covered",
            "CrystalDiskInfo with health, hours and data written (Function > Hide Serial Number)",
            "Back of the drive",
            "Connector contacts close up",
            _EVERYTHING_INCLUDED,
        ),
        checks=(
            "Erase all data with the maker's tool or the BIOS secure erase, then check the result",
            "Record health, data written and power-on time from the SMART data",
            "Disclose any SMART warning or media error",
            "Remove any drive password, so that the buyer can use it",
            "Fill and read back a drive of an unfamiliar brand, to rule out a fake capacity",
        ),
        serial_hint="On the drive label next to a barcode, sometimes under a heatsink.",
    ),
    CategorySpec(
        key="hdd",
        label="Hard drive (HDD)",
        short_label="HDD",
        title_noun="Hard Drive",
        attributes=(
            _CAPACITY,
            AttributeSpec(
                "form_factor",
                "Form factor",
                AttributeKind.CHOICE,
                choices=("3.5-inch", "2.5-inch", "External", "Other"),
                title_format="{value}",
            ),
            AttributeSpec(
                "interface",
                "Interface",
                AttributeKind.CHOICE,
                choices=(
                    "SATA 6 Gb/s",
                    "SATA 3 Gb/s",
                    "SAS 12 Gb/s",
                    "SAS 6 Gb/s",
                    "USB",
                    "IDE (PATA)",
                    "Other",
                ),
                title_format="{value}",
            ),
            AttributeSpec(
                "speed_rpm",
                "Speed",
                AttributeKind.INTEGER,
                "RPM",
                suggestions=("5400", "5900", "7200", "10000", "15000"),
                minimum=1000,
                maximum=20_000,
                title_format="{value}",
            ),
            AttributeSpec(
                "recording",
                "Recording method",
                AttributeKind.CHOICE,
                choices=("CMR", "SMR"),
                hint="Look up the exact model. Many NAS buyers avoid SMR.",
            ),
            AttributeSpec(
                "smart_status",
                "Drive health",
                AttributeKind.CHOICE,
                choices=("SMART passed", "SMART warning", "SMART failed"),
                hint="CrystalDiskInfo calls these Good, Caution and Bad.",
            ),
            _POWER_ON_HOURS,
            AttributeSpec(
                "reallocated_sectors",
                "Reallocated sectors",
                AttributeKind.INTEGER,
                minimum=0,
                maximum=100_000_000,
                hint="Raw value of SMART attribute 05. CrystalDiskInfo may show it in hexadecimal.",
            ),
            AttributeSpec(
                "securely_erased",
                "Securely erased",
                AttributeKind.YES_NO,
                hint="Overwrite the whole drive. A quick format leaves the data behind.",
            ),
        ),
        accessories=(
            "Original box",
            "Antistatic bag",
            "Mounting screws",
            "Drive tray or caddy",
            "SATA data cable",
            "USB enclosure and power adapter",
        ),
        photos=(
            "Top label with the model and capacity readable, serial number and barcodes covered",
            "CrystalDiskInfo with health, hours and bad sectors (Function > Hide Serial Number)",
            "Underside with the circuit board",
            "Connector close up",
            _WEAR,
        ),
        checks=(
            "Erase all data by overwriting the whole drive, then confirm that it is empty",
            "Record power-on time, reallocated sectors and pending sectors from the SMART data",
            "Run the extended SMART self-test and record the result",
            "Listen for clicking, grinding or repeated spin-ups",
            "Say whether it is CMR or SMR, because it matters for a NAS",
            "List a drive that fails SMART as for parts only",
        ),
        serial_hint="On the top label next to a barcode, marked S/N or Serial No.",
    ),
    CategorySpec(
        key="cooling",
        label="Cooler or fan",
        short_label="Cooling",
        title_noun="",
        attributes=(
            AttributeSpec(
                "radiator_mm",
                "Radiator size",
                AttributeKind.INTEGER,
                "mm",
                suggestions=("120", "140", "240", "280", "360", "420"),
                minimum=40,
                maximum=600,
                hint="Liquid coolers only. Three 120 mm fans side by side make 360 mm.",
                title_format="{value}",
            ),
            AttributeSpec(
                "cooler_type",
                "Cooler type",
                AttributeKind.CHOICE,
                choices=(
                    "AIO liquid cooler",
                    "Air cooler",
                    "Case fan",
                    "Fan kit",
                    "Water-cooling part",
                    "Other",
                ),
                hint="AIO means a sealed all-in-one liquid cooler.",
                title_format="{value}",
            ),
            AttributeSpec(
                "fans_included",
                "Fans included",
                AttributeKind.INTEGER,
                minimum=0,
                maximum=20,
                hint="Enter 0 if it comes without fans.",
            ),
            AttributeSpec(
                "fan_size_mm",
                "Fan size",
                AttributeKind.INTEGER,
                "mm",
                suggestions=("80", "92", "120", "140"),
                minimum=20,
                maximum=400,
            ),
            AttributeSpec(
                "height_mm",
                "Cooler height",
                AttributeKind.INTEGER,
                "mm",
                minimum=10,
                maximum=300,
                hint="For air coolers. Buyers compare it with the limit of their case.",
            ),
            AttributeSpec(
                "sockets",
                "Supported sockets",
                suggestions=(
                    "AM5, AM4",
                    "LGA1851, LGA1700",
                    "AM5, AM4, LGA1851, LGA1700",
                    "AM5, AM4, LGA1851, LGA1700, LGA1200, LGA115x",
                ),
                hint="List only the sockets you have the mounting parts for.",
            ),
            AttributeSpec("color", "Color", suggestions=_COLORS),
            _RGB,
            AttributeSpec(
                "mounting_complete",
                "Mounting hardware complete",
                AttributeKind.YES_NO,
                hint="Checked against the parts list in the manual.",
            ),
            AttributeSpec("pump_and_fans_tested", "Pump and fans tested", AttributeKind.YES_NO),
        ),
        accessories=(
            "AM5 and AM4 mounting hardware",
            "Intel LGA1851 and LGA1700 mounting hardware",
            "Backplate",
            "Fans with screws or clips",
            "Fan, pump and USB cables",
            "Thermal paste",
            "Original box",
            "Manual",
        ),
        photos=(
            "Whole cooler with the fans attached",
            "Base or cold plate, cleaned of old paste",
            "Mounting parts laid out by socket",
            "Radiator or heatsink fins, including any that are bent",
            "Tubes and fittings close up, to show that nothing leaks",
            "Cooler running, with the pump display or lights on",
            "Model label, with the serial number covered",
        ),
        checks=(
            "Run it under load for 30 minutes and record the CPU temperature",
            "Listen to the pump and each fan, and disclose rattling, grinding or gurgling",
            "Look for leaks, dried coolant and corrosion around the pump, fittings and radiator",
            "Lay out the mounting parts and list only the sockets they fit",
            "Say how old a liquid cooler is if you know: pumps wear and coolant slowly escapes",
        ),
        serial_hint="On a sticker on the radiator, pump or cable, or on the box. Many have none.",
    ),
    CategorySpec(
        key="psu",
        label="Power supply (PSU)",
        short_label="PSU",
        title_noun="Power Supply",
        attributes=(
            AttributeSpec(
                "wattage",
                "Wattage",
                AttributeKind.INTEGER,
                "W",
                suggestions=("450", "550", "650", "750", "850", "1000", "1200", "1600"),
                minimum=50,
                maximum=5000,
                title_format="{value}",
            ),
            AttributeSpec(
                "efficiency",
                "Efficiency rating",
                AttributeKind.CHOICE,
                choices=(
                    "80 Plus",
                    "80 Plus Bronze",
                    "80 Plus Silver",
                    "80 Plus Gold",
                    "80 Plus Platinum",
                    "80 Plus Titanium",
                    "Cybenetics Bronze",
                    "Cybenetics Silver",
                    "Cybenetics Gold",
                    "Cybenetics Platinum",
                    "Cybenetics Titanium",
                    "Cybenetics Diamond",
                    "Not rated",
                ),
                hint="As printed on the label. 80 Plus and Cybenetics are separate ratings.",
                title_format="{value}",
            ),
            AttributeSpec(
                "modularity",
                "Modularity",
                AttributeKind.CHOICE,
                choices=("Fully modular", "Semi-modular", "Non-modular"),
                hint="Semi-modular means that some cables are fixed to the unit.",
                title_format="{value}",
            ),
            AttributeSpec(
                "form_factor",
                "Form factor",
                AttributeKind.CHOICE,
                choices=("ATX", "SFX", "SFX-L", "TFX", "Flex ATX", "Proprietary", "Other"),
                title_format="{value}",
            ),
            AttributeSpec(
                "atx_version",
                "ATX version",
                suggestions=("ATX 3.1", "ATX 3.0", "ATX 2.x"),
                hint="Printed on newer units. Leave blank if it is not stated.",
            ),
            AttributeSpec(
                "native_12v_2x6",
                "Native 12V-2x6 or 12VHPWR",
                AttributeKind.YES_NO,
                hint="Yes if the unit has its own 16-pin GPU socket or cable, not an adapter.",
            ),
            AttributeSpec(
                "cables_complete",
                "All original cables included",
                AttributeKind.YES_NO,
                hint="Never fill a gap with a cable from another model. The wiring can differ.",
            ),
            AttributeSpec(
                "manufacture_year",
                "Manufacture year",
                AttributeKind.INTEGER,
                minimum=1990,
                maximum=2100,
                hint="On the label, or sometimes part of the serial number.",
            ),
            AttributeSpec(
                "load_tested",
                "Load tested",
                AttributeKind.YES_NO,
                hint="For example 30 minutes with the CPU and GPU under full load.",
            ),
        ),
        accessories=(
            "Original 24-pin motherboard cable",
            "Original CPU (EPS) cables",
            "Original PCIe cables",
            "Original 12V-2x6 or 12VHPWR cable",
            "Original SATA and Molex cables",
            "AC power cord",
            "Mounting screws",
            "Original box and manual",
        ),
        photos=(
            "Label with the wattage table readable, serial number covered",
            "Every included cable, laid out so that each can be counted",
            "Cable sockets on the modular side",
            "Fan side",
            "Power inlet and switch",
            "16-pin GPU plug close up, to show no melting",
        ),
        checks=(
            "Pack only the cables that came with this unit: modular cables are not interchangeable"
            " between models, even from one brand, and a wrong one can destroy parts",
            "Run the CPU and GPU at full load for 30 minutes and note any shutdown, smell or noise",
            "Inspect the 16-pin plug and socket for melted plastic or discoloration",
            "List every cable that is missing",
            "Disclose the manufacture year, and mining or other constant use if you know of it",
            "Do not open it, because it can hold a dangerous charge even when unplugged",
        ),
        serial_hint="On the rating label or a barcode sticker on the housing, and on the box.",
    ),
    CategorySpec(
        key="case",
        label="Computer case",
        short_label="Case",
        title_noun="PC Case",
        attributes=(
            AttributeSpec(
                "largest_motherboard",
                "Largest motherboard",
                AttributeKind.CHOICE,
                choices=("Mini-ITX", "Micro-ATX", "ATX", "E-ATX", "Other"),
                hint="Smaller boards usually fit too.",
                title_format="{value}",
            ),
            AttributeSpec("color", "Color", suggestions=_COLORS, title_format="{value}"),
            AttributeSpec(
                "side_panel",
                "Side panel",
                AttributeKind.CHOICE,
                choices=("Tempered glass", "Acrylic", "Mesh", "Solid", "Other"),
            ),
            AttributeSpec(
                "fans_included",
                "Fans included",
                AttributeKind.INTEGER,
                minimum=0,
                maximum=20,
                hint="Enter 0 if it comes without fans.",
            ),
            AttributeSpec(
                "radiator_support",
                "Radiator support",
                hint="For example 360 mm front, 280 mm top.",
            ),
            AttributeSpec(
                "gpu_clearance_mm",
                "Longest graphics card",
                AttributeKind.INTEGER,
                "mm",
                minimum=50,
                maximum=700,
                hint="From the case maker's spec page.",
            ),
            AttributeSpec("front_usb_c", "Front USB-C port", AttributeKind.YES_NO),
        ),
        accessories=(
            "Screws and standoffs",
            "Drive trays and brackets",
            "Dust filters",
            "Case fans",
            "Fan or lighting hub",
            "PCIe riser cable",
            "Original box",
            "Manual",
        ),
        photos=(
            "Front and one side, at an angle",
            "Inside with the side panel off",
            "Both side panels, lit to show scratches",
            "Front ports and buttons",
            "Back of the case, with any serial number sticker covered",
            "Screws, trays and other loose parts laid out",
            _WEAR,
        ),
        checks=(
            "Test the power button, front USB ports, audio jack, fans and lights",
            "Check glass or acrylic panels for cracks, chips and scratches",
            "Count the screws, standoffs, trays and filters, and list what is missing",
            "Disclose drilled holes, cut metal, dents and smoke or pet odor",
            "Measure and weigh the packed box before you offer shipping",
        ),
        serial_hint="On a sticker on the back, underside or box. Many cases have none.",
    ),
    CategorySpec(
        key="computer",
        label="Complete computer",
        short_label="Computer",
        title_noun="",
        attributes=(
            AttributeSpec(
                "computer_type",
                "Computer type",
                AttributeKind.CHOICE,
                choices=(
                    "Desktop tower",
                    "Small form factor",
                    "Mini PC",
                    "Laptop",
                    "All-in-one",
                    "Workstation",
                    "Server",
                ),
                title_format="{value}",
            ),
            AttributeSpec(
                "cpu",
                "Processor",
                hint="For example Core i5-12500 or Ryzen 7 7700X.",
                title_format="{value}",
            ),
            AttributeSpec(
                "gpu",
                "Graphics card",
                hint="Separate card only. Leave blank for graphics built into the processor.",
                title_format="{value}",
            ),
            AttributeSpec(
                "memory_gb",
                "Memory",
                AttributeKind.CAPACITY,
                maximum=16_000,
                title_format="{value} RAM",
            ),
            AttributeSpec(
                "memory_type",
                "Memory type",
                suggestions=("DDR5", "DDR4", "DDR3", "LPDDR5X", "LPDDR5", "LPDDR4X"),
            ),
            AttributeSpec(
                "storage",
                "Storage",
                suggestions=("256 GB SSD", "512 GB SSD", "1 TB SSD", "2 TB SSD", "No drive"),
                hint="List every drive, or enter No drive.",
                title_format="{value}",
            ),
            AttributeSpec("motherboard", "Motherboard"),
            AttributeSpec(
                "power_supply",
                "Power supply",
                hint="Wattage and model, or the wattage of a laptop charger.",
            ),
            AttributeSpec(
                "operating_system",
                "Operating system",
                suggestions=(
                    "Windows 11 Pro",
                    "Windows 11 Home",
                    "Windows 10 Pro",
                    "Windows 10 Home",
                    "macOS",
                    "ChromeOS",
                    "Linux",
                    "None installed",
                ),
                hint="Say so if Windows is not activated.",
            ),
            AttributeSpec(
                "screen_size_in",
                "Screen size",
                AttributeKind.DECIMAL,
                "in",
                suggestions=("13.3", "14", "15.6", "16", "17.3", "24", "27"),
                minimum=1,
                maximum=120,
                title_format="{value}",
            ),
            AttributeSpec(
                "battery_health_percent",
                "Battery health",
                AttributeKind.INTEGER,
                "%",
                minimum=0,
                maximum=100,
                hint="Windows: powercfg /batteryreport, full charge divided by design capacity.",
            ),
            AttributeSpec(
                "data_erased",
                "Personal data erased",
                AttributeKind.YES_NO,
                hint="Windows: Reset this PC, Remove everything, Clean data on."
                " Mac: Erase All Content and Settings.",
            ),
            AttributeSpec(
                "locks_removed",
                "Account and BIOS locks removed",
                AttributeKind.YES_NO,
                hint="Microsoft, Apple and Google accounts, BIOS password, company management.",
            ),
        ),
        accessories=(
            "Charger or power cord",
            "Wi-Fi antennas",
            "Keyboard and mouse",
            "Stand or mounting bracket",
            "Spare drive trays and screws",
            "Unused power supply cables",
            "Boxes and manuals for the parts",
            "Original box",
        ),
        photos=(
            "Front, or the open laptop with the screen on",
            "Inside with the side panel off",
            "Rear and side ports",
            "System screen with the processor and memory, names and serial number hidden",
            "Model label, with the serial number, service tag and Windows key covered",
            "Laptop keyboard, hinges and battery report",
            _WEAR,
        ),
        checks=(
            "Erase all personal data, or remove the drive and say so",
            "Start it as new and check that it asks for no old account, password or company login",
            "Compare the processor, memory, graphics and storage it reports with the listing",
            "Run a 30 minute load test and record temperatures and any crash",
            "Test every port, Wi-Fi, speakers, camera, keyboard and touchpad",
            "Check a laptop battery for swelling, and never ship a swollen one",
        ),
        serial_hint="Laptops: underside. Desktops: back or side. Dell calls it the Service Tag.",
    ),
    CategorySpec(
        key="peripheral",
        label="Monitor or peripheral",
        short_label="Peripheral",
        title_noun="",
        attributes=(
            AttributeSpec(
                "peripheral_type",
                "Device type",
                AttributeKind.CHOICE,
                choices=(
                    "Monitor",
                    "Keyboard",
                    "Mouse",
                    "Headset",
                    "Speakers",
                    "Microphone",
                    "Webcam",
                    "Docking station",
                    "USB hub",
                    "Controller",
                    "Router",
                    "Access point",
                    "Network switch",
                    "Network adapter",
                    "Printer",
                    "Scanner",
                    "Other",
                ),
                title_format="{value}",
            ),
            AttributeSpec(
                "screen_size_in",
                "Screen size",
                AttributeKind.DECIMAL,
                "in",
                suggestions=("24", "27", "31.5", "32", "34", "49"),
                minimum=1,
                maximum=120,
                title_format="{value}",
            ),
            AttributeSpec(
                "resolution",
                "Resolution",
                suggestions=(
                    "1920 x 1080",
                    "2560 x 1440",
                    "3840 x 2160",
                    "2560 x 1080",
                    "3440 x 1440",
                    "5120 x 1440",
                ),
                title_format="{value}",
            ),
            AttributeSpec(
                "refresh_rate_hz",
                "Refresh rate",
                AttributeKind.INTEGER,
                "Hz",
                suggestions=("60", "75", "120", "144", "165", "180", "240", "360"),
                minimum=1,
                maximum=2000,
                title_format="{value}",
            ),
            AttributeSpec(
                "panel_type",
                "Panel type",
                suggestions=("IPS", "VA", "TN", "OLED", "QD-OLED"),
                title_format="{value}",
            ),
            AttributeSpec(
                "dead_pixels",
                "Dead or stuck pixels",
                AttributeKind.INTEGER,
                minimum=0,
                maximum=10_000,
                hint="Look at full-screen white, black, red, green and blue. 0 means none.",
            ),
            AttributeSpec(
                "connection",
                "Connection",
                suggestions=(
                    "USB-A",
                    "USB-C",
                    "Bluetooth",
                    "2.4 GHz receiver",
                    "HDMI, DisplayPort",
                    "3.5 mm",
                    "XLR",
                    "Ethernet",
                ),
            ),
            AttributeSpec("wireless", "Wireless", AttributeKind.YES_NO),
            AttributeSpec(
                "layout",
                "Layout or switches",
                hint="For keyboards, for example US, 75%, Gateron Brown.",
            ),
            AttributeSpec("color", "Color", suggestions=_COLORS),
        ),
        accessories=(
            "Power cord or adapter",
            "Video or USB cable",
            "Wireless receiver",
            "Stand and screws",
            "Spare keycaps, switches or ear pads",
            "Carrying case",
            "Original box",
            "Manual",
        ),
        photos=(
            "Front, switched on",
            "Back and ports",
            "Monitor showing full-screen white, then black in a dark room",
            "Worn keys, buttons, feet or ear pads close up",
            "Model label, with the serial number covered",
            _WEAR,
            _EVERYTHING_INCLUDED,
        ),
        checks=(
            "Monitor: show full-screen colors and disclose dead pixels, burn-in and uneven light",
            "Keyboard, mouse or controller: test every key, button, wheel and stick",
            "Headset, speakers, microphone or webcam: test both sides, recording and picture",
            "Wireless device: pair it with its own receiver and confirm that the battery charges",
            "Router, dock or printer: restore factory settings and remove it from your accounts",
        ),
        serial_hint="On a label on the back or underside, sometimes inside the battery cover.",
    ),
    CategorySpec(
        key="other_part",
        label="Other PC part",
        short_label="Other part",
        title_noun="",
        attributes=(
            AttributeSpec(
                "part_type",
                "Part type",
                suggestions=(
                    "Sound card",
                    "Capture card",
                    "Network card",
                    "Storage controller",
                    "Optical drive",
                    "Card reader",
                    "PCIe riser cable",
                    "Fan controller",
                    "Cable set",
                    "Mounting kit",
                    "I/O shield",
                ),
                title_format="{value}",
            ),
            AttributeSpec(
                "compatibility",
                "Compatibility",
                hint="The model or platform it fits, for example Corsair 4000D or AM5.",
                title_format="for {value}",
            ),
            AttributeSpec("color", "Color", suggestions=_COLORS),
        ),
        accessories=(
            "Mounting screws or bracket",
            "Low-profile bracket",
            "Cables or adapters",
            "Antistatic bag",
            "Original box",
            "Manual",
        ),
        photos=(
            "Whole part from the front",
            "Back of the part",
            "Connectors close up",
            "Part number label, with the serial number covered",
            _EVERYTHING_INCLUDED,
        ),
        checks=(
            "Test it in a working computer and write down exactly what you tested",
            "Look up the part number to confirm what it fits",
            "Describe damage, missing pieces and modifications",
            "Erase stored data and remove it from your accounts, if it has any",
        ),
        serial_hint="On a barcode sticker on the part or its box, if it has one.",
    ),
    CategorySpec(
        key="general",
        label="General item (not PC hardware)",
        short_label="General",
        title_noun="",
        accessories=(
            "Original box",
            "Manual",
            "Power adapter or charger",
            "Cables",
            "Attachments and spare parts",
        ),
        photos=(
            "Front, on a plain background",
            "Back and sides",
            "Brand and model label, with any serial number covered",
            _WEAR,
            _EVERYTHING_INCLUDED,
        ),
        checks=(
            "Test every function you can, and say what you could not test",
            "Describe wear, damage, repairs and missing parts",
            "Look for a recall at cpsc.gov/Recalls: recalled goods may not be sold in the US",
            "Erase stored data and sign out of accounts, if it has any",
        ),
        serial_hint="Usually on a label on the back, underside or inside the battery cover.",
    ),
)
