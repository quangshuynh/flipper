import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from itertools import count

import pytest

from hardware.attributes import AttributeKind
from hardware.catalog import CATEGORIES
from inventory.corrections import ItemCorrections
from inventory.details import (
    ItemDetails,
    ItemDetailsRepository,
    SerialNotFoundError,
    details_from_facts,
    facts,
    form_fields,
    parse_details,
    warranty_state,
    write_details,
)
from inventory.errors import InventoryNotFoundError, InventoryValidationError
from inventory.events import ItemHistory
from inventory.store import InventoryStore

TODAY = date(2026, 12, 22)
START = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
SERIAL = "PF-4X7 Q19 zt55"

CPU = ItemDetails(
    category="cpu",
    brand="AMD",
    model="Ryzen 7 7700X",
    attributes={"cores": 8, "socket": "AM5", "boost_clock_ghz": "5.4", "delidded": False},
    condition="used_tested",
    included=("Retail box", "Stock cooler", "Thermal paste"),
)


@pytest.fixture
def store(tmp_path):
    """Two items, and a clock that never shows the same time twice."""
    minutes = count()
    store = InventoryStore(
        tmp_path / "inventory.db", clock=lambda: START + timedelta(minutes=next(minutes))
    )
    for title in ("Example item", "Another item"):
        store.add(
            title=title,
            source="Example seller",
            acquired_at="2026-11-01",
            acquisition_cost="150.00",
        )
    return store


@pytest.fixture
def repository(store):
    return ItemDetailsRepository(store)


def events(store, inventory_id="Q0001"):
    """History after the item was added, oldest first."""
    return list(reversed(ItemHistory(store).list(inventory_id)))[1:]


def rows(store, *, without=()):
    """Every stored row: to prove that nothing changed, or that a text is nowhere to be found."""
    with closing(sqlite3.connect(store.path)) as connection:
        names = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        return {
            name: connection.execute(f"SELECT * FROM {name}").fetchall()
            for (name,) in names
            if name not in without
        }


def store_answers(store, attributes, *, category="cpu"):
    """Imitate answers that an older catalog asked for."""
    with closing(sqlite3.connect(store.path)) as connection:
        connection.execute(
            "UPDATE item_details SET category = ?, attributes_json = ?",
            (category, json.dumps(attributes)),
        )
        connection.commit()


def answer(attribute):
    """One valid answer, written the way the form shows it. Prefers "no" and the smallest number."""
    match attribute.kind:
        case AttributeKind.INTEGER:
            return str(attribute.minimum or 0)
        case AttributeKind.DECIMAL:
            return f"{attribute.minimum or 0}.5"
        case AttributeKind.CAPACITY:
            return "512 GB"
        case AttributeKind.CHOICE:
            return attribute.choices[-1]
        case AttributeKind.YES_NO:
            return "no"
    return "Example, with a comma"


# --- Form text and history -------------------------------------------------------------------


@pytest.mark.parametrize("spec", CATEGORIES, ids=lambda spec: spec.key)
def test_a_complete_form_survives_details_and_history_unchanged(spec):
    submitted = {
        "category": spec.key,
        "brand": "Example",
        "model": "Model 9",
        "part_number": "100-000",
        **{f"attr:{attribute.key}": answer(attribute) for attribute in spec.attributes},
        "condition": "used_tested",
        "cosmetic_grade": "good",
        "condition_notes": "Light scratches.\n\nRan for an hour.",
        **{f"included:{name}": "on" for name in spec.accessories[::2]},
        "included_other": "My own cable\nSpare screws",
        "missing": "Backplate",
        "warranty_status": "active",
        "warranty_expires_on": "2027-03-01",
        "warranty_transferable": "no",
        "warranty_note": "Registered online",
    }

    details = parse_details(submitted)

    assert form_fields(details) == submitted
    assert len(details.attributes) == len(spec.attributes)
    recorded = json.loads(json.dumps(facts(details)))
    assert details_from_facts(recorded) == details
    assert facts(details_from_facts(recorded)) == recorded


@pytest.mark.parametrize("spec", CATEGORIES, ids=lambda spec: spec.key)
def test_a_blank_form_records_nothing_but_the_category(spec):
    blank = form_fields(ItemDetails(category=spec.key))
    assert {name for name, text in blank.items() if text} == {"category"}
    assert {f"attr:{attribute.key}" for attribute in spec.attributes} <= blank.keys()

    details = parse_details(blank)

    assert details == ItemDetails(category=spec.key)
    recorded = facts(details)
    assert recorded.pop("category") == spec.key
    assert set(recorded.values()) == {None}
    assert "brand" in recorded and "warranty_status" in recorded


