"""Pasted research comes through exactly or not at all, with every problem named in one go."""

from datetime import date
from decimal import Decimal

import pytest

from deals.comparables import Comparable, ComparableCondition, ComparableType
from deals.models import Money
from research.comparable_import import (
    IMPORT_COLUMNS,
    ComparableImportError,
    ImportedComparable,
    parse_comparables,
    template_csv,
)
from web.evidence import CONDITION_CHOICES

TODAY = date(2026, 12, 22)


def _parse(text):
    return parse_comparables(text, today=TODAY)


def _error(text):
    with pytest.raises(ComparableImportError) as caught:
        _parse(text)
    return caught.value


def _paste(column, value):
    """A spreadsheet paste of one good $100.00 sale, except for what ``column`` holds."""
    cells = {"type": "sold", "price": "100", column: value}
    return "\t".join(cells) + "\n" + "\t".join(cells.values()) + "\n"


def _read(column, value):
    [row] = _parse(_paste(column, value))
    return row


def _problem(column, value):
    """The single problem reported for a bad cell, which must name its row and its column."""
    [problem] = _error(_paste(column, value)).problems
    assert problem.startswith(f"Row 2: {column} ")
    return problem


# Reading whole pastes


def test_a_complete_row_keeps_every_field():
    rows = _parse(
        "type,price,shipping,date,condition,marketplace,title,url,notes\n"
        'sold,"$1,249.99",15,2026-12-01,"Used, tested",eBay,"RTX 4090, FE",'
        "https://www.ebay.com/itm/123456789012,box included\n"
    )
    assert rows == (
        ImportedComparable(
            evidence_type=ComparableType.SOLD,
            price_cents=1_249_99,
            buyer_shipping_cents=15_00,
            event_date=date(2026, 12, 1),
            condition=ComparableCondition.USED_TESTED,
            marketplace="eBay",
            title="RTX 4090, FE",
            url="https://www.ebay.com/itm/123456789012",
            notes="box included",
        ),
    )


def test_a_messy_spreadsheet_paste_is_read_the_way_the_spreadsheet_shows_it():
    first, second = _parse(
        "\ufeff\t\t\t\t\t\r\n"  # byte-order mark, then an empty first row
        "Title\tType\t PRICE \tShipping\tDate\t\t\r\n"  # any order, any case, spare columns
        "RTX 4090\tSold\t $1,249.99 \t$0.00\t12/1/2026\t\t\r\n"
        "\t\t\t\t\t\t\r\n"
        "\r\n"
        'Dell 27" monitor\tactive\t89.5\t\t\t\t\r\n'
        "\r\n"
    )
    assert (first.title, first.price_cents, first.buyer_shipping_cents) == ("RTX 4090", 1_249_99, 0)
    assert (first.evidence_type, first.event_date) == (ComparableType.SOLD, date(2026, 12, 1))
    assert (second.title, second.price_cents) == ('Dell 27" monitor', 89_50)
    assert second.evidence_type is ComparableType.ACTIVE_ASKING


@pytest.mark.parametrize(
    "text",
    [
        "type,price\nsold,100",
        "type,price,shipping,date,condition,marketplace,title,url,notes\nsold,100,,,,,,,",
        "type\tprice\tshipping\tdate\tcondition\ttitle\nsold\t100",  # trailing cells cut off
    ],
)
def test_what_is_not_filled_in_stays_unknown(text):
    [row] = _parse(text)
    assert row.buyer_shipping_cents is None
    assert row.event_date is None
    assert row.condition is ComparableCondition.UNKNOWN
    assert (row.marketplace, row.title, row.url, row.notes) == ("", "", "", "")


@pytest.mark.parametrize("blank", ["  ", "\t\t", "\xa0\t \t", "\u200b", "\u200b\t\t"])
def test_rows_that_look_blank_are_skipped(blank):
    [row] = _parse(f"{blank}\ntype\tprice\t\n{blank}\nsold\t100\t\u200b\n")
    assert row.price_cents == 100_00


def test_free_shipping_is_a_known_zero():
    assert _read("shipping", "0").buyer_shipping_cents == 0


def test_the_template_is_a_header_with_no_rows():
    assert _parse(template_csv()) == ()
    [row] = _parse(template_csv() + "sold,100" + "," * (len(IMPORT_COLUMNS) - 2))
    assert row.price_cents == 100_00


# Cells


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        ("249.99", 249_99),
        ("$1,249.99", 1_249_99),
        ("1249", 1_249_00),
        ("249.9", 249_90),
        ("0.05", 5),
        ("0", 0),
        (" $ 249.99 ", 249_99),  # how accounting formats are copied
        ("\u200e249.99\u200b", 249_99),  # invisible marks that come along from web pages
        ("$99,999,999.99", 99_999_999_99),  # the most an amount typed by hand can be
    ],
)
@pytest.mark.parametrize("column", ["price", "shipping"])
def test_dollar_amounts_are_read_exactly(column, text, cents):
    row = _read(column, text)
    assert (row.price_cents if column == "price" else row.buyer_shipping_cents) == cents


