"""Carry out the steps of ``demo/records.py`` through the services that the app itself uses.

Nothing here writes to a table. Every step sets the store's clock to the time at which it happened
and then calls the same function as the web pages and the command line, so the records of the
demonstration obey every rule that real ones do, and their histories read like a real year.

All stories share one timeline. Numbers such as Q0004 are given out in the order in which things
happened, whichever story they belong to.
"""

from __future__ import annotations

import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from deals.comparables import ComparableCondition, ComparableType
from demo.pictures import draw
from demo.records import STORIES, Found, Step
from inventory.amounts import parse_usd, required_usd
from inventory.archive import archive_item
from inventory.attachments import AttachmentService
from inventory.corrections import ItemCorrections
from inventory.costs import CostLedger, parse_purchase_costs
from inventory.details import ItemDetails, ItemDetailsRepository
from inventory.intake import NewItem, add_item
from inventory.profile import mark_as_demo
from inventory.store import InventoryStore
from marketplace.fee_profiles import FeeProfiles, preset_facts
from marketplace.fees import preset as fee_preset
from marketplace.listing_texts import ListingTexts
from marketplace.listings import MarketplaceListings
from marketplace.offers import Offers
from marketplace.pricing import ItemPricing, parse_pricing
from research.buying_plan import BuyingPlans, parse_buying
from research.comparable_import import ImportedComparable
from research.evidence import Comparables, parse_comparable
from research.prospects import PASSED, USD, Prospects
from research.snapshots import save_prospect_snapshot
from research.values import ItemValues
from sales.corrections import SaleCorrections, parse_return_facts
from sales.recording import ManualSales, parse_sale_facts, parse_selling_costs

LINKS = "https://example.com"
PRICE_NOTE = "Example record. The price is invented."


def build_records(
    database: Path,
    attachments: Path,
    *,
    today: date,
    stories: Mapping[str, tuple[Step, ...]] = STORIES,
) -> None:
    """Fill a new database, marked as a demonstration, with everything up to ``today``."""
    builder = _Builder(database, attachments, today=today)
    builder.carry_out(stories)


@dataclass
class _Progress:
    """What the steps of one story refer to without naming it: the latest one of each kind."""

    item: str = ""
    prospect: str = ""
    sale: str = ""
    offer: str = ""
    expense: str = ""
    comparable: str = ""
    listings: dict[str, str] = field(default_factory=dict)  # by platform
    links: int = 0


