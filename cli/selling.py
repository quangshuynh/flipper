"""Commands for selling: planning a price, listings, offers, and the fees to expect.

Flipper never changes anything on a marketplace. These commands only note what the owner did there.
"""

from __future__ import annotations

import argparse
from decimal import Decimal

from cli.common import (
    DATE,
    MARKETPLACES,
    UNKNOWN,
    add_command,
    amount_text,
    counted,
    day_or_today,
    edited,
    gain,
    line,
    money,
    print_priced,
    print_unknown,
    print_unknown_costs,
    print_wrapped,
    report_day,
    typed,
)
from inventory.amounts import format_money
from inventory.errors import InventoryValidationError
from inventory.store import InventoryRecord, InventoryStore
from marketplace.fee_profiles import (
    FeeProfile,
    FeeProfiles,
    parse_profile,
    profile_fields,
)
from marketplace.fees import FEE_PRESETS
from marketplace.listings import (
    END_REASONS,
    SOLD,
    ListingRecord,
    MarketplaceListings,
    platform_key,
)
from marketplace.offer_check import check_offer
from marketplace.offers import OfferRecord, Offers, why_over
from marketplace.price_ladder import price_ladder
from marketplace.pricing import ItemPricing, Outcome, PricingPlan, parse_pricing, pricing_fields
from reports.item_sales import ItemSales
from reports.service import ACTIVE_INVENTORY_STATUSES
from research.values import ItemValues
from sales.bounds import share_with_limit

_FEES = "selling fees"
_BUYER_PAYS_SHIPPING = "shipping the buyer pays"
_NOTE_ON_AN_OFFER = "about the offer, without names, contact details, or addresses"
# How to enter what an estimate still needs. The names come from sales/profitability.py.
_ENTERED_WITH = {
    _FEES: "--fee-profile, or --fee-rate and --fixed-fee",
    _BUYER_PAYS_SHIPPING: "--buyer-shipping",
    "buyer's sales tax rate": "fees update --buyer-tax",
    "shipping you pay": "--shipping-cost",
    "other selling costs": "--other-costs",
}


# Planning a price


def add_price_command(inventory) -> None:
    price = add_command(
        inventory,
        "price",
        _price,
        "plan the price of an item",
        more="Without options it shows the plan. Options change it, and what you leave out stays "
        "as it is. The word unknown clears an amount. A new plan starts with 0 for shipping the "
        "buyer pays and for other costs.",
    )
    price.add_argument("inventory_id")
    price.add_argument("--asking-price", help="what you want to ask")
    price.add_argument("--minimum-offer", help="the lowest offer you would accept")
    price.add_argument("--fee-profile", help="number or name, see: fees list")
    price.add_argument(
        "--fee-rate", dest="fee_rate_percent", help="your own percentage instead of a profile"
    )
    price.add_argument("--fixed-fee", help="your own fee per order instead of a profile")
    price.add_argument("--buyer-shipping", help="shipping the buyer pays on top, 0 for none")
    price.add_argument("--shipping-cost", help="what shipping and packing cost you")
    price.add_argument("--other-costs", help="any other cost of selling it")
    price.add_argument("--target-profit", help="profit you want, in USD")
    price.add_argument(
        "--target-return", dest="target_roi", help="profit you want, in percent of its cost"
    )


def _price(store: InventoryStore, args: argparse.Namespace) -> None:
    pricing = ItemPricing(store)
    plan = pricing.plan(args.inventory_id)
    stored = pricing_fields(plan.inputs)
    if any(getattr(args, name) is not None for name in stored):
        if args.fee_rate_percent is not None or args.fixed_fee is not None:
            if args.fee_profile is not None:
                raise InventoryValidationError(
                    "use either a fee profile or your own --fee-rate and --fixed-fee"
                )
            stored["fee_profile"] = ""  # a chosen profile would hide the owner's own fees
        elif args.fee_profile is not None and typed(args.fee_profile):
            args.fee_profile = str(_profile(store, args.fee_profile).internal_id)
        plan = pricing.save(args.inventory_id, parse_pricing(edited(stored, args)))
    _print_plan(store, store.get(args.inventory_id), plan)