@pytest.mark.parametrize(
    "text",
    [
        "-5",
        "-$5.00",
        "($5.00)",
        "249.999",
        "€249",
        "249 EUR",
        "C $249",
        "1.249,99",
        "249,99",  # a decimal comma, not 24,999 dollars
        "1,24.99",
        "1 249.99",
        "249.",
        "1e3",
        "NaN",
        "free",
        "$-",  # how accounting formats show zero, but a dash may as well mean "no idea"
        "########",  # a spreadsheet column that was too narrow
        "$100,000,000.00",
        "123456789012",  # an item number in the wrong column
        "9" * 5000,
    ],
)
@pytest.mark.parametrize("column", ["price", "shipping"])
def test_anything_but_a_plain_dollar_amount_is_refused(column, text):
    assert len(_problem(column, text)) < 250


def test_a_price_is_required():
    assert "blank" in _problem("price", "")


def test_a_shipping_problem_explains_the_difference_between_free_and_unknown():
    problem = _problem("shipping", "free")
    assert "0 if shipping was free" in problem
    assert "blank if you do not know" in problem


@pytest.mark.parametrize(
    ("text", "evidence_type"),
    [
        ("sold", ComparableType.SOLD),
        (" SOLD ", ComparableType.SOLD),
        ("Asking", ComparableType.ACTIVE_ASKING),
        ("active", ComparableType.ACTIVE_ASKING),
    ],
)
def test_the_type_says_whether_a_price_was_paid_or_only_asked(text, evidence_type):
    assert _read("type", text).evidence_type is evidence_type


@pytest.mark.parametrize("text", ["", "bought", "sold?", "ended", "Total"])
def test_an_unclear_type_is_refused_rather_than_guessed(text):
    assert "sold or asking" in _problem("type", text)


@pytest.mark.parametrize(
    ("text", "day"),
    [
        ("2026-12-01", date(2026, 12, 1)),
        ("12/1/2026", date(2026, 12, 1)),
        ("02/29/2024", date(2024, 2, 29)),
        ("2026-12-22", TODAY),
        ("", None),
    ],
)
def test_dates_are_read_year_first_or_american(text, day):
    assert _read("date", text).event_date == day


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-23",  # tomorrow
        "2026-02-30",
        "31/12/2026",
        "12/1/26",
        "20261201",
        "2026-W49-2",
        "Dec 1, 2026",
        "46357",  # a date shown as a plain number
    ],
)
def test_impossible_future_and_unclear_dates_are_refused(text):
    _problem("date", text)


@pytest.mark.parametrize(
    ("text", "condition"),
    [
        ("new", ComparableCondition.NEW),
        ("Open box", ComparableCondition.OPEN_BOX),
        ("open-box", ComparableCondition.OPEN_BOX),
        ("used_tested", ComparableCondition.USED_TESTED),
        ("Used, tested", ComparableCondition.USED_TESTED),
        ("Used (untested)", ComparableCondition.USED_UNTESTED),
        ("FOR PARTS", ComparableCondition.FOR_PARTS),
        ("Unknown", ComparableCondition.UNKNOWN),
        ("", ComparableCondition.UNKNOWN),
    ],
)
def test_conditions_are_read_from_values_and_labels(text, condition):
    assert _read("condition", text).condition is condition


@pytest.mark.parametrize(("key", "name"), CONDITION_CHOICES)
def test_the_names_of_the_pages_are_taken_back(key, name):
    for text in (name, name.upper(), name.lower()):
        assert _read("condition", text).condition is ComparableCondition(key)
        # In a file with commas, a spreadsheet puts a name with a comma in quotation marks.
        [row] = _parse(f'type,price,condition,title\nsold,100,"{text}",Ryzen\n')
        assert (row.condition, row.title) == (ComparableCondition(key), "Ryzen")


@pytest.mark.parametrize("text", ["Used", "mint", "tested", "-"])
def test_an_unclear_condition_is_refused_rather_than_guessed(text):
    assert "used untested" in _problem("condition", text)


@pytest.mark.parametrize(
    "url", ["https://www.ebay.com/itm/1?x=a%20b&y=2#photos", "HTTPS://EXAMPLE.COM/1"]
)
def test_https_links_are_kept_as_written(url):
    assert _read("url", url).url == url


