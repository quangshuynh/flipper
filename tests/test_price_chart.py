"""The drawing of prices: nothing may be hidden, cut off, or placed where it does not belong."""

from datetime import date
from itertools import pairwise

import pytest

from deals.comparables import ComparableCondition, ComparableType
from research.estimate import Observation, estimate_market
from web.price_chart import Mark, asked, price_chart

TODAY = date(2026, 12, 22)


def _price(number, cents, kind=ComparableType.SOLD, **changes):
    return Observation(
        reference=f"M{number:06}",
        evidence_type=kind,
        price_cents=cents,
        buyer_shipping_cents=0,
        condition=ComparableCondition.USED_TESTED,
        observed_date=TODAY,
        **{"event_date": TODAY if kind is ComparableType.SOLD else None} | changes,
    )


def _chart(*cents, marks=(), rows=()):
    prices = [_price(number, amount) for number, amount in enumerate(cents, 1)] + list(rows)
    estimate = estimate_market(prices, condition=ComparableCondition.USED_TESTED, today=TODAY)
    return price_chart(prices, estimate, marks)


def _dots(chart):
    return [dot for row in chart.rows for dot in row.dots]


def test_one_price_needs_no_drawing():
    assert _chart(70_000) is None
    assert _chart() is None


def test_prices_keep_their_order_and_distances():
    chart = _chart(70_000, 74_000, 72_000, 78_000)
    places = [dot.x for dot in chart.rows[0].dots]

    assert places == sorted(places)
    assert places[1] - places[0] == pytest.approx(places[2] - places[1], abs=0.05)
    assert places[3] - places[2] == pytest.approx(2 * (places[1] - places[0]), abs=0.05)
    assert [dot.text for dot in chart.rows[0].dots][0] == "USD 700.00, sold 2026-12-22"


@pytest.mark.parametrize(
    "cents",
    [(50_000, 50_000), (0, 0), (1, 2), (0, 9_999_999_999), (19_999, 20_001, 20_000)],
    ids=["equal", "free", "one cent apart", "as far apart as possible", "close"],
)
def test_everything_stays_inside_the_drawing(cents):
    chart = _chart(*cents, marks=(Mark("It cost you", cents[0]),))
    middles = [dot.x for dot in _dots(chart)] + [line.x for line in chart.lines]

    assert all(0 < x < 100 for x in middles + [tick.x for tick in chart.ticks])
    assert all(0 < dot.y < chart.axis_y for dot in _dots(chart))
    assert chart.band_x >= 0 and chart.band_x + chart.band_width <= 100
    assert 2 <= len(chart.ticks) <= 6
    assert len({tick.text for tick in chart.ticks}) == len(chart.ticks)


def test_equal_prices_are_drawn_beside_each_other_instead_of_on_top():
    chart = _chart(70_000, 70_000, 70_000, 90_000)
    places = [(dot.x, dot.y) for dot in chart.rows[0].dots]

    assert len(set(places)) == 4
    assert len({x for x, _ in places}) == 2


def test_a_hundred_equal_prices_do_not_make_a_tall_drawing():
    chart = _chart(*[70_000] * 99, 90_000)

    assert len(_dots(chart)) == 100
    assert chart.height < 150


def test_sold_and_asking_prices_have_rows_of_their_own():
    asking = _price(9, 95_000, ComparableType.ACTIVE_ASKING)
    chart = _chart(70_000, 74_000, rows=[asking])

    assert [(row.label, len(row.dots)) for row in chart.rows] == [("Sold", 2), ("Asking", 1)]
    assert min(dot.y for dot in chart.rows[1].dots) > max(dot.y for dot in chart.rows[0].dots) + 14
    assert chart.rows[1].dots[0].text == "USD 950.00, asking price"
    # An asking price does not widen the range that the estimate gives.
    assert chart.band_x + chart.band_width == pytest.approx(chart.rows[0].dots[-1].x, abs=0.05)


def test_the_line_in_the_shaded_part_stands_at_the_median():
    chart = _chart(70_000, 71_000, 75_000)
    assert chart.middle_x == chart.rows[0].dots[1].x


def test_asking_prices_alone_have_no_shaded_part():
    """Without a sold price there is no estimate, so there is nothing to shade or to explain."""
    asking = [_price(number, 90_000 + number, ComparableType.ACTIVE_ASKING) for number in (1, 2)]
    chart = _chart(rows=asking)
    assert [row.label for row in chart.rows] == ["Asking"]
    assert (chart.band_x, chart.band_width, chart.middle_x) == (None, 0.0, None)
    assert "shaded" not in chart.caption

    # A single sold price is no range either.
    assert "shaded" not in _chart(70_000, rows=asking).caption


def test_a_sold_price_without_a_date_says_only_that_it_was_sold():
    chart = _chart(70_000, rows=[_price(9, 74_000, event_date=None)])
    assert [dot.text for dot in chart.rows[0].dots] == [
        "USD 700.00, sold 2026-12-22",
        "USD 740.00, sold",
    ]


