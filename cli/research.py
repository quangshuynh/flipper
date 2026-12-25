"""Commands for research: possible purchases, prices of similar items, and what an item is worth.

Every price comes from the owner, typed in or read from a file of theirs. Nothing here looks
anything up on a marketplace.
"""

from __future__ import annotations

import argparse
from decimal import Decimal
from pathlib import Path

from cli.common import (
    MARKETPLACES,
    UNKNOWN,
    add_command,
    counted,
    day_or_today,
    edited,
    line,
    money,
    money_range,
    one_line,
    print_priced,
    print_unknown,
    print_wrapped,
    report_day,
    signed_percent,
    today,
    typed,
)
from deals.comparables import ComparableCondition, ComparableType
from deals.models import SourceIdentity
from inventory.amounts import currency_name, format_money
from inventory.details import CONDITIONS, ItemDetailsRepository
from inventory.errors import InventoryValidationError
from inventory.store import InventoryRecord, InventoryStore
from marketplace.channels import CHANNELS
from reports.portfolio import is_stale
from research.buying_plan import BuyingPlan, BuyingPlans
from research.comparable_import import ComparableImportError, parse_comparables, template_csv
from research.estimate import MarketEstimate
from research.evidence import (
    ComparableRecord,
    Comparables,
    comparable_fields,
    parse_comparable,
)
from research.links import search_links, search_name
from research.prospects import (
    BOUGHT,
    PASSED,
    PROSPECT_CATEGORIES,
    PROSPECT_FIELDS,
    PROSPECT_SOURCES,
    USD,
    WATCHING,
    ProspectRecord,
    Prospects,
)
from research.values import FROM_COMPARABLES, ItemValues, ValueRecord, current_of

_CONDITIONS = [condition.value for condition in ComparableCondition]
_SOURCES = [source.value for source in SourceIdentity]
_COMPARABLE_FIELDS = (
    "evidence_type",
    "price",
    "shipping",
    "currency",
    "event_date",
    "observed_date",
    "condition",
    "source",
    "title",
    "source_url",
    "notes",
    "adjustment_percent",
    "adjustment_amount",
    "adjustment_note",
)


# Possible purchases


def add_prospect_commands(prospects) -> None:
    add = add_command(
        prospects,
        "add",
        _add_prospect,
        "keep something that you may buy",
        more="Nothing is bought yet, and the asking price is no cost. What you leave out stays "
        "unknown.",
    )
    _add_prospect_options(add, required=True)

    listed = add_command(
        prospects, "list", _list_prospects, "list possible purchases without a decision"
    )
    listed.add_argument("--all", action="store_true", help="also show passed and bought ones")

    show = add_command(prospects, "show", _show_prospect, "show one possible purchase")
    show.add_argument("prospect_id")

    update = add_command(
        prospects,
        "update",
        _update_prospect,
        "correct a possible purchase",
        more="What you do not name stays as it is. The word unknown clears an answer.",
    )
    update.add_argument("prospect_id")
    _add_prospect_options(update, required=False)

    for name, status, help_text in (
        ("pass", PASSED, "note that you will not buy it"),
        ("watch", WATCHING, "take back a pass, or a purchase that was entered by mistake"),
    ):
        decide = add_command(prospects, name, _decide_prospect, help_text)
        decide.set_defaults(status=status)
        decide.add_argument("prospect_id")
        decide.add_argument("--note", help="the reason (default: keep the note there is)")


