# eBay deal discovery

**Search eBay** on the Deals page finds things that are for sale on eBay right now. It uses eBay's
official Browse API, needs [keys of your own](#authentication-and-configuration), and only reads.
Flipper asks eBay when you submit a search or open a result, and never in the background.

You can do without it: add what you find on any marketplace as a [possible
purchase](possible-purchases.md).

## Taxonomy mapping

eBay category trees are marketplace-specific. Flipper keeps its 18 stable categories and maps an
eBay leaf through official ancestry rather than copying eBay's taxonomy into the product model.

Commerce Taxonomy supplies the default tree ID, version, and hierarchy. Flipper builds one ancestry
index for a result set, caches at most eight environment/marketplace entries for 24 hours, and
reuses an unchanged version. See eBay's official [Categories for Buy
APIs](https://developer.ebay.com/api-docs/buy/buy-categories.html).

If Taxonomy is unavailable or malformed, Browse discovery still works. A known direct US top-level
ID is a weak fallback; otherwise Flipper uses **Everything Else** with unknown mapping confidence
and explicit fallback provenance. It never presents an unknown leaf mapping as authoritative.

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

## Search and normalization

Search supports bounded keyword queries, one broad Flipper category, price range, condition, and
pagination. Flipper requests fixed-price active listings and maps supported eBay top-level category
IDs centrally into the 18 stable Flipper categories. Unrecognized IDs become `everything-else`. That
mapping is organizational evidence, not category-specific pricing expertise.

Available source facts can include the item ID, safe eBay URL, title, asking price and currency,
shipping quote, condition, source location, and listing timestamp. Missing shipping remains unknown.
An asking price never becomes an expected resale value or actual acquisition cost.

## Expected economics and assumptions

On the page of a result, enter what you expect: tax, travel, the selling price, fees, shipping,
other costs, and the days until it sells. What you leave out remains unknown; Flipper does not
silently replace it with zero. It calculates the landed cost, net proceeds, profit, ROI, capital
tied up, and profit per day only when the inputs permit. [Deal
intelligence](../concepts/deal-intelligence.md) explains the calculation.

These are expected deal economics. They are distinct from:

- the eBay asking price, which is a source fact;
- actual acquisition cost and date, which the user supplies after a purchase;
- inventory valuation snapshots;
- realized sale proceeds and recorded accounting components.

Search results, your assumptions, and the prices of similar things that you enter here are not
stored. They are gone when Flipper restarts, unless you choose **Save research snapshot**. eBay's
terms limit what may be kept from its API, so a result does not become a possible purchase by
itself.

## Evidence limitation

Browse returns active purchasable listings. It does not provide a reliable generalized
sold/completed search dataset for this workflow. Flipper therefore does not fabricate sold
comparable counts, sell-through, median sold price, or time-to-sale. Active listings are not sold
evidence. The detail view states this limitation and treats time-to-sale as unknown unless the user
supplies an estimate.

## Recording a purchase

**I bought this** adds the item to your inventory. It asks for what you really paid, the day, and
where you bought it, and it never takes the asking price or an estimate instead. The history of the
new item names the eBay listing it came from. The marketplace fields of the item stay empty, because
they are for the listing with which **you** sell it.

This changes only your own records. Flipper never buys, watches, offers, writes messages, or edits
anything on eBay.
