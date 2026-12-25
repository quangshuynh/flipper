"""Several deals side by side, worked out from what is known and assumed about each of them."""

import re
from datetime import date

import pytest

from deals.comparables import Comparable, ComparableEvidenceSet, ComparableType
from deals.models import CostComponent, DealCategory, DealOpportunity, Money, SourceIdentity
from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfiles, preset_facts
from marketplace.fees import preset
from research.buying_plan import BuyingPlans
from tests.test_item_pages import _press, _text
from tests.test_prospect_pages import PLAN, _price, _watch
from tests.web_client import local_client
from web.app import app
from web.deal_comparison import NONE_FOUND, Fact, from_listing

# Costs 430.00, sells for 540.00 less 60.00 of fees and 10.00 of shipping, and so leaves 40.00.
CPU = {"title": "Ryzen 9 9950X", "base_price": "430", "condition": "new", "source": "local"}
CPU_PLAN = {
    "expected_resale": "540",
    "selling_fees": "60",
    "outbound_shipping": "10",
    "other_selling_cost": "0",
    "tax": "0",
    "travel_cost": "0",
    "other_acquisition_cost": "0",
    "target_profit": "80",
}


@pytest.fixture
def browser(monkeypatch, tmp_path):
    monkeypatch.setenv("FLIPPER_INVENTORY_DB", str(tmp_path / "deals.db"))

    def contact(*_args, **_kwargs):
        raise AssertionError("possible purchases are compared without any other service")

    monkeypatch.setattr("requests.sessions.Session.request", contact)
    return local_client(app, follow_redirects=False)


@pytest.fixture
def store(browser, tmp_path):
    return InventoryStore(tmp_path / "deals.db")


def _planned(browser, plan=PLAN, **fields) -> str:
    page = _watch(browser, **fields)
    assert _press(browser, f"{page}/plan", **plan).status_code == 303
    return page


def _compare(browser, *numbers, **changes):
    keys = [("opportunity_key", f"manual:{number}") for number in numbers]
    return browser.get("/deals/compare", params=[*keys, *changes.items()])


def _row(page, question: str) -> list[str]:
    """What every deal answers to one question, as text."""
    rows = re.findall(r"<tr>(.*?)</tr>", page.text, re.DOTALL)
    found = [row for row in rows if f'<th scope="row">{question}</th>' in row]
    assert len(found) == 1, question
    return [_text_of(cell) for cell in re.findall(r"<td.*?</td>", found[0], re.DOTALL)]


