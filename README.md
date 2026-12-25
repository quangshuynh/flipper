<p align="center">
  <img src="docs/images/flipper-logo.png" alt="Flipper" width="256">
</p>

<p align="center">
  <a href="https://github.com/quangshuynh/flipper/actions/workflows/ci.yml"><img src="https://github.com/quangshuynh/flipper/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/python-3.13%2B-blue.svg" alt="Python 3.13+"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-green.svg" alt="MIT License"></a>
</p>

Flipper is for people who buy, upgrade, and resell PC parts, electronics, and other secondhand
things. It answers five questions: what you own, what you paid, what it is worth, what to list it
for, and what you really earned.

Everything stays on your own computer, in one database and a folder for photos and receipts, and no
marketplace account is needed. A cost that you have not entered is **unknown**, never zero, and a
sale counts as earned only once every cost is known.

```text
Find the flip → Understand the economics → Acquire it → Track inventory
             → Sell it → Reconcile costs → Measure what actually happened
```

## What Flipper does

**Before you buy**

- Keeps the offers you are thinking about, the prices you found for similar things, and the most
  you can pay to still earn what you want
  ([possible purchases](docs/guides/possible-purchases.md)).
- Compares several offers side by side. The Deal Score explains itself and names what is missing.

**What you own**

- Gives every item a Q-number that is never used twice, and adds up its price, tax, shipping,
  repairs, and the trip to fetch it ([what it cost you](docs/guides/acquisition.md)).
- Asks for what buyers of a CPU, a graphics card, a motherboard, memory, a drive, a cooler, a power
  supply, a whole PC, or a peripheral want to know, with condition, accessories, and warranty.
  Serial numbers stay hidden until you ask for one ([details](docs/guides/hardware-details.md)).

**What it is worth, and what to ask**

- Estimates a value from the sold prices that you enter or import, with its range, its age, and how
  far you can trust it. It never makes one up: without sold prices you can only enter your own
  ([prices and values](docs/guides/prices-and-values.md)).
- Shows what each price would leave you after fees and shipping, from the break-even price to the
  profit you want. Every fee can be changed ([pricing](docs/guides/pricing-and-fees.md)).

**Selling**

- Writes a title and a description for eBay, Facebook Marketplace, r/hardwareswap, Mercari, or
  Craigslist from your records, and says what is missing before you post. You copy the text and post
  it yourself ([listing texts](docs/guides/listing-prep.md)).
- Keeps your listings, price changes, offers, sales, returns, and refunds, and lets you correct
  them ([listings and offers](docs/guides/listings-and-offers.md)).

**What you earned**

- Tells realized profit, provisional profit, and the unrealized profit of your stock apart, and
  shows what you earned by month and by category ([sales](docs/guides/sales-accounting.md),
  [reports](docs/guides/reports-dashboard.md)).
- Compares what you expected before the sale with what really happened
  ([Insights](docs/guides/historical-insights.md)).

**Your records**

- Keeps a history of what you change on an item, and can undo an edit.
- Makes verified backups, restores them, exports everything as CSV and JSON, and checks its own
  books by adding them up a second time ([your data](docs/guides/data-export.md)).

The web app and the [command line](docs/reference/cli.md) work with the same records. Optional
connections read your own [eBay](docs/guides/ebay.md) listings, orders, and fees, [search
eBay](docs/guides/ebay-discovery.md) for active listings, and report finds from an [exported
feed](docs/guides/analysis.md) to Discord.

Flipper is not a marketplace crawler, a complete accounting system, or an eBay listing manager. It
never publishes a listing, buys anything, or contacts a buyer or a seller.

## Screenshots

These pictures show the [demo](docs/guides/demo.md). Its records are invented, and its prices are
not market data.

