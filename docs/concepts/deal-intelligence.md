# Generalized deal intelligence

This page explains how Flipper works out a deal before you buy: a [possible
purchase](../guides/possible-purchases.md), a listing from the [eBay
search](../guides/ebay-discovery.md), or one that you type into the command line. They all use the
same calculation. It shows more than the profit, because the profit alone does not say how much
money a deal ties up, for how long, and how sure the numbers are.

What you expect here stays separate from your inventory and from the results of your sales. That a
category or a marketplace has a name here does not mean that Flipper is connected to it or knows its
prices.

## Model layers

1. A source or user supplies raw facts.
2. Source and category normalization produce a `DealOpportunity`.
3. Exact inputs produce `DealEconomics`.
4. Liquidity, confidence, and risk evidence add context.
5. Evaluation exposes economics and evidence; Deal Score v1 summarizes only opportunities that meet
   its explicit evidence requirements. Comparison still preserves the underlying dimensions.

The existing PC pipeline remains a specialization: its deterministic component parser, optional AI
enrichment, heuristic pricing, and legacy score are unchanged. An adapter exposes known PC results
as an Electronics opportunity. The first live adapter now maps active eBay Browse results into this
model. For every other marketplace, you enter the listing yourself, and you always enter [sold
prices](comparable-evidence.md) yourself.

## Categories and sources

Stable category slugs are separate from display labels:

| Slug | Display label |
| --- | --- |
| `vehicle-parts` | Vehicle Parts |
| `electronics` | Electronics |
| `collectibles-art` | Collectibles & Art |
| `home-garden` | Home & Garden |
| `clothing-shoes-accessories` | Clothing, Shoes & Accessories |
| `toys-hobbies` | Toys & Hobbies |
| `sporting-goods` | Sporting Goods |
| `books-movies-music` | Books, Movies & Music |
| `health-beauty` | Health & Beauty |
| `business-industrial` | Business & Industrial |
| `jewelry-watches` | Jewelry & Watches |
| `baby-essentials` | Baby Essentials |
| `pet-supplies` | Pet Supplies |
| `tickets-travel` | Tickets & Travel |
| `everything-else` | Everything Else |
| `real-estate` | Real Estate |
| `gift-cards-coupons` | Gift Cards & Coupons |
| `specialty-services` | Specialty Services |