def _print_plan(store: InventoryStore, record: InventoryRecord, plan: PricingPlan) -> None:
    inputs = plan.inputs
    print_priced(record)
    print(f"Asking price: {money(inputs.asking_price_cents)}")
    print(f"Lowest offer you accept: {money(inputs.minimum_offer_cents)}")
    if plan.profile is not None:
        print(f"Fee profile: {plan.profile.internal_id} | {plan.profile.name}")
    print_wrapped(f"Fees: {plan.fee_summary or UNKNOWN}")
    print(f"Shipping the buyer pays: {money(inputs.buyer_shipping_cents)}")
    print(f"Shipping you pay: {money(inputs.seller_shipping_cents)}")
    print(f"Other selling costs: {money(inputs.other_costs_cents)}")
    print(f"Cost so far: {money(plan.cost_cents)}")
    _print_ladder(store, record, plan)

    for name in plan.missing:
        print(f"Still unknown: {name} ({_ENTERED_WITH[name]})")
    print_unknown_costs(record.cost_basis, record.inventory_id)
    if plan.unknown_costs and plan.cost_cents is not None and not plan.missing:
        print("The estimates leave this out, so the real profit can be lower.")


def _print_ladder(store: InventoryStore, record: InventoryRecord, plan: PricingPlan) -> None:
    """Print every price that matters, with the figures of the pricing page."""
    in_stock = record.status in ACTIVE_INVENTORY_STATUSES
    values = ItemValues(store)
    ladder = price_ladder(
        plan,
        value=values.current(record.inventory_id),
        why_no_value=values.why_none(record.inventory_id) if in_stock else "",
        listings=MarketplaceListings(store).list(record.inventory_id) if in_stock else (),
        offers=Offers(store).list(record.inventory_id) if in_stock else (),
        profiles=FeeProfiles(store).list(),
    )
    if ladder.rungs or ladder.unreachable:
        print("What each price would leave you, estimated before anything is sold")
    for rung in ladder.rungs:
        # An unknown cost has to be earned back as well, so a target is higher than it looks.
        least = "at least " if rung.is_target and plan.unknown_costs else ""
        price = f"{least}{format_money(rung.outcome.price_cents)}"
        print(f"  {rung.label}: {', '.join(filter(None, (price, rung.note)))}")
        print_wrapped(_left(rung.outcome, plan), indent="    ")
        for note in filter(None, (rung.fees, _shipping_not_noted(rung.listing))):
            print(f"    {note}")
    for text in ladder.unreachable:
        print_wrapped(text, indent="  ")


def _shipping_not_noted(listing: ListingRecord | None) -> str:
    """Name the listing that keeps a result unknown, with the command that completes it."""
    if listing is None or listing.buyer_shipping_cents is not None:
        return ""
    command = f"listings edit {listing.listing_id} --buyer-shipping"
    return f"Shipping the buyer pays is not noted ({command})"


def _left(outcome: Outcome, plan: PricingPlan) -> str:
    """Say what a sale at one price would leave, as far as that is known."""
    estimate, profit = outcome.estimate, outcome.profit_cents
    known = (
        [] if estimate.total_fees_cents is None else [f"fees {money(estimate.total_fees_cents)}"]
    )
    if estimate.net_cents is None:
        return ", ".join([*known, "what it would leave you is not known yet"])
    known.append(f"you receive {format_money(estimate.net_cents)}")
    if profit is None:
        return ", ".join([*known, "profit unknown"])
    known.append(" ".join(gain(Decimal(profit).scaleb(-2), outcome.bound)))
    if outcome.roi is not None:
        known.append(share_with_limit(outcome.roi, outcome.roi_bound, "of its cost"))
    return ", ".join(known)


# Listings


def listing_line(listing: ListingRecord) -> str:
    if listing.active:
        today = report_day()
        dates = f"since {listing.listed_on} ({counted(listing.days_listed(today), 'day')})"
        outcome = (
            f"same price for {listing.days_at_price(today)} days"
            if listing.price_is_old(today)
            else ""
        )
    else:
        dates = f"{listing.listed_on} to {listing.ended_on}"
        outcome = END_REASONS.get(listing.end_reason or "", listing.end_reason)
    price = format_money(listing.asking_price_cents)
    return line(listing.listing_id, listing.inventory_id, listing.label, price, dates, outcome)


