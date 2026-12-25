"""What each month earned, worked out as positions for one drawing.

The page has no script and allows no inline styles, so the drawing is plain SVG. Months are placed
across in percent of its width and amounts down in pixels, so that it fits a phone and a wide screen
alike. The table below it says the same in words and numbers.

A month has a solid bar for its result: realized profit less what was written off. Provisional
profit has a hollow bar of its own beside it. The two are never stacked, because they must not be
added up. A month without a result has no solid bar, which is not the same as a result of zero.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from reports.portfolio import MonthResult
from utils.wording import listed
from web.context import limited, money, plain
from web.results_summary import MONTH_NAMES, month_name, wrote_off

PLOT = 180  # pixels between the lowest and the highest grid line
_ABOVE = 22  # room for an amount above the highest bar
_BELOW = 18  # room for one below the deepest loss
_NAMES = 38  # room for the names of the months and the years below them
_SMALLEST = 3  # pixels that even a tiny result gets, so that it does not look like none
_FLAT = 2  # and those for a result of exactly zero, which is a mark on the zero line
_FEWEST = 6  # months across, so that a young business does not get a few lonely bars
_MOST_STEPS = 6  # from the lowest grid line to the highest, before the amounts look crowded
_NARROWEST = 236  # pixels across on a phone, which decides what has to make way there
_NAME = 28  # pixels that the short name of a month needs, and a year too
_CHARACTER = 7  # pixels for one character of an amount beside a grid line


@dataclass(frozen=True)
class Bar:
    """From the zero line up to a gain, or from the zero line down to a loss."""

    y: float
    height: float
    loss: bool


@dataclass(frozen=True)
class Column:
    """One month. What ``makes_way`` on a phone is its name, never its bars."""

    month: str
    left: float  # where it begins, in percent
    x: float  # its middle, in percent
    name: str
    year: str  # written below the name where a year begins, otherwise empty
    narrow_year: str  # the same on a phone, where it moves on when the name above it made way
    is_now: bool
    makes_way: bool
    result: Bar | None
    provisional: Bar | None
    text: str  # shown when pointing at the month


@dataclass(frozen=True)
class Tick:
    y: float
    text: str


@dataclass(frozen=True)
class Amount:
    """An amount written at a bar. Only the best month keeps its amount on a phone."""

    x: float
    y: float
    text: str
    makes_way: bool
    edge: str  # "first" or "last", where a phone has no room for half of the text beside the bar


@dataclass(frozen=True)
class MonthChart:
    height: int
    zero_y: float
    names_y: float
    step: float  # the width of one month, in percent
    axis_width: int  # pixels for the amounts beside the grid lines
    columns: tuple[Column, ...]
    ticks: tuple[Tick, ...]
    amounts: tuple[Amount, ...]
    has_provisional: bool
    description: str


def month_chart(months: Sequence[MonthResult], *, now: str) -> MonthChart | None:
    """Lay out the months, oldest first, or return ``None`` while there is nothing to draw.

    ``now`` is the month that is still running, such as ``2026-08``.
    """
    if not any(_drawn(month) for month in months):
        return None
    months = _with_earlier_months(months)
    drawn = [amount for month in months for amount in _drawn(month)]
    low, high, size = _scale(min(drawn), max(drawn))
    height = _ABOVE + PLOT + (_BELOW if low < 0 else 0) + _NAMES

    def down(amount: Decimal) -> float:
        # A position may be rounded, because no amount is ever read back from it.
        return round(_ABOVE + float((high - amount) / (high - low)) * PLOT, 1)

    columns = _columns(months, now, down)
    places = 0 if size == size.to_integral_value() else 2
    grid = [low + size * index for index in range(int((high - low) / size) + 1)]
    ticks = tuple(Tick(down(amount), f"{amount:,.{places}f}") for amount in grid)
    return MonthChart(
        height=height,
        zero_y=down(Decimal(0)),
        names_y=height - _NAMES + 18,
        step=round(100 / len(months), 3),
        axis_width=_CHARACTER * max(len(tick.text) for tick in ticks) + 2,
        columns=columns,
        ticks=ticks,
        amounts=_amounts(months, columns),
        has_provisional=any(column.provisional for column in columns),
        description=_description(months),
    )


def _drawn(month: MonthResult) -> list[Decimal]:
    result = [] if month.result_usd is None else [month.result_usd]
    return result + ([month.provisional_usd] if month.has_provisional else [])


def _with_earlier_months(months: Sequence[MonthResult]) -> list[MonthResult]:
    months = list(months)
    while len(months) < _FEWEST:
        year, month = map(int, months[0].month.split("-"))
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
        months.insert(0, MonthResult(f"{year:04d}-{month:02d}"))
    return months


def _scale(lowest: Decimal, highest: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    """The amounts at the lowest and the highest grid line, and the distance between two lines."""
    low, high = min(lowest, Decimal(0)), max(highest, Decimal(0))
    if low == high:  # every result is zero
        high = Decimal(10)
    power = Decimal(10) ** (math.floor((high - low).log10()) - 1)
    # The finest round distance that needs few lines leaves the least empty room.
    for step in map(Decimal, ("1", "2", "2.5", "5", "10", "20", "25", "50")):
        size = max(step * power, Decimal("0.01"))
        first, last = math.floor(low / size), math.ceil(high / size)
        if last - first <= _MOST_STEPS:
            break
    return first * size, last * size, size


def _columns(
    months: Sequence[MonthResult], now: str, down: Callable[[Decimal], float]
) -> tuple[Column, ...]:
    zero = down(Decimal(0))

    def bar(amount: Decimal) -> Bar:
        if amount == 0:
            return Bar(round(zero - _FLAT, 1), _FLAT, loss=False)
        height = round(max(abs(down(amount) - zero), _SMALLEST), 1)
        return Bar(zero if amount < 0 else round(zero - height, 1), height, loss=amount < 0)

    step = 100 / len(months)
    crowded = _NARROWEST / len(months) < _NAME
    # Every second name makes way, counted from the end, so that the latest month keeps its own.
    hidden = {index for index in range(len(months)) if crowded and (len(months) - index) % 2 == 0}
    years = _years([month.month for month in months])
    narrow_years = {index + 1 if index in hidden else index for index in years}
    return tuple(
        Column(
            month=month.month,
            left=round(index * step, 3),
            x=round((index + 0.5) * step, 3),
            name=MONTH_NAMES[int(month.month[5:]) - 1][:3],
            year=month.month[:4] if index in years else "",
            narrow_year=month.month[:4] if index in narrow_years else "",
            is_now=month.month == now,
            makes_way=index in hidden,
            result=None if month.result_usd is None else bar(month.result_usd),
            provisional=bar(month.provisional_usd) if month.has_provisional else None,
            text=_text(month),
        )
        for index, month in enumerate(months)
    )


def _years(months: Sequence[str]) -> set[int]:
    """Where a year is written: at each January and at the first month, unless they would touch."""
    marks = {index for index, month in enumerate(months) if month.endswith("-01")}
    if not any(index * _NARROWEST / len(months) < _NAME + 4 for index in marks):
        marks.add(0)
    return marks


def _amounts(months: Sequence[MonthResult], columns: Sequence[Column]) -> tuple[Amount, ...]:
    """Write an amount at the best month and at the running one. The table has all of them."""
    gains = [month for month in months if month.result_usd is not None and month.result_usd > 0]
    best = max(gains, key=lambda month: month.result_usd).month if gains else ""
    written = []
    for month, column in zip(months, columns, strict=True):
        bar = column.result or column.provisional
        if bar is None or not (column.month == best or column.is_now):
            continue
        amount = month.provisional_usd if column.result is None else month.result_usd
        edge = "first" if column is columns[0] else "last" if column is columns[-1] else ""
        written.append(
            Amount(
                x=column.x,
                y=round(bar.y + bar.height + 15 if bar.loss else bar.y - 7, 1),
                text=_short(amount),
                makes_way=column.month != best,
                edge=edge,
            )
        )
    return tuple(written)


def _short(amount: Decimal) -> str:
    """From a thousand on, cents would only make an amount wider than its place."""
    if abs(amount) < 1000:
        return f"{amount:,.2f}"
    return f"{amount.quantize(Decimal(1), rounding=ROUND_HALF_UP):,}"


def _text(month: MonthResult) -> str:
    result = month.result_usd
    if result is not None:
        text = "Broke even" if result == 0 else f"{'Lost' if result < 0 else 'Earned'} "
        text += money(abs(result)) if result else ""
        if month.written_off_usd:
            text += f", {'with' if month.written_off_usd < 0 else 'after'} {wrote_off(month)}"
    elif month.sold_count or month.returned_count or month.written_off_count:
        text = "Nothing final yet"
    else:
        text = "Nothing sold"
    if month.has_provisional:
        text += f". Provisional: {limited(month.provisional_usd, month.provisional_bound)}"
    return f"{month_name(month.month)}: {text}"


def _description(months: Sequence[MonthResult]) -> str:
    """What the drawing shows, for somebody who cannot see it. The table has the details."""
    parts = [
        f"Profit by month from {month_name(months[0].month)} to {month_name(months[-1].month)}"
    ]
    finished = [month for month in months if month.result_usd is not None]
    if finished:
        best = max(finished, key=lambda month: month.result_usd)
        weakest = min(finished, key=lambda month: month.result_usd)
        parts.append(f"Best month: {month_name(best.month)}, {plain(best.result_usd)}")
        if weakest is not best:
            parts.append(f"Weakest month: {month_name(weakest.month)}, {plain(weakest.result_usd)}")
    waiting = [month_name(month.month) for month in months if month.has_provisional]
    if waiting:
        parts.append(f"Provisional results in {listed(waiting)}")
    return ". ".join(parts) + ". The table below has every month."
