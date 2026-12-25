# Reports and dashboard

The dashboard says what is waiting for you, where your money is, and what happened last. It only
reads local records, so it works without eBay. Without any records it shows how to start instead.

## What needs doing

Every line is something that really waits. It says how many there are and which ones, and it leads
to the place where the thing is done: straight to a single item or sale, or to a list of exactly
those when there are several. A line disappears when nothing is left to do.

| Line | What it counts | What ends it |
| --- | --- | --- |
| Offers waiting for your answer | Offers for items in stock that you have not accepted, declined, or countered. A counter-offer waits for the buyer, so it does not count. | Your answer |
| Listings still online for something that is gone | Active listings of items that are sold or archived. | Ending the listing on the marketplace, then in Flipper |
| Accepted offers without a sale | Offers for items in stock that you and the buyer agreed on. | Recording the sale, or reopening the offer |
| Items not listed yet | Items with the status **acquired**. | Listing or archiving the item |
| Items without a purchase price | Items in stock, and items that you wrote off, because their loss is unknown without it. Something you got for free has a price, which is zero. | Entering what you paid, or [saying that you will never know it](acquisition.md#when-you-will-never-know) |
| Sales with unknown costs | Sales with a selling cost that you have not confirmed, or with an unknown cost of the item. | Confirming or entering each of them, or saying that you will never know it |
| Items that need a value | Items in stock without a value, with one for another condition than the item is in now, or with one that is older than 90 days. | A new value on the item's **Research** tab |
| Listings with the same price for more than 30 days | Active listings of items in stock whose price you have neither changed nor kept for that long. Once you have accepted an offer, the asking price does not matter any more. | A new price, or **Keep this price** on the page of the listing |
| Items without photos or files | Items in stock without an attachment. | Attaching a file; the item page shows the command |
| Listed items that are not linked to eBay | Items listed on eBay that lack the item ID or the SKU by which Flipper recognizes them. Only once you have [connected eBay](ebay.md), because Flipper reads nothing from it before. An item that is only listed somewhere else needs no link. | Entering both |

The first two stand out in color, because somebody else is affected: a buyer is waiting, or can
still buy something that you no longer have. The **To do** filter of the inventory list uses the same
checks as the dashboard, so a number and its list always agree.

Under **Gaps in your records**, that filter also finds what nothing on the dashboard asks for: items
in stock whose cost is not fully known, items in stock without a condition, every item without a
purchase date, and items that are marked as sold
[without a sale](listings-and-offers.md#marked-as-sold-but-no-sale-is-recorded). A cost that you will
never know is part of this too. In the list of sales, **Costs still to enter** leaves it out, and
**Some cost is unknown** includes it.

## Where your money is

**In stock** covers everything that is acquired or listed.

- **What it cost you** adds up purchase prices, sales tax, shipping, repairs, and trips. When a part
  is unknown, the note says that the amount is *at least* that, and for how many items.
- **What it is worth** adds up the [values](prices-and-values.md#give-an-item-its-value) that you
  gave your items. A value for another condition than the item is in now does not count. The note
  says how many items have a value, and how many values are older than 90 days.
- **Unrealized profit** compares the two, before selling costs. Only items with both a price and a
  value can be compared, so it is usually not the difference between the two amounts above. The note
  names the two amounts that it does compare.

**Earned** covers what you sold.

- **Realized** results are final, because every cost is known. What you lost on items that were
  thrown away, lost, or sent back is taken off. "This month" is the month on your own calendar.
- **Provisional** results still lack a cost, so a profit is shown as *at most* and a loss as *at
  least*. After a return, fees can still come back, so the amount is what you know *so far*. These
  results are never added to the realized ones. An item that you lost without a sale counts here too,
  while a part of what it cost you is unknown.

A sale without any result is named as well. That happens when the item has no purchase price, when
it came back and the refund is unknown, or when the sale was in another currency, because Flipper
does not convert currencies.
[Insights](historical-insights.md) shows the same results month by month.

## Reports on the command line

| Command | What it prints |
| --- | --- |
| `python main.py reports summary` | Inventory, sales, and what was written off, in total |
| `python main.py reports portfolio` | What is in stock, what it cost, and what it is worth |
| `python main.py reports monthly` | What each month earned, and each year if there is more than one |
| `python main.py reports inventory` | Every item with its dates and days held |
| `python main.py reports sales` | Every sale with its costs, profit, and state |
| `python main.py reports valuation` | How close your estimates came to what buyers paid |
| `python main.py reports check` | Records that contradict each other. It corrects nothing |
| `python main.py reports export inventory` or `sales` | The records as [CSV](data-export.md) |

The reports use the same calculations as the web pages, and none of them stores a total. `--from`
and `--to` include both days: the day of the sale in UTC for sales, the day an item left your stock
for write-offs, and the day you got the item for inventory. The inventory part of `summary` always
describes today.

`summary` ends with the **realized result**, which is the realized profit less what was written off.
`portfolio` and `monthly` name what you archived without a loss, such as an item that you kept.
What it had cost you is in none of the results.

## Phone and small screens

The same server-rendered pages adapt to phones (from 360 CSS pixels wide) and to desktop. There is
no separate mobile app, script, or menu. Below 900 pixels the primary navigation wraps into a grid,
so every destination stays visible without sideways swiping, and **Sign out** (hosted mode) sits
beside the Flipper brand. On phones, each row of a list such as inventory or sales becomes a block
of its own, with the name of every column beside its value. Tables that keep their shape scroll
sideways inside their own panel, also with the keyboard. Long titles, identifiers, filenames, and
exact amounts wrap instead of widening the page.

On phone or touch layouts, form controls render text at 16 pixels or larger, so iOS Safari does
not zoom in when a field is focused, and primary controls are at least 44 pixels tall. Money fields
request a decimal keypad and whole-number fields a numeric keypad; these are keyboard hints only,
and the server still validates every value exactly. Pinch-to-zoom is deliberately left enabled for
accessibility. [Phone access](phone-access.md) explains how to open Flipper on a phone at home, and
[Web security](../operations/web-security.md) how signing in works.