def test_no_zero_and_no_warranty_are_answers():
    details = parse_details(
        {
            "category": "ssd",
            "attr:health_percent": "0",
            "attr:securely_erased": "no",
            "warranty_status": "none",
            "warranty_transferable": "no",
        }
    )
    recorded = facts(details)
    assert recorded["attributes.health_percent"] == 0
    assert recorded["attributes.securely_erased"] is False
    assert recorded["warranty_status"] == "none"
    assert recorded["warranty_transferable"] is False
    assert details_from_facts(recorded) == details


def test_typed_text_is_tidied_and_accessories_collapse_ignoring_case():
    details = parse_details(
        {
            "brand": "  be   quiet! ",
            "condition_notes": " First line\r\nSecond line\r\n",
            "included:Manual": "on",
            "included:Cables": "",
            "included_other": "manual\r\n\r\n  Travel   case \r\nTRAVEL CASE",
            "missing": "Dust cover\r\ndust cover",
            "csrf": "not ours",
        }
    )
    assert details == ItemDetails(
        category="general",
        brand="be quiet!",
        condition_notes="First line\nSecond line",
        included=("Manual", "Travel case"),
        missing=("Dust cover",),
    )


def test_a_tick_belongs_to_the_accessories_only():
    """Some box of another form may be ticked as well, and somebody may type the word."""
    assert parse_details({"model": "on", "all_in": "on"}) == ItemDetails(model="on")


def test_the_longest_answers_are_accepted():
    forty = tuple(f"Part {number}" for number in range(40))
    longest = {
        "brand": "x" * 60,
        "model": "x" * 120,
        "part_number": "x" * 60,
        "condition_notes": "x" * 2000,
        "warranty_note": "x" * 500,
    }
    listed = {"included_other": "\n".join(forty), "missing": "x" * 120}
    assert parse_details(longest | listed) == ItemDetails(
        **longest, included=forty, missing=("x" * 120,)
    )


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"category": "gpus"}, "category must be one of: cpu, gpu"),
        ({"category": "gpu", "attr:cores": "8"}, "Cores is not a detail of"),
        ({"category": "cpu", "attr:cores": "eight"}, "Cores must be a whole number"),
        ({"brand": "x" * 61}, "brand must be at most 60"),
        ({"model": "x" * 121}, "model must be at most 120"),
        ({"part_number": "x" * 61}, "part number must be at most 60"),
        ({"warranty_note": "x" * 501}, "warranty note must be at most 500"),
        ({"condition_notes": "x" * 2001}, "condition notes must be at most 2000"),
        ({"condition": "mint"}, "condition must be one of: new"),
        ({"cosmetic_grade": "9/10"}, "cosmetic grade must be one of: like_new"),
        (
            {"included_other": "\n".join(f"Part {number}" for number in range(41))},
            "included accessories must have at most 40",
        ),
        ({"missing": "x" * 121}, "missing parts: each entry must be at most 120"),
        ({"warranty_status": "lifetime"}, "warranty status must be one of: active"),
        ({"warranty_expires_on": "03/01/2027"}, "warranty expiry date must be a date"),
        ({"warranty_transferable": "maybe"}, "warranty transfer must be yes, no"),
        (
            {"warranty_status": "none", "warranty_expires_on": "2027-03-01"},
            "warranty expiry date must be blank",
        ),
    ],
)
def test_unusable_form_text_is_refused_by_name(fields, message):
    with pytest.raises(InventoryValidationError, match=f"^{message}"):
        parse_details(fields)


def test_switching_category_prefills_only_what_both_kinds_record():
    ssd = parse_details(
        {
            "category": "ssd",
            "brand": "Samsung",
            "attr:capacity_gb": "2 TB",
            "attr:interface": "NVMe PCIe 5.0",
        }
    )
    fields = form_fields(replace(ssd, category="hdd"))
    assert (fields["brand"], fields["attr:capacity_gb"]) == ("Samsung", "2 TB")
    assert fields["attr:interface"] == ""  # both ask, but no hard drive has this answer
    assert parse_details(fields).attributes == {"capacity_gb": 2000}


