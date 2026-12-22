"""Main entry point for Flipper."""

import argparse
import os
import secrets
import sqlite3
import sys
import tempfile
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
    restore_backup,
    verify_backup,
    verify_restored,
)
from cli.common import (
    NOTHING_TO_CHANGE,
    counted,
    dollars,
    exact_number,
    item_cost,
    percent,
    print_wrapped,
    typed,
    whole_number,
)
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
from inventory.attachments import AttachmentService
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
from reports.csv_export import EXPORTS
from reports.estimates import valuation_accuracy_report
from reports.service import (
    build_summary_report,
    inventory_report,
    load_sales_report,
)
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
    counts = {status: 0 for status in SaleImportStatus}
    for result in results:
        counts[result.status] += 1
    print("")
    print(
        "Summary: "
        f"{len(results)} examined | {counts[SaleImportStatus.IMPORTED]} imported | "
        f"{counts[SaleImportStatus.ALREADY_IMPORTED]} already imported | "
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
    print(f"unsupported: {counts[FinanceImportStatus.UNSUPPORTED]}")
    print(f"unmatched: {counts[FinanceImportStatus.UNMATCHED]}")
    print(f"ambiguous: {counts[FinanceImportStatus.AMBIGUOUS]}")
    print(f"insufficient identifiers: {counts[FinanceImportStatus.INSUFFICIENT_IDENTIFIERS]}")
    print(f"conflicts: {counts[FinanceImportStatus.CONFLICT]}")
    print(f"rejected: {counts[FinanceImportStatus.REJECTED]}")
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


def build_parser() -> argparse.ArgumentParser:
    parser = cli.Parser(description="Flipper resale analysis CLI")
    commands = parser.add_subparsers(dest="command")
    acquire = commands.add_parser(
        "acquire", help="explicitly analyze and record one exported listing as acquired"
    )
    acquire.add_argument("--listing-id", required=True)
    acquire.add_argument("--feed", type=Path, default=DEFAULT_JSON_PATH)
    acquire.add_argument(
        "--cost", type=exact_number, required=True, help="actual acquisition cost in USD"
    )
    acquire.add_argument(
        "--acquired-at", required=True, help="actual acquisition date (YYYY-MM-DD)"
    )
    acquire.add_argument("--source", help="actual acquisition source; defaults to listing source")
    acquire.add_argument("--notes", default="")
    acquire.add_argument("--database", default=None, help=argparse.SUPPRESS)
    deals = commands.add_parser("deals", help="analyze source-neutral deal economics")
    deal_commands = deals.add_subparsers(dest="deals_command", required=True)
    deal_analyze = deal_commands.add_parser(
        "analyze", help="analyze one explicitly supplied synthetic or manual opportunity"
    )
    deal_analyze.add_argument("--title", required=True)
    deal_analyze.add_argument(
        "--source", choices=[source.value for source in SourceIdentity], required=True
    )
    deal_analyze.add_argument(
        "--category",
        required=True,
        help=f"one of: {', '.join(category.slug for category in DealCategory)}",
    )
    deal_analyze.add_argument("--currency", default="USD")
    deal_analyze.add_argument("--base-price", type=exact_number, required=True)
    deal_analyze.add_argument(
        "--sold-comparable",
        action="append",
        type=exact_number,
        default=[],
        help="sold comparable price in --currency; repeat for each comparable",
    )
    deal_analyze.add_argument("--condition", help="recorded source condition text")
    deal_analyze.add_argument("--tax", type=exact_number)
    deal_analyze.add_argument("--inbound-shipping", type=exact_number)
    deal_analyze.add_argument("--travel-cost", type=exact_number)
    deal_analyze.add_argument("--one-way-distance", type=exact_number, dest="one_way_miles")
    deal_analyze.add_argument("--vehicle-mpg", type=exact_number)
    deal_analyze.add_argument("--gas-price", type=exact_number)
    deal_analyze.add_argument("--additional-travel-cost", type=exact_number)
    deal_analyze.add_argument("--travel-minutes", type=whole_number, dest="round_trip_minutes")
    deal_analyze.add_argument("--other-acquisition-cost", type=exact_number)
    deal_analyze.add_argument("--expected-resale", type=exact_number)
    deal_analyze.add_argument("--selling-fees", type=exact_number)
    deal_analyze.add_argument("--outbound-shipping", type=exact_number)
    deal_analyze.add_argument("--other-selling-cost", type=exact_number)
    deal_analyze.add_argument("--minimum-sale-days", type=whole_number)
    deal_analyze.add_argument("--maximum-sale-days", type=whole_number)
    ebay = commands.add_parser("ebay", help="eBay seller integration")
    ebay_commands = ebay.add_subparsers(dest="ebay_command", required=True)
    ebay_commands.add_parser("connect", help="authorize a seller account")
    ebay_commands.add_parser("disconnect", help="remove local seller authorization")
    orders = ebay_commands.add_parser("orders", help="show recent seller orders")
    orders.add_argument("--from", dest="start", type=_parse_date, help="start date (YYYY-MM-DD)")
    orders.add_argument("--to", dest="end", type=_parse_date, help="end date (YYYY-MM-DD)")
    reconcile = ebay_commands.add_parser(
        "reconcile", help="match seller order lines to local inventory"
    )
    reconcile.add_argument("--from", dest="start", type=_parse_date, help="start date (YYYY-MM-DD)")
    reconcile.add_argument("--to", dest="end", type=_parse_date, help="end date (YYYY-MM-DD)")
    reconcile.add_argument("--database", default=None, help=argparse.SUPPRESS)
    import_sales = ebay_commands.add_parser(
        "import-sales", help="persist deterministically matched order lines as sales"
    )
    import_sales.add_argument(
        "--from", dest="start", type=_parse_date, help="start date (YYYY-MM-DD)"
    )
    import_sales.add_argument("--to", dest="end", type=_parse_date, help="end date (YYYY-MM-DD)")
    import_sales.add_argument("--database", default=None, help=argparse.SUPPRESS)
    finances = ebay_commands.add_parser(
        "finances", help="show read-only seller financial transactions"
    )
    finances.add_argument("--from", dest="start", type=_parse_date, help="start date (YYYY-MM-DD)")
    finances.add_argument("--to", dest="end", type=_parse_date, help="end date (YYYY-MM-DD)")
    finances.add_argument("--database", default=None, help=argparse.SUPPRESS)
    import_finances = ebay_commands.add_parser(
        "import-finances", help="import supported matched Finances costs into local sales"
    )
    import_finances.add_argument(
        "--from", dest="start", type=_parse_date, help="start date (YYYY-MM-DD)"
    )
    import_finances.add_argument("--to", dest="end", type=_parse_date, help="end date (YYYY-MM-DD)")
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
    import_listing.add_argument("--source", help="actual acquisition source, if known")
    import_listing.add_argument(
        "--acquired-at", help="actual acquisition date (YYYY-MM-DD), if known"
    )
    import_listing.add_argument(
        "--cost", type=exact_number, help="actual acquisition cost in USD, if known"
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
    update = inventory_commands.add_parser("update", help="update an inventory record")
    update.add_argument("inventory_id")
    update.add_argument("--title")
    update.add_argument("--source", help="acquisition source")
    update.add_argument("--acquired-at", help="acquisition date (YYYY-MM-DD)")
    update.add_argument(
        "--cost", dest="acquisition_cost", type=exact_number, help="acquisition cost in USD"
    )
    update.add_argument("--quantity", type=whole_number)
    update.add_argument("--notes")
    update.add_argument("--marketplace")
    update.add_argument("--marketplace-item-id")
    update.add_argument("--marketplace-sku")
    status = inventory_commands.add_parser("status", help="transition inventory lifecycle status")
    status.add_argument("inventory_id")
    status.add_argument("status", choices=VALID_STATUSES)
    attach = inventory_commands.add_parser("attach", help="import a local attachment")
    attach.add_argument("inventory_id")
    attach.add_argument("source")
    attach.add_argument("--category", choices=ATTACHMENT_CATEGORIES, default="other")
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
        "attach-valuation", help="attach exact typed analyzer outputs to a Q-number"
    )
    attach_valuation.add_argument("inventory_id")
    attach_valuation.add_argument("--analyzed-at", type=_parse_date)
    attach_valuation.add_argument("--currency", default="USD")
    attach_valuation.add_argument("--market-value", type=exact_number, required=True)
    attach_valuation.add_argument("--estimated-resale", type=exact_number, required=True)
    attach_valuation.add_argument("--asking-price", type=exact_number, required=True)
    attach_valuation.add_argument("--ideal-buy-price", type=exact_number, required=True)
    attach_valuation.add_argument("--estimated-profit", type=exact_number, required=True)
    attach_valuation.add_argument("--estimated-roi", type=exact_number)
    attach_valuation.add_argument("--deal-score", type=whole_number, required=True)
    attach_valuation.add_argument("--pricing-method", default="component-estimator")
    cli.add_commands(commands, inventory_commands)
    reports = commands.add_parser("reports", help="show local reseller business reports")
    reports.add_argument("--database", default=None, help=argparse.SUPPRESS)
    report_commands = reports.add_subparsers(dest="report_command", required=True)
    for name, help_text in (
        ("summary", "show inventory and realized-economics summary"),
        ("inventory", "show current inventory detail"),
        ("sales", "show sale-level realized economics"),
    ):
        report = report_commands.add_parser(name, help=help_text)
        report.add_argument(
            "--from", dest="start", type=_parse_date, help="inclusive date (YYYY-MM-DD)"
        )
        report.add_argument(
            "--to", dest="end", type=_parse_date, help="inclusive date (YYYY-MM-DD)"
        )
    report_commands.add_parser("valuation", help="show baseline estimate accuracy")
    export = report_commands.add_parser(
        "export", help="write a deterministic CSV export of local inventory or sales"
    )
    export.add_argument("dataset", choices=sorted(EXPORTS))
    export.add_argument(
        "--output", type=Path, help="CSV file to write atomically; defaults to standard output"
    )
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
                ("inbound shipping", args.inbound_shipping),
                ("travel", trip if component_trip_supplied else args.travel_cost),
                ("other costs of buying", args.other_acquisition_cost),
                ("selling fees", args.selling_fees),
                ("outbound shipping", args.outbound_shipping),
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
                text = f"{component.name}: {component.assessment}. {component.explanation}"
                print_wrapped(text, indent="  ")
        else:
            print("Deal Score: Unavailable")
            for reason in deal_score.unavailable_reasons:
                print(f"  Evidence needed: {reason}")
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
        FileNotFoundError,
        ValueError,
        InventoryValidationError,
        ValuationValidationError,
        RuntimeError,
        sqlite3.Error,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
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
                "source": args.source and typed(args.source),
                "acquired_at": args.acquired_at,
                "acquisition_cost": args.acquisition_cost,
                "quantity": args.quantity,
                "notes": args.notes,
                "marketplace": args.marketplace,
                "marketplace_item_id": args.marketplace_item_id,
                "marketplace_sku": args.marketplace_sku,
            }
            named = {name: value for name, value in fields.items() if value is not None}
            if not named:
                raise InventoryValidationError(NOTHING_TO_CHANGE)
            record = store.update(args.inventory_id, **named)
            print(f"Updated inventory item {record.inventory_id}")
            print(
                f"{record.status} | qty {record.quantity} | "
                f"{item_cost(record.cost_basis)} | {record.title}"
            )
            return 0

        if args.inventory_command == "status":
            record = store.transition_status(args.inventory_id, args.status)
            print(f"Inventory item {record.inventory_id}: {record.status}")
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
                    f"{attachment.byte_size} bytes | {attachment.created_at}"
                )
            return 0

        if args.inventory_command == "remove-attachment":
            attachment = attachment_service.remove(args.inventory_id, args.attachment_id)
            print(f"Removed attachment {attachment.attachment_id} from {attachment.inventory_id}")
            return 0

        if args.inventory_command == "attach-valuation":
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
        print(f"  Listed at (UTC): {record.listed_at or 'none'}")
        print(f"  Sold at (UTC): {record.sold_at or 'none'}")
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
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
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
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def _report_date_range(args: argparse.Namespace) -> tuple[date | None, date | None]:
    start = args.start.date() if args.start else None
    end = args.end.date() if args.end else None
    if start is not None and end is not None and start > end:
        raise ValueError("report start date must be on or before end date")
    return start, end


