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

## What to look at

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

## A walk by command line

Every command below names the database of the demo, directly after `inventory`, `sales`, or
`reports`. Without `--database`, the same command opens your own records. A command that works with
attached files needs `--attachment-root data/demo/attachments` as well, because your settings may
name another folder for them.

### Items

```bash
python main.py inventory --database data/demo/inventory.db list
python main.py inventory --database data/demo/inventory.db show Q0011
```

The price of Q0011 was never recorded, and Flipper says so instead of showing zero:

```text
  Cost (USD): unknown
```

Add an item of your own. Its number is the next one, and the numbers of the other items never
change:

```bash
python main.py inventory --database data/demo/inventory.db add --title "Case fan 120 mm" --source "Example seller, local pickup" --acquired-at 2026-12-20 --cost 8.00
python main.py inventory --database data/demo/inventory.db show Q0019
```

### A sale that is not settled yet

```bash
python main.py sales --database data/demo/inventory.db list
python main.py sales --database data/demo/inventory.db show S000010
```

The drive was sold, but eBay's fees are not known yet. The profit looks good and is not final:

```text
  Recorded realized profit: USD 60.68
  Not final, still unknown: marketplace fees, refunds, other costs and credits
```

Enter the fees, and confirm that each kind of cost is complete:

```bash
python main.py sales --database data/demo/inventory.db add-cost S000010 --type marketplace_fee --amount 51.81 --note "From the payout statement"
python main.py sales --database data/demo/inventory.db confirm S000010 --category fees
python main.py sales --database data/demo/inventory.db confirm S000010 --category refunds
python main.py sales --database data/demo/inventory.db confirm S000010 --category adjustments
python main.py sales --database data/demo/inventory.db show S000010
```

Now it is final, and much smaller:

```text
  Recorded realized profit: USD 8.87
  Reconciliation: fully_reconciled
```

### Results

```bash
python main.py reports --database data/demo/inventory.db summary
python main.py reports --database data/demo/inventory.db sales
python main.py reports --database data/demo/inventory.db valuation
```

`valuation` compares what four of the items were expected to sell for with what their buyers paid,
and says where each estimate came from.

## In the web app

Every page works on the demo as it does on your own records, apart from those that need eBay.
Whatever you add, change, or delete there stays in the demo.

Even if you open the demo with your own settings, for example by naming its database in
`FLIPPER_INVENTORY_DB`, nothing from your eBay account is stored in it.

## Start again, or delete it

```bash
python main.py demo create --replace
```

This deletes the demo with everything you changed in it, and builds a new one that ends today. Stop
`demo serve` first. To remove the demo for good, delete the folder `data/demo`. Nothing outside it
belongs to the demo.

## Why it cannot touch your own records

The database itself says that it is a demo, and only an empty database can be marked that way.
Before anything is written, `demo create` looks at the folder and stops if

- it holds a database that does not say it is a demo;
- it holds any other file that the demo did not create;
- your own database or attachments are kept there according to your settings, even if there are none
  yet.

`--replace` does not change that. It only allows deleting a demo that is already there.

A new demo is built in a hidden folder beside its place and moved there when it is complete, so an
interrupted run leaves the old demo as it was. Only after a crash or a power failure can a folder
such as `data/.demo.k3x8a1qz.partial` remain. You can delete it.
