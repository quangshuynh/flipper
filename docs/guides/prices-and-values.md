# Prices and values

What is it worth? Flipper answers that from prices that you looked up yourself. It is the same for
something you own, on the **Research** tab of the item, and for a [possible
purchase](possible-purchases.md), on its page.

Flipper looks up no prices for this and does not guess. As we read it, the license of eBay's API
does not allow its data to be used for suggesting prices, and marketplaces do not allow programs to
collect their pages. So a person reads them, and Flipper does the arithmetic and keeps the evidence.

Only the older [analysis of exported listings](analysis.md#part-prices) estimates with a list of
part prices of its own. An item that you record from it shows that estimate under **Before you
bought it**. It never counts as what the item is worth.

## Two kinds of prices

| Kind | What it is | What it does |
| --- | --- | --- |
| **Sold price** | What a buyer paid | It is the only thing an estimate is made of |
| **Asking price** | What a seller wants | It is shown beside the estimate and never changes it, because nobody has paid it yet |

An ended or missing listing is not a sale. Enter a price as sold only when the page says that it
was.

## Look it up

**Look it up** has links that open a search on each marketplace in a new tab: what eBay buyers paid,
and what sellers ask on eBay, Facebook Marketplace, Mercari, r/hardwareswap, and Swappa. The search
starts with the brand and model of the item, or with its title. Change the text and choose **Update
links** when the results do not fit.

Flipper writes these links and never opens them itself. Some marketplaces show their results only
when you are signed in there.

## Add a price

Only the kind and the price are required. Every further detail makes the estimate more trustworthy:

- **Shipping the buyer paid** counts as part of the price, because the buyer paid it. Blank means
  that you do not know, and 0 that it was free.
- **Sold on** tells how old the evidence is. A sale without a date counts as an old one.
- **Condition** is compared with the condition of your item.
- **Where**, the title, and the link help you to find it again.

When the other one was better or worse than yours, use **Adjust for differences**. Say by how many
percent or by what amount, and why. A minus sign lowers the price: `-20.00` with the reason "Came
with the box" takes USD 20.00 off. The price that you entered stays as it is, and the list shows
both.

A price counts for everything that you bought or would buy together, so for a lot it is the price of
the whole lot. When you have a lot of three drives and find only single ones, enter what one brought
and adjust it by 200 percent, with a reason such as "three of them".

**Leave out** keeps a price in the list without counting it, for example because it turned out to be
another model. **Count again** brings it back.

### Several at once

**Paste several from a spreadsheet** takes rows with these columns, and only `type` and `price` are
needed:

```text
type,price,shipping,date,condition,marketplace,title,url,notes
```

`type` is `sold` or `asking`, amounts are in US dollars, and dates look like `2026-12-05`.
`condition` takes the names that you see on the pages, such as "Used, tested working", and the short
ones of the commands, such as `used_tested`. Rows that are copied from a spreadsheet work as they
are, and there is a link to an empty one. Up to 100 rows are taken at a time. Flipper adds all of
them or none, and names every row that it could not read. A row that is already in the list is
skipped. An item or a possible purchase can hold 100 prices.

## How the estimate is made

The estimate is the price in the middle of all sold prices that count, after your adjustments. One
unusual sale does not move it much. With four sold prices or more, the range covers the middle half
of them, and with fewer it runs from the lowest to the highest.

The confidence starts high, and each of these lowers it:

| Question | One step down | Two steps down |
| --- | --- | --- |
| How many sold prices are there? | Three or four | One or two |
| How old are they? | Fewer than half are from the last 90 days | Fewer than half are from the last 180 days, or none has a date |
| Do they agree? | The range is wider than 40% of the estimate | |
| Do they match the condition of your item? | Fewer than half match it without an adjustment | Yours is for parts or not working, and none of the others was |

What working ones bring says little about a broken one, and an adjustment does not change that. As
soon as one of the prices is from a broken one, this row is judged as for any other item.

No step down is high confidence, one is medium, and two or more are low. The page always says which
of these it was. **What this estimate leaves open** names the rest, such as sales that do not say
whether shipping was extra. If the condition of your item is not recorded, the conditions are not
compared, and that is named there too.

The drawing shows every price as a dot on one scale, with the range behind them and a line for the
estimate, and for something you own also lines for what you paid and what you ask. What you ask is
drawn with the shipping that the buyer pays, like the prices you found. While that is unknown, the
line says **at least**. For a possible purchase, the lines are what the seller asks and what to pay
at most, both with the shipping to you.

## Give an item its value

An estimate changes with every price you add. The **value** of an item is a decision, and it is what
the [dashboard](reports-dashboard.md#where-your-money-is) and [Insights](historical-insights.md) add
up. There are two ways to set it:

- **Use USD … as its value** keeps today's estimate, with its range and its confidence.
- **Enter your own value** is for something that nobody else sells, or where you know better. It
  asks for the day and has room for how you know.

A value is what a buyer pays in all, with shipping, because the prices that you found count that way
too. The [Pricing tab](pricing-and-fees.md) takes the shipping off again to compare it with your
asking price.

A value is never edited. A new one is a new entry with its own day, and the others stay under
**Earlier values**. The one with the latest day counts, so a value from your old notes can be added
at any time. After 90 days a value counts as old, and the dashboard asks you to check it.

A value is for the [condition](hardware-details.md#condition) that the item was in. When the item
turns out to be broken and you change its condition, the value from before stops counting: in the
totals, in the unrealized profit, and on the Pricing tab. The pages say what it was for, as in "USD
340.00 was for a tested one", until you give the item a new one. When you change the condition back,
the old value counts again. A value from a time when no condition was entered counts for every
condition except **For parts or not working**.

While you have found prices and not chosen a value, the pages say so, as in "5 sold prices found, no
value chosen yet".

**More than it cost** compares the value with what the item cost you, before selling costs. Nobody
has paid that difference yet. The [Pricing tab](pricing-and-fees.md) says what would be left after
fees and shipping. When the item is sold, Flipper compares what the buyer paid with the last value
that you had entered before the sale for the condition it was sold in, unless there is an [estimate
from its purchase](historical-insights.md#how-good-your-estimates-were).
