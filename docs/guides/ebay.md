# eBay seller integration

When you connect your eBay account, Flipper can read three things from it: your active listings,
your orders, and what eBay charged you. It only reads. It never creates, changes, or ends a listing,
and it never writes to a buyer.

You do not need this for anything else in Flipper. Without it, you note [listings and
offers](listings-and-offers.md) and [sales](sales-accounting.md) yourself.

## Connect your account

You need keys of your own from eBay's developer program. Enter them in `.env` as
[Configuration](../reference/configuration.md#your-own-ebay-listings-and-orders) describes, and then
run:

```bash
python main.py ebay connect
```

**Settings** shows whether you are connected. `python main.py ebay disconnect` removes the
authorization from your computer. When eBay refuses a request because a permission is missing,
connect again.

The token that eBay hands out is kept in the credential store of your operating system, or on a
server in a [file that only its owner can
read](../reference/configuration.md#file-credential-backend). It never appears on a page and is in
no backup.

## Your listings

Put the Q-number of the item into the **custom label (SKU)** of the listing, exactly as Flipper
writes it, such as `Q0001`. That is the only thing Flipper goes by. It never compares titles or
prices.

Open **eBay** to see your active listings beside your inventory:

| Result | What it means | What to do |
| --- | --- | --- |
| Matched | The label names an item, and nothing speaks against it | Nothing |
| Missing SKU | The listing has no custom label | Add the Q-number on eBay |
| Invalid SKU | The label is not a Q-number | Correct it on eBay |
| Missing local | The label is a Q-number that Flipper does not have | Import the item, or correct the label |
| Conflict | The label and your records disagree | Read the reason beside it |

A conflict always says what disagrees, for example that the item is sold in Flipper although the
listing is still active, that two listings have the same label, or that the item is linked to
another listing. It also says where to correct it.

**Synchronize safe local state** stores the link to the listing with every matched item and marks
the item as listed. It does not add an entry under [Listings](listings-and-offers.md), so note the
price there if you want Flipper to follow it. A listing that is gone changes nothing in Flipper,
because Flipper cannot know why it is gone.

When you import a missing item, Flipper asks where, when, and for how much you bought it. Leave
blank what you do not know, and enter 0 only for something that was free. The asking price on eBay
is never taken for what you paid.

## Orders and Finances

Under **Sales**, **Import from eBay** shows the orders of the last 30 days. It asks eBay each time
you open it, and never in the background. On the command line you can name other days, up to two
years back.

An order can be imported when all of this is true:

- Its custom label is exactly the Q-number of one item, and that item is in stock.
- One unit was sold, and the item has the quantity 1.
- eBay names the price, and the shipping the buyer paid clearly belongs to this one item. When
  several items were bought together and shipping was charged, Flipper does not split it.

**Import matched sale** then records the sale and marks the item as sold. Until you choose it,
nothing changes. Importing the same order again does nothing, and if eBay reports other amounts than
before, Flipper reports a conflict instead of changing your records.

What you earned from an order is the price plus the shipping the buyer paid. Sales tax that eBay
collected is shown, but it is never income and never a cost. Flipper does not work out missing
amounts by subtracting others from a total.

### Fees and labels

An order does not say what eBay charged you. There are two ways to fill that in:

- Enter the fees and the shipping on the [page of the
  sale](sales-accounting.md#enter-the-selling-costs).
- Import them:

    ```bash
    python main.py ebay finances --help
    python main.py ebay import-finances --from 2026-12-01 --to 2026-12-31
    ```

The import takes over selling fees, shipping labels that you bought from eBay, refunds, and credits,
when eBay names the order and the item they belong to. It leaves out everything that belongs to no
single sale, such as a Store subscription. It never adds the same amount twice.

Afterwards, look at the sale and confirm that there is nothing more. Flipper does not do that for
you, because eBay does not know about a label that you bought at the post office.

## What Flipper keeps

Only the facts named above. It throws away the answers of eBay as they came, and it stores no names,
addresses, messages, or payment details of buyers.

## For the technically curious

| What | API | Scope |
| --- | --- | --- |
| Active listings | Trading API, `GetMyeBaySelling` | base scope |
| Orders | Sell Fulfillment, `GET /sell/fulfillment/v1/order` | `sell.fulfillment.readonly` |
| Charges | Sell Finances | `sell.finances` |

The search on the Deals page is [something else](ebay-discovery.md): it uses the Browse API with
keys for the application and knows nothing about your account. A listing that disappears from the
active ones does not matter for orders, because they come from another API.
