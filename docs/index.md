# Flipper

**Local-first resale intelligence and operations.** Flipper is for people who buy, upgrade, and
resell electronics, PC parts, and other secondhand things. It answers five questions: what you own,
what you paid, what it is worth, what to list it for, and what you really earned.

Everything is kept on your own computer, in one database and a folder for photos and receipts. No
marketplace account is needed, and Flipper never publishes a listing, buys anything, or contacts a
buyer or a seller.

## From the find to the result

```text
Possible purchase  →  Item  →  Price and listing  →  Offers and sale  →  Result
  what to pay          every      what it has to        what was           what you
  at most              cost       bring                 really paid        really earned
```

| Step | Guide |
| --- | --- |
| Decide what to pay | [Possible purchases](guides/possible-purchases.md) |
| Find out what similar things sold for | [Prices and values](guides/prices-and-values.md) |
| Record what you bought and what it cost | [Add what you bought](guides/acquisition.md) |
| Describe a CPU, a graphics card, a drive, or a whole PC | [Hardware details](guides/hardware-details.md) |
| Set a price that leaves you what you want | [Pricing and fees](guides/pricing-and-fees.md) |
| Write the listing | [Listing texts](guides/listing-prep.md) |
| Keep track of listings and offers | [Listings and offers](guides/listings-and-offers.md) |
| Record the sale and what it earned | [Sales and what you earned](guides/sales-accounting.md) |
| Look back | [Reports and dashboard](guides/reports-dashboard.md), [Insights](guides/historical-insights.md), and [saved research](guides/research-history.md) |
| Keep your records safe | [Your data](guides/data-export.md) |

The web app and the [command line](reference/cli.md) work with the same records, so you can use
whichever suits you.

New here? [Install Flipper](getting-started.md), or open it with [invented records](guides/demo.md)
to look around first.

## Three kinds of numbers

Flipper never mixes these, and it always says which one you are looking at:

- **Estimates.** What you or Flipper expect, such as a value, a planned price, or a fee before a
  sale.
- **Prices that others asked or paid.** What you found on marketplaces, with the source and the day.
- **What really happened.** What you paid, what a buyer paid, and what it cost to sell.

A cost that you have not entered is **unknown**, and never counted as zero. A result that still has
an unknown cost is **provisional**, and never added to what you have earned.

## What Flipper does not do

It does not read marketplaces automatically, publish listings, convert currencies, or replace
accounting and tax software. The search on eBay finds listings that are still active, which says
nothing about what buyers pay. [Insights](guides/historical-insights.md) describes your past sales
and does not predict the next one.

Connections to [eBay](guides/ebay.md), an AI service, or Discord are optional, and everything else
works without them.

## For developers

[Architecture](development/architecture.md), [design system](development/design-system.md), [testing
and migrations](development/testing-migrations.md), and the [roadmap](roadmap/deals.md).
