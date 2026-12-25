# Insights

**Insights** shows what your stock is worth today, what each month earned, how good your estimates
were, and how your completed sales compare by source and by category. It describes your records. It
does not rank anything, recommend a purchase, or predict a result.

## Three kinds of results

| Name | What it is | How it is shown |
| --- | --- | --- |
| **Realized** | The result of a sale with every cost known | A final amount |
| **Provisional** | The result of a sale with a cost that is still unknown | *At most* a profit, or *at least* a loss, because the missing cost can only make it worse. *So far* after a return, while fees can still come back |
| **Unrealized** | The value of what is in stock compared with what it cost, before selling costs | A difference that nobody has paid yet |

The three are never added up. What is unknown is left out, counted, and named, and it never counts
as zero. A zero that you entered is a known amount. A sale has no result at all while the purchase
price of the item is unknown, or the refund when it came back. Other currencies are listed but never
converted, so a sale in euros of an item that cost US dollars has none either.

## In stock today

The amounts are those of the [dashboard](reports-dashboard.md#where-your-money-is). Below them:

- **Held on average** counts the days since you got each item. The note says how many items it
  leaves out because their purchase date is unknown.
- **Listed** and **Not listed yet** say how long those items have been online or waiting, on average.
- Every count leads to the list of the items that it counts.

The share of your stock that sells in a month is not shown. That needs to know what was in stock
when an earlier month began, and the records do not say that.

## Earned by month

The drawing covers the last twelve months. The table below it has the same months as numbers, newest
first, and what they add up to: all months together, and every calendar year once there is more than
one. Months before that are under **Earlier months** if something happened in them.

- A solid blue bar is the realized profit of a month, less what you lost on items that were thrown
  away, lost, or sent back in it. A loss goes down from the zero line. If a seller refunded more
  than an item had cost you, the page calls it **gained on refunds**.
- A narrower dashed bar beside it is the provisional profit. The two are never stacked.
- A month without a solid bar has no final result, which is not the same as a result of zero. That
  one is a flat mark on the zero line.

Point at a month to read its amounts. A sale belongs to the month in which it was sold. When it
comes back later, the refund and its costs change that month and not the one of the return. An item
that was thrown away, lost, or sent back belongs to the month in which it left your stock, and its
loss is provisional while a part of its cost is unknown.

Below the table is a link to the sales that still have unknown costs. Their profit becomes final
once you confirm or enter them.

An item that you kept, split, or archived for another reason is neither a sale nor a loss, so no
result includes what it cost you. A sentence below the table names those amounts for each reason,
because the money left your stock all the same.

## How good your estimates were

This compares what you expected something to sell for with what its buyer paid. An item can have
more than one estimate, and the first of these that exists counts:

1. The analysis saved with the purchase. `python main.py acquire` saves one, and
   `python main.py inventory attach-valuation` adds one to an item that you already have.
2. The expected selling price of the possible purchase that the item was.
3. The last value that you noted on its **Research** tab.

An estimate from the day of the sale still counts. One that was made after the sale knew the answer
already, so it does not, whichever of the three it is. For a value, the moment you entered it
decides, whatever day it carries.

An estimate for another condition than the one you sold it in is passed over, and the next one
counts. What a working graphics card should bring says nothing about one that you sold for parts.
What you expected of an untested or a broken one still counts when you sold it tested or repaired,
because that is what you bought it for.

Only an estimate in the currency of the sale can be compared, because nothing is ever converted. A
sale that came back is left out. Open the list below the numbers to see every sale beside its
estimate and where that came from. The page of a sale shows the same comparison.

**Off by, on average** ignores the direction of the errors. **In the middle** and **On average** say
whether the estimates were too high or too low. Errors in both directions cancel out there, so
*neither too high nor too low* does not mean that every estimate was right.

## Completed sales

The time range changes everything below it and nothing above it. It ends today and goes by the day of
the sale, and both its first and its last day count.

| Term | Meaning |
| --- | --- |
| Median profit | The realized profit in the middle. One unusual sale does not move it. |
| Median return | Profit compared with what the item cost, again the one in the middle. An item that cost nothing has no return. |
| Time to sell | Whole days from getting the item to selling it |
| Margin | Profit compared with what buyers paid |

**Where the money went** has a line for each kind of result in each currency: what buyers paid, what
the items cost, what selling them cost, and what was left. What an item cost includes the sales tax,
shipping, repairs, and [trips](acquisition.md#record-actual-sourcing-travel) recorded for it.

A sale whose item came back is not a completed sale, so it has no part in the medians, the time to
sell, or the number of items sold. What it cost you is still part of the realized profit.

**By source** uses the source as you entered it. **By category** uses the category that you chose for
the item. An item that is still a general item takes the category of the
[research](research-history.md) linked to it, if all of that research agrees. Flipper does not guess
a category from a title, so some items stay **Unknown**. Groups are ordered by their number of
sales, then by name, and fewer than three sales are marked as a small sample.

## Days and rounding

Days and months are counted in UTC, like in every report. Only the question which month is still
running follows your own calendar. Medians and averages are rounded for display to a cent, a day,
or a tenth of a percent, and nothing is calculated from a rounded amount.

The page that used to be at `/analytics` is part of Insights, and its address leads here.