def print_still_online(store: InventoryStore, record: InventoryRecord) -> None:
    """Remind the owner of listings that outlive the item. Flipper cannot take them down."""
    for listing in MarketplaceListings(store).list(record.inventory_id, active_only=True):
        print(f"Still online: {listing_line(listing)}")
        print(f"  Take it down on {listing.label}, then: listings end {listing.listing_id}")


def _listed_nowhere(store: InventoryStore, inventory_id: str | None = None) -> list[str]:
    """The items that are marked as listed while no listing says where."""
    noted = {listing.inventory_id for listing in MarketplaceListings(store).list(active_only=True)}
    items = [store.get(inventory_id)] if inventory_id else store.list()
    return [
        item.inventory_id
        for item in items
        if item.status == "listed" and item.inventory_id not in noted
    ]


def print_listed_nowhere(store: InventoryStore, inventory_id: str | None = None) -> None:
    if names := _listed_nowhere(store, inventory_id):
        print_wrapped(
            f"Marked as listed, but it is not recorded where: {', '.join(names)} (listings add)"
        )


def print_without_a_sale(record: InventoryRecord, sales: ItemSales, *, indent: str = "") -> None:
    """Point out a sale that is missing behind a status that was set by hand."""
    if record.status == "sold" and sales.current is None:
        print(
            f"{indent}Marked as sold, but no sale is recorded: {record.inventory_id} (sales record)"
        )


def add_listing_commands(listings) -> None:
    add = add_command(
        listings,
        "add",
        _add_listing,
        "note that an item is listed",
        more="Nothing is published. What you leave out stays unknown.",
    )
    add.add_argument("inventory_id")
    add.add_argument("--marketplace", required=True, help=MARKETPLACES)
    add.add_argument("--asking-price", required=True, help="what you ask there")
    add.add_argument("--buyer-shipping", help="shipping the buyer pays on top, 0 for none")
    add.add_argument("--date", help=f"listing date ({DATE})")
    add.add_argument("--url", default="", help="link to the listing")
    add.add_argument("--note", default="", help="a note for yourself")

    listed = add_command(listings, "list", _list_listings, "list what is online")
    listed.add_argument("inventory_id", nargs="?")
    listed.add_argument("--all", action="store_true", help="also show listings that ended")

    show = add_command(listings, "show", _show_listing, "show a listing with its earlier prices")
    show.add_argument("listing_id")

    reprice = add_command(listings, "reprice", _reprice, "note a new asking price")
    reprice.add_argument("listing_id")
    reprice.add_argument("asking_price")
    reprice.add_argument("--date", help=f"day the price changed ({DATE})")

    end = add_command(listings, "end", _end_listing, "note that a listing is offline and unsold")
    end.add_argument("listing_id")
    reasons = ", ".join(reason for reason in END_REASONS if reason != SOLD)
    end.add_argument("--reason", default="ended", help=f"{reasons} (default ended)")
    end.add_argument("--date", help=f"day it ended ({DATE})")

    reopen = add_command(listings, "reopen", _reopen_listing, "take back an end")
    reopen.add_argument("listing_id")

    edit = add_command(
        listings,
        "edit",
        _edit_listing,
        "correct what was noted about a listing",
        more="What you do not name stays as it is. The word unknown clears the shipping, the link, "
        "or the note.",
    )
    edit.add_argument("listing_id")
    edit.add_argument("--buyer-shipping", help="shipping the buyer pays on top, 0 for none")
    edit.add_argument("--date", dest="listed_on", help="listing date (YYYY-MM-DD)")
    edit.add_argument("--url", help="link to the listing")
    edit.add_argument("--note", help="a note for yourself")


def _add_listing(store: InventoryStore, args: argparse.Namespace) -> None:
    listing = MarketplaceListings(store).start(
        args.inventory_id,
        platform=args.marketplace,
        asking_price=args.asking_price,
        listed_on=day_or_today(args.date),
        url=args.url,
        buyer_shipping=typed(args.buyer_shipping),
        note=args.note,
    )
    print(f"Recorded {listing_line(listing)}")
    if listing.buyer_shipping_cents is None:
        print_unknown([_BUYER_PAYS_SHIPPING])