def _text_of(markup: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", markup).replace("&#39;", "'").split())


def test_two_plans_stand_side_by_side(browser, store):
    ssd = _planned(browser)
    cpu = _planned(browser, CPU_PLAN, **CPU)
    page = _compare(browser, "P0001", "P0002")

    assert f'<a href="{ssd}">Samsung 9100 PRO 4TB</a>' in page.text
    assert f'<a href="{cpu}">Ryzen 9 9950X</a>' in page.text
    assert "eBay, used, tested working" in _text(page) and "Local seller, new" in _text(page)
    assert _row(page, "Seller asks") == ["USD 620.00", "USD 430.00"]
    assert _row(page, "Pay at most") == [
        "USD 569.56 The seller asks USD 50.44 more.",
        "USD 390.00 The seller asks USD 40.00 more.",
    ]
    assert _row(page, "It would cost you") == ["USD 626.00", "USD 430.00"]
    assert _row(page, "You would receive") == ["USD 655.56", "USD 470.00"]
    assert _row(page, "Profit") == ["USD 29.56", "USD 40.00"]
    assert _row(page, "Return on its cost") == ["4.7%", "9.3%"]
    assert _row(page, "The trip") == ["USD 6.00", "None"]
    assert _row(page, "Still unknown") == ["Nothing", "Nothing"]
    # Nobody said anything about these, so they take up no room.
    for question in ("Sells within", "Profit a day", "Sellers ask for similar ones"):
        assert question not in _text(page).partition("Change the assumptions")[0]


def test_what_is_unknown_is_named_and_never_counted_as_zero(browser, store):
    _planned(browser)
    _watch(browser, title="Coolers, parts lot", base_price="90", inbound_shipping="")
    page = _compare(browser, "P0001", "P0002")

    assert _row(page, "It would cost you")[1] == "Unknown"
    assert _row(page, "You would receive")[1] == "Unknown"
    assert _row(page, "Profit")[1] == "Unknown"
    assert _row(page, "Return on its cost")[1] == "Unknown"
    assert _row(page, "Pay at most")[1].startswith("Unknown It still needs the expected selling")
    assert _row(page, "Deal Score") == ["Unknown Needs sold prices", "Unknown Needs evaluation"]
    assert _row(page, "Similar ones sold for") == ["Unknown None found yet"] * 2
    assert _row(page, "Still unknown")[1] == (
        "Expected selling price, selling fees, shipping you pay, tax on the purchase, "
        "shipping to you"
    )
    assert "do not differ in anything that is known about both" in _text(page)


def test_a_loss_is_said_with_a_word(browser, store):
    _planned(browser)
    _planned(browser, CPU_PLAN | {"expected_resale": "480"}, **CPU)
    page = _compare(browser, "P0001", "P0002", d1_minimum_sale_days="5", d1_maximum_sale_days="5")
    # The changed days alone would leave everything else blank, so nothing is known any more.
    assert _row(page, "Profit") == ["USD 29.56", "Unknown"]

    page = _compare(browser, "P0001", "P0002")
    assert _row(page, "Profit") == ["USD 29.56", "USD 20.00 loss"]
    assert _row(page, "Return on its cost") == ["4.7%", "-4.7%"]


def test_the_time_until_it_sells_and_the_trip_are_shown_once_somebody_knows_them(browser, store):
    _planned(browser, PLAN | {"minimum_sale_days": "7", "maximum_sale_days": "21"})
    trip = {
        "travel_cost": "",
        "one_way_miles": "12",
        "vehicle_mpg": "24",
        "gas_price": "4",
        "additional_travel_cost": "2",
        "round_trip_minutes": "50",
    }
    _planned(browser, CPU_PLAN | trip, **CPU)
    page = _compare(browser, "P0001", "P0002")

    assert _row(page, "Sells within") == ["7 to 21 days Your assumption", "Unknown"]
    # 29.56 in 21 days, and in 7.
    assert _row(page, "Profit a day") == ["USD 1.41 to USD 4.22", "Unknown"]
    assert _row(page, "The trip") == ["USD 6.00", "USD 6.00 24 miles, 50 minutes"]
    assert _row(page, "Profit")[1] == "USD 34.00"

    blank = _compare(browser, "P0001", "P0002", d1_additional_travel_cost="", d1_one_way_miles="9")
    assert _row(blank, "The trip")[1] == (
        "Unknown 18 miles. It still needs the vehicle MPG, gas price, and tolls and parking."
    )


def test_how_long_a_trip_takes_is_said_even_when_it_costs_nothing(browser, store):
    _planned(browser, PLAN | {"round_trip_minutes": "50"})
    _planned(browser, CPU_PLAN | {"round_trip_minutes": "20"}, **CPU)
    page = _compare(browser, "P0001", "P0002")
    assert _row(page, "The trip") == ["USD 6.00 50 minutes", "USD 0.00 20 minutes"]
    assert _row(page, "Still unknown") == ["Nothing", "Nothing"]


def test_one_that_earns_exactly_nothing_breaks_even(browser, store):
    sells_in = {"minimum_sale_days": "7", "maximum_sale_days": "21"}
    _planned(browser, PLAN | sells_in)
    _planned(browser, CPU_PLAN | sells_in | {"expected_resale": "500"}, **CPU)
    page = _compare(browser, "P0001", "P0002")
    assert _row(page, "Profit") == ["USD 29.56", "Breaks even"]
    assert _row(page, "Return on its cost") == ["4.7%", "0.0%"]
    assert _row(page, "Profit a day") == ["USD 1.41 to USD 4.22", "None"]


def test_one_that_earns_a_few_cents_still_earns(browser, store):
    sells_in = {"minimum_sale_days": "10", "maximum_sale_days": "25"}
    _planned(browser)
    _planned(browser, CPU_PLAN | sells_in | {"expected_resale": "500.50"}, **CPU)
    page = _compare(browser, "P0001", "P0002")
    assert _row(page, "Profit") == ["USD 29.56", "USD 0.50"]
    assert _row(page, "Profit a day") == ["Unknown", "USD 0.02 to USD 0.05"]


@pytest.mark.parametrize(
    "plan",
    [{"target_profit": "900"}, {"target_profit": "", "expected_resale": "50"}],
    ids=["target", "loss"],
)
def test_a_limit_that_no_price_reaches_is_not_called_unknown(browser, store, plan):
    _planned(browser)
    _planned(browser, CPU_PLAN | plan, **CPU)
    limit = _row(_compare(browser, "P0001", "P0002"), "Pay at most")[1]
    assert limit.startswith("No price ")


def _live(shipping, changes=None, *, condition=None, found=()):
    """What a comparison says about a live eBay listing for 430.00."""
    listing = DealOpportunity(
        source=SourceIdentity.EBAY,
        source_listing_id="v1|1|0",
        title="Ryzen 9 9950X",
        category=DealCategory.ELECTRONICS,
        base_price=Money.of("430"),
        condition=condition,
    )
    return from_listing(
        "/deals/ebay/v1|1|0", listing, shipping, ComparableEvidenceSet(tuple(found)), changes
    )


def test_what_ebay_does_not_say_about_a_listing_is_named():
    """A seller can leave out the condition, and a parcel can cost what only the checkout shows."""
    known = {name: CPU_PLAN[name] for name in CPU_PLAN if name != "target_profit"}
    vague = _live(CostComponent.unknown(), known)
    assert vague.summary == "eBay"
    assert vague.facts["Still unknown"].text == "Shipping to you"
    assert vague.facts["Profit"] == Fact()
    assert vague.facts["Similar ones sold for"] == Fact(note="None found yet")
    assert vague.facts["Sellers ask for similar ones"] == NONE_FOUND

    clear = _live(CostComponent.actual("12.00"), known, condition="OPEN_BOX")
    assert clear.summary == "eBay, open box"
    assert clear.facts["Still unknown"].text == "Nothing"
    assert clear.facts["Profit"] == Fact("USD 28.00", tone="profit")


def test_the_parts_of_a_trip_are_as_good_as_its_cost():
    trip = {
        "one_way_miles": "12",
        "vehicle_mpg": "24",
        "gas_price": "4",
        "additional_travel_cost": "2",
    }
    whole = _live(CostComponent.actual("0"), trip).facts
    assert whole["The trip"] == Fact("USD 6.00", "24 miles")
    assert "trip" not in whole["Still unknown"].text

    in_part = _live(CostComponent.actual("0"), trip | {"gas_price": ""}).facts
    assert in_part["The trip"] == Fact(note="24 miles. It still needs the gas price.")
    assert "cost of the trip" in in_part["Still unknown"].text


def test_the_prices_saved_beside_a_listing_count_in_its_currency():
    def price(kind, amount, currency="USD"):
        return Comparable(kind, "eBay", Money.of(amount, currency), date(2026, 12, 20))

    found = _live(
        CostComponent.actual("0"),
        found=[
            price(ComparableType.SOLD, "500"),
            price(ComparableType.SOLD, "520"),
            price(ComparableType.SOLD, "900", "CAD"),
            price(ComparableType.ACTIVE_ASKING, "560"),
        ],
    ).facts
    sold = Fact("USD 510.00", "2 sold, USD 500.00 to USD 520.00")
    assert found["Similar ones sold for"] == sold
    assert found["Sellers ask for similar ones"] == Fact("USD 560.00", "1 found")


def test_the_prices_that_were_found_stand_beside_each_other(browser, store):
    page = _planned(browser)
    for price in ("780", "790", "830"):
        _price(browser, page, price)
    _price(browser, page, "899", evidence_type="active_asking")
    _planned(browser, CPU_PLAN, **CPU)
    compared = _compare(browser, "P0001", "P0002")

    assert _row(compared, "Similar ones sold for") == [
        "USD 790.00 3 sold, USD 780.00 to USD 830.00",
        "Unknown None found yet",
    ]
    assert _row(compared, "Sellers ask for similar ones") == ["USD 899.00 1 found", "None found"]
    score = _row(compared, "Deal Score")[0]
    assert re.fullmatch(r"\d\.\d / 10 Medium confidence", score)
    assert score.split(" ")[0] in _text(browser.get("/deals"))


def test_each_pair_says_what_either_one_is_better_at(browser, store):
    _planned(browser, PLAN | {"minimum_sale_days": "7", "maximum_sale_days": "21"})
    _planned(browser, CPU_PLAN | {"minimum_sale_days": "14", "maximum_sale_days": "60"}, **CPU)
    text = _text(_compare(browser, "P0001", "P0002"))
    assert "Samsung 9100 PRO 4TB should sell sooner and leaves you more a day." in text
    assert "Ryzen 9 9950X leaves you more, has the higher return, and ties up less money." in text
    assert "Flipper does not choose for you." in text
    for jargon in ("pareto", "non-inferior", "dominated", "winner", "best"):
        assert jargon not in text.lower().replace("at best", "")


def test_one_that_is_better_at_nothing_is_said_so(browser, store):
    _planned(browser)
    _planned(browser, CPU_PLAN, **CPU)
    text = _text(_compare(browser, "P0001", "P0002"))
    assert "Ryzen 9 9950X leaves you more, has the higher return, and ties up less money." in text
    assert "Samsung 9100 PRO 4TB is not better at anything that is known about both." in text


def test_of_two_losses_the_smaller_one_leaves_you_nothing_either(browser, store):
    """Each of them has 70.00 of selling costs."""

    def plan(title: str, resale: str, days: str, price: str = "430") -> None:
        changes = {"expected_resale": resale, "minimum_sale_days": "3", "maximum_sale_days": days}
        _planned(browser, CPU_PLAN | changes, **CPU | {"title": title, "base_price": price})

    plan("Loses ten", "490", "10")
    plan("Loses twenty", "480", "40")
    text = _text(_compare(browser, "P0001", "P0002"))
    assert (
        "Loses ten loses less, loses a smaller share of its cost, and should sell sooner." in text
    )
    assert "Loses twenty is not better at anything that is known about both." in text

    # Twenty of 1,000.00 is a smaller share than ten of 430.00.
    plan("A dear one", "1050", "40", price="1000")
    text = _text(_compare(browser, "P0001", "P0003"))
    assert "Loses ten loses less, ties up less money, and should sell sooner." in text
    assert "A dear one loses a smaller share of its cost." in text

    # Neither one that breaks even nor one that earns something is told as a loss.
    plan("Breaks even", "500", "10")
    plan("Earns ten", "510", "10")
    for better, other in ((4, 1), (5, 4), (5, 1)):
        page = _compare(browser, f"P000{better}", f"P000{other}")
        assert "leaves you more and has the higher return." in _text(page)


def test_a_change_counts_only_for_this_comparison(browser, store):
    _planned(browser)
    _watch(browser, title="Another SSD", base_price="500")
    first = _compare(browser, "P0001", "P0002")
    assert "Use the saved assumptions again" not in first.text
    assert _row(first, "It would cost you") == ["USD 626.00", "Unknown"]

    changed = _compare(browser, "P0001", "P0002", d1_travel_cost="0", d1_tax="0")
    assert _row(changed, "It would cost you")[1] == "Unknown"  # other buying costs are blank now
    complete = {"d1_travel_cost": "0", "d1_tax": "25", "d1_other_acquisition_cost": "0"}
    changed = _compare(browser, "P0001", "P0002", **complete)
    assert _row(changed, "It would cost you") == ["USD 626.00", "USD 525.00"]
    assert 'name="d1_tax" value="25.00"' in changed.text
    assert "Use the saved assumptions again" in changed.text
    assert not BuyingPlans(store).get("P0002").is_saved


def test_the_fees_of_a_marketplace_follow_a_changed_price(browser, store):
    fees = FeeProfiles(store).create(preset_facts(preset("ebay_no_store")))
    plan = PLAN | {"selling_fees": "", "fee_profile": str(fees.internal_id)}
    _planned(browser, plan)
    _planned(browser, CPU_PLAN, **CPU)
    page = _compare(browser, "P0001", "P0002")
    # 13.6% of 790.00 and 8% of sales tax is 116.04, and 0.40 for the order.
    assert _row(page, "You would receive")[0] == "USD 655.56"
    assert "Blank takes 13.6%" in _text(page)
    assert re.search(r'name="d0_selling_fees" value=""', page.text)

    form = {name: value for name, value in plan.items() if name not in ("fee_profile",)}
    changes = {f"d0_{name}": value for name, value in (form | {"expected_resale": "700"}).items()}
    changes.pop("d0_target_profit")
    page = _compare(browser, "P0001", "P0002", **changes)
    # 13.6% of 756.00 is 102.82, so 700.00 - 103.22 - 18.00 is left.
    assert _row(page, "You would receive")[0] == "USD 578.78"

    page = _compare(browser, "P0001", "P0002", **(changes | {"d0_selling_fees": "50"}))
    assert _row(page, "You would receive")[0] == "USD 632.00"


def test_a_wrong_amount_is_explained_and_the_saved_ones_count_instead(browser, store):
    _planned(browser)
    _planned(browser, CPU_PLAN, **CPU)
    page = _compare(browser, "P0001", "P0002", d1_tax="a lot")
    text = _text(page)
    assert "Ryzen 9 9950X: tax on the purchase must be" in text
    assert "Its saved assumptions count until that is corrected." in text
    assert _row(page, "Profit") == ["USD 29.56", "USD 40.00"]
    assert 'name="d1_tax" value="a lot"' in page.text  # nothing that was typed is lost


def test_one_that_is_missing_does_not_hide_the_others(browser, store):
    _planned(browser)
    page = _compare(browser, "P0001", "P0077")
    assert page.status_code == 200
    assert "There is no possible purchase P0077." in _text(page)
    assert _row(page, "Seller asks") == ["USD 620.00"]

    nothing = _compare(browser, "P0088", "P0099")
    assert nothing.status_code == 200 and "<table" not in nothing.text


def _compare_again(browser, page):
    """Press the button under the assumptions without changing any of them."""
    form = page.text.split('action="/deals/compare"', 1)[1].split("</form>", 1)[0]
    fields = re.findall(r'<input[^>]*? name="([^"]+)"[^>]*? value="([^"]*)"', form)
    return browser.get("/deals/compare", params=fields)


def test_each_keeps_its_own_assumptions_when_one_before_it_is_missing(browser, store):
    _planned(browser)
    _planned(browser, CPU_PLAN, **CPU)
    page = _compare(browser, "P0077", "P0001", "P0002")
    assert _row(page, "Profit") == ["USD 29.56", "USD 40.00"]

    again = _compare_again(browser, page)
    assert _row(again, "Profit") == ["USD 29.56", "USD 40.00"]
    assert "There is no possible purchase P0077." in _text(again)

    # A listing that eBay does not return right now is asked for again with the one that is left.
    alone = _compare_again(browser, _compare(browser, "P0077", "P0001"))
    assert alone.status_code == 200
    assert _row(alone, "Profit") == ["USD 29.56"]


@pytest.mark.parametrize(
    ("numbers", "message"),
    [
        (["P0001"], "Choose two to four deals to compare."),
        (["P0001", "P0001"], "Choose each deal only once."),
        ([f"P000{number}" for number in range(1, 6)], "Choose two to four deals to compare."),
    ],
)
def test_a_choice_that_cannot_be_compared_is_refused(browser, store, numbers, message):
    page = _compare(browser, *numbers)
    assert page.status_code == 400
    assert message in _text(page)
    assert 'href="/deals">Back to deals</a>' in page.text


def test_amounts_in_different_currencies_are_not_weighed_against_each_other(browser, store):
    _planned(browser)
    _planned(browser, CPU_PLAN, **(CPU | {"currency": "EUR"}))
    page = _compare(browser, "P0001", "P0002")
    assert _row(page, "Profit") == ["USD 29.56", "EUR 40.00"]
    text = _text(page)
    # A return is a share, so it can be compared. The amounts cannot.
    assert "Ryzen 9 9950X has the higher return." in text
    assert "ties up less money" not in text and "leaves you more" not in text
