# Reconciliation

To reconcile a sale means to look at every amount of it once and to say "that is all there is".
Until you have done that, Flipper shows a result as provisional.

## Four selling costs

Every sale has four kinds of selling costs: marketplace fees, shipping you paid, refunds, and other
costs and credits. Each one is confirmed on its own. A confirmation says that you looked, not merely
that an amount exists: "there was no refund" is a confirmation too.

| State of a sale | Meaning |
| --- | --- |
| `incomplete` | None of the four is confirmed |
| `partially_reconciled` | Some are |
| `fully_reconciled` | All four are |

You find these names in the CSV lists and in the reports on the command line. The pages say it in
words.

## When a result is final

A profit is **realized** when all four are confirmed **and** every cost of the item is known. An
unknown purchase tax keeps a fully reconciled sale provisional, because it would lower the profit.
[Sales and what you earned](../guides/sales-accounting.md#realized-or-provisional) shows both parts
with an example.

## Matching with eBay

Flipper only connects records that identify each other:

- An active listing belongs to an item when its custom label (SKU) is exactly the Q-number.
- An order belongs to an item for the same reason, and to a sale by the order and line numbers of
  eBay.
- A fee or a refund from eBay belongs to a sale by those same numbers. A credit must point to one
  single earlier charge that it reverses.

A similar title, a similar amount, a date, or a buyer is never taken as proof. Anything that is not
clear stays visible as unmatched or as a conflict, and nothing changes until you decide.

## What it does not cover

Flipper does not compare its amounts with the payouts to your bank account, and a fully reconciled
sale is no statement about your taxes.