def test_facts_accept_what_history_calls_not_recorded_and_refuse_unknown_fields():
    undone = {name: None for name in facts(CPU)}
    assert details_from_facts(undone) == ItemDetails() == details_from_facts({})
    with pytest.raises(InventoryValidationError, match="^colour is not a field"):
        details_from_facts({"colour": "red"})


# --- Warranty --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "expires_on", "key", "sentence"),
    [
        (None, None, "unknown", "Warranty status is not recorded."),
        (
            None,
            "2020-01-01",
            "unknown",
            "Warranty status is not recorded, only an expiry date of 2020-01-01.",
        ),
        ("none", None, "none", "No warranty."),
        ("active", None, "active", "Under warranty, but the expiry date is not recorded."),
        ("active", "2027-02-21", "active", "Under warranty until 2027-02-21."),
        ("active", "2027-02-20", "active", "Under warranty until 2027-02-20, 60 days left."),
        ("active", "2026-12-23", "active", "Under warranty until 2026-12-23, 1 day left."),
        ("active", "2026-12-22", "active", "Under warranty until today, 2026-12-22."),
        ("active", "2026-12-21", "expired", "Warranty expired on 2026-12-21."),
        ("expired", "2026-12-21", "expired", "Warranty expired on 2026-12-21."),
        ("expired", None, "expired", "Warranty has expired."),
        (
            "expired",
            "2027-03-01",
            "expired",
            "Recorded as expired, although the expiry date is 2027-03-01.",
        ),
    ],
)
def test_warranty_state_says_what_holds_today(status, expires_on, key, sentence):
    details = ItemDetails(warranty_status=status, warranty_expires_on=expires_on)
    assert warranty_state(details, today=TODAY) == (key, sentence)


# --- Saving ----------------------------------------------------------------------------------


def test_details_are_none_until_something_is_saved(repository):
    assert repository.get("Q0001") is None
    assert repository.by_item() == {}

    assert repository.save("q0002", CPU) is True

    assert repository.get("Q0001") is None
    assert repository.get("q0002") == CPU
    assert repository.by_item() == {2: CPU}
    for use in (repository.get, lambda item: repository.save(item, CPU)):
        with pytest.raises(InventoryNotFoundError):
            use("Q0009")


@pytest.mark.parametrize("transferable", [True, False, None])
def test_every_field_is_read_back_exactly_as_saved(repository, transferable):
    details = replace(
        CPU,
        part_number="100-100000591WOF",
        cosmetic_grade="good",
        condition_notes="Light scratches.\nRan for an hour.",
        missing=("Manual",),
        warranty_status="active",
        warranty_expires_on="2027-03-01",
        warranty_transferable=transferable,
        warranty_note="Registered online",
    )
    repository.save("Q0001", details)
    assert repository.get("Q0001") == details


def test_history_shows_only_recorded_fields_and_exact_edits(store, repository):
    repository.save("Q0001", CPU)
    edited = replace(
        CPU,
        brand="",
        attributes={"cores": 8, "socket": "AM5", "delidded": True, "tdp_watts": 105},
        included=("Retail box",),
        warranty_transferable=False,
    )
    repository.save("Q0001", edited)

    first, second = events(store)

    assert (first.kind, first.subject_id) == ("details_edited", None)
    assert first.changes == {
        "category": (None, "cpu"),
        "brand": (None, "AMD"),
        "model": (None, "Ryzen 7 7700X"),
        "condition": (None, "used_tested"),
        "included": (None, ["Retail box", "Stock cooler", "Thermal paste"]),
        "attributes.cores": (None, 8),
        "attributes.socket": (None, "AM5"),
        "attributes.boost_clock_ghz": (None, "5.4"),
        "attributes.delidded": (None, False),
    }
    assert second.changes == {
        "brand": ("AMD", None),
        "included": (["Retail box", "Stock cooler", "Thermal paste"], ["Retail box"]),
        "warranty_transferable": (None, False),
        "attributes.delidded": (False, True),
        "attributes.tdp_watts": (None, 105),
        "attributes.boost_clock_ghz": ("5.4", None),
    }
    assert second.summary == (
        "Edited brand, included accessories, warranty transfer, TDP, Delidded, Boost clock"
    )


