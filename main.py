"""Main entry point for Flipper."""

import argparse
import os
import secrets
import sqlite3
import sys
import warnings
import webbrowser
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from getpass import GetPassWarning, getpass
from pathlib import Path

from dotenv import load_dotenv

import cli
from acquisition import acquire_from_analysis, analyze_listing
from backup.fingerprint import FINGERPRINT_ALGORITHM, database_state
from backup.service import (
    BackupError,
    BackupStatus,
    RestoreError,
    create_backup,
    is_demo_backup,
    restore_backup,
    verify_backup,
    verify_restored,
)
from cli.common import (
    NOTHING_TO_CHANGE,
    counted,
    dollars,
    exact_amount,
    exact_number,
    item_cost,
    moment,
    percent,
    print_wrapped,
    typed,
    whole_number,
)
from cli.selling import print_listed_nowhere, print_without_a_sale
from collectors.json_feed_collector import DEFAULT_JSON_PATH, fetch_listings
from deals.categories import DealCategory, normalize_category
from deals.comparables import Comparable, ComparableCondition, ComparableEvidenceSet, ComparableType
from deals.economics import calculate_economics
from deals.models import (
    CostComponent,
    DealEconomics,
    EvidenceProvenance,
    Money as DealMoney,
    ProvenanceKind,
    RoiState,
    SourceIdentity,
    TimeToSale,
)
from deals.travel import trip_from_values
from deals.scoring import calculate_deal_score
from demo import cli as demo_cli
from ebay.finance_reconciliation import (
    FinanceMatchStatus,
    reconcile_finance_transactions,
)
from ebay.finance_import import FinanceImportStatus, import_finance_transactions
from ebay.finance_transactions import FinanceTransaction
from ebay.active_listings import ActiveListingsApiError, ActiveListingsClient
from ebay.listing_reconciliation import (
    ListingReconciliationState,
    summarize as summarize_listings,
)
from ebay.listing_workflow import import_listing, reconcile_listings, sync_listings
from ebay.finances import FinancesApiError, FinancesClient
from ebay.fulfillment import FulfillmentApiError, FulfillmentClient
from ebay.orders import EbayOrder, Money
from ebay.reconciliation import ReconciliationStatus, reconcile_ebay_orders, summarize
from ebay.sale_import import SaleImportStatus, import_ebay_sales
from ebay.seller_oauth import SellerOAuthClient, SellerOAuthConfig, SellerOAuthError
from inventory.amounts import parse_day
from inventory.attachments import AttachmentService
from inventory.intake import parse_item_changes
from inventory.store import (
    ATTACHMENT_CATEGORIES,
    VALID_STATUSES,
    AttachmentNotFoundError,
    AttachmentValidationError,
    InventoryNotFoundError,
    InventoryRecord,
    InventoryStore,
    InventoryValidationError,
    ValuationValidationError,
)
from notifier.discord_notifier import send_deal_to_discord
from reports.item_sales import load_item_sales
from storage_config import StorageConfigurationError, resolve_storage
from utils.dedupe import init_db, has_seen, mark_seen
from web import lan as web_lan
from web.passwords import PasswordPolicyError, hash_password


EBAY_NOW_SAFETY_MARGIN = timedelta(minutes=5)
_HOME = {"HOME_LAT": "43.0831", "HOME_LON": "-77.6743"}


def _number_setting(name: str, default: str) -> Decimal:
    """Read a number from the configuration. A blank one counts as not set, as everywhere."""
    text = os.getenv(name, "").strip() or default
    try:
        return exact_number(text)
    except argparse.ArgumentTypeError as exc:
        raise ValueError(f"the setting {name} must be a number such as {default}") from exc


def _home() -> dict[str, float]:
    """Where distances are counted from. Coordinates are measured, so they need not be exact."""
    return {name.lower(): float(_number_setting(name, default)) for name, default in _HOME.items()}


def run() -> int:
    """
    Execute one Flipper scan cycle.

    The feed and the settings are read and validated before the dedupe database is touched, so a
    missing or malformed one exits with an actionable error and no local writes.

    :returns: Process exit status.
    """
    load_dotenv()
    try:
        listings = fetch_listings()
        home = _home()
        max_radius_miles = _number_setting("MAX_RADIUS_MILES", "100")
        min_profit = _number_setting("MIN_PROFIT", "100")
        min_score = _number_setting("MIN_DEAL_SCORE", "55")
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    init_db()

    webhook_url = os.getenv("DISCORD_WEBHOOK_URL", "").strip()

    if not webhook_url:
        print("DISCORD_WEBHOOK_URL is not configured; alerts are disabled.")

    print(f"Fetched {counted(len(listings), 'listing')}.\n")

    for listing in listings:
        print("=" * 80)
        print(f"Checking listing: {listing.listing_id}")
        print(f"Title: {listing.title}")

        if has_seen(listing.listing_id):
            print(f"Skipping seen listing: {listing.listing_id}")
            continue

        analysis = analyze_listing(listing, **home)
        deal = analysis.deal

        print(f"AI summary: {analysis.ai_summary}")

        distance_miles = deal.distance_miles

        print(f"Distance: {'unknown' if distance_miles is None else f'{distance_miles:.1f} miles'}")

        if distance_miles is not None and distance_miles > max_radius_miles:
            print(
                f"Skipping {listing.listing_id}: "
                f"out of radius ({distance_miles:.1f} mi > {max_radius_miles:.1f} mi)"
            )
            mark_seen(listing.listing_id)
            continue

        print(
            f"[{listing.listing_id}] listing_price={_usd(listing.price)}, "
            f"estimated_value={_usd(deal.estimated_market_value)}, "
            f"ideal_buy={_usd(deal.ideal_buy_price)}, "
            f"expected_resale={_usd(deal.expected_resale_value)}, "
            f"gross_profit={_usd(deal.estimated_gross_profit)}, score={deal.score}"
        )
        if deal.estimated_gross_profit >= min_profit and deal.score >= min_score:
            print(
                f"Listing PASSED filters (profit {_usd(deal.estimated_gross_profit)} "
                f">= {_usd(min_profit)}, score {deal.score} >= {min_score})"
            )
            if not webhook_url:
                print("Alert skipped because Discord is not configured.")
                continue
            success = send_deal_to_discord(
                webhook_url=webhook_url, deal=deal, ai_summary=analysis.ai_summary
            )
            if success:
                print(f"Sent deal alert for {listing.listing_id}")
                mark_seen(listing.listing_id)
            else:
                print(f"Failed to send alert for {listing.listing_id}")
                print("Not marking as seen so it can retry next run.")
        else:
            print(
                f"Listing FAILED filters (profit {_usd(deal.estimated_gross_profit)} "
                f"< {_usd(min_profit)} or score {deal.score} < {min_score})"
            )
            mark_seen(listing.listing_id)
    return 0