def _list_listings(store: InventoryStore, args: argparse.Namespace) -> None:
    listings = MarketplaceListings(store)
    records = listings.list(args.inventory_id, active_only=not args.all)
    if not records:
        nowhere = _listed_nowhere(store, args.inventory_id)
        print("No listings found." if args.all or nowhere else "Nothing is listed.")
    gone = {listing.listing_id for listing in listings.still_online()}
    for listing in records:
        late = "the item is gone, take it down" if listing.listing_id in gone else ""
        print(line(listing_line(listing), late))
    print_listed_nowhere(store, args.inventory_id)


def _show_listing(store: InventoryStore, args: argparse.Namespace) -> None:
    listings = MarketplaceListings(store)
    listing = listings.get(args.listing_id)
    print(listing_line(listing))
    print(f"Shipping the buyer pays: {money(listing.buyer_shipping_cents)}")
    if listing.url:
        print(f"URL: {listing.url}")
    if listing.note:
        print(f"Note: {listing.note}")
    print("Prices")
    kept = f"kept on {listing.price_kept_on}" if listing.price_kept_on else None
    *earlier, current = listings.prices(listing.listing_id)
    for price in earlier:
        print(f"  {line(price.effective_on, format_money(price.price_cents))}")
    print(f"  {line(current.effective_on, format_money(current.price_cents), kept)}")


def _reprice(store: InventoryStore, args: argparse.Namespace) -> None:
    listings = MarketplaceListings(store)
    before = listings.get(args.listing_id)
    day = day_or_today(args.date)
    listing = listings.reprice(args.listing_id, args.asking_price, effective_on=day)
    price = format_money(listing.asking_price_cents)
    if listing.asking_price_cents != before.asking_price_cents:
        earlier = format_money(before.asking_price_cents)
        print(f"{listing.listing_id}: {earlier} -> {price} on {day}")
    elif listing.price_kept_on != before.price_kept_on:
        print(f"{listing.listing_id} stays at {price}, kept on {listing.price_kept_on}")
    else:
        print(f"Nothing changed: {listing.listing_id} already asks {price}")


def _end_listing(store: InventoryStore, args: argparse.Namespace) -> None:
    listings = MarketplaceListings(store)
    before = store.get(listings.get(args.listing_id).inventory_id).status
    listing = listings.end(args.listing_id, reason=args.reason, ended_on=day_or_today(args.date))
    print(f"Ended {listing_line(listing)}")
    if (status := store.get(listing.inventory_id).status) != before:
        print(f"{listing.inventory_id} is now {status}")


def _reopen_listing(store: InventoryStore, args: argparse.Namespace) -> None:
    listing = MarketplaceListings(store).reopen(args.listing_id)
    print(f"Reopened {listing_line(listing)}")


def _edit_listing(store: InventoryStore, args: argparse.Namespace) -> None:
    listings = MarketplaceListings(store)
    listing = listings.get(args.listing_id)
    fields = {
        "url": listing.url or "",
        "buyer_shipping": amount_text(listing.buyer_shipping_cents),
        "note": listing.note,
        "listed_on": listing.listed_on,
    }
    listings.edit(listing.listing_id, **edited(fields, args))
    _show_listing(store, args)


# Offers


def offer_line(offer: OfferRecord) -> str:
    match offer.status:
        case "open":
            outcome = "open"
        case "countered":
            outcome = f"countered with {money(offer.counter_cents)} on {offer.decided_on}"
        case "accepted":
            outcome = f"accepted at {money(offer.agreed_cents)} on {offer.decided_on}"
        case _:
            outcome = f"{offer.status} on {offer.decided_on}"
    return line(
        offer.offer_id,
        offer.inventory_id,
        offer.label,
        format_money(offer.amount_cents),
        f"received {offer.received_on}",
        outcome,
    )