def _report_money(currency: str, amount: Decimal) -> str:
    exact = format(amount, "f")
    if "." not in exact:
        exact += ".00"
    else:
        whole, fractional = exact.split(".", 1)
        exact = f"{whole}.{fractional.ljust(2, '0')}"
    return f"{currency} {exact}"


def _signed_usd(amount: Decimal) -> str:
    return f"{'-' if amount < 0 else '+'}USD {abs(amount):.2f}"


def _optional_usd(amount: Decimal | None) -> str:
    return "unknown" if amount is None else f"${amount:.2f}"


def _report_decimal(value: Decimal | None, *, suffix: str = "") -> str:
    return "unavailable" if value is None else f"{value:.2f}{suffix}"


def _print_inventory_report(report) -> None:
    print("Inventory Report")
    if not report.rows:
        print("No inventory items found in the selected acquisition-date range.")
    for row in report.rows:
        record = row.record
        print(
            f"{record.inventory_id} | {record.status} | "
            f"{_optional_usd(record.acquisition_cost)} | "
            f"marketplace: {record.marketplace or 'none'} | SKU: {record.marketplace_sku or 'none'}"
        )
        print(
            f"  acquired: {record.acquired_at or 'unknown'} | "
            f"listed: {record.listed_at or 'none'} | "
            f"sold: {record.sold_at or 'none'} | days held: "
            f"{row.days_held if row.days_held is not None else 'unavailable'} | "
            f"sale: {row.linked_sale_id or 'none'}"
        )