def _usd(amount: float | Decimal) -> str:
    """An estimate of the analyzer, which works with floating point numbers, for reading."""
    return f"USD {amount:,.2f}"


def _seller_oauth() -> SellerOAuthClient:
    return SellerOAuthClient(SellerOAuthConfig.from_environment())


def _format_money(value: Money | None) -> str:
    return "not provided" if value is None else dollars(value.value, value.currency)


def _print_orders(orders: list[EbayOrder]) -> None:
    print("Recent eBay Orders")
    if not orders:
        print("\nNo orders found in the selected date range.")
        return
    for order in orders:
        print(f"\n{order.creation_date.date().isoformat()}")
        for item in order.line_items:
            print(item.title)
            details = f"Qty: {item.quantity}"
            if item.sku:
                details += f" | SKU: {item.sku}"
            print(details)
        print(f"Order total: {_format_money(order.pricing.total)}")
        print(f"Fulfillment: {order.fulfillment_status or 'not provided'}")
        print(f"Payment: {order.payment_status or 'not provided'}")
        if order.cancellation_status:
            print(f"Cancellation: {order.cancellation_status}")
        print(f"Order: {order.order_id}")


def _print_reconciliation(orders: list[EbayOrder], inventory: list[InventoryRecord]) -> None:
    results = reconcile_ebay_orders(orders, inventory)
    print("eBay Inventory Reconciliation")
    for result in results:
        line = result.line_item
        print("")
        if result.status is ReconciliationStatus.MATCHED:
            record = result.inventory_matches[0]
            print(f"{record.inventory_id} | {record.title}")
        else:
            print(line.title)
        print(f"eBay order: {result.order_id}")
        print(f"SKU: {line.sku or 'not provided'}")
        print(f"Match: {result.status.value.replace('_', ' ')}")
        if result.status is ReconciliationStatus.AMBIGUOUS:
            identifiers = ", ".join(record.inventory_id for record in result.inventory_matches)
            print(f"Local inventory candidates: {identifiers}")
        if line.legacy_item_id:
            print(f"eBay item ID: {line.legacy_item_id}")

    summary = summarize(results)
    print("")
    print(
        "Summary: "
        f"{summary.examined} examined | {summary.matched} matched | "
        f"{summary.unmatched} unmatched | {summary.missing_sku} missing SKU | "
        f"{summary.ambiguous} ambiguous"
    )


def _print_sale_import(orders: list[EbayOrder], store: InventoryStore) -> bool:
    results = import_ebay_sales(orders, store)
    print("eBay Sale Import")
    for result in results:
        target = f" -> {result.inventory_id}" if result.inventory_id else ""
        print(
            f"{result.order_id} / {result.line_item_id} | "
            f"{result.status.value.replace('_', ' ')}{target}"
        )
        if result.detail:
            print(f"  {result.detail}")
        if sale_id := result.still_counts_as:
            takes_back = f"python main.py sales void {sale_id} takes that back"
            print(f"  it still counts as {sale_id}; {takes_back}")
    counts = {status: 0 for status in SaleImportStatus}
    for result in results:
        counts[result.status] += 1
    print("")
    print(
        "Summary: "
        f"{len(results)} examined | {counts[SaleImportStatus.IMPORTED]} imported | "
        f"{counts[SaleImportStatus.ALREADY_IMPORTED]} already imported | "
        f"{counts[SaleImportStatus.CANCELED]} canceled | "
        f"{counts[SaleImportStatus.UNMATCHED]} unmatched | "
        f"{counts[SaleImportStatus.MISSING_SKU]} missing SKU | "
        f"{counts[SaleImportStatus.AMBIGUOUS]} ambiguous | "
        f"{counts[SaleImportStatus.MISSING_GROSS]} missing gross | "
        f"{counts[SaleImportStatus.UNSUPPORTED_QUANTITY]} unsupported quantity | "
        f"{counts[SaleImportStatus.INCOMPATIBLE_INVENTORY]} incompatible | "
        f"{counts[SaleImportStatus.CONFLICT]} conflict"
    )
    return not any(
        result.status in {SaleImportStatus.INCOMPATIBLE_INVENTORY, SaleImportStatus.CONFLICT}
        for result in results
    )


def _print_finances(transactions: list[FinanceTransaction], sales) -> None:
    matches = reconcile_finance_transactions(transactions, sales)
    print("eBay Financial Transactions")
    for result in matches:
        transaction = result.transaction
        print("")
        print(f"Transaction: {transaction.transaction_id}")
        print(f"Type: {transaction.native_type}")
        if transaction.classification.value == "unknown":
            print("Classification: unknown/unsupported")
        else:
            print(f"Classification: {transaction.classification.value.replace('_', ' ')}")
        print(f"Date: {transaction.transaction_date.isoformat()}")
        print(f"Amount: {dollars(transaction.amount.value, transaction.amount.currency)}")
        print(f"Order: {transaction.order_id or 'not provided'}")
        line_ids = ", ".join(line.order_line_item_id for line in transaction.order_lines)
        print(f"Order line: {line_ids or 'not provided'}")
        fee_types = sorted({fee for line in transaction.order_lines for fee in line.fee_types})
        if fee_types:
            print(f"eBay fee type: {', '.join(fee_types)}")
        sale_ids = ", ".join(sale.sale_id for sale in result.sales)
        print(f"Sale: {sale_ids or 'none'}")
        print(f"Match: {result.status.value.replace('_', ' ')}")

    counts = {status: 0 for status in FinanceMatchStatus}
    for result in matches:
        counts[result.status] += 1
    unknown = sum(transaction.classification.value == "unknown" for transaction in transactions)
    currencies = ", ".join(sorted({transaction.amount.currency for transaction in transactions}))
    print("")
    print(
        "Summary: "
        f"{len(matches)} transactions | {counts[FinanceMatchStatus.MATCHED]} matched | "
        f"{counts[FinanceMatchStatus.UNMATCHED]} unmatched | "
        f"{counts[FinanceMatchStatus.AMBIGUOUS]} ambiguous | "
        f"{counts[FinanceMatchStatus.NOT_ENOUGH_IDENTIFIERS]} not enough identifiers | "
        f"{unknown} unknown/unsupported | currencies: {currencies or 'none'}"
    )