@pytest.mark.parametrize(
    "url",
    [
        "http://www.ebay.com/itm/1",
        "www.ebay.com/itm/1",
        "javascript:alert(1)",
        "https://owner:secret@example.com/1",
        "https://owner@example.com/1",
        "https://",
        "https://:443/1",
        "https://[broken/1",
        "https://example.com/1 (seller says boxed)",
    ],
)
def test_other_links_are_refused_without_repeating_a_password(url):
    problem = _problem("url", url)
    assert "https://" in problem
    assert "secret" not in problem


@pytest.mark.parametrize(
    ("column", "limit"), [("marketplace", 100), ("title", 300), ("url", 2000), ("notes", 1000)]
)
def test_text_is_limited_to_what_a_comparable_can_hold(column, limit):
    longest = "https://example.com/".ljust(limit, "x")
    assert getattr(_read(column, longest), column) == longest
    assert str(limit) in _problem(column, longest + "x")


def test_the_longest_accepted_row_fits_a_comparable():
    link = "https://example.com/"
    [row] = _parse(
        "type,price,date,marketplace,title,url,notes\n"
        f"sold,1.05,2026-12-22,{'m' * 100},{'t' * 300},{link.ljust(2000, 'u')},{'n' * 1000}\n"
    )
    Comparable(
        evidence_type=row.evidence_type,
        source=row.marketplace,
        price=Money(Decimal(row.price_cents).scaleb(-2)),
        observed_date=TODAY,
        condition=row.condition,
        event_date=row.event_date,
        title=row.title,
        source_url=row.url,
        notes=row.notes,
    )


@pytest.mark.parametrize("text", ["=1+1", "+1 cable", "-50% deal", "@SUM(A1)", "'quoted", "0012"])
def test_text_that_looks_like_a_formula_is_only_text(text):
    assert _read("title", text).title == text


@pytest.mark.parametrize(
    "hidden",
    ["\x00", "\x07", "\x0b", "\x1b", "\x1f", "\x7f", "\x85", "\udce9"],  # last: undecoded byte
)
@pytest.mark.parametrize("column", ["type", "price", "title", "notes"])
def test_control_characters_are_refused_and_not_repeated(column, hidden):
    problem = _problem(column, f"1{hidden}00")
    assert "hidden" in problem
    assert hidden not in problem


# Quotation marks, commas and line breaks


def test_quotation_marks_in_a_title_do_not_swallow_the_rows_below():
    rows = _parse(
        "type\tprice\ttitle\n"
        'sold\t100\t"READ" RTX 3080\n'
        'sold\t110\t"As is RTX 3080\n'
        'sold\t120\tDell 27"\n'
        'sold\t130\t"Boxed ""FE"" card"\n'
        "sold\t140\tplain\n"
    )
    assert [row.title for row in rows] == [
        '"READ" RTX 3080',
        '"As is RTX 3080',
        'Dell 27"',
        'Boxed "FE" card',
        "plain",
    ]


@pytest.mark.parametrize(
    "text",
    [
        'type,price,title\nsold,100,"As is RTX 3080\nsold,$110,Dell 27"\n',
        'title,price,type\n"As is RTX 3080,100,sold\nDell 27",$110,sold\n',
        'title\ttype\tprice\tnotes\nRTX 3080\tSold\t100\t"As is\nDell 27"\tSold\t$110\tboxed\n',
    ],
)
def test_a_stray_quotation_mark_that_joins_two_rows_is_reported(text):
    [problem] = _error(text).problems
    assert problem.startswith("Row 2: a quotation mark ")


def test_a_note_may_hold_commas_and_line_breaks():
    notes = "box, cable\nsold, as is\nworth, 20"  # no line has both a type and a price in place
    [row] = _parse(f'type,price,notes\nsold,100,"{notes}"\n')
    assert row.notes == notes


def test_a_fully_quoted_export_with_a_byte_order_mark_is_read():
    [row] = _parse('\ufeff"Type","Price"\r\n"sold","$1,249.99"\r\n')
    assert row.price_cents == 1_249_99


def test_quoted_cells_may_have_spaces_around_them():
    [row] = _parse('type, price, title\nsold, "$1,249.99" , "RTX 4090, FE"\n')
    assert (row.price_cents, row.title) == (1_249_99, "RTX 4090, FE")


def test_a_cell_with_line_breaks_stays_one_cell_and_counts_as_one_row():
    text = 'type\tprice\ttitle\tnotes\r\nsold\t{}\t"RTX\r\n3080"\t"box included\r\nno cable"\r\n'
    [row] = _parse(text.format(100))
    assert (row.title, row.notes) == ("RTX 3080", "box included\nno cable")
    problems = _error(text.format("free") + "sold\tfree\n").problems
    assert [problem[:12] for problem in problems] == ["Row 2: price", "Row 3: price"]