def add_offer_commands(offers) -> None:
    add = add_command(offers, "add", _add_offer, "note an offer on an item")
    add.add_argument("inventory_id")
    add.add_argument("--amount", required=True, help="what the buyer offers for the item")
    where = add.add_mutually_exclusive_group()
    where.add_argument("--listing", help="L-number, default the only active listing of the item")
    where.add_argument("--marketplace", help=MARKETPLACES)
    add.add_argument("--date", help=f"day it was received ({DATE})")
    add.add_argument("--note", default="", help=_NOTE_ON_AN_OFFER)

    listed = add_command(
        offers, "list", _list_offers, "list offers that wait for an answer or for the sale"
    )
    listed.add_argument("inventory_id", nargs="?")
    listed.add_argument("--all", action="store_true", help="also show offers that are over")

    counter = add_command(offers, "counter", _counter, "note the price you asked in return")
    counter.add_argument("offer_id")
    counter.add_argument("amount")
    counter.add_argument("--date", help=f"day of the counter-offer ({DATE})")

    for name, status, help_text in (
        ("accept", "accepted", "note that both sides agreed on a price"),
        ("decline", "declined", "note that you, or the buyer you had asked for more, said no"),
        ("withdraw", "withdrawn", "note that the buyer withdrew an offer"),
        ("expire", "expired", "note that an offer ran out"),
    ):
        decide = add_command(offers, name, _decide, help_text)
        decide.set_defaults(status=status)
        decide.add_argument("offer_id")
        decide.add_argument("--date", help=f"day it was decided ({DATE})")

    reopen = add_command(offers, "reopen", _reopen_offer, "take back a decision or counter-offer")
    reopen.add_argument("offer_id")

    edit = add_command(
        offers,
        "edit",
        _edit_offer,
        "correct an offer that is not decided yet",
        more="What you do not name stays as it is. The word unknown clears the note.",
    )
    edit.add_argument("offer_id")
    edit.add_argument("--amount", help="what the buyer offers for the item")
    edit.add_argument("--date", dest="received_on", help="day it was received (YYYY-MM-DD)")
    edit.add_argument("--note", help=_NOTE_ON_AN_OFFER)


def listing_behind(
    store: InventoryStore, args: argparse.Namespace, *, asks: str
) -> ListingRecord | None:
    """Find the listing that an offer or a sale came from, or ``None`` when it was not listed.

    An item has one active listing on a marketplace at most, so its name is as good as an L-number.
    """
    listings = MarketplaceListings(store)
    if args.listing:
        return listings.get(args.listing)
    active = listings.list(args.inventory_id, active_only=True)
    if args.marketplace is not None:
        key = platform_key(args.marketplace).casefold()
        return next((listing for listing in active if listing.platform.casefold() == key), None)
    if len(active) != 1:
        raise InventoryValidationError(f"{asks} with --marketplace or --listing")
    return active[0]


def _add_offer(store: InventoryStore, args: argparse.Namespace) -> None:
    offers = Offers(store)
    offers.require_in_stock(args.inventory_id)
    listing = listing_behind(store, args, asks="say where the offer came from")
    offer = offers.receive(
        args.inventory_id,
        amount=args.amount,
        received_on=day_or_today(args.date),
        platform=args.marketplace or "",
        listing_id=listing.listing_id if listing else "",
        note=args.note,
    )
    print(f"Recorded {offer_line(offer)}")
    print_unknown(_print_check(store, offer))


def _print_check(store: InventoryStore, offer: OfferRecord, *, indent: str = "") -> list[str]:
    """Print what an offer would leave, with the fees and the shipping of where it came from.

    Return the names of what else is still unknown.
    """
    plan = ItemPricing(store).plan(offer.inventory_id)
    check = check_offer(
        plan,
        offer,
        listings=MarketplaceListings(store).list(offer.inventory_id),
        profiles=FeeProfiles(store).list(),
    )
    estimate = f"At {format_money(check.outcome.price_cents)}: {_left(check.outcome, plan)}"
    shipping = _shipping_not_noted(check.listing)
    units = store.get(offer.inventory_id).quantity
    together = f"For all {units} units together" if units != 1 else ""
    sentences = filter(None, (estimate, *check.remarks, check.fees, shipping, together))
    print_wrapped(f"{'. '.join(sentences)}.", indent=indent)
    # That the shipping is not noted was just said, together with the way to enter it.
    said = {_BUYER_PAYS_SHIPPING} if shipping else set()
    missing = [name for name in check.outcome.estimate.missing if name not in said]
    return [
        *(f"{name} on {offer.label}" if name == _FEES else name for name in missing),
        *plan.unknown_costs,
    ]


