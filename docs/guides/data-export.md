# Your data

Everything you record is in one database file on your own computer. The page **Your data**, which
you open from **Settings**, keeps it safe, gives you a copy that other programs can read, and checks
whether it still adds up.

## Back up

**Back up now** copies every record and every attached file into a new folder. Flipper reads the
copy again before it calls it a backup, and it never deletes an older one. When there is no backup,
or the newest one is old, the page says so.

The page names the folder that the backups go to. Unless you change it, that is `backups`, beside
the folder that holds your records, so it is on the same drive. A copy there protects you from a
mistake, but not from a drive that fails. **Copy the newest backup to another drive now and then**,
or set `FLIPPER_BACKUP_DIR` to a folder on another drive (see
[Configuration](../reference/configuration.md)).

A backup is as private as your records. Your password and your eBay connection are not in it.

On the command line:

```bash
python main.py backup create --output-dir /path/to/a/folder
```

## Restore

Restoring never touches your current records. It builds a new folder from a backup, and you decide
whether Flipper uses that folder from then on:

1. Run the command that the page shows under **Restore a backup**. It checks the backup before and
   after copying it. As long as there is no backup in the folder for them, put in the path of yours.
2. Set `FLIPPER_DATA_DIR` in `.env` to the new folder, without quotation marks, and leave
   `FLIPPER_INVENTORY_DB` and `FLIPPER_ATTACHMENT_ROOT` empty there. If the Flipper folder has no
   `.env` yet, copy `.env.example` and name the copy `.env`.
3. Start Flipper again, and look whether everything is there. The page **Your data** names the
   database that is open under **Where your records are**.

Whatever you recorded after the backup is missing in the restored folder. The old folder stays where
it is until you delete it. [Backup and restore](../operations/backup-boundary.md) describes the
format and every check.

## Move to another computer

A backup is all you need to go on with your records on another computer, or on this one after its
drive has failed:

1. On the old computer, choose **Back up now**, and copy the new backup to a USB stick or another
   drive. It is a folder, for example `flipper-backup-20261222-150405`. Record nothing more there
   from now on, because what you enter on two computers cannot be joined again.