def _add_prospect_options(parser: argparse.ArgumentParser, *, required: bool) -> None:
    parser.add_argument("--title", required=required, help="what it is")
    parser.add_argument(
        "--asking-price", dest="base_price", required=required, help="what the seller asks"
    )
    parser.add_argument(
        "--source",
        type=_source,
        choices=_SOURCES,
        required=required,
        help="where it is offered, facebook for short",
    )
    parser.add_argument("--inbound-shipping", help="shipping you would pay, 0 for none")
    parser.add_argument(
        "--condition", choices=_CONDITIONS, help="its condition, as far as you know it"
    )
    parser.add_argument(
        "--category",
        help="such as gpu, see: inventory categories (for a new one: electronics)",
    )
    parser.add_argument("--currency", help="three-letter code (for a new one: USD)")
    parser.add_argument("--url", dest="source_url", help="link to the offer")
    parser.add_argument("--location", dest="location_text", help="where to pick it up")
    parser.add_argument("--notes", help="notes for yourself")


def _source(text: str) -> str:
    # Listings and comparables call the same place facebook.
    return SourceIdentity.FACEBOOK_MARKETPLACE.value if text == "facebook" else text


def _prospect_form(stored: dict[str, str], args: argparse.Namespace) -> dict[str, str]:
    fields = edited(stored, args)
    # This form has a word of its own for an unknown condition, and refuses a blank.
    return {**fields, "condition": fields["condition"] or UNKNOWN}


def asking_price(prospect: ProspectRecord) -> str:
    return _prospect_amount(prospect, "base_price")


def _prospect_amount(prospect: ProspectRecord, name: str) -> str:
    text = prospect.fields[name]
    return f"{prospect.fields['currency']} {Decimal(text):,.2f}" if text else UNKNOWN


def _status(prospect: ProspectRecord) -> str:
    return f"bought as {prospect.inventory_id}" if prospect.status == BOUGHT else prospect.status


def _prospect_line(prospect: ProspectRecord) -> str:
    return line(
        prospect.prospect_id,
        _status(prospect),
        f"asking {asking_price(prospect)}",
        PROSPECT_SOURCES[prospect.fields["source"]],
        prospect.title,
    )


def _add_prospect(store: InventoryStore, args: argparse.Namespace) -> None:
    blank = dict.fromkeys(PROSPECT_FIELDS, "") | {"category": "electronics", "currency": USD}
    prospect = Prospects(store).create(_prospect_form(blank, args))
    print(f"Recorded {_prospect_line(prospect)}")
    print_unknown(
        name
        for name, text in (
            ("condition", prospect.fields["condition"].replace(UNKNOWN, "")),
            ("shipping to you", prospect.fields["inbound_shipping"]),
        )
        if not text
    )


def _list_prospects(store: InventoryStore, args: argparse.Namespace) -> None:
    prospects = Prospects(store).list(status=None if args.all else WATCHING)
    if not prospects:
        undecided = "No possible purchase waits for a decision."
        print("No possible purchases found." if args.all else undecided)
    for prospect in prospects:
        print(_prospect_line(prospect))


def _show_prospect(store: InventoryStore, args: argparse.Namespace) -> None:
    _print_prospect(store, Prospects(store).get(args.prospect_id))


def _print_prospect(store: InventoryStore, prospect: ProspectRecord) -> None:
    fields = prospect.fields
    print(f"{prospect.prospect_id}: {prospect.title}")
    print(f"Status: {_status(prospect)}")
    print(f"Asking price: {asking_price(prospect)}")
    print(f"Shipping to you: {_prospect_amount(prospect, 'inbound_shipping')}")
    print(f"Condition: {CONDITIONS.get(fields['condition'], fields['condition'])}")
    print(f"Source: {PROSPECT_SOURCES[fields['source']]}")
    print(f"Category: {PROSPECT_CATEGORIES[fields['category']]}")
    for label, text in (
        ("Location", fields["location_text"]),
        ("Link", fields["source_url"]),
        ("Notes", fields["notes"]),
        ("Decision note", prospect.note),
    ):
        if text:
            print(f"{label}: {one_line(text)}")
    if count := len(Comparables(store).list(prospect.prospect_id)):
        print(f"Prices found: {count}")
    plan = BuyingPlans(store).get(prospect.prospect_id)
    if plan.is_saved or prospect.status != BOUGHT:
        _print_limit(plan)