A possible purchase can also have one of the [categories of an
item](../guides/hardware-details.md#choose-a-category), such as `gpu`. Those count as Electronics
here, and a general item as Everything Else.

Named sources are eBay, Facebook Marketplace, r/hardwareswap, Mercari, Swappa, Craigslist, estate
sale, local seller, and somewhere else. They say where you found something, and with private sellers
the tax of a [possible purchase](../guides/possible-purchases.md#what-is-unknown-stays-unknown)
starts at zero.

## Exact expected economics

Money uses `Decimal` plus a three-letter currency. Binary floating-point input is rejected. Flipper
does no currency conversion and returns a currency-mismatch state when required values cannot be
combined. Each optional component is actual, estimated, unknown, or not applicable. Unknown is not
zero; an explicitly unknown component prevents the affected aggregate from being calculated.

```text
landed acquisition cost = base price + tax + inbound shipping + travel
                          + other acquisition costs
expected net proceeds = expected resale - selling fees - outbound shipping
                        - other selling costs
expected net profit = expected net proceeds - landed acquisition cost
expected ROI = expected net profit / landed acquisition cost
capital tied up = landed acquisition cost
```

## Local trip economics

For an in-person opportunity, Deals can decompose the existing travel component from explicit
assumptions:

```text
round-trip miles = one-way miles × 2
estimated gallons = round-trip miles / vehicle MPG
estimated fuel cost = estimated gallons × gas price per gallon
total modeled travel cost = estimated fuel cost
                            + additional direct travel expense
```

One-way distance is always labeled explicitly; Flipper never guesses whether mileage is one-way or
round-trip. Distance, MPG, gas price, additional expense, and round-trip travel minutes are user
assumptions. Round-trip miles, gallons, fuel cost, and total travel cost are Flipper calculations.
The total enters the existing landed-cost calculation exactly once.

Intermediate Decimal values retain their precision. Currency display rounds to the normal two-place
money presentation; the calculation does not round fuel or cost early. Gas price is manually
entered, not live or verified. Once one of the four cost inputs is known, a missing one leaves the
total travel cost unknown and is named. Neither fuel nor tolls are free because nobody mentioned
them, so an explicit 0 says that there are none.

Travel time is sourcing-effort context. It is not time-to-sale and is not converted to wages or an
opportunity cost. Flipper performs no geocoding, routing, traffic lookup, GPS tracking, gas-price
lookup, or external request from trip inputs.

The older direct travel-cost input remains available as an alternative. It cannot be combined with
distance/MPG/gas/additional-expense components, preventing double-counting.

Tax is only source- or user-supplied. Inbound and outbound shipping remain distinct. Fee amounts are
explicit inputs, or are worked out from [fees that you chose](../guides/pricing-and-fees.md) and can
read. Expected values never become realized accounting entries. A zero-cost opportunity has an
explicit ROI state, never infinity.

## Time, evidence, and risk

Time-to-sale is unknown or an attributed range. Profit velocity is calculated only when expected
profit and that range exist: conservative profit/day divides by maximum days; optimistic profit/day
divides by minimum days. No midpoint is invented.

Liquidity can carry sold and active comp counts, sell-through ratio, typical sold time, price
dispersion, recency, and comp quality. Confidence is decomposed into pricing, time-to-sale,
condition, and category-match evidence. Missing evidence stays missing. Risks are explicit
code-plus-explanation factors, not an opaque score.

## Explainable Deal Score v1

Deal Score is deterministic decision support from the evidence currently recorded. It ranges from
1.0 to 10.0; it is not a guarantee, a scam detector, a prediction of profit, or an instruction to
purchase. The labels are: 1.0–2.9 Very unfavorable, 3.0–4.9 Weak, 5.0–6.9 Marginal / needs
investigation, 7.0–8.9 Promising, and 9.0–10.0 Exceptional potential.

A label stands beside the score of a listing from the eBay search, in a saved snapshot, and in
`deals analyze`. A [possible purchase](../guides/possible-purchases.md) has a limit that says what
to pay at most, and that is its only verdict. Its score is a number with a confidence, there and in
a comparison, for setting several finds side by side.

A score is available only with a positive same-currency sold-comparable median and complete existing
modeled economics: landed cost, positive expected net proceeds, and expected net profit. Active
asking listings never substitute for sold evidence. Missing optional costs stay unknown and make
economics incomplete; explicit zero and not-applicable remain distinct and usable.

```text
price discount = (sold median - asking price) / sold median
price component = linear 1–10 from -25% to +75% discount, clamped (45%)

ROI component = linear 1–10 from -25% to 300% ROI, clamped
net-margin component = linear 1–10 from -25% to 75% net margin, clamped
economic spread = 60% ROI component + 40% net-margin component (55%)

Deal Score = 45% price component + 55% economic-spread component
```

The pages call the first component **Asking price against sold prices** and the second one **What
you would earn**.

Full marks need a return of 300% and an asking price 75% below the sold median. Each component is
worded by what it does to the score: from 8.5 it raises the score a lot, from 6.5 it raises it, from
4.5 it neither raises nor lowers it, from 2.5 it lowers it, and below 2.5 it lowers it a lot. A
component that lowers the score can still stand for a profit.

Both prices in the first line have to mean the same thing. For a [possible
purchase](../guides/possible-purchases.md#deal-score) they are what somebody pays in all: the asking
price with the shipping to you, and the median of the [estimate](comparable-evidence.md), which
counts what buyers paid for shipping and your adjustments. The explanation of the score names both
amounts. For a listing from the eBay search and for `deals analyze`, both are prices without
shipping, because that is how sold prices are noted there.

The result is clamped to 1.0–10.0 and rounded once to one decimal with decimal half-up rounding.
Existing landed cost includes modeled travel and explicit other acquisition cost, so each affects
the economic component once. There is no automatic repair estimate. Target condition is free text,
so it does not change the v1 score.

Confidence is separate: Low, Medium, or High from sold-comparable count, sold-price dispersion
`(maximum - minimum) / median`, and whether source condition is recorded. A condition that says
"unknown" does not count as recorded. One comp can support a score but cannot establish dispersion,
so a high score with Low confidence is possible. Condition completeness affects confidence only;
Flipper does not interpret the text. For a possible purchase the confidence is never higher than
that of the [estimate](comparable-evidence.md) from the same prices, which also looks at the age of
the sales and at the condition they were in.

The page of a deal shows the score for what is recorded today. A [saved
snapshot](../guides/research-history.md) freezes the score, the confidence, the explanations, and
the version of the calculation, or the reasons why there was no score. Older snapshots are not
filled in later, and the result of a sale never changes the score from the day of the decision.

## Comparison example

| Dimension | Opportunity A | Opportunity B |
| --- | ---: | ---: |
| Landed capital | $250 | $55 |
| Expected net profit | $80 | $40 |
| Expected ROI | 32% | 72.73% |
| Time-to-sale | 35 days | 6 days |
| Expected profit/day | $2.29 | $6.67 |

A has greater nominal profit. B uses less capital, has higher ROI, and has greater profit velocity.
The comparator reports a tradeoff rather than forcing a universal winner.

## Manual CLI input

This calculates a synthetic opportunity and writes nothing to inventory:

```bash
python main.py deals analyze --title "Test opportunity" --source local --category electronics --base-price 55 --expected-resale 95 --sold-comparable 90 --sold-comparable 100 --condition "Used, tested" --one-way-distance 12 --vehicle-mpg 28 --gas-price 3.45 --additional-travel-cost 2 --travel-minutes 40 --minimum-sale-days 4 --maximum-sale-days 7
```

The command performs no lookup, geocoding, persistence, or marketplace request.