def _print_sales_report(report) -> None:
    print("Sales Report")
    if not report.rows:
        print("No sales found in the selected sold-date range.")
    for row in report.rows:
        sale = row.sale
        profit = (
            _report_money(sale.currency, row.economics.recorded_profit)
            if row.economics
            else "unavailable"
        )
        margin = (
            _report_decimal(row.margin * 100, suffix="%")
            if row.margin is not None
            else "unavailable"
        )
        print(
            f"{sale.sale_id} | {sale.inventory_id} | {sale.sold_at} | "
            f"gross: {_report_money(sale.currency, sale.gross_amount)} | "
            f"acquisition: {_optional_usd(row.acquisition_cost_usd)}"
        )
        print(
            f"  reducing: {_report_money(sale.currency, row.reducing_costs)} | "
            f"credits: {_report_money(sale.currency, row.increasing_credits)} | "
            f"recorded profit: {profit} | margin: {margin} | "
            f"reconciliation: {row.reconciliation_state}"
        )
        if row.missing_categories:
            print(f"  needs attention: {', '.join(row.missing_categories)}")


def _print_summary_report(report, *, start, end) -> None:
    inventory = report.inventory
    sales = report.sales
    print("Reseller Business Summary")
    print("Inventory snapshot (current state; not affected by sale date filters)")
    print(
        f"  Active: {inventory.active_count} "
        f"(acquired {inventory.status_counts.get('acquired', 0)}, "
        f"listed {inventory.status_counts.get('listed', 0)})"
    )
    print(
        f"  Sold: {inventory.status_counts.get('sold', 0)} | "
        f"archived: {inventory.status_counts.get('archived', 0)}"
    )
    print(
        "  Acquisition capital tied up: "
        + (
            f"USD {inventory.active_capital_usd:.2f}"
            if inventory.active_capital_usd is not None
            else "unavailable (unknown acquisition cost)"
        )
    )
    average_cost = inventory.average_active_acquisition_cost_usd
    print(f"  Average active acquisition cost: {_report_decimal(average_cost)}")
    listed_age = _report_decimal(inventory.average_listed_age_days, suffix=" days")
    print(f"  Average listed age: {listed_age}")
    oldest = inventory.oldest_active
    oldest_text = (
        f"{oldest.record.inventory_id} ({oldest.days_held} days)"
        if oldest is not None and oldest.days_held is not None
        else "unavailable"
    )
    print(f"  Oldest active item: {oldest_text}")
    range_text = f"{start or 'beginning'} through {end or 'present'}"
    print(f"Sales (sold_at: {range_text})")
    print(f"  Sales count: {len(sales.rows)}")
    for currency, amount in sorted(sales.gross_by_currency.items()):
        print(f"  Gross sales ({currency}): {_report_money(currency, amount)}")
    print(
        "  Acquisition cost / COGS (USD): "
        + (
            f"USD {sales.acquisition_cost_usd:.2f}"
            if sales.acquisition_cost_usd is not None
            else "unavailable (unknown acquisition cost)"
        )
    )
    for currency in sorted(set(sales.reducing_by_currency) | set(sales.increasing_by_currency)):
        print(
            f"  Recorded reducing costs ({currency}): "
            f"{_report_money(currency, sales.reducing_by_currency.get(currency, Decimal(0)))}"
        )
        print(
            f"  Recorded increasing credits ({currency}): "
            f"{_report_money(currency, sales.increasing_by_currency.get(currency, Decimal(0)))}"
        )
    for currency, amount in sorted(sales.recorded_profit_by_currency.items()):
        print(f"  Recorded realized profit ({currency}): {_report_money(currency, amount)}")
        reconciled_profit = sales.fully_reconciled_profit_by_currency.get(currency, Decimal(0))
        incomplete_profit = sales.incomplete_recorded_profit_by_currency.get(currency, Decimal(0))
        print(
            f"  Fully reconciled realized profit ({currency}): "
            f"{_report_money(currency, reconciled_profit)}"
        )
        print(
            f"  Incomplete recorded profit ({currency}): "
            f"{_report_money(currency, incomplete_profit)}"
        )
        margin = sales.aggregate_margin_by_currency[currency]
        print(
            f"  Aggregate recorded margin ({currency}): "
            f"{_report_decimal(margin * 100, suffix='%') if margin is not None else 'unavailable'}"
        )
    counts = sales.reconciliation_counts
    print(
        "  Reconciliation: "
        f"{counts.get('incomplete', 0)} incomplete | "
        f"{counts.get('partially_reconciled', 0)} partially reconciled | "
        f"{counts.get('fully_reconciled', 0)} fully reconciled"
    )
    print(f"  Average days held: {_report_decimal(sales.average_days_held)}")
    print(f"  Median days held: {_report_decimal(sales.median_days_held)}")


