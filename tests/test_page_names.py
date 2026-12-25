"""What a screen reader has to go by: names that lead somewhere and tell similar things apart."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from html.parser import HTMLParser

import pytest

from inventory.costs import CostLedger
from inventory.details import ItemDetailsRepository, parse_details
from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfiles
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from research.evidence import Comparables, parse_comparable
from research.prospects import Prospects
from sales.corrections import SaleCorrections, parse_return_facts
from sales.recording import ManualSales, parse_sale_facts
from tests.test_item_pages import _add
from tests.web_client import local_client
from web.app import app

ITEM, DEAL, SALE = "/inventory/Q0001", "/deals/opportunities/P0001", "/sales/S000001"
PAGES = [
    "/",
    "/deals",
    "/deals/history",
    "/deals/compare?opportunity_key=manual:P0001&opportunity_key=manual:P0002",
    "/deals/opportunities/new",
    DEAL,
    f"{DEAL}/edit",
    f"{DEAL}/comparables/M000003",
    "/inventory",
    "/inventory/new",
    ITEM,
    f"{ITEM}?edit_notes=true",
    f"{ITEM}/edit",
    f"{ITEM}/details",
    f"{ITEM}/costs",
    f"{ITEM}/research",
    f"{ITEM}/research/comparables/M000001",
    f"{ITEM}/pricing",
    f"{ITEM}/listing",
    f"{ITEM}/selling",
    f"{ITEM}/listings/L000001",
    f"{ITEM}/offers/O000001",
    f"{ITEM}/history",
    "/inventory/Q0002/selling",
    "/sales",
    SALE,
    f"{SALE}?edit_accounting=true",
    f"{SALE}/edit",
    f"{SALE}/return",
    "/sales/S000002",
    "/insights",
    "/settings",
    "/settings/data",
    "/settings/fees",
    "/settings/fees/1",
]


@pytest.fixture
def browser(monkeypatch, tmp_path):
    """Two of everything, because a second one is where names stop telling things apart."""
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "names.db"))
    browser = local_client(app)
    store = InventoryStore(tmp_path / "names.db")
    _add(store, "RTX 4080", price="600", tax="0", acquired_on="2026-05-01")
    details = ItemDetailsRepository(store)
    details.save("Q0001", parse_details({"category": "gpu", "brand": "NVIDIA"}))
    ledger = CostLedger(store)
    for number, amount in enumerate(("640.00", "655.00"), 1):
        details.add_serial("Q0001", f"SN-4080-{number}", label=f"Card {number}")
        ledger.add_expense("Q0001", category="repair", amount=amount, incurred_on="2026-05-03")
        MarketplaceListings(store).start(
            "Q0001",
            platform=("ebay", "mercari")[number - 1],
            asking_price=amount,
            listed_on="2026-06-01",
        )
        Offers(store).receive(
            "Q0001", amount=amount, received_on="2026-06-10", listing_id=f"L00000{number}"
        )
        _find_price(store, "Q0001", amount)
        store.update("Q0001", **{("title", "source")[number - 1]: f"RTX 4080, edit {number}"})
        FeeProfiles(store).from_preset(("ebay_no_store", "mercari")[number - 1])
        sold = _add(store, f"Ryzen 7 7700X, number {number}", paid="150", acquired_on="2026-05-01")
        _sell(store, sold)
        Prospects(store).create(
            {
                "title": f"Samsung 9100 PRO 2TB, number {number}",
                "category": "electronics",
                "condition": "open_box",
                "base_price": amount,
                "currency": "USD",
                "source": "facebook-marketplace",
            }
        )
    for amount in ("170.00", "180.00"):
        _find_price(store, "P0001", amount)
    SaleCorrections(store).record_return(
        "S000002", parse_return_facts({"returned_on": "2026-06-28"})
    )
    return browser


def _find_price(store, owner: str, amount: str) -> None:
    found = {
        "evidence_type": "sold",
        "price": amount,
        "event_date": "2026-06-02",
        "observed_date": "2026-06-03",
        "currency": "USD",
        "condition": "used_tested",
    }
    Comparables(store).add(owner, parse_comparable(found, today=date(2026, 6, 30)))


def _sell(store, item: str) -> None:
    facts = {"marketplace": "eBay", "price": "200", "buyer_shipping": "0", "sold_on": "2026-06-20"}
    ManualSales(store).record(item, parse_sale_facts(facts))


class _Names(HTMLParser):
    """Collect the ids, the controls, and what names them."""

    _VOID = {"input", "img", "br", "meta", "link", "hr"}

    def __init__(self) -> None:
        super().__init__()
        self.ids: list[str] = []
        self.texts: dict[int, str] = {}  # the text of every open or closed element
        self.elements: list[tuple[int, str, dict[str, str]]] = []
        self.around: dict[int, tuple[int, ...]] = {}
        self._open: list[tuple[int, str]] = []

    def handle_starttag(self, tag, attrs):
        given = {name: value or "" for name, value in attrs}
        number = len(self.elements)
        self.elements.append((number, tag, given))
        self.texts[number] = ""
        self.around[number] = tuple(index for index, _ in self._open)
        if "id" in given:
            self.ids.append(given["id"])
        if tag not in self._VOID:
            self._open.append((number, tag))

    def handle_data(self, data):
        for number, _ in self._open:
            self.texts[number] += data

    def handle_endtag(self, tag):
        while self._open:
            if self._open.pop()[1] == tag:
                return


def _read(page) -> _Names:
    reader = _Names()
    reader.feed(page.text)
    return reader


@pytest.mark.parametrize("address", PAGES)
def test_names_lead_somewhere_and_tell_things_apart(browser, address):
    page = browser.get(address)
    assert page.status_code == 200
    names = _read(page)
    by_id = {given["id"]: (tag, number) for number, tag, given in names.elements if "id" in given}

    assert [name for name, count in Counter(names.ids).items() if count > 1] == [], "ids"

    labels = defaultdict(str)
    for number, tag, given in names.elements:
        for attribute in ("aria-labelledby", "aria-describedby", "for", "list"):
            for target in given.get(attribute, "").split():
                assert target in by_id, (attribute, target)
        if tag == "label" and "for" in given:
            assert by_id[given["for"]][0] in {"input", "select", "textarea"}, given
            labels[given["for"]] += names.texts[number].strip()

    does = defaultdict(set)
    for number, tag, given in names.elements:
        around = [names.elements[index] for index in names.around[number]]
        if tag in {"input", "select", "textarea"} and given.get("type") != "hidden":
            wrapped = "".join(names.texts[index] for index, kind, _ in around if kind == "label")
            named = given.get("aria-label") or labels[given.get("id", "")] or wrapped.strip()
            assert named, ("a field without a name", given)
        if tag == "button":
            form = next(outer for _, kind, outer in around if kind == "form")
            name = given.get("aria-label") or " ".join(names.texts[number].split())
            does[name].add((form.get("action"), given.get("value")))
        if given.get("tabindex") == "0":
            assert given.get("aria-label") or given.get("aria-labelledby"), given
            assert tag == "section" or given.get("role") == "region", given
    assert {name: sorted(ways) for name, ways in does.items() if len(ways) > 1} == {}, "buttons"
