# Evidence provenance and comparison

Flipper keeps four kinds of economic information visibly separate:

| Kind | Example | Meaning |
| --- | --- | --- |
| Source fact | eBay asking price | Returned by a named external API for the current listing. |
| Estimate | Expected resale entered during analysis | An assumption of yours, not an observed sale. |
| Derived value | Expected net profit | A Flipper calculation over named facts and estimates. |
| Actual historical fact | Acquisition cost or sale proceeds | A durable fact recorded after an event. |

Provenance answers **where a value came from**. Confidence answers **how strong the evidence is**. A
value can have clear provenance and weak or unknown confidence.

## Derived economics

- Landed cost uses asking price, tax, inbound shipping, travel, and other acquisition cost.
- Expected net proceeds uses expected resale less selling fees, outbound shipping, and other costs.
- Expected net profit uses expected net proceeds less landed cost.
- ROI uses expected net profit and landed cost.
- Profit velocity uses expected net profit and the supplied time-to-sale range.

Unknown inputs remain unknown. Native currencies are never compared or combined as equivalent.

## Side by side

Two to four [possible purchases](../guides/possible-purchases.md#compare-several) and results of the
eBay search can stand side by side. A possible purchase brings the assumptions that you saved with
it. A listing on eBay is looked up again every time, and what eBay says about it cannot be
overwritten by what you type. Nothing that you change on that page is stored.

For each pair, Flipper names what each one is better at, among the things that are known about both:
the profit, the return, the money tied up, the time until it sells, and the profit a day. The last
one counts only when both earn something, because a loss gets smaller per day the longer it takes.
Flipper does not add these up, and it does not choose. Being better at everything that is known is
still no advice to buy. Amounts in different currencies are not weighed against each other, although
a return, which has no currency, is.

## Why Flipper has no sold prices of its own

As reviewed in December 2026:

- eBay's [Browse API](https://developer.ebay.com/api-docs/buy/api-browse.html) returns listings that
  can still be bought. It says nothing about completed sales.
- eBay describes Marketplace Insights as its sales-history API, but the [marketplace support
  page](https://developer.ebay.com/api-docs/buy/ref-marketplace-supported.html) says it is
  restricted and not open to new users.
- Production Buy access requires approval and agreements under the [Buy API
  requirements](https://developer.ebay.com/api-docs/buy/buy-requirements.html), and the license
  limits what the data may be used for.
- Your own orders, which Flipper can read when you [connect your account](../guides/ebay.md), show
  what you sold and not what the market pays.
- Reading web pages of marketplaces automatically is not an alternative, because their terms do not
  allow it.

No official source of sold prices is open to a tool like this one. So Flipper has no sales counts,
no usual prices, and no usual time to sell. On the Deals page, **Sold prices** gives you links that
you open yourself, and you [enter what you find](comparable-evidence.md). A listing that ended or
disappeared does not show that it was sold, or for how much.

The prices you enter are counted for the Deal Score and for an estimate that you can adopt. They
never change your assumptions, a comparison, or a result on their own.