2. On the new computer, install Flipper as described under
   [Requirements](../getting-started.md#requirements).
3. Choose a new folder for your records, for example `C:\my-records`, and restore the backup into
   it. Run this in the Flipper folder, with your own two paths:

    ```powershell
    python main.py backup restore "E:\flipper-backup-20261222-150405" --destination "C:\my-records"
    ```

    On macOS and Linux, paths look like `/home/you/my-records`.

4. Copy the file `.env.example` in the Flipper folder, name the copy `.env`, and write the path of
   the new folder into it, without quotation marks:

    ```text
    FLIPPER_DATA_DIR=C:\my-records
    ```

5. Start Flipper with `uvicorn web.app:app`, and open `http://127.0.0.1:8000`. Your items, sales,
   and attached files are there, and **Your data** names the new folder.
6. Your password, your eBay connection, and the other settings in the `.env` of the old computer are
   in no backup. If you used them, [set them up](../reference/configuration.md) again. Then make the
   first backup on the new computer.

## Export everything

**Download all records** gives you one ZIP file with every record as CSV and as JSON. You need no
Flipper to read it: a `README.txt` inside explains every file and how amounts and dates are written.
Use it to work with your records elsewhere, or to keep them readable for good.

- **Serial numbers are left out**, unless you tick **Include serial numbers**. Flipper cannot remove
  one that you typed into a title, a note, or a listing text, but the README says where it found
  one.
- Attached files are not in it. The command below adds them.
- It is no backup, because Flipper cannot load it again.

The same on the command line, with your attached files:

```bash
python main.py export create --output /path/to/a/folder --attachments
```

`--serials` adds the serial numbers. `python main.py export verify` with the name of the file checks
later that it is complete and unchanged.

## One list for a spreadsheet

**Export CSV** on the inventory and sales pages downloads that one list, always complete, whatever
the filters show. The same files on the command line:

```bash
python main.py reports export inventory --output inventory.csv
python main.py reports export sales --output sales.csv
```

Without `--output`, the list is printed. A file is replaced in one step, so a failed export leaves
the previous one as it was. No export changes a record or asks eBay for anything.

### How the values are written

- **An empty cell means unknown, not recorded, or not applicable. `0.00` is a known zero.**
- Amounts are exact, with at least two decimals, and without a currency sign or separators. Nothing
  is converted. Only a trip with a fraction of a cent, such as 7.125, from an earlier version is
  rounded, and the [export of everything](#export-everything) still has it exactly.
- Moments are written in UTC as `YYYY-MM-DDTHH:MM:SSZ`, days as `YYYY-MM-DD`.
- Items are in the order of their Q-numbers, sales in the order they happened. The same records
  always give the same file, byte by byte.
- Files are UTF-8 with a byte-order mark, so Excel shows every letter correctly.
- A text that begins with `=`, `+`, `-`, or `@` gets a `'` in front, so that a spreadsheet does not
  run it as a formula.
- New columns are only ever added at the end, so a spreadsheet built on an older export keeps
  working.

### Inventory columns

| Columns | What they hold |
| --- | --- |
| `inventory_id`, `title`, `status`, `quantity` | The item |
| `acquisition_source`, `acquired_at`, `acquisition_cost_usd` | Where, when, and for how much you bought it |
| `sourcing_fuel_cost_usd`, `sourcing_additional_expense_usd` | The trip to fetch it |
| `marketplace`, `marketplace_item_id`, `marketplace_sku` | Its link to a marketplace |
| `listed_at`, `sold_at`, `sale_id` | When it was listed and sold, and as which sale |
| `estimate_currency`, `estimate_expected_resale_value`, `estimate_gross_profit`, `estimate_analyzed_at` | What the analysis you bought it with expected. This is an estimate and is never used in the sales list |
| `notes` | Your notes |
| `price_covers` | `everything`, or `itemized` when tax and shipping are listed apart |
| `purchase_tax_usd`, `inbound_shipping_usd`, `repairs_and_other_costs_usd` | The other costs of the item |
| `total_recorded_cost_usd`, `unknown_costs` | All known costs added up, and the names of those that are missing |
| `archive_reason`, `archived_on` | Why you took it out of stock, and on which day it left |

### Sales columns

| Columns | What they hold |
| --- | --- |
| `sale_id`, `inventory_id`, `title`, `marketplace`, `marketplace_sku` | The sale and its item |
| `external_order_id`, `external_line_item_id` | The eBay order, for imported sales |
| `quantity`, `acquired_at`, `sold_at`, `days_held` | How many, and how long you had it |
| `currency`, `seller_revenue`, `item_revenue`, `buyer_shipping_revenue` | What the buyer paid you, in total and in its two parts |
| `acquisition_cost_usd`, `sourcing_travel_expense_usd` | The purchase price, and the trip as far as it is known |
| `marketplace_fees`, `seller_shipping_cost`, `refunds`, `other_adjustments_net` | The selling costs as far as they are known. More credits than costs give a negative amount |
| `reconciliation_state`, `unconfirmed_categories` | Whether each selling cost is confirmed, and which ones are not |
| `recorded_profit` | What is left after every cost known so far |
| `realized_profit` | The same, but only once nothing is unknown any more. Otherwise it is empty |
| `profit_status` | `realized`, `provisional`, or `unavailable` with the reason |
| `other_item_costs_usd`, `unknown_costs` | Tax, shipping to you, and repairs as far as they are known, and the names of all costs that are missing |
| `returned_on` | The day the item came back |
| `recorded_by` | `hand` or `import` |

The selling costs are in the currency of the sale, and the costs of the item in USD. A voided sale
is not in the list. A returned sale is, with a cost of `0.00` for the item, because the item is back
in stock and its cost counts when it is sold again. Sales tax that a marketplace collected is not
exported, and Flipper has no data of buyers to export. [Sales and what you
earned](sales-accounting.md) explains when a profit is realized.

## Check the records

**Check the records** works out every sale, and every loss of an item that you never sold, a second
time, independently of the pages that show them, and looks for records that contradict each other.
It changes nothing.

- **Problems** are contradictions and wrong figures, for example an item in stock whose sale still
  counts, or a return before the sale. Flipper does not repair them, because only you know which
  record is right.
- **Worth a look** are things that can be right but are often a mistake, for example an item marked
  as sold without a sale, or a listing that is still active for something you no longer have.

`python main.py reports check` does the same on the command line.