def _print_limit(plan: BuyingPlan) -> None:
    """Print the most to pay by the owner's plan, or what that plan still needs."""
    limit, goal = plan.break_even, "to lose nothing"
    if plan.limit is not None:
        limit, goal = plan.limit, "to reach your target"
    label = "Your limit was" if plan.prospect.status == BOUGHT else "Pay at most"
    if limit.missing:
        print(f"{label}: {UNKNOWN}")
        print_unknown(limit.missing)
        if plan.outdated_expectation:
            print_wrapped(f"Does not count: {plan.outdated_expectation}")
    elif limit.price_cents is None:
        print(f"{label}: no price is low enough {goal}")
    else:
        print(f"{label}: {line(format_money(limit.price_cents, plan.currency), goal)}")


def _update_prospect(store: InventoryStore, args: argparse.Namespace) -> None:
    prospects = Prospects(store)
    prospect = prospects.get(args.prospect_id)
    form = _prospect_form(dict(prospect.fields), args)
    _print_prospect(store, prospects.update(prospect.prospect_id, form))


def _decide_prospect(store: InventoryStore, args: argparse.Namespace) -> None:
    prospect = Prospects(store).set_status(args.prospect_id, args.status, note=args.note)
    print(_prospect_line(prospect))
    if prospect.note:
        print(f"Decision note: {one_line(prospect.note)}")


# Comparables


def add_comparable_commands(comparables) -> None:
    add = add_command(
        comparables,
        "add",
        _add_comparable,
        "record what a similar item sold for, or what a seller asks",
        more="Only sold prices form an estimate. Asking prices are shown beside it. What you leave "
        "out stays unknown.",
    )
    _add_owner(add)
    _add_comparable_options(add, required=True)

    listed = add_command(comparables, "list", _list_comparables, "list recorded prices")
    _add_owner(listed)

    update = add_command(
        comparables,
        "update",
        _update_comparable,
        "correct a recorded price",
        more="What you do not name stays as it is. The word unknown clears an answer.",
    )
    update.add_argument("comparable_id")
    _add_comparable_options(update, required=False)

    for name, run, help_text in (
        ("exclude", _exclude, "leave a price out of estimates, but keep it"),
        ("include", _exclude, "count an excluded price again"),
        ("remove", _remove_comparable, "delete a recorded price for good"),
    ):
        one = add_command(comparables, name, run, help_text)
        one.set_defaults(excluded=name == "exclude")
        one.add_argument("comparable_id")

    imported = add_command(
        comparables,
        "import",
        _import_comparables,
        "read prices from a CSV or TSV file of your own",
        more="Everything is imported, or nothing if a row has a problem. Rows that are already "
        "recorded are skipped, so a file that has grown can be imported again.",
    )
    _add_owner(imported)
    imported.add_argument("file", type=Path, help="see: comparables template")
    imported.add_argument("--seen", help="day you collected the prices (YYYY-MM-DD, default today)")
    add_command(comparables, "template", _print_template, "print the column names for such a file")

    estimate = add_command(
        comparables,
        "estimate",
        _estimate,
        "estimate a price from the sold prices",
        more="Nothing is stored. To keep it for an item: inventory value --from-comparables",
    )
    _add_owner(estimate)

    links = add_command(
        comparables,
        "links",
        _print_links,
        "print links to marketplace searches",
        more="Flipper never opens them. Read the results yourself and record what you find.",
    )
    _add_owner(links)
    links.add_argument("--query", help="what to search for (default: the title)")