def _print_valuation_report(report) -> None:
    print("Valuation Accuracy Report")
    if not report.rows:
        print("No sold item had an estimate from before its sale yet.")
    for row in report.rows:
        comparison = row.comparison
        if comparison is None:
            reason = "unsold" if row.sale is None else "currency mismatch"
            print(f"{row.inventory.inventory_id} | comparison unavailable ({reason})")
            continue
        print(
            f"{row.inventory.inventory_id} | estimated resale: "
            f"{_report_money(comparison.currency, comparison.estimated_resale)} | actual gross: "
            f"{_report_money(comparison.currency, comparison.actual_gross)} | resale error: "
            f"{_report_money(comparison.currency, comparison.resale_error)}"
        )
        print(f"  {row.estimate.label}, {row.estimate.made_on}")
        if comparison.fully_reconciled_actual_profit is not None:
            reconciled_profit = _report_money(
                comparison.currency, comparison.fully_reconciled_actual_profit
            )
            print(
                f"  fully reconciled actual profit: {reconciled_profit} | "
                "profit error: unavailable (gross estimate is not comparable)"
            )
        elif comparison.recorded_actual_profit is not None:
            print(
                "  recorded actual profit (incomplete): "
                f"{_report_money(comparison.currency, comparison.recorded_actual_profit)} | "
                "profit error: unavailable until fully reconciled"
            )
    print(f"Comparable sales: {report.comparable_count}")
    print(
        "Average absolute resale error: "
        + (
            _report_money(report.aggregate_currency, report.average_absolute_resale_error)
            if report.average_absolute_resale_error is not None
            else "unavailable"
        )
    )


