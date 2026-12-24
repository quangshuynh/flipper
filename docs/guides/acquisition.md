# Add what you bought

Everything you own gets a number, such as **Q0001**. The number is never used again, not even after
the item is sold or archived, so you can write it on the box.

## Add an item

Choose **Inventory**, then **Add an item**. Only the title is required. The rest can wait, and
Flipper shows what is still missing.

| Field | What to enter |
| --- | --- |
| **Title** | What it is, for example "Ryzen 7 7700X". Listings can use another title later |
| **Category** | Decides which [details](hardware-details.md) Flipper asks for. **Not recorded** counts as a general item until you choose one |
| **Condition** | Blank means that you have not recorded it yet |
| **Bought from**, **Bought on** | Where and when. The date starts the time you have held it. Leave it blank if you no longer know it |
| **Price**, **Tax**, **Shipping to you** | See [what it cost you](#what-it-cost-you) below |
| **Notes** | For yourself. They never appear in a listing |

Each unit gets an item of its own, because each one is sold for its own price. **Add another like
it** on the page of an item copies the title, the source, the date, the category, and the
specifications, so the second memory kit takes a few seconds.

**Add and enter the next one** is the quick way to enter everything that you already own. It adds
the item and opens the form again. Where and when you bought the last one is filled in, and so is
the tick for **The price is everything I paid**. For things from one place, a title and a price are
then all you type.

There are more ways to get an item into the inventory:

- **I bought it** on a [possible purchase](possible-purchases.md#decide) fills in the form. The
  prices you found move to the new item, and so do the parts of your plan that count for it.
- **I bought it** on the page of an [eBay listing](ebay-discovery.md) asks for what you paid in
  total, the date, and the source.
- An active eBay listing of your own can be [imported](ebay.md). Flipper then does not know what you
  paid, and says so.
- The [command line](../reference/cli.md) can add an item as well.

An item remembers where it came from in its
[history](inventory-attachments.md#history-and-mistakes). The marketplace fields of an item are for
**your own** listing, so buying something on eBay leaves them empty.

## What it cost you

What you paid is more than the price. Enter **Price**, **Tax**, and **Shipping to you** on their
own, or tick **The price is everything I paid** when tax and shipping are included or there were
none.

!!! important "Blank is unknown, 0 is zero"
    A blank field means that you do not know the amount. Flipper never counts it as zero. The total
    then says **Known so far**, and the profit of a sale stays provisional until the amount is
    there. Enter 0 where there really was no cost.

The **Costs** tab of the item adds everything up like a receipt. You can correct what you paid at
any time, also after the sale. The profit of the sale follows.

### When you will never know

Some amounts are gone for good, such as the price of something you have had for years. Choose **I
will never know it** below the total. The cost stays unknown: Flipper counts nothing for it, and no
result becomes final without it. It only stops asking, so the item or its sale leaves the [list of
things to do](reports-dashboard.md#what-needs-doing). If the amount turns up after all, enter it
like any other. What you said comes back when you take that amount out again. **Ask for it again**
takes the statement back.

This covers what is unknown at that moment. When something else turns out to be missing later,
Flipper asks for that.

### Costs that came later

**Added since** is for everything you spend on the item afterwards. Choose what it was for:

| It raises the cost | It lowers the cost |
| --- | --- |
| Repair or service | Refund from the seller |
| Replacement parts | Rebate or cashback |
| Accessories bought for it | |
| Cleaning and packing supplies | |
| Testing | |
| Other cost | |

**Void** takes a cost out of the total when it was entered by mistake. It stays in the list of
voided costs, and **Restore** brings it back.

What selling the item costs you, such as fees and the shipping label, belongs to the
[sale](sales-accounting.md) and not here.

## Record actual sourcing travel

If you drove to fetch the item, enter the trip under **Actual sourcing travel**: the miles, the
minutes, the fuel, and other expenses such as tolls. Fuel and other expenses are costs of the item,
in whole cents like every other amount. Miles and minutes are only for you, because Flipper does not
put a price on your time.

A trip whose fuel or other expense is blank has an unknown cost, so a sale stays provisional until
both are entered. Enter 0 where there was none. An item without a recorded trip has no trip cost,
and nothing is missing.

You enter what really happened. Flipper takes nothing over from an estimate you made before buying,
and only reminds you of it when you add the item. It uses no map, no GPS, and no gas prices. **Clear
actual travel** removes the trip. It is not a mileage log for your taxes.

!!! note "Different from earlier versions"
    Earlier versions counted a trip as complete when only one of the two amounts was known. A sale
    with such a trip now goes back to provisional until you enter the other amount. They also took
    fractions of a cent, such as 7.125, which now count rounded to a cent everywhere, here as
    USD 7.13. No recorded amount changes.

## From an exported feed

If you use the [feed analysis](analysis.md), `acquire` turns one of its listings into an item and
keeps the value it had estimated:

```bash
python main.py acquire --feed data/listings.json --listing-id LISTING_ID --cost 241.37 --date 2026-09-16
```

The cost is what you paid in total. The asking price and the estimates of the feed never take its
place. The item and its first valuation are saved together or not at all. The listing IDs of a feed
are not unique for ever, so repeat the command only when the first attempt failed.