def _list_offers(store: InventoryStore, args: argparse.Namespace) -> None:
    book = Offers(store)
    offers = book.list(args.inventory_id) if args.all else book.waiting(args.inventory_id)
    if not offers:
        print("No offers found." if args.all else "No offer is waiting.")
    for offer in offers:
        in_stock = store.get(offer.inventory_id).status in ACTIVE_INVENTORY_STATUSES
        waits_for = ""
        if in_stock and offer.awaits_sale:
            waits_for = "no sale is recorded yet"
        elif in_stock and offer.undecided and not offer.needs_answer:
            waits_for = "the buyer has not answered yet"
        print(line(offer_line(offer), waits_for, offer.note))
        if in_stock and offer.undecided:
            _print_check(store, offer, indent="  ")


def _counter(store: InventoryStore, args: argparse.Namespace) -> None:
    offer = Offers(store).counter(
        args.offer_id, amount=args.amount, decided_on=day_or_today(args.date)
    )
    print(f"Recorded {offer_line(offer)}")
    print_unknown(_print_check(store, offer))


def _decide(store: InventoryStore, args: argparse.Namespace) -> None:
    offer = Offers(store).decide(args.offer_id, args.status, decided_on=day_or_today(args.date))
    print(f"Recorded {offer_line(offer)}")
    if offer.agreed_cents is not None:
        over = why_over(offer, store.get(offer.inventory_id).status)
        print(over or f"Not a sale yet. Once you are paid: sales record {offer.inventory_id}")


def _reopen_offer(store: InventoryStore, args: argparse.Namespace) -> None:
    print(f"Reopened {offer_line(Offers(store).reopen(args.offer_id))}")


def _edit_offer(store: InventoryStore, args: argparse.Namespace) -> None:
    offers = Offers(store)
    offer = offers.get(args.offer_id)
    fields = {
        "amount": amount_text(offer.amount_cents),
        "received_on": offer.received_on,
        "note": offer.note,
    }
    offer = offers.edit(offer.offer_id, **edited(fields, args))
    print(line(offer_line(offer), offer.note))


# Expected fees


def add_fee_commands(fees) -> None:
    add_command(fees, "list", _list_profiles, "list your fee profiles")
    show = add_command(fees, "show", _show_profile, "show one fee profile")
    show.add_argument("profile", help="number or name")

    add = add_command(
        fees, "add", _add_profile, "add a fee profile", more="Fees that you leave out are 0."
    )
    add.add_argument("--name", required=True, help="what you want to call it")
    add.add_argument("--marketplace", dest="platform", required=True, help=MARKETPLACES)
    add.add_argument("--percent", required=True, help="marketplace percentage, such as 13.6")
    add.add_argument("--fixed", required=True, help="fixed fee per order in USD, 0 for none")
    _add_fee_options(add)

    update = add_command(
        fees,
        "update",
        _update_profile,
        "change a fee profile",
        more="What you do not name stays as it is. Estimates of every item that uses it follow at "
        "once. Recorded sales do not change.",
    )
    update.add_argument("profile", help="number or name")
    update.add_argument("--name", help="what you want to call it")
    update.add_argument("--marketplace", dest="platform", help=MARKETPLACES)
    update.add_argument("--percent", help="marketplace percentage, such as 13.6")
    update.add_argument("--fixed", help="fixed fee per order in USD, 0 for none")
    _add_fee_options(update)

    delete = add_command(fees, "delete", _delete_profile, "delete a fee profile")
    delete.add_argument("profile", help="number or name")
    add_command(fees, "presets", _list_presets, "list published fees that you can copy")
    copy = add_command(
        fees, "copy-preset", _copy_preset, "copy published fees into a profile of your own"
    )
    copy.add_argument("key", help="see: fees presets")


