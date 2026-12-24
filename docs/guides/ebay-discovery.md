# eBay deal discovery

**Search eBay** on the Deals page finds things that are for sale on eBay right now. It uses eBay's
official Browse API, needs [keys of your own](#authentication-and-configuration), and only reads.
Flipper asks eBay when you submit a search or open a result, and never in the background.

You can do without it: add what you find on any marketplace as a [possible
purchase](possible-purchases.md).

## What a search shows

Enter keywords and, if you like, a category, a range of prices, or a condition. Flipper shows active
listings with a fixed price, 24 at a time, and **Show more results** leads on. Each one comes with
its asking price, the shipping to you, its condition, and where it is. What eBay does not say stays
**Unknown**.

An asking price is only what a seller hopes for. Flipper never takes it as the price that you expect
to sell for, nor as the price that you paid.

eBay's search returns only listings that are still for sale, so it cannot tell you what similar
things sold for. Choose **Sold prices** for links to pages where you can look that up yourself.

## Look closer at one listing

Open a result to see what you would earn if you paid what the seller asks. Under **Your
assumptions**, enter the price that you expect to sell it for, the fees, the shipping on both ways,
and your other costs. Everything that you leave out stays unknown, and the page names what it still
needs instead of counting it as zero. [Deal intelligence](../concepts/deal-intelligence.md) explains
the calculation.

Add the prices of similar things under **Add a price you found**. With at least one sold price and
all of your assumptions, the page shows a Deal Score as well.

These notes are for a quick look, and they are gone when Flipper restarts. There are two ways to
keep something:

| Button | What it keeps |
| --- | --- |
| **Add to possible purchases** | A [possible purchase](possible-purchases.md) with the facts of the listing, where Flipper keeps the prices you find and says what to pay at most. You enter the asking price yourself, because eBay's terms limit what may be kept and used from its API. |
| **Save snapshot** | A frozen copy of everything on the page, for [comparing it later](research-history.md) with what really happened. |

## When you bought it

**I bought it** adds the item to your inventory. It asks for what you really paid, the day, and
where you bought it, and it never takes the asking price or an estimate instead. The history of the
new item names the eBay listing it came from. The marketplace fields of the item stay empty, because
they are for the listing with which **you** sell it.

This changes only your own records. Flipper never buys, watches, offers, writes messages, or edits
anything on eBay.

## Authentication and configuration

Discovery uses an OAuth **Application access token** minted by the client-credentials grant. It is
separate from the eBay seller authorization-code flow and its keyring-held refresh token.

```dotenv
EBAY_DISCOVERY_ENV=production
EBAY_DISCOVERY_CLIENT_ID=...
EBAY_DISCOVERY_CLIENT_SECRET=...
EBAY_DISCOVERY_MARKETPLACE=EBAY_US
```

Production Browse access is subject to eBay's Buy API eligibility and approval requirements. The
Sandbox uses `api.sandbox.ebay.com`; Production uses `api.ebay.com`. Credentials and tokens must
never be committed or exposed in logs.

## How eBay's categories are sorted

Flipper has 18 categories of its own, and it finds the one for a listing by following eBay's
official category tree upward. eBay's Taxonomy API supplies that tree, and Flipper keeps it for a
day. See eBay's own page about [categories for its Buy
APIs](https://developer.ebay.com/api-docs/buy/buy-categories.html).

The search also works while that tree cannot be read. Flipper then recognizes the main categories of
eBay in the United States, and sorts everything else under **Everything Else**.
