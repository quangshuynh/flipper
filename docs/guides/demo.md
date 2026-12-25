# Demo with example records

The demo is a complete Flipper database with invented records. It shows the whole way from a first
offer to a settled sale, and you can try every feature on it without eBay keys and without any risk
to your own records.

**Nothing in it is real.** The products exist, but all prices, sellers, links, and serial numbers
are invented. The prices are not market data. Do not use them to value anything. Every page of the
web app says so as well, as long as it shows a demo.

## Create it

Run this in the repository folder:

```bash
python main.py demo create
```

The demo is kept in `data/demo`: a database named `inventory.db` and a folder `attachments` with a
few simple drawings in place of photos. It holds about eight months of records and ends on the day
on which you create it.

You can keep it somewhere else, or let it end on another day. The same day always gives the same
records:

```bash
python main.py demo create --folder my-demo --today 2026-12-22
```

## Open it

```bash
python main.py demo serve
```

This starts the web app on the demo, on this computer only, and prints its address,
`http://127.0.0.1:8001`. It creates the demo first if there is none. The app for your own records
uses port 8000, so both can be open at the same time. Add `--port` to use another port, and
`--folder` if the demo is not in `data/demo`.

Your settings in `.env` do not apply here. eBay, Discord, AI, and sign-in are switched off, so
nothing is fetched and nothing is sent.

## One deal from start to finish

This walk follows one drive from an offer that you are only thinking about to a sale with a final
result. It uses the command line and names the page of the web app that shows the same. Go through
it in order, on a new demo.

Every command names the database of the demo, directly after `prospects`, `inventory`, or another
group. Without `--database`, the same command opens your own records.

### 1. Find out what it is worth

Somebody asks USD 295.00 for a Samsung 9100 PRO 4TB. The demo keeps that offer as P0004, together
with the prices of similar drives:

```bash
python main.py prospects --database data/demo/inventory.db show P0004
python main.py comparables --database data/demo/inventory.db estimate P0004
```

```text
Estimated value: USD 365.00
Range: USD 359.00 to USD 379.00
Confidence: medium
Why: Based on only 3 sold prices. High confidence needs 5.
```

**This is an estimate.** The page of the offer, <http://127.0.0.1:8001/deals/opportunities/P0004>,
goes on from there. After fees, shipping, and tax, you would lose USD 16.11 at the asking price. To
earn USD 20.00, which the demo has as its goal, you can pay at most USD 261.56.

### 2. Buy it

The seller accepts USD 250.00, and the marketplace adds USD 20.00 of sales tax. Nothing becomes part
of your inventory until you say that you bought it:

```bash
python main.py prospects --database data/demo/inventory.db buy P0004 --cost 250 --tax 20 --inbound-shipping 0 --category ssd
```

```text
Cost so far: USD 270.00
Prices moved to Q0019: 4
```

**This is a fact.** The drive is now item Q0019, a number that no other item will ever get. The
prices that you collected moved along with it.

### 3. Decide on a price

Keep the estimate as the value of the item, and see what a price would leave you:

```bash
python main.py inventory --database data/demo/inventory.db value Q0019 --from-comparables
python main.py inventory --database data/demo/inventory.db price Q0019
```

The second command starts with the price at which you lose nothing. Everything it shows is worked
out from the assumptions above it. The same table is on
<http://127.0.0.1:8001/inventory/Q0019/pricing>, where you can change them.

### 4. List it, and answer an offer

Flipper publishes nothing and writes to nobody. You list the drive on the marketplace yourself, and
note where it is and what buyers offer:

```bash
python main.py listings --database data/demo/inventory.db add Q0019 --marketplace ebay --asking-price 365 --buyer-shipping 0
python main.py offers --database data/demo/inventory.db add Q0019 --amount 350
```

```text
At USD 350.00: fees USD 51.81, you receive USD 289.69, profit USD 19.69, 7.3% of
  its cost. 96% of the USD 365.00 you ask there.
```

That is close to the goal, so you accept it on the marketplace and note that here:

```bash
python main.py offers --database data/demo/inventory.db accept O000010
```

### 5. Record the sale

The buyer has paid:

```bash
python main.py sales --database data/demo/inventory.db record Q0019 --price 350 --buyer-shipping 0
```

```text
Provisional profit: at most USD 80.00
Still unknown: marketplace fees, shipping you paid, refunds, other costs and
  credits (sales costs S000011)
```

**This is a result with unknown costs.** Nobody has entered yet what the marketplace charged, so
Flipper does not pretend that it was nothing. The result says "at most" and is not counted as earned
money. <http://127.0.0.1:8001/sales/S000011> shows the same sale, with every unknown cost by name.

### 6. Settle it

The payout statement shows a fee of USD 51.81, the label cost USD 9.15, and there was nothing else:

```bash
python main.py sales --database data/demo/inventory.db costs S000011 --fees 51.81 --shipping-cost 9.15 --nothing-else
```

```text
Realized profit: USD 19.04
Margin: 5.4%
Return on its cost: 7.1%
Every cost is confirmed, so this result is final.
```

**This is the final result.** `--nothing-else` says that there was no refund and no other cost.
Without it, the profit would stay provisional.

### 7. Compare it with what you expected

```bash
python main.py reports --database data/demo/inventory.db valuation
python main.py reports --database data/demo/inventory.db summary
python main.py reports --database data/demo/inventory.db check
```

`valuation` compares the estimate from before the purchase with what the buyer paid:

```text
Q0019 | estimated resale: USD 365.00 | actual gross: USD 350.00 | resale error: USD -15.00
```

