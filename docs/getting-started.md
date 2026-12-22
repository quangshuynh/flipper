# Getting started

## Requirements

Use Python 3.13 or newer and Git. Clone the repository, create a virtual environment, and install
the runtime dependencies.

=== "Windows PowerShell"

    ```powershell
    py -3.13 -m venv .venv
    .\.venv\Scripts\Activate.ps1
    python -m pip install -r requirements.txt
    ```

=== "macOS / Linux"

    ```bash
    python3.13 -m venv .venv
    source .venv/bin/activate
    python -m pip install -r requirements.txt
    ```

No account, key, or setting is needed for anything on this page.

## Look around first

```bash
python main.py demo serve
```

This opens Flipper at `http://127.0.0.1:8001` with invented records: 18 items, 5 possible purchases,
and 9 sales. Your own records are not touched. The [demo guide](guides/demo.md) walks through it.

## Start with your own records

```bash
uvicorn web.app:app
```

Open `http://127.0.0.1:8000`. The first start creates an empty database,
`data/flipper_inventory.db`, and only this computer can open the page. Then:

1. **Add something you own.** [Add an item](guides/acquisition.md#add-an-item) with what you paid.
   Only the title is required, and you can fill in the rest later.
2. **Describe it.** Choose the category on the **Details** tab, and Flipper asks what buyers of such
   a thing ask. See [Hardware details](guides/hardware-details.md).
3. **Find out what it is worth.** Look up what similar ones sold for, and enter the prices on the
   **Research** tab. See [Prices and values](guides/prices-and-values.md).
4. **Set a price.** Choose the fees of your marketplace once, and the **Pricing** tab shows what
   every price would leave you. See [Pricing and fees](guides/pricing-and-fees.md).
5. **List it and sell it.** The **Listing text** tab writes a draft for you to copy, and the
   **Selling** tab keeps the listings, the offers, and the sale.
6. **Back up** under **Settings**, **Your data**. See [Your data](guides/data-export.md).

Do you want to know what to pay for something before you buy it? Start with a [possible
purchase](guides/possible-purchases.md) instead.

### Where your records are

Set `FLIPPER_DATA_DIR` to keep your records in another folder (see
[Configuration](reference/configuration.md#storage-locations)). When you start a newer version of
Flipper, it brings an older database up to date once, and it does not start if that fails. **Back up
before you update**, because there is no way back to an older version except a backup.

### Sign in, and use your phone

By default there is no password, and only this computer is answered. To require one, create a
password hash and a session secret with `python main.py auth hash-password` and `python main.py auth
session-secret`, and set both. [Web security](operations/web-security.md) explains this and what has
to be done before Flipper may be reached from the internet. To open Flipper on a phone in your home
network, run `python main.py web lan`; see [Phone access](guides/phone-access.md).

## Analyze a file of listings

`python main.py` reads `data/listings.json`, a file of listings for used computers. It is a JSON
array of objects with an ID, title, description, asking price, URL, location, and optional distance,
or an object of the form `{"listings": [...]}`. Other shapes, such as an object without a `listings`
array, and invalid JSON are rejected with an error that names the file, and nothing is written. `[]`
and `{"listings": []}` are valid empty feeds. The file that comes with Flipper is safe to try. See
[Analyze exported listings](guides/analysis.md) before using your own.

## Optional connections

[Configuration](reference/configuration.md) describes how to connect the [eBay
search](guides/ebay-discovery.md), your [eBay seller account](guides/ebay.md), an AI service for the
analysis above, and Discord. Never commit `.env` or a token.
