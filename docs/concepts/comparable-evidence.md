# Comparable evidence

What is something worth? The best answer is what similar things were sold for a short while ago.
Flipper collects such prices, but it takes them from you, because no service open to it reports
them.

## Two kinds that never mix

- A **sold price** is what a buyer paid.
- An **asking price** is what a seller hopes for.

They are counted, shown, and summarized apart. An asking price never fills in for a missing sold
price, and an offer that disappeared is not taken as sold. Amounts in different currencies are kept
apart as well, because Flipper does not convert.

Every price carries where it came from, when it was sold, when you saw it, and the condition of the
thing. A day or a condition that you do not know stays unknown. Flipper does not open the links and
does not check the prices, so they are marked as your own research.

## Where they belong

| You are looking at | The prices are kept | How many count |
| --- | --- | --- |
| An [item](../guides/prices-and-values.md) in your inventory | With the item, for good | All that you did not leave out, 100 at most |
| A [possible purchase](../guides/possible-purchases.md) | With it, and they move to the item when you buy it | The same; a snapshot keeps the newest 25 |
| An [eBay listing](../guides/ebay-discovery.md) from the search | Only until Flipper restarts, unless you save a snapshot | 25 at most |

## What Flipper makes of them

For items and possible purchases, Flipper works out an estimate with a range and says how much to
trust it. [Prices and values](../guides/prices-and-values.md) explains every step. The estimate is a
proposal: it becomes the value of an item, or the expected selling price of a possible purchase,
only when you choose it.

The [Deal Score](deal-intelligence.md#explainable-deal-score-v1) of a possible purchase takes the
median from this estimate, so both speak of the same amount. A snapshot keeps the prices as you
entered them, without shipping and adjustments, and the explanation of its score names the median
with both.

The page of an eBay listing from the search has no such estimate. Its score takes the prices as you
noted them, without any weighting: how many there are, the lowest, the highest, and the median. With
an even number of prices, the median is the exact mean of the two in the middle.

The weak points are named in words instead of being hidden in a score: fewer than three prices,
sales older than 180 days, mixed or unknown conditions, unknown days, only asking prices, or several
currencies.

## What they cannot tell you

A few prices do not show how many similar things did not sell, or how long the others took. Flipper
therefore works out neither a demand nor a time until something sells. The days that a possible
purchase should take to sell are your own assumption, and your own sales show later how good it was.

## Where the prices come from

- You type them in, one by one, or [paste rows from a spreadsheet](../guides/prices-and-values.md).
- Your own earlier sales are good evidence too. Flipper does not add them on its own, so enter them
  like any other price.
- eBay's API for developers only returns offers that are still running. None of these estimates use
  it, because asking prices would mislead you, and because the license, as we read it, does not
  allow it. The older [analysis of exported PC listings](../guides/analysis.md#part-prices) is
  separate and can use a price list of its own.
- Flipper does not read web pages of marketplaces.

A source that may be used later has to say what kind of price it reports, where it comes from, and
when it was, and its terms have to allow it.
