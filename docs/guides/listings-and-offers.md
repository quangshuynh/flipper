# Listings and offers

The **Selling** tab of an item is your notebook for the time between posting it and being paid:
where it is listed, what you asked, who offered how much, and what you answered. Flipper does not
read the marketplaces and sends them nothing. Do everything on the marketplace first, and then note
it here.

## Note where it is listed

**Add a listing** takes the marketplace, the asking price, the shipping that the buyer pays, the
day, a link, and a note. An item can be listed on several marketplaces at once, with one active
listing on each, and every listing has its own number, such as **L000001**.

What a listing and its offers would earn you depends on **Shipping the buyer pays**, and each
listing counts with its own. Enter 0 for free shipping or pickup. While you leave it blank, their
profit is unknown, whatever you planned on the **Pricing** tab.

The first listing marks the item as listed, and ending the last one puts it back in stock. Open a
listing to:

- **Change the price.** Flipper keeps the earlier prices with their days. When a price has been the
  same for more than 30 days, the dashboard reminds you to look at it. If you would rather wait,
  **Keep this price** puts that off for another 30 days.
- **End the listing**, because you took it down, because it expired, or because the marketplace
  removed it. A sale ends it too, so record the sale instead when it sold.
- **Correct what you noted**, or **make it active again** when you ended it by mistake.

## Note an offer

**Add an offer** takes the amount, where it came from, and the day. Leave out the names and contact
details of buyers. Flipper does not need them, and a note is no safe place for them.

The page of the offer shows what it would leave you: the fees of that marketplace, the shipping that
the buyer pays and the shipping you pay, what the item cost you, and the profit or the loss. It also
says how the offer compares with the lowest one you accept and with what you ask there. If something
is unknown, such as the fees, it says what is missing and gives no number.

When you have answered the buyer on the marketplace, note how it ended:

| Choice | What it means |
| --- | --- |
| **I accepted it** | You agreed on a price. This is **not a sale yet**, so nothing is counted as income |
| **Save counter-offer** | You asked for another price. The offer now waits for the buyer, not for you |
| **I declined it**, **It expired**, **The buyer withdrew it** | It is over |

After a counter-offer, the page asks what the buyer said. **The buyer said yes to USD 230.00**, with
the price that you asked, makes that price the agreed one.

An offer that you agreed on stays on the dashboard and on the item's page until its sale is
recorded. When that sale comes back later, the offer does not count again, because the item needs a
new buyer. You can also note an answer after the item was sold, to tidy up. Flipper then asks for no
second sale. Only the days between a sale and its return are refused, because the item was not yours
to sell then.

Only one offer for an item can be accepted at a time. **Reopen the offer** takes back an answer that
you noted by mistake. It also takes back your counter-offer, for example to accept the first price
after all.

## Record the sale

Fill in **Record the sale** once you have been paid:

- **Where it sold.** Choose the listing, or name another place. The listing ends as sold. Other
  listings of the item stay active until you end them, and the page reminds you while they are still
  online.
- **Price** and **Shipping the buyer paid.** Leave out the sales tax that the marketplace collected,
  because it was never yours. Enter 0 when there was no shipping.
- **Marketplace fees** and **Shipping you paid.** Leave them blank while you do not know them. The
  profit is provisional until you enter them with [the sale](sales-accounting.md).
- **No refund and no other costs.** Tick it when that is so. It is a statement of yours, and without
  it the result is not final.

An item with a quantity above 1 cannot be sold in one step, because each unit needs its own price
and cost. Set the quantity to 1, correct the cost, and [add the others](acquisition.md#add-an-item)
as items of their own. Until then, its cost is for all of its units together, and so is every asking
price, offer, and value. The pages say so.

A sale that eBay already knows can be [imported](ebay.md) instead, together with its fees.

### Marked as sold, but no sale is recorded

Earlier versions could only mark an item as sold, and the command `inventory status` still can. What
such an item brought in is missing from every total. Its **Selling** page says so: record the sale
there, even if you do not know all of its costs any more, or press **It was not sold** to put the
item back in stock. The filter **No sale recorded** under **To do** in the inventory finds all of
these items.

## Edit it later

Everything here is recorded in the [history](inventory-attachments.md#history-and-mistakes) of the
item, without the text of your notes. Once an item is sold or archived, its listings and offers stay
readable. You can still end a listing that is online.