def test_saving_the_same_details_again_changes_nothing(store, repository):
    # The form returns the suggested accessories first, so in another order than this one.
    details = replace(CPU, included=("Thermal paste", "Stock cooler", "Retail box"))
    repository.save("Q0001", details)
    before = rows(store)

    assert repository.save("Q0001", details) is False
    assert repository.save("Q0001", parse_details(form_fields(details))) is False

    assert rows(store) == before
    assert repository.get("Q0001") == details


@pytest.mark.parametrize(
    ("invalid", "message"),
    [
        ({"category": "laptop"}, "category must be"),
        ({"attributes": {"memory_gb": 16}}, "Memory gb is not a detail of"),
        ({"attributes": {"cores": 0}}, "Cores must be"),
        ({"attributes": {"packaging": "Bulk"}}, "Packaging must be one of"),
        ({"condition": "mint"}, "condition must be"),
        ({"model": "x" * 121}, "model must be"),
        ({"missing": ("x" * 121,)}, "missing parts: each entry"),
        ({"warranty_status": "none", "warranty_expires_on": "2027-03-01"}, "warranty expiry"),
    ],
)
def test_rejected_details_change_nothing(store, repository, invalid, message):
    repository.save("Q0001", CPU)
    before = rows(store)
    for inventory_id in ("Q0001", "Q0002"):
        with pytest.raises(InventoryValidationError, match=f"^{message}"):
            repository.save(inventory_id, replace(CPU, brand="Changed", **invalid))
    assert rows(store) == before


def test_a_new_category_drops_the_answers_it_has_no_use_for(store, repository):
    repository.save("Q0001", CPU)
    repository.save("Q0001", replace(CPU, category="motherboard"))

    # A motherboard has a socket too, but no cores.
    assert repository.get("Q0001").attributes == {"socket": "AM5"}
    event = events(store)[-1]
    assert event.changes == {
        "category": ("cpu", "motherboard"),
        "attributes.cores": (8, None),
        "attributes.boost_clock_ghz": ("5.4", None),
        "attributes.delidded": (False, None),
    }
    assert event.summary == "Edited category, Cores, Boost clock, Delidded"


def test_a_shared_question_does_not_carry_an_answer_that_no_longer_fits(repository):
    ssd = {"capacity_gb": 2000, "interface": "NVMe PCIe 5.0", "form_factor": "2.5-inch"}
    repository.save("Q0001", ItemDetails(category="ssd", attributes=ssd))
    repository.save("Q0001", ItemDetails(category="hdd", attributes=ssd))
    assert repository.get("Q0001").attributes == {"capacity_gb": 2000, "form_factor": "2.5-inch"}


# --- Answers that outlive their question -----------------------------------------------------


@pytest.mark.parametrize("through_form", [True, False])
def test_answers_the_catalog_no_longer_knows_survive_an_unrelated_edit(
    store, repository, through_form
):
    repository.save("Q0001", CPU)
    old = {"cores": 8, "stepping": "B2", "engineering_sample": False, "packaging": "Blister pack"}
    store_answers(store, old)
    details = repository.get("Q0001")
    assert details.attributes == old
    if through_form:
        details = parse_details(form_fields(details))

    repository.save("Q0001", replace(details, brand="AMD (tested)"))

    assert repository.get("Q0001").attributes == old
    assert events(store)[-1].changes == {"brand": ("AMD", "AMD (tested)")}


def test_an_outdated_choice_gives_way_to_a_new_answer(store, repository):
    repository.save("Q0001", CPU)
    store_answers(store, {"packaging": "Blister pack", "integrated_graphics": 1})
    fields = form_fields(repository.get("Q0001"))
    assert fields["attr:packaging"] == fields["attr:integrated_graphics"] == ""

    fields |= {"attr:packaging": "Tray or OEM", "attr:integrated_graphics": "yes"}
    repository.save("Q0001", parse_details(fields))

    assert events(store)[-1].changes == {
        "attributes.packaging": ("Blister pack", "Tray or OEM"),
        "attributes.integrated_graphics": (1, True),
    }
    # In Python 1 == True, so compare the types too: the item now has a real yes.
    assert repository.get("Q0001").attributes["integrated_graphics"] is True


