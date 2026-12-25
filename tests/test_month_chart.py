"""The drawing of what each month earned, checked as numbers before anything is drawn."""

from decimal import Decimal

import pytest

from reports.portfolio import MonthResult
from web.month_chart import PLOT, Bar, month_chart


def month(label, result=None, provisional=None, **counts):
    """One month with a final result, a provisional one, both, or neither."""
    if result is not None:
        counts |= {"realized_usd": Decimal(result), "realized_count": 1, "sold_count": 1}
    if provisional is not None:
        counts |= {"provisional_usd": Decimal(provisional), "provisional_count": 1}
        counts["sold_count"] = counts.get("sold_count", 0) + 1
    return MonthResult(label, **counts)


def months(first, count, **entries):
    """So many months in a row. ``m3="50"`` gives the third of them a result."""
    year, number = map(int, first.split("-"))
    listed = []
    for position in range(1, count + 1):
        label = f"{year:04d}-{number:02d}"
        listed.append(month(label, entries.get(f"m{position}"), entries.get(f"p{position}")))
        year, number = (year + 1, 1) if number == 12 else (year, number + 1)
    return listed


def test_gains_rise_from_the_zero_line_and_losses_hang_from_it():
    chart = month_chart(months("2026-03", 6, m1="100", m2="-50", m3="25"), now="2026-08")

    # From -50 to 100 in steps of 25: 180 pixels for 150 dollars, below 22 pixels for an amount.
    assert [tick.text for tick in chart.ticks] == ["-50", "-25", "0", "25", "50", "75", "100"]
    assert [tick.y for tick in chart.ticks] == [202, 172, 142, 112, 82, 52, 22]
    assert chart.zero_y == 142
    gain, loss, small = (column.result for column in chart.columns[:3])
    assert gain == Bar(y=22, height=120, loss=False)
    assert loss == Bar(y=142, height=60, loss=True)
    assert small == Bar(y=112, height=30, loss=False)


def test_a_month_without_a_result_is_a_gap_and_a_result_of_zero_is_a_mark():
    chart = month_chart(months("2026-03", 6, m1="40", m3="0", m5="0.01"), now="2026-08")
    columns = chart.columns

    assert columns[1].result is columns[1].provisional is None
    assert columns[2].result == Bar(y=chart.zero_y - 2, height=2, loss=False)
    # A cent is far below one pixel here. It is still something, so it stays visible.
    assert columns[4].result == Bar(y=chart.zero_y - 3, height=3, loss=False)


def test_provisional_profit_stands_beside_the_result_and_never_on_top_of_it():
    chart = month_chart(months("2026-03", 6, m1="60", p1="30", p2="-20"), now="2026-08")
    both, only = chart.columns[:2]

    assert chart.has_provisional
    # Each of them starts at the zero line, so no height adds the two up.
    assert both.result.y + both.result.height == chart.zero_y
    assert both.provisional.y + both.provisional.height == chart.zero_y
    assert both.result.height == pytest.approx(2 * both.provisional.height, abs=0.2)
    assert max(Decimal(tick.text) for tick in chart.ticks) == 60
    assert only.result is None and only.provisional.loss
    assert not month_chart(months("2026-03", 6, m1="60"), now="2026-08").has_provisional


@pytest.mark.parametrize(
    "amounts",
    [
        ("0.01",),
        ("-0.03",),
        ("0",),
        ("9.99", "-0.01"),
        ("129.41", "-26.65", "-10.82"),
        ("1000",),
        ("996.81", "-1391.30"),
        ("-75", "-74.99"),
        ("123456.78", "-3.10"),
    ],
)
def test_grid_lines_are_round_and_few_and_hold_every_bar(amounts):
    given = months("2026-01", 6, **{f"m{index + 1}": text for index, text in enumerate(amounts)})
    chart = month_chart(given, now="2026-06")

    lines = [Decimal(tick.text.replace(",", "")) for tick in chart.ticks]
    distance = lines[1] - lines[0]
    assert 2 <= len(lines) <= 7
    assert Decimal(0) in lines
    assert {later - line for line, later in zip(lines, lines[1:])} == {distance}
    # 1, 2, 2.5, or 5 with zeros behind or in front of it
    assert distance.normalize().as_tuple().digits in {(1,), (2,), (2, 5), (5,)}
    assert lines[0] <= min(map(Decimal, amounts)) and max(map(Decimal, amounts)) <= lines[-1]
    top, bottom = chart.ticks[-1].y, chart.ticks[0].y
    assert (top, bottom) == (22, 22 + PLOT)
    for column in chart.columns[: len(amounts)]:
        bar = column.result
        assert bar.height > 0
        assert top - 0.1 <= bar.y and bar.y + bar.height <= bottom + 0.1
    # The names stand below the deepest bar, and the drawing has room for them and a year.
    assert bottom + 12 < chart.names_y < chart.height - 15


def test_amounts_beside_the_lines_show_cents_only_when_the_lines_need_them():
    large = month_chart(months("2026-01", 6, m1="1500"), now="2026-06")
    small = month_chart(months("2026-01", 6, m1="0.20"), now="2026-06")

    assert large.ticks[-1].text == "1,500"
    assert small.ticks[-1].text == "0.20"
    assert large.axis_width == 5 * 7 + 2