class _Builder:
    def __init__(self, database: Path, attachments: Path, *, today: date) -> None:
        self._today = today
        self._now = _moment(today, 0, "00:00")
        self._story = ""
        self._stories: dict[str, _Progress] = {}
        self._fee_profiles: dict[str, int] = {}
        self._store = store = InventoryStore(
            database, clock=lambda: self._now, reuse_schema_check=True
        )
        self._attachments = AttachmentService(store, attachments)
        self._comparables = Comparables(store)
        self._costs = CostLedger(store)
        self._details = ItemDetailsRepository(store)
        self._listings = MarketplaceListings(store)
        self._offers = Offers(store)
        self._prospects = Prospects(store)
        self._corrections = SaleCorrections(store)
        self._values = ItemValues(store)

    def carry_out(self, stories: Mapping[str, tuple[Step, ...]]) -> None:
        self._store.initialize()
        # Before the first record, so there is never a moment in which they could pass as real.
        with self._store.transaction() as connection:
            mark_as_demo(connection)
        timeline = [
            (_moment(self._today, step.days_ago, step.time), story, step)
            for story, steps in stories.items()
            for step in steps
        ]
        for moment, story, step in sorted(timeline, key=lambda entry: entry[0]):
            self._now, self._story = moment, story
            getattr(self, step.action)(**step.facts)

    @property
    def _at(self) -> _Progress:
        return self._stories.setdefault(self._story, _Progress())

    @property
    def _owner(self) -> str:
        """What research belongs to: the item, or the prospect as long as nothing was bought."""
        return self._at.item or self._at.prospect

    @property
    def _day(self) -> str:
        return self._now.date().isoformat()

    def _link(self, kind: str) -> str:
        self._at.links += 1
        return f"{LINKS}/{kind}/{self._story}-{self._at.links}"

    # Looking for something to buy, and finding out what it is worth

    def consider(self, **facts: str) -> None:
        prospect = self._prospects.create(
            {
                "category": "electronics",
                "currency": USD,
                "source_url": self._link("offers"),
                **facts,
            }
        )
        self._at.prospect = prospect.prospect_id

    def plan_purchase(self, fees: str = "", **assumptions: str) -> None:
        """Work out what to pay at most, from guesses about the later sale."""
        profile = str(self._fee_profiles[fees]) if fees else ""
        plan = parse_buying({"fee_profile": profile, **assumptions}, currency=USD)
        BuyingPlans(self._store).save(self._at.prospect, plan)

    def keep_research(self) -> None:
        """Keep a copy of what is known before buying, so the sale can be compared with it."""
        save_prospect_snapshot(
            self._store,
            self._at.prospect,
            as_of=self._now.date(),
            save_token=uuid5(NAMESPACE_URL, self._link("research")).hex,
        )

    def pass_on(self, note: str) -> None:
        self._prospects.set_status(self._at.prospect, PASSED, note=note)

    def import_prices(self, about: str, found: Iterable[Found]) -> None:
        """Add several prices at once, as if they had been pasted from a spreadsheet."""
        rows = [
            ImportedComparable(
                evidence_type=ComparableType(price.kind),
                price_cents=required_usd(price.price, "price"),
                buyer_shipping_cents=parse_usd(price.shipping, "shipping"),
                event_date=self._now.date() - timedelta(days=price.days_before),
                condition=ComparableCondition(price.condition),
                marketplace=price.marketplace,
                title=about,
                url=self._link("prices"),
                notes=PRICE_NOTE,
            )
            for price in found
        ]
        self._comparables.add_imported(self._owner, rows, observed_on=self._day)

    def add_price(
        self, about: str, found: Found, adjust_percent: str = "", adjust_note: str = ""
    ) -> None:
        today = self._now.date()
        comparable = parse_comparable(
            {
                "evidence_type": found.kind,
                "price": found.price,
                "shipping": found.shipping,
                "event_date": (today - timedelta(days=found.days_before)).isoformat(),
                "observed_date": today.isoformat(),
                "condition": found.condition,
                "source": found.marketplace,
                "title": about,
                "source_url": self._link("prices"),
                "notes": PRICE_NOTE,
                "adjustment_percent": adjust_percent,
                "adjustment_note": adjust_note,
            },
            today=today,
        )
        self._at.comparable = self._comparables.add(self._owner, comparable).comparable_id

    def leave_out_price(self) -> None:
        self._comparables.set_excluded(self._at.comparable, True)

    def adopt_estimate(self, note: str = "") -> None:
        details = self._details.get(self._at.item)
        estimate = self._comparables.estimate(
            self._at.item,
            condition=details.condition if details else None,
            today=self._now.date(),
        )
        self._values.adopt(self._at.item, estimate, valued_on=self._day, note=note)

    def set_own_value(self, **facts: str) -> None:
        self._values.set_own(self._at.item, valued_on=self._day, **facts)

    # Buying it, and what it cost

    def buy(
        self,
        title: str,
        source: str,
        notes: str,
        price: str = "",
        all_in: bool = False,
        tax: str = "",
        shipping: str = "",
        details: ItemDetails = ItemDetails(),
        warranty_left: int | None = None,
    ) -> None:
        if warranty_left is not None:
            ends = self._today + timedelta(days=warranty_left)
            details = replace(details, warranty_expires_on=ends.isoformat())
        record = add_item(
            self._store,
            NewItem(
                title=title,
                source=source,
                acquired_on=self._day,
                costs=parse_purchase_costs(price=price, all_in=all_in, tax=tax, shipping=shipping),
                notes=notes,
                details=details,
            ),
            prospect_id=self._at.prospect or None,
        )
        self._at.item = record.inventory_id

    def correct_costs(self, price: str, tax: str, shipping: str) -> None:
        costs = parse_purchase_costs(price=price, all_in=False, tax=tax, shipping=shipping)
        self._costs.set_purchase_costs(self._at.item, costs)

    def keep_estimate(self, deal_score: int, **figures: str) -> None:
        """Keep what the PC analyzer expected, so that the sale can be compared with it later."""
        self._store.add_valuation_snapshot(
            self._at.item,
            analyzed_at=self._now,
            currency="USD",
            deal_score=deal_score,
            pricing_method="component-estimator",
            **{name: Decimal(figure) for name, figure in figures.items()},
        )

    def add_travel(self, **facts: str) -> None:
        self._store.set_sourcing_travel(self._at.item, **facts)

    def add_expense(self, category: str, amount: str, note: str) -> None:
        expense = self._costs.add_expense(
            self._at.item, category=category, amount=amount, incurred_on=self._day, note=note
        )
        self._at.expense = expense.expense_id

    def void_expense(self, reason: str) -> None:
        self._costs.void_expense(self._at.expense, reason=reason)

    # Describing it

    def describe(self, attributes: Mapping[str, object] | None = None, **facts: object) -> None:
        """Change what is known about an item and keep the rest, like the form on its page."""
        known = self._details.get(self._at.item) or ItemDetails()
        merged = {**known.attributes, **(attributes or {})}
        self._details.save(self._at.item, replace(known, attributes=merged, **facts))

    def add_serial(self, number: str, label: str) -> None:
        self._details.add_serial(self._at.item, number, label=label)

    def add_picture(self, drawing: str, label: str, name: str) -> None:
        with tempfile.TemporaryDirectory() as folder:
            picture = Path(folder) / f"{name}.png"
            picture.write_bytes(draw(drawing, label))
            self._attachments.add(self._at.item, picture, category="product_photo")

    def edit(self, **facts: str) -> None:
        self._store.update(self._at.item, **facts)

    def undo_edit(self) -> None:
        corrections = ItemCorrections(self._store)
        corrections.undo(self._at.item, max(corrections.undoable(self._at.item)))

    def archive(self, reason: str, note: str) -> None:
        archive_item(self._store, self._at.item, reason=reason, note=note)

    # Planning a price and offering it for sale

    def copy_fees(self, preset: str) -> None:
        profile = FeeProfiles(self._store).create(preset_facts(fee_preset(preset)))
        self._fee_profiles[preset] = profile.internal_id

    def write_listing(self, platform: str, title: str, body: str) -> None:
        """Keep a text of the owner's own. The others are written from the records of the item."""
        ListingTexts(self._store).save(self._at.item, platform, title=title, body=body)

    def disclose(self, flaws: str) -> None:
        ListingTexts(self._store).save_flaws(self._at.item, flaws)

    def plan_prices(self, fees: str, **amounts: str) -> None:
        plan = parse_pricing({"fee_profile": str(self._fee_profiles[fees]), **amounts})
        ItemPricing(self._store).save(self._at.item, plan)

    def list_on(self, platform: str, price: str, buyer_shipping: str, note: str = "") -> None:
        listing = self._listings.start(
            self._at.item,
            platform=platform,
            asking_price=price,
            listed_on=self._day,
            url=self._link("listings"),
            buyer_shipping=buyer_shipping,
            note=note,
        )
        self._at.listings[platform] = listing.listing_id

    def reprice(self, platform: str, price: str) -> None:
        self._listings.reprice(self._at.listings[platform], price, effective_on=self._day)

    def end_listing(self, platform: str, reason: str) -> None:
        self._listings.end(self._at.listings[platform], reason=reason, ended_on=self._day)

    def receive_offer(self, platform: str, amount: str) -> None:
        offer = self._offers.receive(
            self._at.item,
            amount=amount,
            received_on=self._day,
            listing_id=self._at.listings[platform],
        )
        self._at.offer = offer.offer_id

    def counter_offer(self, amount: str) -> None:
        self._offers.counter(self._at.offer, amount=amount, decided_on=self._day)

    def decide_offer(self, decision: str) -> None:
        self._offers.decide(self._at.offer, decision, decided_on=self._day)

    # Selling it, and what comes afterwards

    def sell(
        self,
        platform: str,
        price: str,
        buyer_shipping: str,
        fees: str = "",
        shipping_cost: str = "",
        nothing_else: bool = False,
        note: str = "",
    ) -> None:
        """Record a sale. A cost that is left out is unknown, and "0" says there was none."""
        sale = ManualSales(self._store).record(
            self._at.item,
            parse_sale_facts(
                {
                    "marketplace": platform,
                    "sold_on": self._day,
                    "price": price,
                    "buyer_shipping": buyer_shipping,
                    "note": note,
                }
            ),
            parse_selling_costs(
                {
                    "fees": fees,
                    "shipping_cost": shipping_cost,
                    "nothing_else": "yes" if nothing_else else "",
                }
            ),
            listing_id=self._at.listings[platform],
        )
        self._at.sale = sale.sale_id

    def settle_fees(self, amount: str, note: str) -> None:
        """Enter the fees once the payout shows them, and confirm that nothing else is open."""
        self._store.add_sale_cost(
            self._at.sale, category="marketplace_fee", amount=Decimal(amount), note=note
        )
        for category in ("fees", "refunds", "adjustments"):
            self._store.set_reconciliation_confirmation(self._at.sale, category, confirmed=True)

    def void_sale(self, reason: str) -> None:
        self._corrections.void(self._at.sale, reason=reason)

    def take_back(self, **facts: str) -> None:
        self._corrections.record_return(
            self._at.sale, parse_return_facts({"returned_on": self._day, **facts})
        )


def _moment(today: date, days_ago: int, clock: str) -> datetime:
    day = today - timedelta(days=days_ago)
    return datetime.combine(day, time.fromisoformat(clock), tzinfo=timezone.utc)