def test_an_undo_restores_exactly_what_history_recorded(store, repository):
    repository.save("Q0001", CPU)
    store_answers(store, {"cores": 8, "stepping": "B2"})
    before = repository.get("Q0001")
    repository.save("Q0001", ItemDetails(category="gpu", attributes={"memory_gb": 16}))
    change = events(store)[-1]
    assert change.changes["attributes.stepping"] == ("B2", None)

    ItemCorrections(store).undo("Q0001", change.event_id)

    assert repository.get("Q0001") == before
    undone, undo = events(store)[-2:]
    assert undo.reverts_event_id == change.event_id == undone.event_id
    assert undone.reverted_by_event_id == undo.event_id
    assert undo.summary.startswith("Undid changes to category, brand, model")
    assert undo.changes == {name: (new, old) for name, (old, new) in change.changes.items()}


def test_an_item_whose_category_is_gone_can_be_read_and_given_a_new_one(store, repository):
    repository.save("Q0001", CPU)
    store_answers(store, {"platters": 3}, category="tape_drive")
    details = repository.get("Q0001")
    assert (details.category, details.attributes) == ("tape_drive", {"platters": 3})
    fields = form_fields(details)
    assert fields["brand"] == "AMD"
    with pytest.raises(InventoryValidationError, match="^category must be one of"):
        parse_details(fields)

    repository.save("Q0001", parse_details(fields | {"category": "other_part"}))

    assert events(store)[-1].changes == {
        "category": ("tape_drive", "other_part"),
        "attributes.platters": (3, None),
    }


# --- Composition -----------------------------------------------------------------------------


def test_write_details_joins_the_callers_transaction_and_leaves_the_event_to_it(store, repository):
    with store.transaction() as connection:
        item = store.item_row(connection, "Q0001")
        changes = write_details(connection, item["internal_id"], CPU, at=store.now())
    assert changes["attributes.cores"] == (None, 8)
    assert repository.get("Q0001") == CPU
    assert events(store) == []

    before = rows(store)
    with pytest.raises(RuntimeError, match="later step"):
        with store.transaction() as connection:
            write_details(connection, item["internal_id"], ItemDetails(), at=store.now())
            raise RuntimeError("later step")
    assert rows(store) == before


def test_details_can_be_copied_to_another_item_with_outdated_answers(store, repository):
    repository.save("Q0001", CPU)
    store_answers(store, {"cores": 8, "stepping": "B2"})
    original = repository.get("Q0001")
    with store.transaction() as connection:
        copy = store.item_row(connection, "Q0002")["internal_id"]
        # Without ``exact`` an answer that was never stored for this item is taken for a mistake.
        with pytest.raises(InventoryValidationError, match="^Stepping is not a detail of"):
            write_details(connection, copy, original, at=store.now())
        write_details(connection, copy, original, at=store.now(), exact=True)
    assert repository.get("Q0002") == original


# --- Serial numbers --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("number", "masked"),
    [
        ("SN1234567890", "****7890"),
        ("abcd-12ef", "****12ef"),
        ("AB 12-CD 34", "****CD34"),
        ("1234567", "****"),
        ("A-B - C-1234", "****"),  # long only because of its separators
        ("7", "****"),
    ],
)
def test_masking_shows_four_characters_only_when_four_stay_hidden(repository, number, masked):
    record = repository.add_serial("Q0001", f"  {number} ", label="Box")
    assert (record.masked, record.label) == (masked, "Box")
    assert repository.serials("q0001") == [record]
    assert repository.reveal_serial("q0001", record.key) == number


def test_a_serial_number_stays_in_its_table(store, repository):
    record = repository.add_serial("Q0001", SERIAL, label="Graphics card")
    repository.add_serial("Q0001", "ABCD-EFGH-WXYZ")
    repository.save("Q0001", CPU)

    assert "4X7" not in f"{record} {repository.serials('Q0001')} {repository.by_item()}"
    # History and all other tables do not even have the four characters that a list shows.
    elsewhere = f"{events(store)} {rows(store, without=('item_serials',))}"
    for part in ("4X7", "zt55", "ABCD", "WXYZ"):
        assert part not in elsewhere

    repository.remove_serial("Q0001", record.key)

    assert [left.masked for left in repository.serials("Q0001")] == ["****WXYZ"]
    assert repository.find_serial(SERIAL) == []
    assert SERIAL.encode() not in store.path.read_bytes()
    recorded = [event for event in events(store) if event.kind != "details_edited"]
    assert [(event.kind, event.summary) for event in recorded] == [
        ("serial_added", "Serial number added: Graphics card"),
        ("serial_added", "Serial number added"),
        ("serial_removed", "Serial number removed: Graphics card"),
    ]
    assert all((event.changes, event.subject_id) == ({}, None) for event in recorded)