def test_a_new_year_is_named_once_below_its_january():
    chart = month_chart(months("2026-11", 6, m1="10", m2="20", m3="-5", m4="8"), now="2027-04")

    names = [(column.name, column.year, column.month) for column in chart.columns]
    assert names == [
        ("Nov", "2026", "2026-11"),
        ("Dec", "", "2026-12"),
        ("Jan", "2027", "2027-01"),
        ("Feb", "", "2027-02"),
        ("Mar", "", "2027-03"),
        ("Apr", "", "2027-04"),
    ]
    assert [column.is_now for column in chart.columns] == [False] * 5 + [True]
    # Six names fit side by side on a phone.
    assert not any(column.makes_way for column in chart.columns)
    assert [column.narrow_year for column in chart.columns] == ["2026", "", "2027", "", "", ""]


@pytest.mark.parametrize("first", [f"2025-{number:02d}" for number in range(1, 13)])
def test_twelve_months_keep_every_second_name_on_a_phone_and_the_latest_always(first):
    chart = month_chart(months(first, 12, m1="10", m12="20"), now="")
    columns = chart.columns

    assert [column.makes_way for column in columns] == [True, False] * 6
    # There a year stands below a name that stayed, and two years are at least two names apart.
    years = [index for index, column in enumerate(columns) if column.narrow_year]
    assert not any(columns[index].makes_way for index in years)
    assert all(later - earlier >= 2 for earlier, later in zip(years, years[1:]))
    assert [columns[index].narrow_year for index in years] == [
        column.year for column in columns if column.year
    ]


def test_months_share_the_width_evenly():
    chart = month_chart(months("2026-01", 8, m1="10"), now="2026-08")

    assert chart.step == 12.5
    assert [column.left for column in chart.columns] == [12.5 * index for index in range(8)]
    assert all(column.x == column.left + 6.25 for column in chart.columns)


def test_a_young_business_gets_empty_months_before_its_first_one():
    chart = month_chart([month("2027-01", "12")], now="2027-01")

    assert [column.month for column in chart.columns] == [
        "2026-08",
        "2026-09",
        "2026-10",
        "2026-11",
        "2026-12",
        "2027-01",
    ]
    assert [bool(column.result) for column in chart.columns] == [False] * 5 + [True]


def test_only_the_best_month_and_the_running_one_carry_their_amount():
    chart = month_chart(
        months("2026-01", 12, m2="80", m3="1240.50", m5="-300", m12="-57.86"), now="2026-12"
    )
    best, running = chart.amounts
    march, december = chart.columns[2], chart.columns[11]

    # From a thousand on, the cents are left to the table. Half a dollar is rounded up.
    assert (best.text, best.x, best.makes_way) == ("1,241", march.x, False)
    assert best.y < march.result.y
    assert (running.text, running.edge, running.makes_way) == ("-57.86", "last", True)
    assert running.y > december.result.y + december.result.height
    assert best.edge == ""


def test_an_amount_in_the_first_month_is_not_cut_off_on_a_phone():
    chart = month_chart(months("2026-01", 12, m1="1000", m12="999.99"), now="2026-12")
    assert [(amount.text, amount.edge) for amount in chart.amounts] == [
        ("1,000", "first"),
        ("999.99", "last"),
    ]


def test_a_loss_is_never_the_best_month_and_a_provisional_amount_only_stands_in_for_now():
    chart = month_chart(months("2026-01", 6, m1="-20", m2="0", p3="70", p6="60.68"), now="2026-06")

    assert [amount.text for amount in chart.amounts] == ["60.68"]


def test_a_few_cents_are_earned_like_any_other_amount():
    lost = {"written_off_usd": Decimal("0.25"), "written_off_count": 1}
    chart = month_chart([month("2026-05", "0.75", **lost), month("2026-06")], now="2026-06")

    assert chart.columns[-2].text == "May 2026: Earned USD 0.50, after USD 0.25 written off"
    assert [amount.text for amount in chart.amounts] == ["0.50"]


def test_pointing_at_a_month_says_what_it_earned():
    chart = month_chart(
        [
            MonthResult("2026-04", returned_count=1, unavailable_count=1),
            month("2026-05", "37.23"),
            month("2026-06", "-26.65"),
            month("2026-07", "27.18", written_off_usd=Decimal("38"), written_off_count=1),
            month("2026-08", "0"),
            month("2026-09"),
            month("2026-10", None, "13.45"),
            month("2026-11", "14.21", "-5"),
            MonthResult(
                "2026-12",
                provisional_usd=Decimal("-15"),
                written_off_count=1,
                written_off_open=1,
            ),
        ],
        now="2026-12",
    )

    assert [column.text for column in chart.columns] == [
        "April 2026: Nothing final yet",
        "May 2026: Earned USD 37.23",
        "June 2026: Lost USD 26.65",
        "July 2026: Lost USD 10.82, after USD 38.00 written off",
        "August 2026: Broke even",
        "September 2026: Nothing sold",
        "October 2026: Nothing final yet. Provisional: at most USD 13.45",
        "November 2026: Earned USD 14.21. Provisional: a loss of at least USD 5.00",
        "December 2026: Nothing final yet. Provisional: a loss of at least USD 15.00",
    ]
    assert chart.columns[-1].provisional.loss
    assert chart.description == (
        "Profit by month from April 2026 to December 2026. Best month: May 2026, USD 37.23. "
        "Weakest month: June 2026, a loss of USD 26.65. Provisional results in October 2026, "
        "November 2026, and December 2026. The table below has every month."
    )


@pytest.mark.parametrize(
    "listed",
    [
        [],
        [month("2026-08")],
        # A sale without a purchase price has no result at all, so there is no bar for it.
        [month("2026-08", sold_count=1, unavailable_count=1)],
        [month("2026-08", written_off_count=1, written_off_unknown=1)],
    ],
)
def test_nothing_is_drawn_while_no_month_has_an_amount(listed):
    assert month_chart(listed, now="2026-08") is None
