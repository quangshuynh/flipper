"""What the owner has, what it is worth, and what was earned: the dashboard and Insights."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response

from reports.estimates import valuation_accuracy_report
from reports.portfolio import DEFAULT_MONTHS, MonthResult, build_portfolio
from reports.service import historical_insights, inventory_report, load_sales_report
from research.values import ItemValues
from web.context import local_today, open_store, redirect, render, today
from web.month_chart import month_chart
from web.results_summary import (
    days,
    earned_figures,
    estimate_figures,
    in_currencies,
    month_table,
    stock_figures,
    to_cents,
    typical_figures,
    what_waits,
    without_a_loss,
    wrote_off,
)
from web.to_do import load_shelf, to_do

router = APIRouter()

_RECENT = 5
# The time ranges of Insights: what the address says, what the page says, and how many days it is.
RANGES = {
    "all": ("All time", None),
    "30": ("Last 30 days", 30),
    "90": ("Last 90 days", 90),
    "365": ("Last 365 days", 365),
}


def _this_month() -> str:
    """The month on the owner's calendar.

    Reports count days in UTC, like every stored moment. Which month is still running is a
    different question, and on the last evening of a month the two answers can differ.
    """
    return f"{local_today():%Y-%m}"


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    store = open_store()
    inventory = store.list()
    sales = load_sales_report(store)
    shelf = load_shelf(store, today=today())
    portfolio = build_portfolio(inventory, sales, shelf.values, today=today())
    figures = stock_figures(portfolio.stock, shelf.why_no_value)
    now = _this_month()
    month = next((entry for entry in portfolio.months if entry.month == now), MonthResult(now))
    return render(
        request,
        "dashboard.html",
        section="dashboard",
        title="Dashboard",
        any_items=bool(inventory),
        tasks=to_do(inventory, sales.rows, shelf),
        stock=portfolio.stock,
        stock_figures=figures if portfolio.stock.item_count else (),
        total=portfolio.total,
        earned_figures=earned_figures(month, portfolio.total) if portfolio.months else (),
        recent_items=inventory[: -_RECENT - 1 : -1],
        recent_sales=sales.rows[: -_RECENT - 1 : -1],
        titles={item.internal_id: item.title for item in inventory},
    )


@router.get("/insights", response_class=HTMLResponse)
def insights_page(request: Request, range: str = "all"):
    selected = range if range in RANGES else "all"
    start, end = _period(RANGES[selected][1])
    store = open_store()
    inventory = store.list()
    sales = load_sales_report(store)
    values = ItemValues(store)
    portfolio = build_portfolio(
        inventory, sales, values.current_by_item(), today=today(), months=None
    )
    figures = stock_figures(portfolio.stock, values.why_none_by_item())
    now = _this_month()
    insights = historical_insights(store, start=start, end=end)
    valuations = valuation_accuracy_report(store)
    return render(
        request,
        "insights.html",
        section="insights",
        title="Insights",
        any_items=bool(inventory),
        any_sales=bool(sales.rows),
        stock=portfolio.stock,
        stock_figures=figures if portfolio.stock.item_count else (),
        shelf=inventory_report(inventory, store.list_sales(), today=today()),
        chart=month_chart(portfolio.months[-DEFAULT_MONTHS:], now=now),
        months=month_table(portfolio, sales.rows, now=now),
        without_a_loss=without_a_loss(portfolio.set_aside),
        confirmed=sales.reconciliation_counts,
        unfinished=sum(bool(row.unknown_costs) for row in sales.rows),
        valuations=valuations,
        compared=sorted(
            (row for row in valuations.rows if row.comparison is not None),
            key=lambda row: (row.sale.sold_at, row.sale.internal_id),
            reverse=True,
        ),
        estimates=estimate_figures(valuations),
        insights=insights,
        typical=typical_figures(insights.overall),
        ranges=[(key, label) for key, (label, _length) in RANGES.items()],
        selected_range=selected,
        days=days,
        in_currencies=in_currencies,
        to_cents=to_cents,
        what_waits=what_waits,
        wrote_off=wrote_off,
    )


def _period(length: int | None) -> tuple[date | None, date | None]:
    """The first and the last day of a range that ends today, both of them included."""
    if length is None:
        return None, None
    return today() - timedelta(days=length - 1), today()


@router.get("/analytics")
def analytics_page() -> Response:
    """The address where parts of Insights were shown before."""
    return redirect("/insights")