def test_a_price_that_was_left_out_is_still_drawn_and_says_so():
    chart = _chart(70_000, 74_000, rows=[_price(9, 20_000, excluded=True)])
    lowest = chart.rows[0].dots[0]

    assert lowest.excluded and lowest.text.endswith("left out")
    assert "Pale dots are left out." in chart.caption


def test_the_price_shown_includes_shipping_and_adjustments():
    adjusted = Observation(
        reference="M000009",
        evidence_type=ComparableType.SOLD,
        price_cents=70_000,
        buyer_shipping_cents=1_500,
        condition=ComparableCondition.USED_TESTED,
        event_date=TODAY,
        observed_date=TODAY,
        adjustment_bps=-1_000,
        adjustment_cents=500,
        adjustment_note="Came with the box",
    )
    chart = _chart(70_000, rows=[adjusted])

    assert chart.rows[0].dots[0].text.startswith("USD 648.50, sold")


def test_the_text_of_a_mark_runs_away_from_the_nearer_edge():
    marks = (Mark("Left", 71_000), Mark("Middle", 75_000), Mark("Right", 79_000))
    chart = _chart(70_000, 80_000, marks=marks)
    assert [line.anchor for line in chart.lines] == ["start", "middle", "end"]


def test_marks_have_texts_on_lines_of_their_own():
    chart = _chart(70_000, 80_000, marks=(Mark("It cost you", 72_000), Mark("You ask", 79_000)))

    assert [line.text for line in chart.lines] == ["It cost you USD 720.00", "You ask USD 790.00"]
    assert [line.anchor for line in chart.lines] == ["start", "end"]
    assert chart.lines[0].text_y < chart.lines[1].text_y < chart.top


def test_a_price_that_is_asked_counts_with_its_shipping_like_the_prices_that_were_found():
    marks = (asked("You ask", 72_000, 1_500), asked("The seller asks", 73_000, 0))
    chart = _chart(70_000, 80_000, marks=marks)

    assert [line.text for line in chart.lines] == [
        "You ask USD 735.00 in all",
        "The seller asks USD 730.00",
    ]
    assert "You ask USD 735.00 in all. The seller asks USD 730.00." in chart.description
    assert "unknown" not in chart.caption


def test_unknown_shipping_makes_a_price_that_is_asked_the_least_it_can_be():
    mark = asked("You ask", 72_000, None)
    chart = _chart(70_000, 80_000, marks=(mark,))

    assert [line.text for line in chart.lines] == ["You ask at least USD 720.00"]
    said = "You ask at least that much, because the shipping is unknown."
    assert chart.caption.endswith(said)
    # Too far away to be drawn, so there is nothing to explain.
    assert said not in _chart(10_000, 10_100, marks=(mark,)).caption


def test_a_mark_far_from_the_prices_is_left_out_so_that_they_stay_readable():
    near, far = Mark("You ask", 79_000), Mark("It cost you", 1_000)
    chart = _chart(70_000, 80_000, marks=(far, near))
    prices = [dot.x for dot in chart.rows[0].dots]

    assert [line.text for line in chart.lines] == ["You ask USD 790.00"]
    assert prices[1] - prices[0] > 80
    assert "It cost you" not in chart.description


def test_the_description_says_what_the_drawing_shows():
    asking = _price(9, 95_000, ComparableType.ACTIVE_ASKING)
    chart = _chart(70_000, 74_000, rows=[asking], marks=(Mark("You ask", 79_000),))

    assert chart.description == (
        "2 sold prices from USD 700.00 to USD 740.00. "
        "1 asking price at USD 950.00. You ask USD 790.00."
    )


def test_every_amount_in_the_drawing_has_the_currency_of_the_prices():
    prices = [_price(1, 70_000), _price(2, 74_000)]
    estimate = estimate_market(prices, condition=ComparableCondition.USED_TESTED, today=TODAY)
    chart = price_chart(prices, estimate, (Mark("The seller asks", 72_000),), "EUR")

    assert [line.text for line in chart.lines] == ["The seller asks EUR 720.00"]
    assert chart.description == (
        "2 sold prices from EUR 700.00 to EUR 740.00. The seller asks EUR 720.00."
    )
    assert "one price in EUR" in chart.caption
    assert all(dot.text.startswith("EUR ") for dot in _dots(chart))


@pytest.mark.parametrize(
    ("cents", "said"),
    [
        ((70_000, 72_000), "runs from the lowest to the highest sold price"),
        ((70_000, 71_000, 72_000, 73_000), "holds the middle half of the sold prices"),
    ],
)
def test_the_caption_explains_the_shaded_part(cents, said):
    assert said in _chart(*cents).caption


def test_ticks_are_round_amounts_at_even_distances():
    chart = _chart(70_000, 83_000)
    amounts = [int(tick.text.replace(",", "")) for tick in chart.ticks]

    assert len({later - earlier for earlier, later in pairwise(amounts)}) == 1
    assert all(amount % 10 == 0 for amount in amounts)
    assert "." in _chart(100, 180).ticks[0].text
