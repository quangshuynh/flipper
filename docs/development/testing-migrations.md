# Testing and migrations

Use temporary databases in focused tests. The full handoff checks are:

```bash
python -m pytest
python -m ruff check .
python -m ruff format --check .
mkdocs build --strict
git diff --check
```

A test never sees the settings of the person who runs it: `tests/conftest.py` keeps the `.env` file
out before the app is imported, and clears the settings for sign-in. Tests of the command line use
`tests/command_line.py`, which runs a command as typed, on a temporary database and with a fixed
date.

Tests should assert meaningful structure and behavior rather than decorative CSS values. Networked
integrations are mocked unless an explicitly authorized, read-only production smoke is being run.

Two pages of this documentation are tests as well. Every command in the [demo
guide](../guides/demo.md) and every example in the [command line reference](../reference/cli.md) is
run, and what the demo guide quotes is compared with the real output. Change the page together with
the program.

## Schema versions

Every persistent schema change requires the next ordered migration and upgrade coverage from older
schemas. Migrations must preserve existing databases, exact money, quantity, lifecycle, stable IDs,
and non-reuse of Q-numbers. A presentation or documentation change should not need a migration.

Versions 1 to 15 are in `inventory/store.py`. Later ones are in `inventory/migrations.py`, one
function each, in the order in which they run. Whatever a database lacks is applied in one
transaction, so an upgrade happens completely or not at all. A version that was released is never
edited, and there is no downgrade.

Before the first change, `inventory/upgrade_copy.py` keeps a complete copy of the old database
beside it, as `<name>.before-upgrade-v<old version>.db`, and the store logs where it is. A failure
to make the copy stops the upgrade. An earlier copy is never overwritten, and one that is the same
is used again, so an upgrade that fails at every start does not leave a new file each time. There is
no copy of a database without records, of a demo, or of the scratch copy that an export works on.

Schema v11 adds durable research snapshots. It preserves existing rows, creates no snapshot
automatically, and stores bounded version-1 research payloads with authoritative UTC save times.
Upgrade is automatic through the ordered transaction; downgrade is not supported.

Schema v12 adds one optional actual sourcing-travel record per inventory item. It creates no facts
for existing Q-numbers, preserves unknown separately from zero, stores exact scaled decimals, and
restricts ownership to an explicit inventory foreign key.

Schema v13 makes historical acquisition source, date, and cost nullable. The inventory-table rebuild
preserves existing records, identifiers, lifecycle timestamps, marketplace linkage, and foreign-key
relationships. Missing historical facts remain unknown; an explicit zero acquisition cost remains a
known zero.

Schema v14 adds nullable sale-revenue component fields for item revenue, buyer-paid shipping,
marketplace-collected tax, and checkout total. Existing aggregate seller revenue remains
authoritative, while every newly added component stays unknown until an explicit, compatible eBay
re-import safely enriches it. The migration never derives components from totals or rewrites a
historical sale with guessed values.

Schema v15 adds the `listing_drafts` table: at most one user-authored listing draft per inventory
item, owned through an explicit foreign key. It changes no existing table or row. Optional amounts
are exact integer cents where `NULL` means unknown, and checks keep the minimum offer at or below
the asking price. Drafts never feed valuation or accounting.

Versions 16 to 23 only add tables. Versions 24 and 26 add a column to one of those, version 25
writes another one anew, with all of its rows, and version 27 adds a trigger to two of them. None of
them changes what was recorded before, and they invent nothing for older records: what was never
entered stays unknown.

| Version | Tables | What they hold |
| --- | --- | --- |
| 16 | `item_events` | The history of an item. The database itself refuses to change or delete a line, and since version 27 to replace one. The history of an older item starts with the upgrade |
| 17 | `purchase_costs`, `item_expenses` | Purchase tax and shipping apart from the price, and repairs or credits later on. Without a row, the older price is still the whole cost. An expense is voided, never deleted |
| 18 | `manual_sales`, `sale_voids`, `sale_returns`, `item_archives` | Sales entered by hand, reversible corrections and returns, and why an item was archived |
| 19 | `item_details`, `item_serials` | Category, attributes, condition, accessories, and warranty. Serial numbers have a table of their own, because pages, histories, and exports leave them out unless the owner asks |
| 20 | `marketplace_listings`, `listing_prices`, `listing_offers` | Listings that the owner keeps on any marketplace, their price changes, and offers |
| 21 | `prospects`, `market_comparables`, `market_values` | Possible purchases, prices found for them or for an item, and the values taken from those. A value is never changed, only followed by a newer one |
| 22 | `fee_profiles`, `item_pricing`, `listing_platform_texts`, `app_profile` | Fees and goals for a price, rewritten listing texts, and whether the database is a demo |
| 23 | `prospect_plans` | What the owner assumes about a possible purchase. The most to pay is worked out from it and never stored |
| 24 | `sale_returns` | Which costs a sale had when its item came back. If the return is cancelled, only a kind of cost that is still the same counts as confirmed again |
| 25 | `item_archives` | Allows one more reason: the item was sent back to the seller. SQLite cannot change the check of a table, so the table is rebuilt |
| 26 | `market_values` | Which condition an item was in when it was valued. A value counts only for that one. A value from before does not say it, and counts unless the item is for parts |
| 27 | `item_events`, `market_values` | A trigger each. `INSERT OR REPLACE` deletes the old row without asking the trigger that refuses a deletion, so this one refuses the insert |
| 28 | `costs_never_known` | Unknown costs of an item or of a sale that the owner will never find out. They stay unknown in every result, and only the list of things to do leaves them out |
| 29 | `marketplace_listings` | The day on which the owner looked at the price of a listing and left it as it was, so that nothing asks about it again too soon |

Listings, offers, prospects, comparables, expenses, and returns have counters like the one for
Q-numbers, so their numbers are never used twice.

A new table also needs a line in the portable export (`backup/portable.py`) and must be reachable
from the check that decides whether a database is empty enough to become a demo
(`inventory/profile.py`). Tests fail until both are done.

## Backups

The backup logical fingerprint covers every table and schema object automatically, so a new
migration needs no fingerprint change. A migration does change the fingerprint of the databases it
upgrades, which is expected. Backup verification rejects backups whose schema is newer than the
running code.
