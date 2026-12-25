"""Where the prices of similar items lie, worked out as positions for one small drawing.

The page has no script and allows no inline styles, so the drawing is plain SVG. Everything across
is placed in percent of its width and everything down in pixels. It therefore fits a phone and a
wide screen alike, and its text keeps its size. The list of prices below it says the same in words.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal

from deals.comparables import ComparableType
from inventory.amounts import currency_name, format_money
from research.estimate import PRICES_FOR_QUARTILES, MarketEstimate, Observation

RADIUS = 7
_NARROWEST = 250  # pixels across on a phone, which decides which dots have to make way
_EDGE = 6.0  # percent kept free on both sides, for dots and texts at the ends
_STEP = 2 * RADIUS + 1  # pixels between two dots that would overlap
_LANES = (0, -1, 1, -2, 2)  # where a dot may go in its row, the middle first
_LINE = 17  # pixels for one line of text above the rows
_LEAST_SHARE = 0.4  # of the width that the prices themselves keep when a mark is far away


@dataclass(frozen=True)
class Mark:
    """An amount of the owner's own to compare the prices with, such as what the item cost."""

    label: str
    cents: int
    ending: str = ""  # a word after the amount
    remark: str = ""  # a sentence for the caption

    def text(self, currency: str) -> str:
        return f"{self.label} {format_money(self.cents, currency)} {self.ending}".rstrip()


def asked(label: str, price_cents: int, shipping_cents: int | None) -> Mark:
    """A price that is asked, counted like the prices that were found: with its shipping."""
    if shipping_cents is None:
        label = f"{label} at least"
        because = f"{label} that much, because the shipping is unknown."
        return Mark(label, price_cents, remark=because)
    return Mark(label, price_cents + shipping_cents, "in all" if shipping_cents else "")


@dataclass(frozen=True)
class Dot:
    x: float
    y: int
    text: str  # shown when pointing at the dot
    excluded: bool


@dataclass(frozen=True)
class Row:
    label: str
    kind: str  # "sold" or "asking"
    y: int
    dots: tuple[Dot, ...]


@dataclass(frozen=True)
class Line:
    """A mark as a dashed line with its text on a line of its own above the rows."""

    x: float
    text: str
    text_y: int
    anchor: str  # which end of the text stands at the line: start, middle or end


@dataclass(frozen=True)
class Tick:
    x: float
    text: str


@dataclass(frozen=True)
class PriceChart:
    height: int
    rows: tuple[Row, ...]
    band_x: float | None  # the estimated range, behind the sold prices
    band_width: float
    middle_x: float | None
    ticks: tuple[Tick, ...]
    lines: tuple[Line, ...]
    top: int  # where the plot begins, below the texts of the lines
    axis_y: int
    description: str
    caption: str


def price_chart(
    observations: Sequence[Observation],
    estimate: MarketEstimate,
    marks: Sequence[Mark] = (),
    currency: str = "USD",
) -> PriceChart | None:
    """Lay out the prices, or return ``None`` for a single one, which needs no drawing.

    Every price and every mark is an amount in ``currency``.
    """
    if len(observations) < 2:
        return None
    prices = [row.adjusted_cents for row in observations]
    low, high, shown = _span(min(prices), max(prices), marks)

    def across(cents: int) -> float:
        return round(_EDGE + (cents - low) / (high - low) * (100 - 2 * _EDGE), 2)

    top = _LINE * len(shown) + 8
    lines = tuple(
        Line(
            across(mark.cents),
            mark.text(currency),
            _LINE * index + 12,
            _anchor(across(mark.cents)),
        )
        for index, mark in enumerate(shown)
    )
    rows, bottom = [], top
    for kind, label in ((ComparableType.SOLD, "sold"), (ComparableType.ACTIVE_ASKING, "asking")):
        of_kind = [row for row in observations if row.evidence_type is kind]
        if of_kind:
            row, bottom = _row(label, of_kind, across, bottom, currency)
            rows.append(row)
    band = estimate.range_low_cents is not None and estimate.range_high_cents is not None
    band_x = across(estimate.range_low_cents) if band else None
    return PriceChart(
        height=bottom + 26,
        rows=tuple(rows),
        band_x=band_x,
        band_width=round(across(estimate.range_high_cents) - band_x, 2) if band else 0.0,
        middle_x=None if estimate.value_cents is None else across(estimate.value_cents),
        ticks=tuple(Tick(across(cents), text) for cents, text in _ticks(low, high)),
        lines=lines,
        top=top,
        axis_y=bottom + 4,
        description=_description(rows, observations, shown, currency),
        caption=_caption(estimate, observations, shown, currency),
    )


