# Possible purchases

A possible purchase is something that somebody sells and that you might buy. Flipper keeps it with a
number of its own, such as **P0001**, collects what similar ones sold for, and works out what to pay
at most. It stays in your database until you decide, and afterwards as well.

Open **Deals** to see all of them in one list: what the seller asks, what to pay at most, how many
prices you found, and the Deal Score.

## Add one

Choose **Add a possible purchase**. Flipper needs a title, a category, the condition, the asking
price, and where you found it. The shipping to you, the location, a link, and a note are optional.

- The categories start with the kinds of hardware, such as **Graphics card (GPU)**. When you buy it,
  the new item is filed under the same one. The wider categories below them are for everything else.
- **Not stated** is a valid condition. It is better than a guess, and the Deal Score says so.
- Leave **Shipping to you** blank when you do not know it, and enter 0 when you pick it up.
- The link is for you to open later. Flipper never reads the page behind it, so everything on the
  page of a possible purchase is what you entered.
- The currency can be another one than US dollars. Nothing is converted, so the prices of similar
  things have to be in the same currency to count.

A listing that you found with the [eBay search](ebay-discovery.md) is not kept that way. Its page
has assumptions of its own, and eBay's terms limit what may be stored from its search.

## Find out what similar ones sold for

Add the prices you find on the page of the possible purchase. [Prices and
values](prices-and-values.md) explains how to look them up, how the estimate is worked out, and how
far to trust it.

**Expect USD … as its selling price** takes the estimate over into your assumptions. You can enter
another price there at any time. Nothing takes it over without you.

All of these prices count for everything that you would buy together. For a lot of three drives, the
expected selling price is what all three bring, and so is every [price that you
add](prices-and-values.md#add-a-price).

## What to pay at most

Fill in **Your assumptions**, and the box beside them answers the question. It takes three things:

1. **What a sale would bring in.** The expected selling price, less the fees of the marketplace, the
   shipping you pay, and other selling costs.
2. **What buying it costs besides the price.** Tax, shipping to you, the trip to fetch it, and other
   buying costs such as a missing part.
3. **What you want to earn.** A profit, a return on what it costs you, or both. With both, the limit
   satisfies both.

For example, a graphics card should sell for USD 790.00. eBay takes 13.6% of what the buyer pays
including sales tax, plus USD 0.40, and the label costs USD 18.00. The trip costs USD 6.00.

| Step | Amount |
| --- | ---: |
| Expected selling price | USD 790.00 |
| Marketplace fee: 13.6% of USD 853.20, plus USD 0.40 | USD -116.44 |
| Shipping you pay | USD -18.00 |
| **You would receive** | **USD 655.56** |
| Less the trip | USD -6.00 |
| **Above this price you lose money** | **USD 649.56** |
| Less the USD 80.00 that you want to earn | USD -80.00 |
| **Pay at most** | **USD 569.56** |

When the seller asks USD 620.00, Flipper says that this is USD 50.44 more than your limit, and that
you would still earn USD 29.56 at that price. **Try another price** shows the same for any other
amount, which helps before you make an offer.

### What is unknown stays unknown

A blank field is unknown, and 0 is a known zero. As long as something is missing, there is no limit,
and Flipper names what it still needs. A few fields start with a zero that you can see and change:
the trip, other buying costs, and other selling costs, and also the tax for something found on
Facebook Marketplace, on r/hardwareswap, on Craigslist, or with a local seller. The fees and what
you want to earn are taken over from the last possible purchase that you planned, and the page says
from which one.

The expected selling price counts only for the condition that you had noted when you saved it. What a
tested card brings says nothing about a broken one. When you change the condition, there is no limit
until you save the assumptions again, with a new price or with the same one.

**Tax at the asking price** is an amount. If you pay less than the seller asks, the tax falls with
the price, so the limit counts it as a share of the price.

**Work out the trip from distance and fuel** calculates the cost of the trip from the miles one way,
the miles per gallon, the gas price, and tolls and parking. Once you enter one of the four, it needs
the others as well and names what is still blank, so enter 0 when there are no tolls. Everything
there is typed by you. Flipper looks up no route and no gas price. The minutes are for your own
judgment and have no price.

## Deal Score

The score weighs what the seller asks against the sold prices you found, and what you would earn
against what it would cost you. [How it is
calculated](../concepts/deal-intelligence.md#explainable-deal-score-v1) is described in full. It
needs at least one sold price in the currency of the asking price, and every assumption that the
profit depends on. Until then the page says what is missing.

It is for comparing finds with each other, and it is no advice to buy. Full marks need a return of
300%, so a purchase that you may well want to make can score 4 or 5. Whether the price is low enough
is what **Pay at most** says. The score therefore stands there as a number with its confidence, and
each part says what it does to the score, such as **Lowers the score**. It is never surer than the
estimate from the same prices.

What the seller asks counts with the shipping to you, because the prices you found count with
theirs. The score takes them from **What similar ones sold for**, so your adjustments count as well.
It names both amounts, such as USD 55.00 with the shipping to you and a median of USD 80.00.

## Compare several

Tick two to four possible purchases and choose **Compare selected**. They stand side by side: what
the seller asks, the most you should pay, what it would cost you and leave you, how soon it should
sell, the Deal Score, and what is still unknown. Results of an [eBay search](ebay-discovery.md) can
be compared with them, too.

- **What each is better at** says in words which one leaves you more, has the higher return, ties up
  less money, or should sell sooner. When both would lose money, it says which one loses less, and
  it compares the profit a day only when both earn something. It does not pick a winner: a small
  profit soon can be worth more to you than a larger one later.
- **Change the assumptions** lets you try other numbers. They count only for this comparison, and
  **Use the saved assumptions again** takes you back.

Amounts in different currencies are never set against each other.

## Keep what you knew

**Save snapshot** keeps the prices, your assumptions, and the results the way they are today. Later
changes never touch it. Once you have sold the item, the [saved research](research-history.md)
compares what you expected with what really happened.

## Decide

- **I bought it** opens the form for a [new item](acquisition.md). The title, the kind of hardware,
  the condition, where you found it, your notes, and the link are filled in. The asking price is not
  filled in as what you paid, because only you know that. The prices you found move to the new item.
  From a plan in US dollars it also takes over the fees you chose, the shipping you pay, other
  selling costs, and what you want to earn. An amount of fees that you typed stays behind, because
  it counts for one price only. The form names what the new item takes over. A trip and other buying
  costs that you planned are not copied, because a plan is no expense. The form and the confirmation
  name both amounts, and you enter what you really spent on the item's **Costs** tab. The possible
  purchase stays readable as it was, with a link to the item.
- **Pass on it** moves it out of the list, with a reason if you like. **Watch it again** brings it
  back at any time. Nothing is ever deleted, because the next offer may look like this one.
- If you chose **I bought it** by mistake,
  [take the item out of stock](inventory-attachments.md#take-an-item-out-of-stock) with the reason
  **Entered by mistake**. The possible purchase then offers **Watch it again**, and the prices you
  found move back to it.