def run_reports_command(args: argparse.Namespace) -> int:
    try:
        store = InventoryStore(args.database)
        if args.report_command == "export":
            return _write_export(EXPORTS[args.dataset](store), args.output)
        if args.report_command == "valuation":
            _print_valuation_report(valuation_accuracy_report(store))
            return 0
        start, end = _report_date_range(args)
        today = _utc_now().date()
        if args.report_command == "summary":
            report = build_summary_report(store, today=today, start=start, end=end)
            _print_summary_report(report, start=start, end=end)
        elif args.report_command == "inventory":
            report = inventory_report(
                store.list(), store.list_sales(), today=today, start=start, end=end
            )
            _print_inventory_report(report)
        else:
            _print_sales_report(load_sales_report(store, start=start, end=end))
        return 0
    except (ValueError, RuntimeError, sqlite3.Error, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def _write_export(content: bytes, output: Path | None) -> int:
    """Write a fully built export; a file target is replaced atomically or left untouched."""
    if output is None:
        sys.stdout.buffer.write(content)
        sys.stdout.flush()
        return 0
    output.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{output.name}.", dir=output.parent)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(content)
        os.replace(temporary, output)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    print(f"Wrote {output}", file=sys.stderr)
    return 0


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
    except FileNotFoundError:
        print("Error: database file does not exist", file=sys.stderr)
        return 1
    except (BackupError, RestoreError, ValueError, OSError, sqlite3.Error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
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
    # Redirected output on Windows has no place for every character. A title with one must not end
    # a command after its record was stored, which would look as if nothing had happened.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    load_dotenv()
    args = build_parser().parse_args(argv)
    try:
        cli.check_numbers(args)
        _resolve_storage_arguments(args)
    except (InventoryValidationError, StorageConfigurationError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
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
    if args.command == "reports":
        return run_reports_command(args)
    if args.command == "backup":
        return run_backup_command(args)
    if args.command == "auth":
        return run_auth_command(args)
    if args.command == "web":
        return run_web_command(args)
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