`summary` adds up final and provisional results separately, as <http://127.0.0.1:8001/insights>
does. `check` works out every sale a second time from the stored records and reports differences:

```text
Checked 19 items, 11 sales, 20 selling costs: no problems
```

### What you have seen

| Figure | What it is | What changes it |
| --- | --- | --- |
| USD 365.00 | An estimate from prices that you collected | Another estimate. It never counts as income |
| USD 270.00 | A fact: what you paid | Only a correction by you, which the history keeps |
| At most USD 80.00 | A result while some costs are unknown | Every cost that you enter |
| USD 19.04 | The final result | Only a correction by you |

What is unknown stays unknown until you enter it. The price of Q0011, for example, was never
recorded, and Flipper says so instead of showing zero:

```bash
python main.py inventory --database data/demo/inventory.db show Q0011
```

```text
  Purchase price: unknown
```

The guides go on from here: [possible purchases](possible-purchases.md), [adding what you
bought](acquisition.md), [prices and values](prices-and-values.md), [listings and
offers](listings-and-offers.md), and [sales and accounting](sales-accounting.md). For your own
records, start with [Getting started](../getting-started.md).

## What else to look at

Possible purchases are on the Deals page:

| Number | Title | What it shows |
| --- | --- | --- |
| P0004 | Samsung 9100 PRO 4TB, open box | What to pay at most. At the asking price it would lose money |
| P0005 | Three 360 mm AIO coolers, parts lot | An offer without prices yet, and what is still missing to judge it |
| P0003 | Ryzen 9 9950X, sealed box | A purchase below the limit that was worked out before. It is now Q0015 |
| P0001 | RTX 4080 Founders Edition, runs hot | The research from before the purchase, which can be compared with the sale. It is now Q0004 |
| P0002 | Gaming PC with Ryzen 9 7950X and RTX 4080 | An offer that was passed on, with the reason |

Items are in the inventory, and the sold ones on the Sales page too:

| Item | Title | What it shows |
| --- | --- | --- |
| Q0004 | NVIDIA GeForce RTX 4080 Founders Edition | The whole way: a possible purchase with collected prices, a trip to pick it up, a repair, two listings, offers, and the sale |
| Q0011 | Corsair iCUE H150i Elite Capellix | A purchase price that is unknown, which is not the same as zero |
| Q0018 | AMD Ryzen 7 7700X, second chip | The least that an item needs: a title, a source, and a price |
| Q0015 | AMD Ryzen 9 9950X, sealed | A value with high confidence, a complete price plan, listing texts that follow its records, and an edit that was undone |
| Q0017 | Samsung 9100 PRO 2TB, second drive | A value with low confidence, because only two sales were found |
| Q0013 | Gigabyte GeForce RTX 4080 Gaming OC, for parts | A value set by hand, and a price plan that still lacks the shipping cost |
| Q0014 | AMD Ryzen 9 9950X3D | Two listings, a price cut, a listing text that was rewritten by hand, an open offer, and a counter-offer that waits for an answer |
| Q0016 | Kingston FURY Beast 64GB DDR5-6000 CL30 | An accepted offer that is not paid yet, and a price that was left out of the estimate |
| Q0001 | AMD Ryzen 7 7700X | A sale with a profit |
| Q0005 | Arctic Liquid Freezer III 360 | A sale at a loss, after three price cuts |
| Q0012 | Crucial T700 4TB with heatsink | A sale whose fees are still unknown, so its profit is provisional |
| Q0008 | G.Skill Flare X5 32GB DDR5-6000 CL30 | A sale whose profit is provisional because the tax on the purchase is unknown |
| Q0002 | MSI MAG B650 TOMAHAWK WIFI | A sale that was returned, a new listing, and a value that is more than 90 days old |
| Q0009 | Corsair RM850x | A sale that was entered by mistake and voided |
| Q0006 | Gaming PC with Ryzen 5 7600 and RTX 4060 | New parts and supplies, and an expense that was entered twice and voided |
| Q0010 | Dell UltraSharp U2723QE | An item that was archived because it was kept |
| Q0007 | Seagate IronWolf 8TB | An item that was written off |

## In the web app

Every page works on the demo as it does on your own records, apart from those that need eBay.
Whatever you add, change, or delete there stays in the demo.

That includes its backups. **Back up now** on the page [Your data](data-export.md) keeps them in the
folder `backups` of the demo, and none of them ever counts as a backup of your own records. A backup
of a demo says what it is, and so does Flipper when you restore one.

Even if you open the demo with your own settings, for example by naming its database in
`FLIPPER_INVENTORY_DB`, nothing from your eBay account is stored in it.

## Start again, or delete it

```bash
python main.py demo create --replace
```

This deletes the demo, everything you changed in it, and its backups, and builds a new one that ends
today. Stop `demo serve` first. To remove the demo for good, delete the folder `data/demo`. Flipper
puts nothing of the demo anywhere else, unless you name another folder yourself when you restore a
backup of it, or when you make a backup or an export on the command line.

## Why it cannot touch your own records

The database itself says that it is a demo, and only an empty database can be marked that way.
Before anything is written, `demo create` looks at the folder and stops if

- it holds a database that does not say it is a demo;
- it holds any other file that the demo did not create, such as a backup of your own records;
- your own database, attachments, or backups are kept there according to your settings, even if
  there are none yet.

`--replace` does not change that. It only allows deleting a demo that is already there.

A new demo is built in a hidden folder beside its place and moved there when it is complete, so an
interrupted run leaves the old demo as it was. Only after a crash or a power failure can a folder
such as `data/.demo.k3x8a1qz.partial` remain. You can delete it.
