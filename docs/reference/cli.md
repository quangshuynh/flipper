# CLI reference

Most of what you can do in the browser works on the command line too, with the same local database.
Run the commands in the Flipper folder: without a setting for it, they look for the database in the
folder `data` of the current one. A command that finds none creates it, says so, and prints its full
path.

[Configuration](configuration.md#storage-locations) says how to choose another database. For a
single command, `--database PATH` directly after the area does that, as in
`python main.py inventory --database trial.db list`.

`python main.py --help` lists the areas below. `--help` after a command explains its options, for
example `python main.py sales record --help`.

| Area | What it is for |
| --- | --- |
| none | Scan an exported feed and send alerts |
| `acquire` | Record one listing of that feed as bought |
| `deals` | Work out one deal from numbers that you type |
| `prospects` | Possible purchases, until you buy them or pass |
| `comparables` | What similar items sold for, and the estimate that follows |
| `inventory` | Items: what they are, costs, value, price, listing text, files, and history |
| `fees` | The selling fees you expect, with published fees to start from |
| `listings`, `offers` | Where items are listed, and what buyers offered |
| `sales` | Sales, what they cost you, corrections, and returns |
| `reports` | Stock value, results, a check of the books, and CSV files |
| `export` | One file with everything that is recorded |
| `backup` | Create, verify, and restore backups |
| `ebay` | Your own eBay listings, orders, and fees, read-only |
| `auth`, `web` | Values for the sign-in, and the web app on your phone |
| `demo` | The same with invented records, to try things on |

A command that did what you asked exits with status 0. One that refuses changes nothing and says
why. It exits with status 1, or with status 2 when the command itself cannot be read, such as an
unknown option or a word where a number belongs. What a command prints into a file or to another
program is UTF-8, unless `PYTHONIOENCODING` names another encoding.

## From a find to a sale

The commands in this part record what you know and what you did. They look nothing up and change
nothing on a marketplace.

- Amounts are US dollars, printed as `USD 1,234.56`, and dates are `YYYY-MM-DD`. The day something
  happened is `--date`, and for the day of a purchase the older `--acquired-at` works as well. A
  date that you leave out is today where a record needs one, and the output shows the day that was
  used.
- What you leave out stays **unknown**, which is not zero. Enter `0` when there was no such cost. A
  command that corrects a record changes only what you name.
- `--note` or `--notes` is a text for yourself, without names or addresses of buyers. `--url` is the
  link to a listing.
- Each command prints what it recorded and names what is still unknown.

The examples follow one graphics card from the first look to a return. They work in this order on an
empty database. To try them away from your own records, set `FLIPPER_INVENTORY_DB` to the path of a
new file first.

### Possible purchases and prices

```bash
python main.py prospects add --title "RTX 3070 Founders Edition" --source facebook --asking-price 180 --condition used_untested --category gpu
python main.py prospects list
python main.py comparables links P0001
python main.py comparables add P0001 --sold 240 --shipping 12 --date 2026-12-02 --condition used_tested --marketplace ebay
python main.py comparables add P0001 --asking 265 --marketplace mercari
python main.py comparables template
python main.py comparables import P0001 prices.csv
python main.py comparables list P0001
python main.py comparables estimate P0001
python main.py prospects buy P0001 --cost 160 --date 2026-12-03
```

Prices belong to a possible purchase or to an item, so `P0001` and `Q0001` work in the same places.
Only sold prices form an estimate, and asking prices are shown beside it. `comparables links` prints
searches for you to open. `comparables template` prints the columns of a file that
`comparables import` can read, such as a spreadsheet saved as CSV UTF-8. Only the type and the price
are required. The example reads a `prices.csv` with these lines:

```text
type,price,shipping,date,condition,marketplace,title
sold,228.50,0,2026-11-28,used_tested,eBay,RTX 3070 FE
sold,235,9.99,2026-12-05,used_tested,eBay,RTX 3070 FE boxed
```

Importing the same file again skips the rows that are already recorded.

A plan for a [possible purchase](../guides/possible-purchases.md#what-to-pay-at-most) is entered in
the browser. `prospects show` prints what to pay at most by that plan, or what it still needs.

`prospects buy` needs the price you paid, because the asking price is not a cost. The prices you
found move to the new item, and it takes over the category. From a plan in US dollars it also takes
over the fees you chose, the shipping you pay, other selling costs, and what you want to earn. The
command names what it took over. An amount of fees that you typed stays behind, because it counts
for one price only. A trip and other buying costs that you planned are named and not copied. These
commands correct a possible purchase or decide against it:

```bash
python main.py prospects add --title "16 GB DDR4 kit" --source craigslist --asking-price 25
python main.py prospects update P0002 --asking-price 20 --location "Across town"
python main.py prospects pass P0002 --note "too far away"
python main.py prospects list --all
python main.py prospects watch P0002
python main.py prospects show P0002
```

`prospects watch` takes back a pass. It also takes back a purchase that you entered by mistake, once
its item is archived with `inventory archive --reason entered_in_error`.

These correct a price, leave it out of the estimate, count it again, or delete it:

```bash
python main.py comparables update M000001 --adjust-percent -5 --adjust-note "sold with the box"
python main.py comparables exclude M000003
python main.py comparables include M000003
python main.py comparables remove M000002
```

These commands take more than the examples show:

| Option | Commands | What to type |
| --- | --- | --- |
| `--inbound-shipping` | `prospects add` and `update` | Shipping that you would pay, 0 for none |
| `--tax`, `--inbound-shipping`, `--quantity` | `prospects buy` | The same as for `inventory add` |
| `--seen` | `comparables add`, `update`, and `import` | The day you saw the price, if not today |
| `--adjust-amount` | `comparables add` and `update` | A correction as an amount in place of a percentage, such as `-15` for a missing cooler |
| `--currency` | `prospects` and `comparables`, `add` and `update` | Three letters such as `CAD`, if the amounts are not US dollars |
| `--query` | `comparables links` | What to search for in place of the title |

### Items

```bash
python main.py inventory add --title "Case fan" --source "Local shop" --cost 10 --tax 0.80
python main.py inventory list
python main.py inventory show Q0001
python main.py inventory categories
python main.py inventory categories gpu
python main.py inventory describe Q0001 --set brand=NVIDIA model="RTX 3070" memory_gb=8 condition=used_tested
python main.py inventory describe Q0001 --set included="power adapter" warranty_status=none
python main.py inventory details Q0001
python main.py inventory update Q0002 --title "Case fan, 120 mm" --notes "Never used"
```

`inventory add` needs only a title. `--cost` alone is everything you paid. With `--tax` or
`--inbound-shipping` it is the price without them, and the one you leave out stays unknown.
`inventory update --cost` is different: it changes only the price, and tax and shipping that are
recorded stay. `inventory list` shows what each item cost so far, and `inventory show` sums up what
is recorded about one, with every sale and what it earned.

`inventory categories` lists the categories, or the keys that `inventory describe` accepts for one
of them. `inventory add` takes a `--category` and a `--condition` too. `--quantity` is for several
units that you keep as one item.

`--marketplace-item-id` and `--marketplace-sku` tie an item to its listing on eBay, or on the
`--marketplace` that you name. The [commands for eBay](#ebay) fill them in by themselves. In
`inventory update`, an option with nothing after its `=`, such as `--notes=`, clears the notes or one
of these. The marketplace can only be cleared together with the two numbers.

Flipper asks for a serial number instead of taking it as part of the command, because your shell
keeps a history of commands. It also reads one from standard input. Every command masks serial
numbers except `inventory serial reveal`. `inventory serial remove` erases one from the database for
good. Only a backup, an export, or a copy from before an update can still have it, if it was made
before:

```bash
python main.py inventory serial add Q0001 --label GPU
python main.py inventory serial list Q0001
python main.py inventory serial find
python main.py inventory serial reveal Q0001 1
python main.py inventory serial remove Q0001 1
```

Photos, receipts, and other files are copied beside the database. `ATTACHMENT_ID` stands for the
long identifier at the start of a line of `inventory attachments`:

```bash
python main.py inventory attach Q0001 receipt.pdf --category receipt
python main.py inventory attachments Q0001
python main.py inventory remove-attachment Q0001 ATTACHMENT_ID
```

`inventory history` starts every change with its number, and `inventory undo` takes back the edit
with that number:

```bash
python main.py inventory history Q0002
python main.py inventory undo Q0002 9
```

`inventory archive` takes an item out of stock without a sale. An item is listed or sold as soon as
you record a listing or a sale of it, so `inventory status` is only for setting that by hand:

```bash
python main.py inventory archive Q0002 --reason kept --note "for the test bench"
python main.py inventory bring-back Q0002
python main.py inventory status Q0002 listed
python main.py inventory status Q0002 acquired
```

An item that is only marked as sold is missing from every total, because no sale says what it brought
in. Record it with `sales record`, or mark the item as `listed` again if it was not sold.

`--date` is the day it left, if that was not today. For an item that you sent back to the seller,
use `--reason sent_back` with `--refund`, which is what came back or 0 for nothing.
`--return-shipping` is what sending it back cost you. The same command also corrects the reason, the
day, or the note of an item that is archived already.

### Costs, value, and price

```bash
python main.py inventory expense add Q0001 --category repair --amount 8.50 --note "thermal pads"
python main.py inventory expense void E000001 --reason "from my own stock"
python main.py inventory expense restore E000001
python main.py inventory travel Q0001 --miles 24 --fuel 3.10 --other 0
python main.py inventory set-costs Q0002 --inbound-shipping 0
python main.py inventory costs Q0001
python main.py inventory value Q0001 --from-comparables
python main.py inventory value Q0002 --set 12 --low 9 --high 15
python main.py inventory value Q0001
```

`inventory set-costs` corrects the `--price`, the `--tax`, and the `--inbound-shipping` that you
paid. Its option `--all-in` says that the price is everything. `inventory expense void` stops
counting a cost without erasing it. A trip needs its fuel and its other expenses: enter 0 where
there was none, because a sale stays provisional while one of them is unknown. `--minutes` is how
long the trip took, and `--clear` erases everything about it. A value is an estimate with a date,
for the condition that the item was in. The latest one for the condition it is in now counts, and
the others are kept.

If you will never find out what is still unknown, `inventory set-costs Q0001 --never-known` says so.
It stays unknown and no result becomes final without it, but nothing asks for it any more.
`--ask-again` takes that back. `sales costs` has the same two options, for everything that a sale
names as unknown.

`inventory travel`, `inventory value`, and `inventory price` show what is recorded when you give no
options. The word `unknown` clears an amount again in `inventory travel`, `inventory set-costs`, and
`inventory price`. In `inventory update` it clears everything but the title and the quantity.

What a price leaves you depends on the fees, so choose or enter those first:

```bash
python main.py fees presets
python main.py fees copy-preset ebay_no_store
python main.py fees add --name "Cash on pickup" --marketplace facebook --percent 0 --fixed 0
python main.py fees list
python main.py inventory price Q0001 --asking-price 249 --minimum-offer 220 --fee-profile "eBay, no Store" --buyer-shipping 12 --shipping-cost 14 --other-costs 0
python main.py inventory price Q0001 --target-profit 50
```

`inventory price` works out what is left at every price that matters: your asking price, the lowest
offer you accept, breaking even, and your target. The target is a profit in dollars, or with
`--target-return` in percent of what the item cost. Each listing counts with the fees of its
marketplace and with its own `--buyer-shipping`. A new plan starts with `0` for the shipping that
the buyer pays and for other costs.

Expected fees come from a fee profile, or from `--fee-rate` and `--fixed-fee` for one item.
Published fees change, so compare them with a payout of your own. These commands look after your
profiles by name or by number:

```bash
python main.py fees show "Cash on pickup"
python main.py fees update 2 --name "Local pickup" --note "Cash only"
python main.py fees delete 2
```

A profile can say more than one percentage and one fixed fee. A fee that you leave out of
`fees add` is 0:

| Option of `fees add` and `update` | What to type |
| --- | --- |
| `--minimum` | The least that the marketplace charges for an order |
| `--promoted` | The percentage for promoting the listing |
| `--payment-percent`, `--payment-fixed` | What a separate payment service charges |
| `--on-buyer-shipping` | `no`, if the percentages leave out the shipping that the buyer pays |
| `--on-sales-tax` | `yes`, if the percentages apply to the buyer's sales tax too |
| `--buyer-tax` | The sales tax of a typical buyer in percent, for fees that apply to it |
| `--source-url`, `--checked-on` | The page that states the fees, and the day you read it |

### Listings and offers

```bash
python main.py inventory listing-text Q0001 ebay
python main.py listings add Q0001 --marketplace ebay --asking-price 249 --buyer-shipping 12
python main.py listings add Q0001 --marketplace facebook --asking-price 240 --buyer-shipping 0
python main.py listings reprice L000001 245
python main.py listings show L000001
python main.py listings list
python main.py offers add Q0001 --amount 215 --marketplace ebay
python main.py offers list
python main.py offers counter O000001 235
python main.py offers accept O000001
```

`inventory listing-text` prints a title and a description to copy. It is your own version when you
saved one in the browser, and one written from the records otherwise. What to check before you post
goes to standard error, so `> text.txt` keeps only the text. Windows PowerShell 5.1, the one that
comes with Windows, changes characters such as ″ and ° on the way into the file. There, leave the
writing to `cmd`:

```powershell
cmd /c "python main.py inventory listing-text Q0001 ebay > text.txt"
```

The other commands note what you did on a marketplace. With one active listing, `offers add` and
`sales record` use it when you name no marketplace. `--listing` names one by its number instead, for
an offer also one that has ended. `offers add` shows what the offer would leave, with the fees of
the marketplace and the shipping of the listing it came from. An accepted offer is not a sale yet.
`listings list` names a price that has been the same for more than 30 days. `listings reprice` with
that same price says that you keep it, for another 30 days.

An offer can also be corrected, end in another way, and be opened again. So can a listing:

```bash
python main.py offers add Q0001 --amount 180 --marketplace facebook
python main.py offers edit O000002 --amount 185
python main.py offers decline O000002
python main.py offers reopen O000002
python main.py offers withdraw O000002
python main.py offers reopen O000002
python main.py offers expire O000002
python main.py offers list --all
python main.py listings edit L000002 --note "pickup only"
python main.py listings end L000002
python main.py listings reopen L000002
```

### Sales and returns

```bash
python main.py sales record Q0001 --marketplace ebay --price 235 --buyer-shipping 12 --fees 36.68
python main.py listings end L000002
python main.py sales costs S000001 --shipping-cost 14.10 --refund 0 --other-costs 0
python main.py sales show S000001
python main.py sales list
```

The profit is **provisional** until the fees, the shipping, the refunds, and the other costs of the
sale are known, and the cost of the item too. A provisional profit is shown as *at most*, and a loss
as *at least*, because a missing cost can only make it worse. `sales costs` enters what you know by
now. What you leave out stays unknown, and `--nothing-else` says that there was no refund and no
other cost. If an amount of that kind is recorded already, the command names those that correct it or
add another one. When you know everything at once, `sales record` takes the same options.
`--fee-credit` is for fees that you got back. `sales costs` also takes `--never-known` for what you
will never find out, and `--ask-again`. In place of `--marketplace`, `sales record` takes the number
of an active listing with `--listing`.

`sales return` keeps the sale and what it lost, and puts the item back in stock. Without
`--refund` the sale has no result until you enter it with `sales costs`. Without `--fee-credit` the
result is what you know *so far*, because fees can still come back. `sales cancel-return` takes a
return back, with the amounts that the return itself had entered. What you entered afterwards stays,
and the command names it:

```bash
python main.py sales return S000001 --refund 247 --fee-credit 36.28 --return-shipping 0 --reason "arrived damaged"
python main.py sales cancel-return R000001
```

These correct a sale. `sales edit` is for sales that you recorded by hand, because imported ones
keep what eBay reported. `sales change-cost` corrects an amount that you entered, `sales add-cost`
adds another one, and `sales remove-cost` takes one away. A fee cannot go while more of it came back
than would be left. With `--effect increase` an amount raises the profit instead of lowering it.
`--currency` has to be that of the sale, which it is when you leave it out. `sales confirm` says
that you know all costs of one kind, and `sales unconfirm` takes that back. `sales void` takes a
sale that never happened out of the books:

```bash
python main.py sales edit S000001 --price 236 --note "Paid by card"
python main.py sales add-cost S000001 --type other_adjustment --amount 2 --note "insurance"
python main.py sales change-cost C000005 --amount 2.50
python main.py sales remove-cost C000005
python main.py sales unconfirm S000001 --category adjustments
python main.py sales confirm S000001 --category adjustments
python main.py sales void S000001 --reason "wrong item"
python main.py sales list --all
python main.py sales restore S000001
```

### Reports

```bash
python main.py reports portfolio
python main.py reports monthly --months 3
python main.py reports summary
python main.py reports inventory
python main.py reports sales --from 2026-12-01
python main.py reports valuation
python main.py reports check
```

`reports portfolio` compares the recorded values with what the stock cost. The difference is an
estimate before selling costs, never income. `reports monthly`, `reports summary`, and
`reports sales` keep realized and provisional profit apart, and `reports monthly` adds up every
year once there is more than one. Its revenue leaves out sales that came back, and it says so when
there is one. `reports summary` and `reports sales` count what those buyers paid, and the refund as
a selling cost, so their revenue is higher and the profit is the same. `--from` and `--to` limit
`reports sales` to the sales of those days, `reports summary` to the sales and to what was written
off then, and `reports inventory` to the items that you bought then.

`reports valuation` compares what you expected an item to sell for with what its buyer paid, and
says where each estimate came from: from the purchase, or else the last value you noted before the
sale. One for [another
condition](../guides/historical-insights.md#how-good-your-estimates-were) than the one sold does not
count. `reports check` recalculates the books and exits with status 1 when records contradict each
other. It corrects nothing.

### Taking your records elsewhere

```bash
python main.py reports export sales --output sales.csv
python main.py reports export inventory
python main.py export create --output exports --attachments
python main.py export verify exports/EXPORT_FILE
```

`reports export` writes one table as [CSV](../guides/data-export.md), to standard output unless you
name a file. `export create` writes a ZIP file with every record as CSV and JSON. It leaves out the
files you attached unless you add `--attachments`, and serial numbers unless you add `--serials`,
and it says so. `EXPORT_FILE` stands for the name it prints. `export verify` checks that such a file
is complete and unchanged. Flipper cannot load it again, so it does not replace a backup.

## Exported listings

`python main.py` without a command reads `data/listings.json`, estimates what each new listing is
worth, and sends an alert for the good ones when Discord is configured. See
[Analyze exported listings](../guides/analysis.md).

```bash
python main.py
python main.py acquire --listing-id fb_101 --cost 640 --date 2026-12-06
```

`acquire` records one listing of that feed as bought and keeps what was estimated then, so that
`reports valuation` can compare it with the result later. `--feed` names another file than
`data/listings.json`, `--source` another place than the one it was listed on, and `--notes` is a
text for yourself. The next commands show such an estimate, and add another one:

```bash
python main.py inventory valuation Q0003
python main.py inventory attach-valuation Q0003 --market-value 720 --estimated-resale 700 --asking-price 650 --ideal-buy-price 500 --estimated-profit 50 --estimated-roi 0.0769 --deal-score 40
```

The profit is what you expect to sell it for less the asking price. `--estimated-roi` is that profit
as a fraction of the asking price, so `0.0769` stands for 7.69%. The deal score is a whole number
from 0 to 100. `--analyzed-at` is the day of the estimate if it is not today, `--currency` three
letters if the amounts are not US dollars, and `--pricing-method` a word for how you estimated.

`deals analyze` works out one deal from what you type. It stores nothing:

```bash
python main.py deals analyze --title "Office PC" --source local --category electronics --base-price 55 --expected-resale 95 --sold-comparable 90 --sold-comparable 100 --selling-fees 0 --travel-cost 4 --minimum-sale-days 4 --maximum-sale-days 7
```

A cost that you leave out is not counted, and the answer names it:

| Option | What to type |
| --- | --- |
| `--tax`, `--inbound-shipping`, `--other-acquisition-cost` | What buying it costs on top of the price |
| `--travel-cost` | What the trip to pick it up costs in all |
| `--one-way-distance`, `--vehicle-mpg`, `--gas-price`, `--additional-travel-cost` | The same trip in parts, always all four: miles one way, miles on a gallon, the price of a gallon, and tolls and parking |
| `--travel-minutes` | Minutes there and back, which are only shown |
| `--expected-resale` | What you expect to sell it for. The profit is unknown without it |
| `--selling-fees`, `--outbound-shipping`, `--other-selling-cost` | What selling it will cost you |
| `--sold-comparable` | What a similar one sold for, once for each price. The score needs at least one |
| `--condition` | Its condition. The score is more certain when you know it |
| `--minimum-sale-days`, `--maximum-sale-days` | How long it takes to sell, for a profit per day |
| `--currency` | Three letters, if the amounts are not US dollars |

## Backups

```bash
python main.py backup create --output-dir ../flipper-backups --name before-cleanup
python main.py backup verify ../flipper-backups/before-cleanup
python main.py backup restore ../flipper-backups/before-cleanup --destination ../flipper-restored
python main.py backup verify-restore ../flipper-backups/before-cleanup ../flipper-restored
python main.py backup fingerprint
```

`backup create` and `backup fingerprint` read the database without changing or migrating it. Without
`--name` a backup is named after the time, and `backup fingerprint` can also be given the path of
another database. `backup restore` only creates a new folder and never changes which database
Flipper uses. `backup verify` exits with status 0 when the backup is valid, 1 when it is not, 3 for
an unknown backup format, and 4 for the database of a newer Flipper. See
[Backup and restore](../operations/backup-boundary.md).

## eBay

These read your own seller account and need the setup in
[eBay seller integration](../guides/ebay.md). They never change anything on eBay.

| Command | What it does |
| --- | --- |
| `python main.py ebay connect` | Let Flipper read your seller account |
| `python main.py ebay disconnect` | Forget that permission on this computer |
| `python main.py ebay listings` | Compare your active listings with the inventory |
| `python main.py ebay sync-listings` | Fill in what the listings say about items with the same Q-number |
| `python main.py ebay import-listing Q0004 --cost 45` | Add an item that is only listed on eBay |
| `python main.py ebay orders --from 2026-12-01` | Show recent orders |
| `python main.py ebay reconcile` | Show which item each order line belongs to |
| `python main.py ebay import-sales` | Record the orders that match one item exactly as sales |
| `python main.py ebay finances --from 2026-12-01 --to 2026-12-15` | Show fees, refunds, and labels that eBay reported |
| `python main.py ebay import-finances` | Record those that match a sale as its costs |

`ebay import-listing` takes `--source` and `--date` too, for where and when you bought the item. The
commands for orders and fees cover the last 30 days unless you give `--from` and `--to`.
Importing the same days again adds nothing twice, and a kind of cost that you entered yourself is
left out, with both amounts named. Only the command line can import fees, refunds, and labels from
eBay. In this area `--database PATH` comes at the end of the command.

## Sign-in values

```bash
python main.py auth hash-password
python main.py auth session-secret
```

`auth hash-password` asks for the password twice without showing it and prints only the value for
`FLIPPER_PASSWORD_HASH`. There is deliberately no option for the password. `auth session-secret`
prints a new random value for `FLIPPER_SESSION_SECRET`. Neither changes a file or a setting. See
[Web security](../operations/web-security.md).

## The web app on your phone

```bash
python main.py web lan
python main.py web lan --port 8123 --bind 192.168.1.23
```

`web lan` serves the web app over plain HTTP to devices on this computer's private network. It needs
`FLIPPER_PASSWORD_HASH` and refuses the settings of a hosted installation. Without
`FLIPPER_SESSION_SECRET` it makes up a secret that lasts until it stops. It uses port 8000 on every
address of this computer unless you choose another port or one private address. It prints the
addresses to open and the path of the database, never a secret, and exits with status 1 when a
setting is wrong or the port is taken. See [Phone access](../guides/phone-access.md).

## A demo

```bash
python main.py demo create
python main.py demo serve
```

`demo create` builds a database with invented records in `data/demo`, and `demo serve` opens it in
the web app on this computer. Neither touches your own records. `--folder` keeps the demo somewhere
else. `demo create --replace` builds it again, `--today` lets it end on another day, and
`demo serve --port` uses another port than 8001. See
[Demo with example records](../guides/demo.md).