def test_removed_serial_numbers_leave_nothing_behind(tmp_path):
    """SQLite moves rows to other pages while a table grows, and would leave copies behind."""
    store = InventoryStore(tmp_path / "records" / "inventory.db", reuse_schema_check=True)
    store.add(title="Lot", source="Shop", acquired_at="2026-11-01", acquisition_cost="150.00")
    repository = ItemDetailsRepository(store)
    numbers = [f"SNX{number:04d}ZT{number * 7919:09d}" for number in range(100)]
    records = [repository.add_serial("Q0001", number) for number in numbers]
    assert all(number.encode() in store.path.read_bytes() for number in numbers)

    for record in records:
        repository.remove_serial("Q0001", record.key)

    assert list(store.path.parent.iterdir()) == [store.path], "no journal stays either"
    left = store.path.read_bytes()
    assert [number for number in numbers if number.encode() in left] == []


def test_no_error_repeats_the_serial_number(store, repository):
    repository.add_serial("Q0001", SERIAL)
    before = rows(store)
    for attempt, message in (
        (lambda: repository.add_serial("Q0001", SERIAL), "already recorded for Q0001"),
        (lambda: repository.add_serial("Q0001", "pf4x7q19 ZT55"), "already recorded for Q0001"),
        (lambda: repository.add_serial("Q0009", SERIAL), "Q0009 was not found"),
        (lambda: repository.add_serial("Q0002", SERIAL * 9), "at most 100 characters"),
        (lambda: repository.add_serial("Q0002", f"{SERIAL}\x00"), "cannot be stored"),
        (lambda: repository.add_serial("Q0002", f"{SERIAL}\ud800"), "cannot be stored"),
        (lambda: repository.add_serial("Q0002", f"{SERIAL}\x7f"), "cannot be stored"),
        (lambda: repository.add_serial("Q0002", SERIAL, label="x" * 61), "at most 60 characters"),
        (lambda: repository.add_serial("Q0002", SERIAL, label="SN PF4X7Q19ZT55"), "label must not"),
        (lambda: repository.add_serial("Q0002", " - "), "serial number is required"),
        (lambda: repository.reveal_serial("Q0001", SERIAL), "not found for Q0001"),
        (lambda: repository.remove_serial("Q0001", SERIAL), "not found for Q0001"),
    ):
        with pytest.raises((InventoryValidationError, LookupError), match=message) as caught:
            attempt()
        error = caught.value
        while error is not None:
            assert "4X7" not in repr(error).upper()
            error = error.__cause__ or error.__context__
    assert rows(store) == before


def test_returned_stock_can_have_the_same_serial_number_again(store, repository):
    repository.add_serial("Q0001", SERIAL)
    second = repository.add_serial("Q0002", SERIAL.lower())

    assert repository.reveal_serial("Q0002", second.key) == SERIAL.lower()
    # The history of the second item does not tell that the first one has it too.
    assert [event.summary for event in events(store, "Q0002")] == ["Serial number added"]
    copied = "PF\N{EN DASH}4X7 Q19\N{ZERO WIDTH SPACE}ZT55"
    for text in (SERIAL, "pf4x7q19zt55", " PF 4X7-Q19-ZT55 ", copied):
        assert repository.find_serial(text) == ["Q0001", "Q0002"]
    for text in ("", " - ", "ZT55", f"{SERIAL}0", "PF/4X7 Q19 ZT55"):
        assert repository.find_serial(text) == []


def test_a_serial_number_is_only_reached_through_its_own_item(store, repository):
    record = repository.add_serial("Q0001", SERIAL)
    before = rows(store)
    for reach in (repository.reveal_serial, repository.remove_serial):
        with pytest.raises(SerialNotFoundError):
            reach("Q0002", record.key)
        with pytest.raises(SerialNotFoundError):
            reach("Q0001", record.key + 1)
    assert rows(store) == before


def test_invisible_marks_from_copied_text_are_not_part_of_a_serial_number(repository):
    record = repository.add_serial("Q0001", "\u200eSN1234\u200b567890\ufeff")
    assert repository.reveal_serial("Q0001", record.key) == "SN1234567890"