def _add_owner(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("owner", help="Q-number of an item or P-number of a possible purchase")


def _add_comparable_options(parser: argparse.ArgumentParser, *, required: bool) -> None:
    price = parser.add_mutually_exclusive_group(required=required)
    price.add_argument(
        "--sold", metavar="PRICE", help="what a buyer paid, for a lot the price of the whole lot"
    )
    price.add_argument("--asking", metavar="PRICE", help="what a seller asks")
    parser.add_argument("--shipping", help="shipping the buyer pays on top, 0 for none")
    parser.add_argument("--date", dest="event_date", help="day it was sold or listed (YYYY-MM-DD)")
    parser.add_argument("--condition", choices=_CONDITIONS, help="the condition it was in")
    parser.add_argument("--marketplace", dest="source", help=MARKETPLACES)
    parser.add_argument("--title", help="title of the listing")
    parser.add_argument("--url", dest="source_url", help="link to the listing")
    parser.add_argument("--notes", help="notes for yourself")
    parser.add_argument(
        "--adjust-percent",
        dest="adjustment_percent",
        metavar="PERCENT",
        help="your own correction for a difference from your item, such as -10",
    )
    parser.add_argument(
        "--adjust-amount",
        dest="adjustment_amount",
        metavar="AMOUNT",
        help="the same as an amount, such as -15 for a missing cooler",
    )
    parser.add_argument("--adjust-note", dest="adjustment_note", metavar="TEXT", help="the reason")
    parser.add_argument(
        "--currency",
        help="three-letter code (new prices: that of the possible purchase, USD for an item)",
    )
    parser.add_argument(
        "--seen", dest="observed_date", help="day you saw the price (YYYY-MM-DD, default today)"
    )


def _comparable_form(stored: dict[str, str], args: argparse.Namespace) -> dict[str, str]:
    for option, kind in (("sold", ComparableType.SOLD), ("asking", ComparableType.ACTIVE_ASKING)):
        if (price := getattr(args, option)) is not None:
            args.evidence_type, args.price = kind.value, price
    if args.source is not None:
        # The same words as for a listing, stored under the name that a spreadsheet would have.
        args.source = CHANNELS.get(args.source.strip().casefold(), args.source)
    return edited(stored, args)


def _comparable_line(record: ComparableRecord) -> str:
    kind = "sold" if record.evidence_type is ComparableType.SOLD else "asking"
    condition = record.condition.value
    return line(
        record.comparable_id,
        "excluded" if record.excluded else "",
        f"{kind} {format_money(record.price_cents, record.currency)}",
        f"shipping {money(record.buyer_shipping_cents, record.currency)}",
        record.event_date or "date unknown",
        "condition unknown" if condition == UNKNOWN else condition,
        record.marketplace,
        _adjustment(record),
        record.title,
    )


def _adjustment(record: ComparableRecord) -> str:
    percent, cents = record.adjustment_bps, record.adjustment_cents
    parts = []
    if percent:
        parts.append(signed_percent(percent))
    if cents:
        parts.append(format_money(cents, record.currency))
    if not parts:
        return ""
    counts_as = format_money(record.observation().adjusted_cents, record.currency)
    reason = f": {record.adjustment_note}" if record.adjustment_note else ""
    return f"adjusted by {' and '.join(parts)} to {counts_as}{reason}"


def _add_comparable(store: InventoryStore, args: argparse.Namespace) -> None:
    blank = dict.fromkeys(_COMPARABLE_FIELDS, "")
    blank |= {
        "currency": _currency(store, args.owner),
        "observed_date": today().isoformat(),
    }
    item = parse_comparable(_comparable_form(blank, args), today=today())
    record = Comparables(store).add(args.owner, item)
    print(f"Recorded {_comparable_line(record)}")
    print(f"For {record.owner}, seen on {record.observed_on}")


def _list_comparables(store: InventoryStore, args: argparse.Namespace) -> None:
    records = Comparables(store).list(args.owner)
    if not records:
        print(f"No prices recorded for {args.owner.upper()}.")
    for record in records:
        print(_comparable_line(record))


def _update_comparable(store: InventoryStore, args: argparse.Namespace) -> None:
    comparables = Comparables(store)
    form = _comparable_form(comparable_fields(comparables.get(args.comparable_id)), args)
    item = parse_comparable(form, today=today())
    print(_comparable_line(comparables.update(args.comparable_id, item)))


def _exclude(store: InventoryStore, args: argparse.Namespace) -> None:
    print(_comparable_line(Comparables(store).set_excluded(args.comparable_id, args.excluded)))


def _remove_comparable(store: InventoryStore, args: argparse.Namespace) -> None:
    comparables = Comparables(store)
    record = comparables.get(args.comparable_id)
    comparables.remove(record.comparable_id)
    print(f"Removed {_comparable_line(record)}")


def _import_comparables(store: InventoryStore, args: argparse.Namespace) -> None:
    if (currency := _currency(store, args.owner)) != USD:
        raise InventoryValidationError(
            f"a file has prices in {currency_name(USD)}, and {args.owner.upper()} is in "
            f"{currency}; enter its prices one by one with comparables add"
        )
    try:
        rows = parse_comparables(args.file.read_text(encoding="utf-8-sig"), today=today())
    except OSError as exc:
        raise InventoryValidationError(f"cannot read {args.file}: {exc.strerror}") from exc
    except UnicodeDecodeError as exc:
        raise InventoryValidationError(
            f"{args.file} is not UTF-8 text; save it from your spreadsheet as CSV UTF-8"
        ) from exc
    except ComparableImportError as exc:
        problems = str(exc).replace("\n", "\n  ")
        raise InventoryValidationError(
            f"nothing was imported from {args.file}\n  {problems}"
        ) from exc
    seen = day_or_today(args.seen)
    added = Comparables(store).add_imported(args.owner, rows, observed_on=seen)
    print(f"Imported for {args.owner.upper()}: {counted(len(added), 'price')}, seen on {seen}")
    if skipped := len(rows) - len(added):
        print(f"Skipped: {counted(skipped, 'row')} already recorded")
    for record in added:
        print(_comparable_line(record))


def _print_template(store: InventoryStore, args: argparse.Namespace) -> None:
    print(template_csv().rstrip())


def _estimate(store: InventoryStore, args: argparse.Namespace) -> None:
    if not _is_prospect(args.owner):
        _estimate_item(store, store.get(args.owner))
        return
    prospect = Prospects(store).get(args.owner)
    condition, currency = prospect.fields["condition"], prospect.fields["currency"]
    print(f"{prospect.prospect_id}: {prospect.title}")
    _print_estimate(
        Comparables(store).estimate(
            prospect.prospect_id, condition=condition, today=report_day(), currency=currency
        ),
        currency,
    )


def _estimate_item(store: InventoryStore, record: InventoryRecord) -> MarketEstimate:
    """Print and return the estimate for an item in the condition that is recorded for it."""
    details = ItemDetailsRepository(store).get(record.inventory_id)
    estimate = Comparables(store).estimate(
        record.inventory_id, condition=details.condition if details else None, today=report_day()
    )
    print_priced(record)
    _print_estimate(estimate, USD)
    return estimate


def _is_prospect(owner: str) -> bool:
    return owner.upper().startswith("P")


def _currency(store: InventoryStore, owner: str) -> str:
    """The currency that counts for a possible purchase. An item is always counted in dollars."""
    return Prospects(store).get(owner).fields["currency"] if _is_prospect(owner) else USD


def _print_estimate(estimate: MarketEstimate, currency: str) -> None:
    print(f"Estimated value: {money(estimate.value_cents, currency)}")
    if estimate.value_cents is not None:
        lowest, highest = estimate.range_low_cents, estimate.range_high_cents
        print(f"Range: {money_range(lowest, highest, currency)}")
        print(f"Confidence: {estimate.confidence}")
    for reason in estimate.reasons:
        print_wrapped(f"Why: {reason}")
    for limitation in estimate.limitations:
        print_wrapped(f"Note: {limitation}")
    if asking := estimate.asking:
        prices = money_range(asking.low_cents, asking.high_cents, currency)
        print(f"Asking prices, not part of the estimate: {prices} ({asking.count})")


def _print_links(store: InventoryStore, args: argparse.Namespace) -> None:
    query = args.query
    if query is None and _is_prospect(args.owner):
        query = search_name(Prospects(store).get(args.owner).title, None)
    elif query is None:
        item = store.get(args.owner)
        query = search_name(item.title, ItemDetailsRepository(store).get(item.inventory_id))
    try:
        links = search_links(query)
    except ValueError as exc:
        raise InventoryValidationError(f"{exc} Use --query to search for something else.") from exc
    for link in links:
        print(line(link.shows, link.label, link.url))


# What an item is worth


def add_value_command(inventory) -> None:
    value = add_command(
        inventory,
        "value",
        _value,
        "show or record what an item is worth",
        more="Without options it shows the current value and the earlier ones. A value is an "
        "estimate of what a buyer pays in all, with shipping. It never counts as income.",
    )
    value.add_argument("inventory_id")
    kind = value.add_mutually_exclusive_group()
    kind.add_argument("--set", dest="value", metavar="AMOUNT", help="your own judgment")
    kind.add_argument(
        "--from-comparables", action="store_true", help="estimate it from the recorded sold prices"
    )
    value.add_argument("--low", help="lowest price you expect, with --set")
    value.add_argument("--high", help="highest price you expect, with --set")
    value.add_argument("--date", help="day of your judgment, with --set (default today)")
    value.add_argument("--note", help="a note for yourself, such as why you think so")


def value_line(value: ValueRecord) -> str:
    """One recorded value with its date, where it comes from, and a warning when it is old."""
    basis = value.label
    if value.basis == FROM_COMPARABLES:
        basis = f"{basis}, {value.confidence} confidence"
    now = report_day()
    return line(
        format_money(value.value_cents),
        value.valued_on,
        basis,
        _value_range(value),
        f"{(now - value.valued_on).days} days old" if is_stale(value, now) else "",
        value.mismatch,
        value.note,
    )


def _value_range(value: ValueRecord) -> str:
    low, high = value.range_low_cents, value.range_high_cents
    if low is not None and high is not None:
        return "" if low == high else money_range(low, high)
    if low is not None:
        return f"at least {format_money(low)}"
    return "" if high is None else f"at most {format_money(high)}"


def _value(store: InventoryStore, args: argparse.Namespace) -> None:
    record = store.get(args.inventory_id)
    values = ItemValues(store)
    if args.value is None and any(text is not None for text in (args.low, args.high, args.date)):
        raise InventoryValidationError("--low, --high, and --date need a value of yours in --set")
    if args.from_comparables:
        estimate = _estimate_item(store, record)
        value = values.adopt(record.inventory_id, estimate, valued_on=today(), note=args.note or "")
        print(f"Recorded as the value of {record.inventory_id} on {value.valued_on}")
    elif args.value is not None:
        value = values.set_own(
            record.inventory_id,
            value=args.value,
            valued_on=day_or_today(args.date),
            note=args.note or "",
            low=typed(args.low),
            high=typed(args.high),
        )
        print(f"Recorded for {record.inventory_id}: {value_line(value)}")
    elif args.note is not None:
        raise InventoryValidationError("--note needs a value, from --set or --from-comparables")
    else:
        _print_values(record, values)
        return
    current = values.current(record.inventory_id)
    if current is not None and current != value:  # there is one for a later day
        print(f"Current value: {value_line(current)}")


def _print_values(record: InventoryRecord, values: ItemValues) -> None:
    history = values.history(record.inventory_id)
    current = current_of(history)
    print_priced(record)
    if current is None:
        print(f"Current value: {line(UNKNOWN, values.why_none(record.inventory_id))}")
    else:
        print(f"Current value: {value_line(current)}")
    for value in history:
        if value != current:
            print(f"Earlier value: {value_line(value)}")
