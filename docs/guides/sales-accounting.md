# Sales and what you earned

A sale gets a number of its own, such as **S000001**, and a page that adds up what it earned you.
Flipper says which part of that is certain, and it never counts a cost you have not entered as zero.

## How a sale gets in

- **You record it.** Use **Record the sale** on the [Selling
  tab](listings-and-offers.md#record-the-sale) of the item. This works for every marketplace and for
  a cash sale at your door.
- **You import it from eBay.** Under **Sales**, choose **Import from eBay**, look at the orders of
  the last 30 days, and import those that match an item. [eBay seller
  integration](ebay.md#orders-and-finances) explains when an order matches. Nothing is imported on
  its own, and importing the same order again changes nothing.

Flipper stores no names, addresses, or messages of buyers. Leave them out of your notes as well.

## How it adds up

The receipt on the page of the sale follows the money. For example:

| Line | Amount |
| --- | ---: |
| Price | USD 90.00 |
| Shipping the buyer paid | USD 9.50 |
| Marketplace fees | USD -15.01 |
| Shipping you paid | USD -8.40 |
| Refunds | USD 0.00 |
| Other costs and credits | USD 0.00 |
| **Left after selling costs** | **USD 76.09** |
| Purchase price | USD -50.00 |
| Purchase tax | USD -4.00 |
| Shipping to you | USD -6.00 |
| **Realized profit** | **USD 16.09** |
| Realized margin | 16.2% |
| Return on its cost | 26.8% |

- **What the buyer paid** is the price and the shipping they paid you, here USD 99.50. The
  marketplace may collect sales tax on top, say USD 7.96, so the buyer sees USD 107.46 at the
  checkout. That tax was never yours. It counts neither as income nor as a cost.
- **Shipping the buyer paid** and **Shipping you paid** are two amounts. The first is income, the
  second a cost.
- **What the item cost you** comes from its [Costs tab](acquisition.md#what-it-cost-you): the price,
  tax, shipping to you, repairs, and the trip to fetch it. If you correct it there, the sale
  follows.
- **Margin** is the profit compared with what the buyer paid. **Return on its cost** is the profit
  compared with what the item cost you.

Everything is counted in whole cents. If the buyer paid in another currency, there is no profit to
show, because Flipper does not convert currencies.

## Realized or provisional

A result is **realized** when nothing about it is open any more:

1. Each of the four selling costs is recorded or confirmed as zero: marketplace fees, shipping you
   paid, refunds, and other costs and credits.
2. Every cost of the item is known: the price, the tax, the shipping to you, and both amounts of a
   trip that you recorded.

Until then it is **provisional**. The page names what is missing and takes you there with **Enter
selling costs** or **Enter what you paid**. The profit then reads "at most", and a loss "at least",
because a cost that is still missing can only make it worse. After a return there is one more
possibility: the marketplace can give fees back. As long as you have not said how much, the result
reads "so far" and claims no limit. When the purchase price itself is unknown, there is no profit at
all. The same goes for a sale that came back while you do not know the refund.

If nobody can find out a cost any more, choose **I will never know it**. The result stays as open as
it is, but the sale is [not asked about any more](acquisition.md#when-you-will-never-know).

[Reports](reports-dashboard.md) keep the two apart. A provisional profit is never added to what you
have realized.

## Enter the selling costs

Choose **Edit selling costs**. Fees and shipping can be entered together, and **No refund and no
other costs** settles the other two. Each of the four can also be answered on its own:

| Choice | What it does |
| --- | --- |
| **Add and confirm** | Records an amount and says that there are no more of this kind |
| **There was none** | Says that this cost was zero |
| **Nothing more** | Says that the amounts recorded so far are all |
| **Not confirmed after all** | Makes it unknown again. The amounts stay |

**Change or remove** corrects an amount that you entered. What you save replaces it, and the history
of the item keeps the old one. When you remove it, that kind of cost is open again. **Add another
amount** is for a second cost of the same kind, such as a second label. Both amounts then count.

Money can also come back, for example a part of the fees. Enter it as another amount of the cost
that it belongs to, and choose **I got this back**. After a return, the page asks for **Fees you got
back** by itself. No more can come back than was charged, and no more can be refunded than the buyer
paid. So to remove a cost of which something came back, remove what came back first. Costs that were
[imported from eBay](ebay.md#orders-and-finances) cannot be changed or removed here.

## When something went wrong

**You mistyped something.** **Correct it** changes where and when the item sold, the price, the
shipping the buyer paid, and the note. The history of the item keeps the old values. Of the note it
only says that it changed, so what you take out of a note does not stay in the history. An imported
sale cannot be changed that way, because it repeats what eBay reported.

**The buyer got money back and kept the item.** That is a refund. **Add a refund** lowers what you
earned.

**The buyer sent it back.** **Record a return** asks for the day, the refund, the fees you got back,
and the return shipping you paid. The item is in stock again at its full cost. What the sale cost
you, such as fees that were not returned and two shipping labels, stays in your books as a loss. You
can leave amounts blank and enter them later, on the page of the sale. Until you know the refund,
the sale has no result, because what the buyer paid may have to go back.

The form names what is recorded already, for example a refund that eBay reported. Enter only what
comes on top of it, and 0 when that was all. Exactly the amount that eBay reported is refused,
because it is most likely the same money.

You can sell the item again. Each sale then has a result of its own, and the page of the item adds
them up: **Over both sales you lost** is what the item really cost you. While it is in stock, the
page names what the returned sale lost you on its own.

If it did not come back after all, **Cancel return** takes back what the return had entered. An
amount that you entered or corrected afterwards stays, because it can belong to the sale. The page
names it, and that kind of cost has to be confirmed again.

**The sale never happened.** **Void this sale** takes it out of every total and puts the item back
in stock. It stays readable under the list of sales, and **Restore this sale** brings it back.

**An item has two sales that count.** Versions of Flipper without returns let you put a sold item
back on sale and sell it again. The page of the item then names both sales. Record a return for the
earlier one. The item stays sold, because the later sale still counts.

## Look back

**Estimate vs actual** compares what the buyer paid with what you expected before the sale: the
value from the analysis you bought it with, the selling price you had planned, or the last value you
noted. If you kept your [research](research-history.md), **Decision vs. Outcome** compares every
part of it, from the trip to the days until it sold.

## Sales from earlier versions

Early versions stored only the total that a buyer had paid. Flipper does not invent the parts of it.
If you import such a sale from eBay again, the parts are filled in, but only when the order, the
item, and the amounts agree. Anything else is reported as a conflict and changes nothing.

## On the command line

```bash
python main.py sales --help
python main.py ebay import-finances --help
```

The [command reference](../reference/cli.md) lists every command.

## What it is not

Flipper does not compare its numbers with the payouts to your bank, and it is no tax software. A
realized profit is what is left of a sale after the costs you recorded, no more.
