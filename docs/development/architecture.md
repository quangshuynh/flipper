# Architecture

Flipper is one Python application with two faces: a command line (`main.py` and `cli/`) and a
server-rendered web app (`web/`, FastAPI and Jinja). Both hand what the owner typed to the same
domain modules, so they accept and refuse the same answers. Templates contain no SQL and no
accounting. The style sheets are static files and need no build step. See the [web design
system](design-system.md) for tokens and components.

## Where things live

| Package | What it owns |
| --- | --- |
| `inventory/` | The database: items, their costs, details, files, and history, and all migrations |
| `hardware/` | What is recorded about each kind of product, as a catalog of typed attributes |
| `research/` | Possible purchases, prices the owner found, the estimate from them, and values |
| `marketplace/` | Fees, price plans, listings, offers, and listing texts, all as the owner's own notes |
| `sales/` | Recording, correcting, and returning a sale, and the arithmetic of a profit |
| `reports/` | Results, stock value, the check of the books, and the CSV files |
| `deals/` | Working out one deal, its score, and saved copies of research |
| `ebay/` | Read-only clients for the owner's own eBay account and for public listings |
| `backup/` | Backup, restore, and the portable export |
| `demo/` | A database of invented records, built through the same services |
| `parser/`, `pricing/`, `collectors/`, `notifier/` | The scan of an exported listing feed |

`cli/` has one module per area: possible purchases and prices, items, costs, fees with listings and
offers, listing text, sales, reports, and exports. `main.py` registers these commands and keeps the
scan, `acquire`, `deals`, `ebay`, `backup`, `auth`, and `web`, along with the older `inventory`
commands.

`web/app.py` puts the web app together and still holds the pages about live eBay data, research
history, settings, and signing in. Everything else is in `web/routes/`, one module per thing that
the owner is doing. `web/context.py` has what every page shares: storage, templates, forms, and
redirects. Modules beside it, such as `web/buying_advice.py` or `web/price_chart.py`, turn results
into sentences and drawings. What the pages and the commands both show, such as the price ladder,
the check of an offer, or the receipt of a sale, is worked out in the domain modules.

## Storage

SQLite under `inventory/` is authoritative and versioned by ordered
[migrations](testing-migrations.md). `storage_config.py` resolves writable locations for both faces.
The web app migrates its database once during startup and fails to start on error. Request stores
then skip the schema check, while each SQLite operation still opens and closes its own connection.
Stores of the command line check migrations on every operation. Before the first migration of older
records, a [copy of the database](testing-migrations.md#schema-versions) is kept. Attachments are
controlled local files.

New facts about an item or a sale go into tables of their own, so an older table never changes its
meaning. Three rules hold for all of them:

- **Unknown is not zero.** A missing amount is `NULL` all the way to the page. A result is final
  only when every cost of the sale is confirmed and the cost of the item is complete.
- **Money is exact.** Amounts are whole cents, or whole minor units with their scale and currency.
  Nothing is stored or added up as a binary fraction, and no currency is converted.
- **Nothing recorded disappears silently.** Changes to an item are written to a history that the
  database itself refuses to alter. Sales and expenses of an item are voided, never deleted, and a
  selling cost that is removed stays readable in the history.

`backup/` owns full backups: a consistent SQLite snapshot through the online backup API, the
attachment files that this snapshot references, a verification manifest, restore into a new
directory, and the `flipper-logical-v1` fingerprint used to prove equivalence. It reads the source
database read-only and never goes through `InventoryStore`, so a backup never migrates or creates a
database. `web/routes/data.py` offers backups, the portable export, and the records check in the
browser. Restoring stays on the command line.

## Research and estimates

Three kinds of numbers never mix: what the owner expects, what the market showed, and what was
really paid or received.

- `research/` works only with prices that the owner entered or imported from an own spreadsheet. It
  never uses the prices of live eBay results.
- `deals/analysis.py` works out one deal from what the source says and what the owner assumes, for
  live eBay listings and possible purchases alike. `deals analyze` uses the arithmetic below it,
  `deals/economics.py`, directly.
- `reports/estimates.py` compares an estimate with what a buyer paid afterwards. Estimates are never
  part of an accounting total.

Working research on a live eBay listing stays in memory. A bounded store keys it by a random browser
cookie and the identity of the listing. Saving a copy writes a dated snapshot: header fields that
can be queried, and a bounded, validated, versioned JSON payload. Historical views use the captured
calculations and never depend on the working copy or a live response. An optional foreign key links
a snapshot to a Q-number, without making the inventory depend on research.

The older PC parser and estimator adapt into the `deals/` domain and keep their own behavior.

## External services

eBay data is normalized in memory, and only explicit imports create minimized records. The local
pages do not depend on live eBay. The eBay listings and orders pages isolate their live reads. Keep
optional AI, market data, Discord, and marketplace paths able to fail on their own.

## Web security

`web/security.py` is the single security boundary of the web app: one middleware that validates the
configuration and trusted hosts, requires same-origin proof for every request that is not a `GET`,
requires an owner session for every route outside an explicit public allow-list, and adds security
headers. Routes never check authentication themselves. `web/passwords.py` (scrypt hash of the owner
password) and `web/sessions.py` (stateless signed session cookie) have no database state. See [Web
security](../operations/web-security.md).

`web/lan.py` is the explicit `python main.py web lan` launcher. It validates the LAN configuration,
resolves storage exactly as the web app does, and runs one Uvicorn process in the `lan` security
mode ([Phone access](../guides/phone-access.md)). `demo/server.py` starts the same app on the
example database, with none of the owner's settings left in it.
