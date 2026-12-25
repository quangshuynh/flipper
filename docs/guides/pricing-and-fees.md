# Pricing and fees

What should you ask for it, and what would be left? The **Pricing** tab of an item works that out
from what it cost you, your marketplace's fees, and the shipping. Everything on it is an estimate.
It is worked out again on every view and is never recorded as a sale.

## What a price would leave you

Take a graphics card that cost you USD 450.00 altogether. You ask USD 620.00 on eBay with free
shipping, and the label and the box cost you USD 18.00:

| Line | Amount |
| --- | ---: |
| Price | USD 620.00 |
| Marketplace fee: 13.6% of USD 669.60, plus USD 0.40 | USD -91.47 |
| Shipping you pay | USD -18.00 |
| **You receive** | **USD 510.53** |
| It cost you | USD -450.00 |
| **Profit** | **USD 60.53** |

eBay takes its percentage of everything the buyer pays, and that includes sales tax. The USD 669.60
are the price and 8% of tax, which is an assumption that you can change.

**What each price would leave you** repeats this for all prices that matter, the lowest one first:

- your asking price, on each marketplace where the item is listed;
- what it is worth, if it has a [value](prices-and-values.md#give-an-item-its-value) for the
  condition that it is in now. A value includes shipping, so the shipping that the buyer pays is
  taken off first;
- the lowest offer you accept, and every offer that is not decided yet;
- the price at which you **break even**, here USD 549.04;
- the prices that would earn what you want, here USD 666.26 for a profit of USD 100.00, and USD
  680.91 for a return of 25% on its cost.

**Try another price** adds any other amount for one look, without saving it.

If an item stands for [more than one unit](listings-and-offers.md#record-the-sale), its cost is for
all of them, and so is every price here.

## Enter your assumptions

| Field | What it means |
| --- | --- |
| **Asking price** | What you plan to ask. The price of a real listing is kept with [that listing](listings-and-offers.md) |
| **Lowest offer you accept** | A note to yourself. It never appears in a listing text |
| **Where you sell it** | The fees to use. Published ones are in the list too, and choosing one adds it to yours |
| **Your own fee rate** and **fixed fee** | For this item only, instead of the fees above |
| **Shipping the buyer pays** | On top of the price. 0 for free shipping or pickup. A real listing keeps its own |
| **Shipping you pay** | Label, box, and packing |
| **Other selling costs** | Anything else that this sale would cost you, such as a drive to the buyer |
| **What you want to earn** | A profit, a return on its cost, or both |

Blank means that you do not know yet, and 0 means that there is none. While something is blank, the
result stays **Unknown**, and Flipper names what it still needs. Two fields start with a visible 0:
the shipping that the buyer pays, and other selling costs.

If something about the purchase is unknown, such as the tax, Flipper calculates with what it knows
and says so: the profit is **at most** the amount shown, and the break-even price is **at least**
that high. Enter it on the **Costs** tab to get rid of these words.

### Prices on another marketplace

You plan an item for one marketplace, but listings and offers can come from several. Each of them is
calculated with the fees of its own marketplace, and the line says which ones. When you have not set
up any for that place, its result is unknown instead of wrong.

A listing and its offers also count with the shipping that you
[noted for that listing](listings-and-offers.md#note-where-it-is-listed), not with the one above.

## Set up your fees

**Settings** and then **Selling fees** lists what each marketplace takes. **Add** copies published
fees into your own list, where you can change everything about them. These were checked on
2026-12-22, and each one links to its source:

| Fees | What they are |
| --- | --- |
| eBay, no Store | 13.6% of price, shipping, and sales tax, plus USD 0.40 per order |
| eBay Basic Store: CPUs, RAM, motherboards, drives, computers, monitors | 7.35% of the same, plus USD 0.40 |
| eBay Basic Store: graphics cards, coolers, power supplies, other parts | 9.35% of the same, plus USD 0.40 |
| eBay Basic Store: keyboards, mice, cables, accessories | 12.7% of the same, plus USD 0.40 |
| Facebook Marketplace, shipped | 10% of price, shipping, and sales tax, at least USD 0.80 |
| Facebook Marketplace, local pickup | None |
| Mercari | 10% of price and shipping |
| r/hardwareswap with PayPal Goods and Services | 2.99% of the whole payment |
| Local cash sale | None |

Marketplaces change their fees, and Flipper does not notice. Compare your list with a payout now and
then, and correct it when they differ. Two rules cannot be expressed, so the estimate is too high
there: eBay charges 2.35% on the part of an order above USD 7,500.00 (USD 2,500.00 with a Store),
and only USD 0.30 on orders of up to USD 10.00.

**Enter your own** is for everything else, such as a rate with promoted listings. A change counts
from then on for every item that uses these fees. Fees that you remove become unknown for those
items, not zero.

The fees that you were really charged are recorded with [each sale](sales-accounting.md). They never
come from this list.

## How a fee is worked out

```text
marketplace fee  = (price + shipping + sales tax) x percentage + fixed fee,
                   but at least the minimum
promotion        = (price + shipping + sales tax) x promotion percentage
payment fee      = everything the buyer pays x percentage + fixed fee
you receive      = price + shipping the buyer pays - all fees
                   - shipping you pay - other costs
profit           = you receive - everything the item cost you
return           = profit / everything the item cost you
```

Shipping and sales tax are part of the first two only where the marketplace counts them. Each
percentage is rounded to the cent, half a cent upward. All amounts are whole cents, and a price that
Flipper suggests is always the lowest one that reaches the goal: at USD 549.03 you would lose one
cent.