def _print_finance_import(transactions: list[FinanceTransaction], store: InventoryStore) -> bool:
    results = import_finance_transactions(transactions, store)
    print("eBay Finances Accounting Import")
    for result in results:
        target = f" -> {result.sale.sale_id}" if result.sale else ""
        category = f" | {result.category}" if result.category else ""
        print(
            f"{result.transaction_id} | {result.status.value.replace('_', ' ')}{target}{category}"
        )
        if result.detail:
            print(f"  {result.detail}")
    counts = {status: 0 for status in FinanceImportStatus}
    for result in results:
        counts[result.status] += 1
    print("")
    print(f"examined: {len(transactions)}")
    print(f"imported: {counts[FinanceImportStatus.IMPORTED]}")
    print(f"already imported: {counts[FinanceImportStatus.ALREADY_IMPORTED]}")
    print(f"entered by hand: {counts[FinanceImportStatus.ENTERED_BY_HAND]}")
    print(f"unsupported: {counts[FinanceImportStatus.UNSUPPORTED]}")
    print(f"unmatched: {counts[FinanceImportStatus.UNMATCHED]}")
    print(f"ambiguous: {counts[FinanceImportStatus.AMBIGUOUS]}")
    print(f"insufficient identifiers: {counts[FinanceImportStatus.INSUFFICIENT_IDENTIFIERS]}")
    print(f"conflicts: {counts[FinanceImportStatus.CONFLICT]}")
    print(f"rejected: {counts[FinanceImportStatus.REJECTED]}")
    if counts[FinanceImportStatus.ENTERED_BY_HAND]:
        print("")
        print("Your own amounts stayed as they are. To count what eBay reports instead, remove")
        print("yours with sales remove-cost and import again. If both count, add the one from")
        print("eBay with sales add-cost.")
    return not any(
        result.status in {FinanceImportStatus.CONFLICT, FinanceImportStatus.REJECTED}
        for result in results
    )