def _span(low: int, high: int, marks: Sequence[Mark]) -> tuple[int, int, list[Mark]]:
    """The amounts at both ends. A mark so far away that it would squeeze the prices is left out."""
    if low == high:
        # Equal prices need some room around them, and a price of zero has no share to give.
        low, high = max(0, low - max(100, low // 10)), high + max(100, high // 10)
    shown = []
    ends = (low, high)
    for mark in marks:
        wider = (min(ends[0], mark.cents), max(ends[1], mark.cents))
        if (high - low) >= _LEAST_SHARE * (wider[1] - wider[0]):
            ends = wider
            shown.append(mark)
    return *ends, shown


def _row(
    label: str, observations: Sequence[Observation], across, top: int, currency: str
) -> tuple[Row, int]:
    """Place one row of dots, and say where the next one may begin."""
    lanes: dict[int, float] = {}  # the position of the last dot in each lane
    least = 100 * _STEP / _NARROWEST
    placed = []
    for item in sorted(observations, key=lambda row: (row.adjusted_cents, row.reference)):
        x = across(item.adjusted_cents)
        free = [lane for lane in _LANES if x - lanes.get(lane, -math.inf) >= least]
        # When every lane is taken, dots overlap where the last one is farthest away.
        lane = free[0] if free else min(_LANES, key=lambda each: lanes[each])
        lanes[lane] = x
        placed.append((x, lane, item))
    above = -min(lane for _, lane, _ in placed)
    below = max(lane for _, lane, _ in placed)
    middle = top + RADIUS + 5 + above * _STEP
    dots = tuple(
        Dot(x, middle + lane * _STEP, _dot_text(item, currency), item.excluded)
        for x, lane, item in placed
    )
    return (
        Row(label.capitalize(), label, middle, dots),
        middle + below * _STEP + RADIUS + 5,
    )


def _dot_text(item: Observation, currency: str) -> str:
    sold = item.evidence_type is ComparableType.SOLD
    text = f"{format_money(item.adjusted_cents, currency)}, {'sold' if sold else 'asking price'}"
    if sold and item.event_date is not None:
        text += f" {item.event_date}"
    return f"{text}, left out" if item.excluded else text


def _anchor(x: float) -> str:
    """Keep a text inside the drawing by letting it run away from the nearer edge."""
    if x < 35:
        return "start"
    return "end" if x > 65 else "middle"


def _ticks(low: int, high: int) -> Iterator[tuple[int, str]]:
    """Three to six round amounts between both ends."""
    rough = (high - low) / 4
    size = 10 ** math.floor(math.log10(rough))
    step = max(1, round(next(m * size for m in (1, 2, 2.5, 5, 10) if m * size >= rough)))
    places = 0 if step % 100 == 0 else 2
    for cents in range(-(-low // step) * step, high + 1, step):
        yield cents, f"{Decimal(cents).scaleb(-2):,.{places}f}"


def _description(
    rows: Sequence[Row], observations: Sequence[Observation], marks: Sequence[Mark], currency: str
) -> str:
    parts = []
    for row in rows:
        kind = ComparableType.SOLD if row.kind == "sold" else ComparableType.ACTIVE_ASKING
        prices = [item.adjusted_cents for item in observations if item.evidence_type is kind]
        low, high = min(prices), max(prices)
        parts.append(
            f"{len(prices)} {row.kind} {'price' if len(prices) == 1 else 'prices'} "
            + (
                f"at {format_money(low, currency)}"
                if low == high
                else f"from {format_money(low, currency)} to {format_money(high, currency)}"
            )
        )
    parts += [mark.text(currency) for mark in marks]
    return ". ".join(parts) + "."


def _caption(
    estimate: MarketEstimate,
    observations: Sequence[Observation],
    marks: Sequence[Mark],
    currency: str,
) -> str:
    text = (
        f"Each dot is one price in {currency_name(currency)}, with shipping and your adjustments."
    )
    if estimate.sold is not None and estimate.sold.count > 1:
        text += (
            " The shaded part holds the middle half of the sold prices"
            if estimate.sold.count >= PRICES_FOR_QUARTILES
            else " The shaded part runs from the lowest to the highest sold price"
        )
        text += ", and the line in it is their median."
    if any(row.excluded for row in observations):
        text += " Pale dots are left out."
    return " ".join([text, *(mark.remark for mark in marks if mark.remark)])