@pytest.mark.parametrize(
    "text",
    [
        "type,price\nsold,$1,249.99\n",
        "type,price,shipping,title\nsold,$1,249.99,15,RTX 4090\n",
        "type,price,shipping,title\nsold,$1,249.99\n",  # would be $1.00 plus $249.99 shipping
        "type,price,shipping\nsold,$1,000.00\n",
        "type,price,shipping\nsold,\u200e$\xa01,249.99\n",  # invisible mark, no-break space
        "type,price,title\nsold,$1,249.99\n",
    ],
)
def test_a_price_cut_in_two_at_its_comma_is_refused_rather_than_misread(text):
    [problem] = _error(text).problems
    assert problem.startswith("Row 2: price ")
    assert "comma" in problem


@pytest.mark.parametrize(
    ("text", "price", "shipping"),
    [
        ("type,price,shipping\nsold,45,12.50", 45_00, 12_50),
        ("type,price,shipping\nsold,250,120.00", 250_00, 120_00),
        ("type,price,shipping\nsold,85.00,120", 85_00, 120_00),
        ("type,shipping,price\nsold,12,250", 250_00, 12_00),
        ("type\tprice\tshipping\nsold\t85\t120", 85_00, 120_00),
    ],
)
def test_a_price_next_to_its_shipping_is_not_mistaken_for_one_number(text, price, shipping):
    [row] = _parse(text)
    assert (row.price_cents, row.buyer_shipping_cents) == (price, shipping)


@pytest.mark.parametrize(
    "text",
    [
        "type,price,title\nsold,100,RTX 3080, boxed\n",
        "type\tprice\nsold\t100\tboxed\n",
        "type\t\tprice\nsold\tboxed\t100\n",
    ],
)
def test_text_without_a_column_name_is_reported_not_dropped(text):
    [problem] = _error(text).problems
    assert problem.startswith("Row 2: ")
    assert '"boxed"' in problem


def test_a_stray_spreadsheet_cell_does_not_hide_the_other_problems_of_its_row():
    stray, price = _error("type\tprice\nsold\t€5\tboxed\tno cable\n").problems
    assert "boxed" in stray and "no cable" in stray
    assert price.startswith("Row 2: price ")


def test_an_unquoted_comma_is_one_problem_although_it_shifts_the_cells_after_it():
    [problem] = _error("type,price,title,date\nsold,100,RTX 3080, boxed,2026-12-01\n").problems
    assert "quotation marks" in problem


# The header row


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("price,title\n100,RTX\n", '"type"'),
        ("type,title\nsold,RTX\n", '"price"'),
        ("type,price,Colour,seller\nsold,100,red,bob\n", '"Colour", "seller"'),
        ("type,price,Price\nsold,100,200\n", '"price"'),
        ("type,price,no\x00te\nsold,100,x\n", '"no?te"'),
        ("type;price\nsold;100\n", '"type;price"'),  # neither commas nor tabs
        ("sold,249.99,eBay\nsold,260,eBay\n", '"sold, 249.99, eBay"'),  # no header at all
        ("My sheet\t\t\ntype\tprice\t\nsold\t100\t\n", '"My sheet"'),  # a title above it
    ],
)
def test_a_header_problem_is_named_once_and_not_repeated_for_every_row(text, named):
    [problem] = _error(text).problems
    assert named in problem


@pytest.mark.parametrize("text", ["", "\ufeff", " \r\n\t\t\r\n", ",,,\n"])
def test_an_empty_paste_is_explained(text):
    [problem] = _error(text).problems
    assert "nothing to import" in problem


# Reporting


def test_every_bad_row_is_reported_at_once_by_its_row_in_the_spreadsheet():
    error = _error(
        "type,price,date,colour\nsold,100,2026-12-01,\nbought,€5,someday,\n,,,\nsold,,2026-12-01,\n"
    )
    header, *rows = error.problems
    assert "colour" in header
    assert [problem.split(" ")[:3] for problem in rows] == [
        ["Row", "3:", "type"],
        ["Row", "3:", "price"],
        ["Row", "3:", "date"],
        ["Row", "5:", "price"],
    ]


def test_at_most_twenty_problems_are_listed_and_the_rest_are_counted():
    twenty = _error("type,price\n" + "sold,free\n" * 20)
    assert (len(twenty.problems), twenty.omitted) == (20, 0)
    assert str(twenty) == "\n".join(twenty.problems)
    many = _error("type,price\n" + "sold,free\n" * 23)
    assert (many.problems, many.omitted) == (twenty.problems, 3)
    assert str(many).splitlines()[-1] == "And 3 more."


def test_a_paste_is_limited_to_one_hundred_filled_rows():
    hundred = "type,price\n" + "sold,100\n\n" * 100
    assert len(_parse(hundred)) == 100
    [problem] = _error(hundred + "sold,100\n").problems
    assert "101" in problem and "100" in problem