def _parse_port(value: str) -> int:
    try:
        return web_lan.parse_port(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _parse_bind(value: str) -> str:
    try:
        return web_lan.parse_bind(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _parse_date(value: str) -> datetime:
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a date such as 2026-09-01") from exc
    return parsed.replace(tzinfo=timezone.utc)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _aware_utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _order_date_range(
    start: datetime | None,
    end: datetime | None,
    *,
    clock: Callable[[], datetime] = _utc_now,
) -> tuple[datetime, datetime]:
    current = _aware_utc(clock(), "Current time")
    safe_now = current - EBAY_NOW_SAFETY_MARGIN
    start_utc = _aware_utc(start, "Order start date") if start else None

    if end is None:
        inclusive_end = safe_now
    else:
        end_utc = _aware_utc(end, "Order end date")
        if end_utc.date() > current.date():
            raise ValueError("Order end date cannot be in the future")
        end_of_date = end_utc + timedelta(days=1, milliseconds=-1)
        # Only today's boundary represents "now" and needs clock-skew protection.
        inclusive_end = min(end_of_date, safe_now)

    start_utc = start_utc or (inclusive_end - timedelta(days=30))
    if start_utc >= inclusive_end:
        raise ValueError("Order start date must be before end date")
    return start_utc, inclusive_end


def _add_order_days(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--from",
        dest="start",
        type=_parse_date,
        help="first day (YYYY-MM-DD, default 30 days before the last)",
    )
    command.add_argument(
        "--to", dest="end", type=_parse_date, help="last day (YYYY-MM-DD, default today)"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = cli.Parser(description="Flipper resale analysis CLI")
    commands = parser.add_subparsers(dest="command")
    acquire = commands.add_parser(
        "acquire",
        help="record one listing of an exported feed as bought",
        description="Record one listing of an exported feed as bought, and keep what Flipper "
        "estimates it to be worth.",
    )
    acquire.add_argument(
        "--listing-id", required=True, help="ID of the listing in the feed, such as fb_101"
    )
    acquire.add_argument(
        "--feed",
        type=Path,
        default=DEFAULT_JSON_PATH,
        help="file that holds the listing (default: data/listings.json)",
    )
    acquire.add_argument(
        "--cost", type=exact_amount, required=True, help="what you paid in USD, in total"
    )
    acquire.add_argument(
        "--acquired-at",
        "--date",
        metavar="DATE",
        required=True,
        help="day you bought it (YYYY-MM-DD)",
    )
    acquire.add_argument("--source", help="where you bought it (default: where it was listed)")
    acquire.add_argument("--notes", default="", help="notes for yourself")
    acquire.add_argument("--database", default=None, help=argparse.SUPPRESS)
    deals = commands.add_parser("deals", help="analyze source-neutral deal economics")
    deal_commands = deals.add_subparsers(dest="deals_command", required=True)
    deal_analyze = deal_commands.add_parser(
        "analyze",
        help="work out one deal from numbers that you type",
        description="Work out one deal from numbers that you type. Nothing is looked up or stored. "
        "A cost that you leave out is not counted, and the answer names it.",
    )
    deal_analyze.add_argument("--title", required=True, help="what it is")
    deal_analyze.add_argument(
        "--source",
        choices=[source.value for source in SourceIdentity],
        required=True,
        help="where it is offered",
    )
    deal_analyze.add_argument(
        "--category",
        required=True,
        help=f"one of: {', '.join(category.slug for category in DealCategory)}",
    )
    deal_analyze.add_argument(
        "--currency", default="USD", help="three-letter code for every amount (default USD)"
    )
    deal_analyze.add_argument(
        "--base-price", type=exact_number, required=True, help="what the seller asks"
    )
    deal_analyze.add_argument(
        "--sold-comparable",
        action="append",
        type=exact_number,
        default=[],
        help="what a similar one sold for; repeat it for each price. The score needs at least one",
    )
    deal_analyze.add_argument(
        "--condition", help="its condition; the score is more certain when you know it"
    )
    for option, help_text in (
        ("--tax", "purchase tax on top of the price"),
        ("--inbound-shipping", "shipping to you"),
        ("--travel-cost", "what the trip to pick it up costs in all"),
        ("--other-acquisition-cost", "any other cost of buying it"),
        ("--expected-resale", "what you expect to sell it for; the profit is unknown without it"),
        ("--selling-fees", "what the marketplace will charge you"),
        ("--outbound-shipping", "what shipping it to the buyer will cost you"),
        ("--other-selling-cost", "any other cost of selling it"),
    ):
        deal_analyze.add_argument(option, type=exact_number, help=help_text)
    deal_analyze.add_argument(
        "--travel-minutes",
        type=whole_number,
        dest="round_trip_minutes",
        help="minutes there and back; they are only shown",
    )
    deal_analyze.add_argument(
        "--minimum-sale-days",
        type=whole_number,
        help="fewest days until it sells, together with --maximum-sale-days",
    )
    deal_analyze.add_argument(
        "--maximum-sale-days",
        type=whole_number,
        help="most days until it sells; both together give a profit per day",
    )
    trip = deal_analyze.add_argument_group(
        "the trip in parts", "Name all four in place of --travel-cost."
    )
    for option, name, help_text in (
        ("--one-way-distance", "one_way_miles", "miles to the seller, one way"),
        ("--vehicle-mpg", "vehicle_mpg", "miles your vehicle drives on a gallon"),
        ("--gas-price", "gas_price", "price of a gallon"),
        ("--additional-travel-cost", "additional_travel_cost", "tolls and parking, 0 for none"),
    ):
        trip.add_argument(option, type=exact_number, dest=name, help=help_text)
    ebay = commands.add_parser("ebay", help="eBay seller integration")
    ebay_commands = ebay.add_subparsers(dest="ebay_command", required=True)
    ebay_commands.add_parser("connect", help="authorize a seller account")
    ebay_commands.add_parser("disconnect", help="remove local seller authorization")
    orders = ebay_commands.add_parser("orders", help="show recent seller orders")
    _add_order_days(orders)
    reconcile = ebay_commands.add_parser(
        "reconcile", help="match seller order lines to local inventory"
    )
    _add_order_days(reconcile)
    reconcile.add_argument("--database", default=None, help=argparse.SUPPRESS)
    import_sales = ebay_commands.add_parser(
        "import-sales", help="persist deterministically matched order lines as sales"
    )
    _add_order_days(import_sales)
    import_sales.add_argument("--database", default=None, help=argparse.SUPPRESS)
    finances = ebay_commands.add_parser(
        "finances", help="show read-only seller financial transactions"
    )
    _add_order_days(finances)
    finances.add_argument("--database", default=None, help=argparse.SUPPRESS)
    import_finances = ebay_commands.add_parser(
        "import-finances", help="import supported matched Finances costs into local sales"
    )
    _add_order_days(import_finances)
    import_finances.add_argument("--database", default=None, help=argparse.SUPPRESS)
    listings = ebay_commands.add_parser(
        "listings", help="show active seller listings and local reconciliation"
    )
    listings.add_argument("--database", default=None, help=argparse.SUPPRESS)
    sync_listings = ebay_commands.add_parser(
        "sync-listings", help="explicitly sync safe matched listings to local inventory"
    )
    sync_listings.add_argument("--database", default=None, help=argparse.SUPPRESS)
    import_listing = ebay_commands.add_parser(
        "import-listing", help="adopt one missing-local listing; unknown history may be omitted"
    )
    import_listing.add_argument("sku")
    import_listing.add_argument("--source", help="where you bought it, if known")
    import_listing.add_argument(
        "--acquired-at",
        "--date",
        metavar="DATE",
        help="day you bought it (YYYY-MM-DD), if known",
    )
    import_listing.add_argument(
        "--cost", type=exact_amount, help="what you paid in USD, in total, if known"
    )
    import_listing.add_argument("--database", default=None, help=argparse.SUPPRESS)
    inventory = commands.add_parser("inventory", help="manage local inventory")
    inventory.add_argument("--database", default=None, help=argparse.SUPPRESS)
    inventory.add_argument("--attachment-root", help=argparse.SUPPRESS)
    inventory_commands = inventory.add_subparsers(dest="inventory_command", required=True)
    cli.add_new_item_command(inventory_commands)
    inventory_commands.add_parser("list", help="list inventory")
    show = inventory_commands.add_parser("show", help="show one inventory record")
    show.add_argument("inventory_id")
    update = inventory_commands.add_parser(
        "update",
        help="correct what is recorded about an item",
        description="Correct what is recorded about an item. What you do not name stays as it is. "
        "An empty answer, such as --notes=, clears the notes or what is said about a listing.",
    )
    update.add_argument("inventory_id")
    update.add_argument("--title", help="what it is")
    update.add_argument("--source", help="where you bought it, or unknown")
    update.add_argument(
        "--acquired-at",
        "--date",
        metavar="DATE",
        help="day you bought it (YYYY-MM-DD), or unknown",
    )
    update.add_argument(
        "--cost",
        dest="acquisition_cost",
        type=exact_amount,
        help="the price you paid in USD. Tax and shipping that are recorded stay",
    )
    update.add_argument("--quantity", type=whole_number, help="how many of them")
    update.add_argument("--notes", help="notes for yourself, in place of those there are")
    cli.add_listing_link_options(update)
    status = inventory_commands.add_parser("status", help="transition inventory lifecycle status")
    status.add_argument("inventory_id")
    status.add_argument("status", choices=VALID_STATUSES)
    attach = inventory_commands.add_parser("attach", help="import a local attachment")
    attach.add_argument("inventory_id")
    attach.add_argument("source")
    attach.add_argument(
        "--category",
        choices=ATTACHMENT_CATEGORIES,
        help="what it is (default: product_photo for a picture, other for a PDF)",
    )
    attachments = inventory_commands.add_parser(
        "attachments", help="list attachments for one inventory item"
    )
    attachments.add_argument("inventory_id")
    remove_attachment = inventory_commands.add_parser(
        "remove-attachment", help="remove one attachment by durable ID"
    )
    remove_attachment.add_argument("inventory_id")
    remove_attachment.add_argument("attachment_id")
    valuation = inventory_commands.add_parser(
        "valuation", help="show immutable valuation snapshots for one inventory item"
    )
    valuation.add_argument("inventory_id")
    attach_valuation = inventory_commands.add_parser(
        "attach-valuation",
        help="keep an estimate with an item, as acquire does",
        description="Keep an estimate with an item, as acquire does. It cannot be changed later. "
        "The first one of an item is what reports valuation compares with its sale.",
    )
    attach_valuation.add_argument("inventory_id")
    attach_valuation.add_argument(
        "--analyzed-at", type=_parse_date, help="day of the estimate (YYYY-MM-DD, default now)"
    )
    attach_valuation.add_argument(
        "--currency", default="USD", help="three-letter code for every amount (default USD)"
    )
    for option, help_text in (
        ("--market-value", "what it is worth"),
        ("--estimated-resale", "what you expect to sell it for"),
        ("--asking-price", "what the seller asked"),
        ("--ideal-buy-price", "what it should cost to be a good buy"),
        ("--estimated-profit", "what you expect to sell it for, less the asking price"),
    ):
        attach_valuation.add_argument(option, type=exact_number, required=True, help=help_text)
    attach_valuation.add_argument(
        "--estimated-roi",
        type=exact_number,
        help="that profit as a fraction of the asking price, so 0.15 for 15 percent (default: "
        "unknown)",
    )
    attach_valuation.add_argument(
        "--deal-score",
        type=whole_number,
        required=True,
        help="a whole number from 0 to 100, like that of the analysis of a feed",
    )
    attach_valuation.add_argument(
        "--pricing-method",
        default="component-estimator",
        help="how it was estimated (default component-estimator, which is the analysis of a feed)",
    )
    cli.add_commands(commands, inventory_commands)
    auth = commands.add_parser(
        "auth", help="generate web sign-in configuration values (never stored by Flipper)"
    )
    auth_commands = auth.add_subparsers(dest="auth_command", required=True)
    auth_commands.add_parser(
        "hash-password",
        help="prompt for the owner password without echo and print FLIPPER_PASSWORD_HASH",
    )
    auth_commands.add_parser(
        "session-secret", help="print a new random FLIPPER_SESSION_SECRET value"
    )
    web = commands.add_parser("web", help="serve the web app beyond this computer")
    web_commands = web.add_subparsers(dest="web_command", required=True)
    web_lan_parser = web_commands.add_parser(
        "lan",
        help="serve Flipper to a phone on this trusted private network (sign-in required)",
        description=(
            "Expose Flipper to devices on this computer's private network over plain HTTP. "
            "Requires FLIPPER_PASSWORD_HASH. Not for public Wi-Fi, port forwarding, or the "
            "Internet. Ordinary `uvicorn web.app:app` stays on this computer only."
        ),
    )
    web_lan_parser.add_argument(
        "--port",
        type=_parse_port,
        default=web_lan.DEFAULT_PORT,
        help=f"TCP port (default {web_lan.DEFAULT_PORT})",
    )
    web_lan_parser.add_argument(
        "--bind",
        type=_parse_bind,
        default=web_lan.ALL_INTERFACES,
        help="one private IPv4 address of this computer to listen on (default: all interfaces)",
    )
    backup = commands.add_parser(
        "backup", help="create, verify, and restore local database + attachment backups"
    )
    backup.add_argument("--database", default=None, help=argparse.SUPPRESS)
    backup.add_argument("--attachment-root", help=argparse.SUPPRESS)
    backup_commands = backup.add_subparsers(dest="backup_command", required=True)
    backup_create = backup_commands.add_parser(
        "create", help="capture a verified backup of the configured database and attachments"
    )
    backup_create.add_argument(
        "--output-dir",
        required=True,
        help="directory to hold the new backup; must be outside the data being backed up",
    )
    backup_create.add_argument("--name", help="backup directory name (default: timestamped)")
    backup_verify = backup_commands.add_parser(
        "verify", help="independently verify a backup without the source database"
    )
    backup_verify.add_argument("backup_path", help="backup directory")
    backup_restore = backup_commands.add_parser(
        "restore", help="restore a verified backup into a new directory"
    )
    backup_restore.add_argument("backup_path", help="backup directory")
    backup_restore.add_argument(
        "--destination", required=True, help="new directory to create (must not exist)"
    )
    backup_verify_restore = backup_commands.add_parser(
        "verify-restore", help="prove a restored directory is equivalent to its backup"
    )
    backup_verify_restore.add_argument("backup_path", help="backup directory")
    backup_verify_restore.add_argument("restored_path", help="restored data directory")
    backup_fingerprint = backup_commands.add_parser(
        "fingerprint", help="print the read-only logical fingerprint of a database"
    )
    backup_fingerprint.add_argument(
        "database_path", nargs="?", help="database file (default: configured database)"
    )
    demo_cli.add_commands(commands)
    return parser


def run_deals_command(args: argparse.Namespace) -> int:
    """Print ephemeral generalized economics without writing inventory."""
    try:
        category = normalize_category(args.category)
        if (args.minimum_sale_days is None) != (args.maximum_sale_days is None):
            raise ValueError("minimum and maximum sale days must be supplied together")
        time_to_sale = (
            TimeToSale(args.minimum_sale_days, args.maximum_sale_days, "manual CLI input")
            if args.minimum_sale_days is not None
            else None
        )

        user_assumption = EvidenceProvenance(ProvenanceKind.USER_ASSUMPTION, "User assumption")

        def estimate(value: Decimal | None, *, unknown: bool = False) -> CostComponent:
            if value is not None:
                return CostComponent.estimated(value, args.currency, provenance=user_assumption)
            return CostComponent.unknown() if unknown else CostComponent.not_applicable()

        component_trip_supplied = any(
            value is not None
            for value in (
                args.one_way_miles,
                args.vehicle_mpg,
                args.gas_price,
                args.additional_travel_cost,
            )
        )
        if args.travel_cost is not None and component_trip_supplied:
            raise ValueError("--travel-cost cannot be combined with component trip assumptions")
        trip = None
        if component_trip_supplied or args.round_trip_minutes is not None:
            trip = trip_from_values(
                currency=args.currency,
                one_way_miles=args.one_way_miles,
                vehicle_mpg=args.vehicle_mpg,
                gas_price_per_gallon=args.gas_price,
                additional_travel_cost=args.additional_travel_cost,
                round_trip_minutes=args.round_trip_minutes,
            )
        travel_cost = (
            trip.total_travel_cost
            if trip is not None and component_trip_supplied
            else estimate(args.travel_cost)
        )

        economics = calculate_economics(
            base_price=DealMoney(args.base_price, args.currency),
            acquisition_tax=estimate(args.tax),
            inbound_shipping=estimate(args.inbound_shipping),
            pickup_travel_cost=travel_cost,
            other_acquisition_cost=estimate(args.other_acquisition_cost),
            expected_resale=estimate(args.expected_resale, unknown=True),
            selling_fees=estimate(args.selling_fees),
            outbound_shipping=estimate(args.outbound_shipping),
            other_selling_cost=estimate(args.other_selling_cost),
            time_to_sale=time_to_sale,
        )
        comparable_evidence = ComparableEvidenceSet(
            tuple(
                Comparable(
                    evidence_type=ComparableType.SOLD,
                    source="CLI user research",
                    price=DealMoney(amount, args.currency),
                    observed_date=date.today(),
                    condition=ComparableCondition.UNKNOWN,
                )
                for amount in args.sold_comparable
            ),
            as_of=date.today(),
        )
        deal_score = calculate_deal_score(
            asking_price=DealMoney(args.base_price, args.currency),
            economics=economics,
            evidence=comparable_evidence,
            condition_known=bool(args.condition),
        )
        print(f"{args.title} | {category.label} | {args.source}")
        print(f"Economics state: {economics.state.value.replace('_', ' ')}")
        for label, value in (
            ("Landed acquisition cost", economics.landed_cost),
            ("Expected net proceeds", economics.expected_net_proceeds),
            ("Expected net profit", economics.expected_net_profit),
            ("Capital tied up", economics.capital_tied_up),
        ):
            print(f"{label}: {_format_deal_money(value)}")
        print(f"Expected ROI: {_roi_text(economics)}")
        left_out = [
            name
            for name, value in (
                ("purchase tax", args.tax),
                ("shipping to you", args.inbound_shipping),
                ("travel", trip if component_trip_supplied else args.travel_cost),
                ("other costs of buying", args.other_acquisition_cost),
                ("selling fees", args.selling_fees),
                ("shipping to the buyer", args.outbound_shipping),
                ("other costs of selling", args.other_selling_cost),
            )
            if value is None
        ]
        if left_out:
            print_wrapped(f"Not counted, because you did not name it: {', '.join(left_out)}")
        if deal_score.available:
            print(
                f"Deal Score: {deal_score.value} / 10 | {deal_score.label} | "
                f"Confidence: {deal_score.confidence.value}"
            )
            for component in deal_score.components:
                text = f"{component.name}: {component.effect}. {component.explanation}"
                print_wrapped(text, indent="  ")
        else:
            print("Deal Score: Unavailable")
            for reason in deal_score.unavailable_reasons:
                print(f"  Reason: {reason}")
        if trip:
            miles, gallons = trip.round_trip_miles, trip.estimated_gallons
            print(f"Round-trip mileage: {'unknown' if miles is None else f'{miles:,.1f} miles'}")
            used = "unknown" if gallons is None else f"{gallons:,.2f} gallons"
            print(f"Estimated fuel used: {used}")
            print(f"Estimated fuel cost: {_format_deal_money(trip.estimated_fuel_cost)}")
            print(f"Total modeled travel cost: {_format_deal_money(trip.total_travel_cost.money)}")
            if trip.assumptions.round_trip_minutes is not None:
                print(f"Round-trip travel time: {trip.assumptions.round_trip_minutes} minutes")
            for missing in trip.missing_inputs:
                print(f"Trip input needed: {missing}")
        if time_to_sale:
            print(f"Time to sale: {time_to_sale.minimum_days}-{time_to_sale.maximum_days} days")
        if economics.profit_velocity:
            velocity = economics.profit_velocity
            print(
                "Expected profit/day: "
                f"{_format_deal_money(velocity.conservative_profit_per_day)} to "
                f"{_format_deal_money(velocity.optimistic_profit_per_day)}"
            )
        for reason in economics.unavailable_reasons:
            print(f"Unavailable: {reason}")
        return 0
    except (TypeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def _roi_text(economics: DealEconomics) -> str:
    if economics.roi is not None:
        return percent(economics.roi)
    if economics.roi_state is RoiState.UNAVAILABLE:
        return "unknown"
    return "no meaningful return, because it cost nothing"


def _format_deal_money(value: DealMoney | None) -> str:
    if value is None:
        return "unknown"
    # Adding zero turns the -0.00 of a rounded amount into 0.00.
    return dollars(value.amount.quantize(Decimal("0.01")) + 0, value.currency)


def run_acquisition_command(args: argparse.Namespace) -> int:
    """Analyze one selected exported listing and explicitly record its acquisition."""
    try:
        matches = [
            listing
            for listing in fetch_listings(args.feed)
            if listing.listing_id == args.listing_id
        ]
        if not matches:
            raise ValueError(f"listing {args.listing_id} was not found in {args.feed}")
        if len(matches) != 1:
            raise ValueError(f"listing ID {args.listing_id} is not unique in {args.feed}")
        analysis = analyze_listing(matches[0], **_home())
        record = acquire_from_analysis(
            InventoryStore(args.database),
            analysis,
            acquisition_cost=args.cost,
            acquired_at=args.acquired_at,
            acquisition_source=args.source,
            notes=args.notes,
        )
        print(f"Acquired {record.inventory_id}: {record.title}")
        print(f"Actual acquisition cost: {dollars(record.acquisition_cost)}")
        print("Baseline valuation attached from the selected analysis.")
        return 0
    except (
        ValueError,
        InventoryValidationError,
        ValuationValidationError,
        RuntimeError,
        sqlite3.Error,
        OSError,
    ) as exc:
        cli.print_error(exc, args.database)
        return 1


def run_inventory_command(args: argparse.Namespace) -> int:
    store = InventoryStore(args.database)
    attachment_service = AttachmentService(store, args.attachment_root)
    try:
        if args.inventory_command == "list":
            records = store.list()
            if not records:
                print("No inventory items found.")
                return 0
            for record in records:
                print(
                    f"{record.inventory_id} | {record.status} | qty {record.quantity} | "
                    f"{item_cost(record.cost_basis)} | {record.title}"
                )
            return 0

        if args.inventory_command == "update":
            fields = {
                "title": args.title,
                "source": None if args.source is None else typed(args.source),
                "acquired_at": None if args.acquired_at is None else typed(args.acquired_at),
                "quantity": None if args.quantity is None else str(args.quantity),
                "notes": args.notes,
                "marketplace": args.marketplace,
                "marketplace_item_id": args.marketplace_item_id,
                "marketplace_sku": args.marketplace_sku,
            }
            if args.acquisition_cost is None and set(fields.values()) == {None}:
                raise InventoryValidationError(NOTHING_TO_CHANGE)
            item = store.get(args.inventory_id)
            changes = parse_item_changes(fields, item, now=store.now())
            if args.acquisition_cost is not None:
                changes["acquisition_cost"] = args.acquisition_cost
            record = store.update(item.inventory_id, **changes)
            print(f"Updated inventory item {record.inventory_id}")
            print(
                f"{record.status} | qty {record.quantity} | "
                f"{item_cost(record.cost_basis)} | {record.title}"
            )
            return 0

        if args.inventory_command == "status":
            record = store.transition_status(args.inventory_id, args.status)
            print(f"Inventory item {record.inventory_id}: {record.status}")
            print_listed_nowhere(store, record.inventory_id)
            print_without_a_sale(record, load_item_sales(store, record))
            return 0

        if args.inventory_command == "attach":
            attachment = attachment_service.add(
                args.inventory_id, args.source, category=args.category
            )
            print(f"Attached {attachment.attachment_id} to {attachment.inventory_id}")
            print(
                f"{attachment.category} | {attachment.original_filename} | "
                f"{attachment.media_type} | {attachment.byte_size} bytes"
            )
            return 0

        if args.inventory_command == "attachments":
            attachments = attachment_service.list(args.inventory_id)
            if not attachments:
                print(f"No attachments found for {args.inventory_id.upper()}.")
                return 0
            for attachment in attachments:
                print(
                    f"{attachment.attachment_id} | {attachment.category} | "
                    f"{attachment.original_filename} | {attachment.media_type} | "
                    f"{attachment.byte_size} bytes | {moment(attachment.created_at)}"
                )
            return 0

        if args.inventory_command == "remove-attachment":
            attachment = attachment_service.remove(args.inventory_id, args.attachment_id)
            print(f"Removed attachment {attachment.attachment_id} from {attachment.inventory_id}")
            return 0

        if args.inventory_command == "attach-valuation":
            if args.analyzed_at is not None:
                parse_day(args.analyzed_at.date(), "day of the estimate", now=store.now())
            snapshot = store.add_valuation_snapshot(
                args.inventory_id,
                analyzed_at=args.analyzed_at or _utc_now(),
                currency=args.currency,
                estimated_market_value=args.market_value,
                expected_resale_value=args.estimated_resale,
                asking_price=args.asking_price,
                ideal_buy_price=args.ideal_buy_price,
                estimated_gross_profit=args.estimated_profit,
                estimated_roi=args.estimated_roi,
                deal_score=args.deal_score,
                pricing_method=args.pricing_method,
            )
            kind = "baseline" if snapshot.is_baseline else "additional"
            print(f"Attached {kind} valuation to {snapshot.inventory_id}")
            return 0

        if args.inventory_command == "valuation":
            snapshots = store.list_valuation_snapshots(args.inventory_id)
            if not snapshots:
                print(f"No valuation snapshots found for {args.inventory_id.upper()}.")
                return 0
            for snapshot in snapshots:
                label = "baseline" if snapshot.is_baseline else "additional"
                print(f"{snapshot.inventory_id} | {label} | {snapshot.analyzed_at}")
                resale = dollars(snapshot.expected_resale_value, snapshot.currency)
                profit = dollars(snapshot.estimated_gross_profit, snapshot.currency)
                print(
                    f"  estimated resale: {resale} | estimated gross profit: {profit} | "
                    f"deal score: {snapshot.deal_score}"
                )
                print(f"  pricing method: {snapshot.pricing_method or 'unavailable'}")
            return 0

        record = store.get(args.inventory_id)
        print(f"{record.inventory_id}: {record.title}")
        print("Acquisition")
        print(f"  Source: {record.source or 'unknown'}")
        print(f"  Date: {record.acquired_at or 'unknown'}")
        print(f"  Purchase price: {dollars(record.acquisition_cost)}")
        print(f"  Quantity: {record.quantity}")
        print(f"  Status: {record.status}")
        print(f"  Listed on: {(record.listed_at or 'none')[:10]}")
        print(f"  Sold on: {(record.sold_at or 'none')[:10]}")
        print(f"  Notes: {record.notes or 'none'}")
        print("Marketplace linkage")
        print(f"  Marketplace: {record.marketplace or 'none'}")
        on_ebay = record.marketplace_item_id and (record.marketplace or "").casefold() == "ebay"
        origin = " (bought there)" if on_ebay and not record.ebay_listing_id else ""
        print(f"  Listing/item ID: {record.marketplace_item_id or 'none'}{origin}")
        print(f"  SKU/custom label: {record.marketplace_sku or 'none'}")
        cli.print_known(store, record)
        return 0
    except (
        InventoryValidationError,
        InventoryNotFoundError,
        AttachmentValidationError,
        AttachmentNotFoundError,
        ValuationValidationError,
        RuntimeError,
        sqlite3.Error,
        OSError,
    ) as exc:
        cli.print_error(exc, args.database)
        return 1


def run_ebay_command(args: argparse.Namespace) -> int:
    try:
        oauth = _seller_oauth()
        if args.ebay_command == "connect":
            state = oauth.new_state()
            url = oauth.authorization_url(state)
            print("Open this URL to authorize Flipper with eBay:")
            print(url)
            webbrowser.open(url)
            redirected_url = getpass(
                "Paste the full URL eBay redirected you to (input hidden): "
            ).strip()
            code = oauth.parse_redirect(redirected_url, state)
            oauth.exchange_code(code)
            print(
                "eBay seller account connected. "
                "Refresh token stored in the configured credential store."
            )
            return 0
        if args.ebay_command == "disconnect":
            if oauth.disconnect():
                print("Local eBay seller authorization removed.")
            else:
                print("No local eBay seller authorization was stored.")
            return 0

        if args.ebay_command in {"listings", "sync-listings", "import-listing"}:
            listings = ActiveListingsClient(oauth).get_active_listings()
            store = InventoryStore(args.database)
            results = reconcile_listings(store, listings)
            if args.ebay_command == "listings":
                print("SKU | Item ID | Price | Qty | State | Title")
                for result in results:
                    listing = result.listing
                    price = _format_money(listing.asking_price)
                    quantity = (
                        listing.quantity_available
                        if listing.quantity_available is not None
                        else "-"
                    )
                    print(
                        f"{listing.sku or '-'} | {listing.item_id} | {price} | "
                        f"{quantity} | {result.state.value} | {listing.title}"
                    )
                    if result.reason:
                        print_wrapped(result.reason, indent="  ", hanging="")
                counts = summarize_listings(results)
                print(
                    f"Summary: total={len(results)} "
                    f"matched={counts[ListingReconciliationState.MATCHED]} "
                    f"missing_local={counts[ListingReconciliationState.MISSING_LOCAL]} "
                    f"missing_sku={counts[ListingReconciliationState.MISSING_SKU]} "
                    f"invalid_sku={counts[ListingReconciliationState.INVALID_SKU]} "
                    f"conflicts={counts[ListingReconciliationState.CONFLICT]}"
                )
                return 0
            if args.ebay_command == "sync-listings":
                summary = sync_listings(store, results)
                print(
                    f"Synchronized {summary.updated} local item(s); "
                    f"{summary.conflicts} conflict(s) require "
                    "review; eBay was not modified."
                )
                return 0
            sku = args.sku.strip()
            matches = [result for result in results if result.listing.sku == sku]
            if len(matches) != 1:
                raise ValueError("listing cannot be imported safely; inspect 'ebay listings'")
            record, created = import_listing(
                store,
                results,
                item_id=matches[0].listing.item_id,
                sku=sku,
                source=args.source,
                acquired_at=args.acquired_at,
                acquisition_cost=args.cost,
            )
            print(
                f"{'Imported' if created else 'Already imported'} {record.inventory_id}; "
                "eBay was not modified."
            )
            return 0

        start, end = _order_date_range(args.start, args.end)
        if args.ebay_command in {"finances", "import-finances"}:
            if end - start > timedelta(days=1096):
                raise SellerOAuthError("Finance date range cannot exceed eBay's 36-month window")
            transactions = FinancesClient(oauth).get_transactions(start, end)
            store = InventoryStore(args.database)
            if args.ebay_command == "finances":
                _print_finances(transactions, store.list_sales())
            elif not _print_finance_import(transactions, store):
                return 1
            return 0
        if end - start > timedelta(days=730):
            raise SellerOAuthError("Order date range cannot exceed eBay's two-year history window")
        orders = FulfillmentClient(oauth).get_orders(start, end)
        if args.ebay_command == "reconcile":
            _print_reconciliation(orders, InventoryStore(args.database).list())
        elif args.ebay_command == "import-sales":
            if not _print_sale_import(orders, InventoryStore(args.database)):
                return 1
        else:
            _print_orders(orders)
        return 0
    except (
        SellerOAuthError,
        FulfillmentApiError,
        FinancesApiError,
        ActiveListingsApiError,
        ValueError,
        RuntimeError,
        sqlite3.Error,
        OSError,
    ) as exc:
        cli.print_error(exc, getattr(args, "database", None))
        return 1


_VERIFY_EXIT_CODES = {
    BackupStatus.VALID: 0,
    BackupStatus.INVALID: 1,
    BackupStatus.UNSUPPORTED_FORMAT: 3,
    BackupStatus.NEWER_SCHEMA: 4,
}


def _print_verification(result, label: str) -> int:
    if result.ok:
        manifest = result.manifest
        print(f"{label}: valid")
        print(f"  Schema version: v{manifest['flipper_schema_version']}")
        print(f"  Logical fingerprint: {manifest['logical_fingerprint']['sha256']}")
        print(f"  Attachments: {manifest['attachments']['count']}")
    else:
        print(f"{label}: {result.status.value}")
        for problem in result.problems:
            print(f"  - {problem}")
    return _VERIFY_EXIT_CODES[result.status]


def _read_new_password() -> str:
    """Prompt twice without echo; refuse to run where the terminal would echo the password."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        password = getpass("New Flipper owner password: ")
        confirmation = getpass("Confirm owner password: ")
    if password != confirmation:
        raise PasswordPolicyError("passwords do not match")
    return password


def run_auth_command(args: argparse.Namespace) -> int:
    """Print configuration values for the host environment; nothing is written or logged."""
    if args.auth_command == "session-secret":
        print(secrets.token_urlsafe(48))
        return 0
    try:
        encoded = hash_password(_read_new_password())
    except GetPassWarning:
        print(
            "Error: an interactive terminal is required so the password is not echoed",
            file=sys.stderr,
        )
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nError: password entry was cancelled", file=sys.stderr)
        return 1
    except PasswordPolicyError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(encoded)
    return 0


def run_web_command(args: argparse.Namespace) -> int:
    """Serve on the private network; storage resolves exactly as the web app resolves it."""
    try:
        web_lan.serve(args.port, args.bind)
    except web_lan.LanStartupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


def run_backup_command(args: argparse.Namespace) -> int:
    """Backups never migrate, repoint, or modify the configured authoritative database."""
    try:
        if args.backup_command == "create":
            result = create_backup(
                args.database,
                args.output_dir,
                attachment_root=args.attachment_root,
                name=args.name,
            )
            manifest = result.manifest
            print(f"Created verified backup: {result.path}")
            print(f"  Schema version: v{manifest['flipper_schema_version']}")
            print(f"  Logical fingerprint: {manifest['logical_fingerprint']['sha256']}")
            counters = manifest["counters"]
            print(
                f"  Counters: Q {counters['q_number']} | S {counters['s_number']} | "
                f"C {counters['c_number']}"
            )
            attachments = manifest["attachments"]
            print(f"  Attachments: {attachments['count']} ({attachments['total_bytes']} bytes)")
            print("  Credentials and secrets: excluded")
            if result.unreferenced_files:
                print(
                    f"  Not backed up: {len(result.unreferenced_files)} file(s) in the attachment "
                    "directory that the database does not reference (left untouched):"
                )
                for name in result.unreferenced_files:
                    print(f"    {name}")
            return 0
        if args.backup_command == "verify":
            return _print_verification(verify_backup(args.backup_path), "Backup")
        if args.backup_command == "verify-restore":
            result = verify_restored(args.backup_path, args.restored_path)
            code = _print_verification(result, "Restored data")
            if result.ok:
                print("Restored data is logically equivalent to the backup.")
            return code
        if args.backup_command == "restore":
            result = restore_backup(
                args.backup_path,
                args.destination,
                active_database=args.database,
                active_attachment_root=args.attachment_root,
            )
            manifest = result.manifest
            print(f"Restored backup into new directory: {result.destination}")
            print(f"  Logical fingerprint verified: {manifest['logical_fingerprint']['sha256']}")
            print(f"  Attachments verified: {manifest['attachments']['count']}")
            if is_demo_backup(args.backup_path, manifest):
                print(
                    "  These are the example records of a demo, not your own. Leave your settings "
                    "as they are."
                )
            else:
                print(
                    "  Flipper configuration was not changed; point FLIPPER_DATA_DIR at this "
                    "directory only when you intend it to become the single authoritative copy."
                )
            return 0
        state = database_state(args.database_path or args.database)
        print(f"Logical fingerprint ({FINGERPRINT_ALGORITHM}): {state.fingerprint}")
        print(f"  Schema version: v{state.schema_version}")
        counters = state.counters
        print(
            f"  Counters: Q {counters['q_number']} | S {counters['s_number']} | "
            f"C {counters['c_number']}"
        )
        for table, count in sorted(state.table_row_counts.items()):
            print(f"  {table}: {count}")
        return 0
    except (BackupError, RestoreError, ValueError, OSError, sqlite3.Error) as exc:
        cli.print_error(exc, getattr(args, "database_path", None) or args.database)
        return 1


def _resolve_storage_arguments(args: argparse.Namespace) -> None:
    """Fill unset storage flags from shared configuration; explicit flags always win.

    Without configuration the database remains the working-directory-relative
    ``data/flipper_inventory.db`` and attachments remain beside it.
    """
    if not hasattr(args, "database") and not hasattr(args, "attachment_root"):
        return
    storage = resolve_storage()
    if getattr(args, "database", "") is None:
        args.database = str(storage.inventory_database)
    if getattr(args, "attachment_root", "") is None and storage.attachment_root is not None:
        args.attachment_root = str(storage.attachment_root)


def main(argv: list[str] | None = None) -> int:
    _keep_every_character()
    load_dotenv()
    args = build_parser().parse_args(argv)
    try:
        cli.check_numbers(args)
        _resolve_storage_arguments(args)
    except (InventoryValidationError, StorageConfigurationError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    database = getattr(args, "database", None)
    existed = database is None or os.path.exists(database)
    try:
        return _run_command(args)
    finally:
        if not existed and os.path.exists(database):
            _name_new_database(database)


def _keep_every_character() -> None:
    """Write what goes into a file or to another program in UTF-8.

    Windows would use an old encoding there, which has no place for most characters. A console and
    an encoding that the owner chose stay as they are. A character that cannot be shown must not end
    a command after its record was stored, which would look as if nothing had happened.
    """
    chosen = os.environ.get("PYTHONIOENCODING") or os.environ.get("PYTHONUTF8")
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            encoding = None if chosen or stream.isatty() else "utf-8"
            stream.reconfigure(encoding=encoding, errors="backslashreplace")


def _name_new_database(database: str) -> None:
    """Say which database a command has just created, also when it failed after that.

    Without any setting, every folder in which a command runs has a database of its own. Nothing
    else would show the owner that this one is not the one with their records.
    """
    print(f"Created a new database: {os.path.abspath(database)}", file=sys.stderr)
    if database == str(resolve_storage({}).inventory_database):
        print(
            "If you already have records, run your commands in the Flipper folder to see them.",
            file=sys.stderr,
        )


def _run_command(args: argparse.Namespace) -> int:
    if hasattr(args, "handler"):
        return args.handler(args)
    if args.command == "acquire":
        return run_acquisition_command(args)
    if args.command == "deals":
        return run_deals_command(args)
    if args.command == "ebay":
        return run_ebay_command(args)
    if args.command == "inventory":
        return run_inventory_command(args)
    if args.command == "backup":
        return run_backup_command(args)
    if args.command == "auth":
        return run_auth_command(args)
    if args.command == "web":
        return run_web_command(args)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
