# Analyze exported listings

Flipper can go through a file of listings for used computers, estimate what the parts are worth, and
pick out those that look like a good buy. It reads a file that you exported. It does not visit
marketplaces.

```bash
python main.py
```

This reads `data/listings.json`. For every listing that it has not seen before, Flipper:

1. finds the parts in the title and the description,
2. sends the title and the description to an AI service that reads them as well, but only when you
   have set a key for one,
3. adds up what the parts are worth and works out a price to buy at, a resale value, a profit, and a
   score,
4. leaves out what is too far away, and
5. sends a message to Discord when profit and score are high enough, but only when you have set a
   webhook.

Everything except the second and the last step works without the internet.
[Configuration](../reference/configuration.md) lists the settings for distance, profit, score, AI,
and Discord.

The price of a listing is what the seller asks. The price to buy at and the resale value are rough
estimates, not costs and not earnings. An analysis never adds anything to your inventory. When you
buy something from the file, record it with [`acquire`](acquisition.md#from-an-exported-feed).

## Part prices

The estimates come from a list of part prices in the source code. `python -m pricing.market_updater`
can replace some of them by the median **asking** price of active eBay listings, which it keeps in
`data/part_prices.db`. It needs an access token of your own and never runs by itself.

Asking prices are usually higher than what buyers pay. Also read eBay's API license before you use
it: as we read it, data from the API must not be used to suggest prices for things sold on eBay.
Nothing else in Flipper uses this list. For something you want to buy or own, use the [prices that
you found yourself](prices-and-values.md).

## One deal at a time

`python main.py deals analyze` works out one deal from what you enter and stores nothing. [Deal
intelligence](../concepts/deal-intelligence.md) explains the calculation and has an example. In the
browser, a [possible purchase](possible-purchases.md) does the same and keeps it.