def _add_fee_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--minimum", help="smallest marketplace fee per order")
    parser.add_argument("--promoted", help="percentage for promoting the listing")
    parser.add_argument("--payment-percent", help="percentage of a separate payment service")
    parser.add_argument("--payment-fixed", help="fixed fee of a separate payment service")
    parser.add_argument(
        "--on-buyer-shipping",
        choices=("yes", "no"),
        help="whether percentages also apply to shipping (new profiles: yes)",
    )
    parser.add_argument(
        "--on-sales-tax",
        choices=("yes", "no"),
        help="whether percentages also apply to the buyer's sales tax (new profiles: no)",
    )
    parser.add_argument("--buyer-tax", help="sales tax rate to assume, in percent")
    parser.add_argument("--source-url", help="page that states the fees")
    parser.add_argument("--checked-on", help="day you checked them (YYYY-MM-DD)")
    parser.add_argument("--note", help="what else to remember about these fees")


def _profile(store: InventoryStore, text: str) -> FeeProfile:
    """Find a profile by its number or its name."""
    wanted = text.strip()
    profiles = FeeProfiles(store).list()
    for profile in profiles:
        if wanted == str(profile.internal_id) or wanted.casefold() == profile.name.casefold():
            return profile
    known = ", ".join(f"{profile.internal_id} ({profile.name})" for profile in profiles)
    raise InventoryValidationError(
        f"there is no fee profile {wanted}; "
        f"{f'there are: {known}' if known else 'add one with fees add or fees copy-preset'}"
    )


def _list_profiles(store: InventoryStore, args: argparse.Namespace) -> None:
    profiles = FeeProfiles(store).list()
    if not profiles:
        print("No fee profiles yet. Published fees to start from: fees presets")
    for profile in profiles:
        used = f"used by {profile.usage}" if profile.usage else ""
        print(line(profile.internal_id, profile.name, profile.label, profile.summary, used))


def _show_profile(store: InventoryStore, args: argparse.Namespace) -> None:
    _print_profile(_profile(store, args.profile))


def _print_profile(profile: FeeProfile) -> None:
    facts = profile.facts
    print(f"{profile.internal_id}: {profile.name}")
    print(f"Marketplace: {profile.label}")
    print_wrapped(f"Fees: {profile.summary}")
    if profile.usage:
        print(f"Used by: {profile.usage}")
    if facts.source_url:
        print(f"Source: {facts.source_url}")
    if facts.checked_on:
        print(f"Checked on: {facts.checked_on}")
    for text in facts.note.splitlines():
        print_wrapped(f"Note: {text}")


def _add_profile(store: InventoryStore, args: argparse.Namespace) -> None:
    unset = dict.fromkeys(("buyer_tax", "source_url", "checked_on", "note"), "")
    none = dict.fromkeys(("minimum", "promoted", "payment_percent", "payment_fixed"), "0")
    given = dict.fromkeys(("name", "platform", "percent", "fixed"), "")
    defaults = {**given, **none, **unset, "on_buyer_shipping": "yes", "on_sales_tax": "no"}
    facts = parse_profile(edited(defaults, args), now=store.now())
    profile = FeeProfiles(store).create(facts)
    print("Added fee profile")
    _print_profile(profile)


def _update_profile(store: InventoryStore, args: argparse.Namespace) -> None:
    profile = _profile(store, args.profile)
    facts = parse_profile(edited(profile_fields(profile.facts), args), now=store.now())
    _print_profile(FeeProfiles(store).update(profile.internal_id, facts))


def _delete_profile(store: InventoryStore, args: argparse.Namespace) -> None:
    profile = _profile(store, args.profile)
    FeeProfiles(store).delete(profile.internal_id)
    print(f"Deleted fee profile {profile.internal_id}: {profile.name}")
    if profile.usage:
        print(f"Without fees until you choose others: {profile.usage}")


def _list_presets(store: InventoryStore, args: argparse.Namespace) -> None:
    for preset in FEE_PRESETS:
        print(line(preset.key, preset.name, f"checked {preset.checked_on}"))
        print_wrapped(preset.summary, indent="  ", hanging="")


def _copy_preset(store: InventoryStore, args: argparse.Namespace) -> None:
    key, known = args.key.strip(), [preset.key for preset in FEE_PRESETS]
    if key not in known:
        raise InventoryValidationError(
            f"there is no preset {key}; choose one of: {', '.join(known)}"
        )
    profiles = FeeProfiles(store)
    is_new = key in {preset.key for preset in profiles.unused_presets()}
    profile = profiles.from_preset(key)
    print("Added fee profile" if is_new else "You have these fees already")
    _print_profile(profile)
