# Troubleshooting

## The analyzer skips every listing

Flipper remembers the listings that it is done with and skips them in every later run. To look at
them again, delete `data/flipper_seen.db`, or give that file another name. The next run starts a new
one. It holds only the IDs of the listings, so you lose no records. To look at a single one again,
give it a new `id` in `data/listings.json` instead.

## The web app opens the wrong inventory

The page **Your data** under **Settings** names the database that is open. To open another one, set
`FLIPPER_INVENTORY_DB` (or `FLIPPER_DATA_DIR`) before you start Flipper. The start upgrades that
database, so do not point tests at a developer database. If every page says that these records are
examples, you opened the [demo](../guides/demo.md).

## Your records were not upgraded

A newer version of Flipper keeps a copy of your database beside it before it changes anything. The
message says why that was not possible, for example because there is no room on the drive. Your
records are as they were. Free as much space as the database needs, or make its folder writable, and
start Flipper again.

## I want to go back to an older version

1. Stop Flipper, open a terminal in its folder, and activate the virtual environment as [for a
   start](../getting-started.md#start-flipper-again). Every version has a short code, which begins
   the lines that these commands print. The first lists the versions that you had, and the second
   the newest that there are:

    ```bash
    git reflog -10
    git log --oneline -20
    ```

2. Go to the version that you want, with its code in place of this one, and install what it needs.
   Git answers with a long note about a "detached HEAD". It only means that you are at one fixed
   version now.

    ```bash
    git checkout 2dfa427
    python -m pip install -r requirements.txt
    ```

3. Start Flipper. If it opens, you are done. If it stops and says that the "inventory database
   schema is newer than this Flipper version", the newer version has upgraded your records, and the
   older one needs the copy from before that. The copy lies beside the database, in the folder
   `data` unless you keep your records elsewhere, and is named after the old version of the
   database, for example `flipper_inventory.before-upgrade-v15.db`.
4. Rename `flipper_inventory.db`, for example to `flipper_inventory.newer.db`. If a crash left a
   `flipper_inventory.db-journal` beside it, rename that to `flipper_inventory.newer.db-journal`,
   because it belongs to this file only.
5. Copy the file from before the upgrade, name the new copy `flipper_inventory.db`, and start
   Flipper again.

Everything that you recorded after the upgrade is missing in it. Without such a copy, [restore a
backup](../guides/data-export.md#restore) from before the upgrade.

If you [update without Git](../getting-started.md#update-without-git), start Flipper in the folder
of the older version instead. It still has your records from before the update.

### Return to the newest version

Stop Flipper. `git pull` does not work while you are at an older version, so go back to the newest
one first:

```bash
git switch main
git pull
python -m pip install -r requirements.txt
```

The next start upgrades the records of the older version again. To go on with those in
`flipper_inventory.newer.db` instead, swap the names of the two files before that.

## A profit stays provisional

The page of the sale names what is still unknown: a selling cost that nobody confirmed, or a cost of
the item, such as the tax you paid or the fuel for the trip. Enter the amount, or 0 when there was
none. See [Sales and what you earned](../guides/sales-accounting.md#realized-or-provisional).

## Something in my records looks wrong

Open **Settings**, **Your data**, and choose **Check the records**. It works out every sale a second
time and names records that contradict each other. Most mistakes can be [taken
back](../guides/inventory-attachments.md#history-and-mistakes) where they were made.

## A backup says that an attachment is missing

A file that you attached to an item is not in the attachment folder any more, and a backup without
it would not be complete. The message names the item and the file. Copy the file back under that
name: an older backup has it in its own `attachments` folder. If it is gone for good, run the
command from the message. It removes the entry of the file, and backups work again.

## The buttons for copying a listing text are missing

They need a script, and your browser does not run it or does not allow a page to use the clipboard.
Select the text and copy it by hand. Everything else works without scripts.

## My phone cannot reach Flipper

See the troubleshooting table in [Phone access](../guides/phone-access.md#troubleshooting).

## eBay says authorization is unavailable

Look at the status on the Settings page, check the seller keys in your
[configuration](../reference/configuration.md#your-own-ebay-listings-and-orders), then run `python
main.py ebay disconnect` and `python main.py ebay connect` to grant the current scopes. Tokens stay
in the configured credential store (the OS keyring by default).

## A sale or transaction will not import

Read the explicit state: missing/ambiguous identity, incompatible lifecycle/quantity, unsupported
transaction type, missing money, and immutable-data conflicts are protective failures. Do not “fix”
them by inventing facts.

## Documentation build fails

Install `requirements-dev.txt` and run `mkdocs build --strict` from the repository root. Strict mode
treats broken navigation, missing files, and documentation warnings as failures.