<table>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/images/flipper-dashboard.png" alt="Dashboard with a list of what needs doing, such as an offer waiting for an answer and sales with unknown costs, above what the stock cost, what it is worth, and what was earned">
      <br>
      <sub><strong>Dashboard: </strong>What needs doing today, and where your money is.</sub>
    </td>
    <td width="50%" valign="top">
      <img src="docs/images/flipper-research.png" alt="Possible purchase of an SSD for USD 295.00: three sold prices give an expected selling price of USD 365.00, the most to pay is USD 261.56, and paying the asking price would lose USD 16.11">
      <br>
      <sub><strong>Possible purchase: </strong>What similar ones sold for, the most you can pay, and what the asking price would leave you.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/images/flipper-inventory.png" alt="Inventory table with the Q-number, status, purchase day, cost so far, asking price, value, and next step of each item; unknown costs are named">
      <br>
      <sub><strong>Inventory: </strong>What each item has cost so far, what it is worth, how long you have had it, and what comes next.</sub>
    </td>
    <td width="50%" valign="top">
      <img src="docs/images/flipper-pricing.png" alt="Pricing page of a processor: a table from the lowest offer over the break-even price to the asking price, each with what you receive, the profit, and the return">
      <br>
      <sub><strong>Pricing: </strong>What each price would leave you, from an offer over the break-even price to the price you ask.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <img src="docs/images/flipper-listing.png" alt="Listing text for eBay with a title, a description, buttons to copy them, and a list of things to check before posting, such as a flaw that the text does not mention">
      <br>
      <sub><strong>Listing text: </strong>A text for each marketplace to copy, and what to check before you post it.</sub>
    </td>
    <td width="50%" valign="top">
      <img src="docs/images/flipper-sale.png" alt="Sale of an SSD with a provisional profit of at most USD 60.68: the shipping cost is confirmed, while marketplace fees, refunds, and other costs are marked as unknown">
      <br>
      <sub><strong>Sale: </strong>Costs that are not confirmed read Unknown, and the profit stays provisional until they are.</sub>
    </td>
  </tr>
</table>

## Quick start

You need Python 3.13 or newer and Git. On Windows, run this in PowerShell:

```powershell
git clone https://github.com/quangshuynh/flipper.git
cd flipper
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

On macOS and Linux, the third line is `python3 -m venv .venv`, and the fourth is
`source .venv/bin/activate`. If Windows does not run the script in the fourth line, there are [two
ways on](docs/getting-started.md#windows-refuses-to-run-the-script). Then look around in the demo,
which does not touch your own records:

```bash
python main.py demo serve
```

It opens at `http://127.0.0.1:8001`. When you want to enter your own items, start Flipper with your
own database, which is created on the first start:

```bash
uvicorn web.app:app
```

Open `http://127.0.0.1:8000`. The [getting-started guide](docs/getting-started.md) goes through the
first item step by step, says how to start Flipper again on another day and how to get a newer
version, and also covers settings, optional connections, and the scan of an exported file of
listings (`python main.py`).

## Web app

Without an owner password, the web app answers only this computer. Single-user sign-in, protection
against forged requests, and the hosted mode are described in
[Web security](docs/operations/web-security.md). The production container, the Render service, and
the runbook for moving real data are documented in
[Hosted deployment](docs/operations/deployment.md).

### Use Flipper from your phone at home

```bash
python main.py web lan
```

LAN mode keeps Flipper and its database on your computer while allowing a phone on the same
trusted Wi-Fi network to sign in. It requires an owner password and refuses non-private clients.

LAN mode is not intended for public Wi-Fi, port forwarding, or Internet exposure. See
[Phone access on your home network](docs/guides/phone-access.md).

## Documentation

The source documentation lives in [`docs/`](docs/index.md). Build it locally with:

```bash
python -m pip install -r requirements-dev.txt
mkdocs serve
```

GitHub Pages is enabled with **GitHub Actions** as its source. Documentation from this branch is
published at <https://quangshuynh.github.io/flipper/> after merge and a successful deployment
workflow.

## Local-first principles

The local inventory database is authoritative. Estimates, prices that others asked or paid, and what
really happened are kept apart, and none of them silently turns into another.

Runtime databases, attachments, credentials, tokens, buyer details, and raw marketplace
responses do not belong in Git. Optional AI, Discord, market-data, and eBay integrations remain
separable from deterministic local workflows.

## Development

```bash
python -m pytest
python -m ruff check .
python -m ruff format --check .
mkdocs build --strict
```

See [architecture](docs/development/architecture.md),
[testing and migrations](docs/development/testing-migrations.md), and the repository's
`AGENTS.md` before changing persistent or marketplace behavior.

## License

MIT. See [LICENSE](LICENSE).
