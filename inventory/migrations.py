"""Ordered schema migrations from v16 onward.

``InventoryStore.initialize`` applies v1 through v15 itself and then runs every migration listed
here, all inside one transaction. Each migration is append-only: once released it is never edited.
New facts live in side tables that reference ``inventory_items`` or ``sales``, so upgrading never
rebuilds or rewrites a table that already holds a user's records.

Conventions shared by every table below:

- Timestamps are UTC ``YYYY-MM-DDTHH:MM:SSZ`` and dates are ``YYYY-MM-DD``; both are checked.
- USD amounts are exact integer cents. ``NULL`` means unknown and is never treated as zero.
- Human-facing identifiers come from a singleton sequence table and are never reused.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

Migration = Callable[[sqlite3.Connection], None]


def _timestamp_check(column: str) -> str:
    return f"length({column}) = 20 AND substr({column}, 11, 1) = 'T' AND substr({column}, -1) = 'Z'"


def _date_check(column: str) -> str:
    return f"length({column}) = 10 AND date({column}) IS {column}"


def _sequence(connection: sqlite3.Connection, table: str) -> None:
    """Create a singleton counter for identifiers that are never reused."""
    connection.execute(
        f"""CREATE TABLE {table} (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            last_value INTEGER NOT NULL CHECK (last_value >= 0)
        )"""
    )
    connection.execute(f"INSERT INTO {table} (singleton, last_value) VALUES (1, 0)")


def _item_history(connection: sqlite3.Connection) -> None:
    """v16: one append-only event per change to an item, its sales, or their costs."""
    connection.execute(
        f"""CREATE TABLE item_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            inventory_internal_id INTEGER NOT NULL,
            occurred_at TEXT NOT NULL CHECK ({_timestamp_check("occurred_at")}),
            kind TEXT NOT NULL CHECK (length(kind) BETWEEN 1 AND 40),
            subject_id TEXT CHECK (subject_id IS NULL OR length(subject_id) BETWEEN 1 AND 64),
            summary TEXT NOT NULL CHECK (length(summary) BETWEEN 1 AND 500),
            changes_json TEXT CHECK (changes_json IS NULL OR json_valid(changes_json)),
            reverts_event_id INTEGER,
            FOREIGN KEY (inventory_internal_id) REFERENCES inventory_items(internal_id)
                ON DELETE RESTRICT,
            FOREIGN KEY (reverts_event_id) REFERENCES item_events(event_id) ON DELETE RESTRICT
        )"""
    )
    connection.execute(
        "CREATE INDEX item_events_by_item ON item_events (inventory_internal_id, event_id)"
    )
    connection.execute(
        """CREATE TRIGGER item_events_immutable_update BEFORE UPDATE ON item_events
        BEGIN SELECT RAISE(ABORT, 'item history is append-only'); END"""
    )
    connection.execute(
        """CREATE TRIGGER item_events_immutable_delete BEFORE DELETE ON item_events
        BEGIN SELECT RAISE(ABORT, 'item history is append-only'); END"""
    )


def _item_costs(connection: sqlite3.Connection) -> None:
    """v17: itemized purchase costs and an expense ledger whose rows are voided, never deleted."""
    connection.execute(
        f"""CREATE TABLE purchase_costs (
            inventory_internal_id INTEGER PRIMARY KEY,
            cost_scope TEXT NOT NULL CHECK (cost_scope IN ('all_in', 'itemized')),
            purchase_tax_cents INTEGER
                CHECK (purchase_tax_cents IS NULL OR purchase_tax_cents >= 0),
            inbound_shipping_cents INTEGER
                CHECK (inbound_shipping_cents IS NULL OR inbound_shipping_cents >= 0),
            updated_at TEXT NOT NULL CHECK ({_timestamp_check("updated_at")}),
            CHECK (
                cost_scope = 'itemized'
                OR (purchase_tax_cents IS NULL AND inbound_shipping_cents IS NULL)
            ),
            FOREIGN KEY (inventory_internal_id) REFERENCES inventory_items(internal_id)
                ON DELETE RESTRICT
        )"""
    )
    _sequence(connection, "expense_id_sequence")
    connection.execute(
        f"""CREATE TABLE item_expenses (
            internal_id INTEGER PRIMARY KEY,
            expense_id TEXT NOT NULL UNIQUE,
            inventory_internal_id INTEGER NOT NULL,
            category TEXT NOT NULL CHECK (length(category) BETWEEN 1 AND 40),
            effect TEXT NOT NULL CHECK (effect IN ('cost', 'credit')),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            incurred_on TEXT NOT NULL CHECK ({_date_check("incurred_on")}),
            note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
            created_at TEXT NOT NULL CHECK ({_timestamp_check("created_at")}),
            voided_at TEXT CHECK (voided_at IS NULL OR ({_timestamp_check("voided_at")})),
            void_reason TEXT NOT NULL DEFAULT '' CHECK (length(void_reason) <= 500),
            FOREIGN KEY (inventory_internal_id) REFERENCES inventory_items(internal_id)
                ON DELETE RESTRICT
        )"""
    )
    connection.execute(
        "CREATE INDEX item_expenses_by_item ON item_expenses (inventory_internal_id)"
    )


def _optional(column: str, check: str) -> str:
    return f"{column} IS NULL OR ({check})"


def _item_link(on_delete: str = "RESTRICT") -> str:
    return (
        "FOREIGN KEY (inventory_internal_id) REFERENCES inventory_items(internal_id) "
        f"ON DELETE {on_delete}"
    )


def _sale_corrections(connection: sqlite3.Connection) -> None:
    """v18: sales recorded by hand, reversible voids and returns, and why an item was archived."""
    sale_link = "FOREIGN KEY (sale_internal_id) REFERENCES sales(internal_id) ON DELETE RESTRICT"
    connection.execute(
        f"""CREATE TABLE manual_sales (
            sale_internal_id INTEGER PRIMARY KEY,
            note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
            updated_at TEXT NOT NULL CHECK ({_timestamp_check("updated_at")}),
            {sale_link}
        )"""
    )
    connection.execute(
        f"""CREATE TABLE sale_voids (
            sale_internal_id INTEGER PRIMARY KEY,
            voided_at TEXT NOT NULL CHECK ({_timestamp_check("voided_at")}),
            reason TEXT NOT NULL DEFAULT '' CHECK (length(reason) <= 500),
            {sale_link}
        )"""
    )
    _sequence(connection, "return_id_sequence")
    # A return remembers exactly what it changed, so undoing it restores the sale as it was.
    connection.execute(
        f"""CREATE TABLE sale_returns (
            internal_id INTEGER PRIMARY KEY,
            return_id TEXT NOT NULL UNIQUE,
            sale_internal_id INTEGER NOT NULL,
            returned_on TEXT NOT NULL CHECK ({_date_check("returned_on")}),
            reason TEXT NOT NULL DEFAULT '' CHECK (length(reason) <= 500),
            sale_cost_ids_json TEXT NOT NULL CHECK (json_valid(sale_cost_ids_json)),
            prior_confirmations_json TEXT NOT NULL CHECK (json_valid(prior_confirmations_json)),
            prior_listed_at TEXT CHECK (
                {_optional("prior_listed_at", _timestamp_check("prior_listed_at"))}),
            created_at TEXT NOT NULL CHECK ({_timestamp_check("created_at")}),
            cancelled_at TEXT CHECK (
                {_optional("cancelled_at", _timestamp_check("cancelled_at"))}),
            {sale_link}
        )"""
    )
    connection.execute(
        "CREATE UNIQUE INDEX sale_returns_one_active ON sale_returns (sale_internal_id) "
        "WHERE cancelled_at IS NULL"
    )
    connection.execute(
        f"""CREATE TABLE item_archives (
            inventory_internal_id INTEGER PRIMARY KEY,
            archived_at TEXT NOT NULL CHECK ({_timestamp_check("archived_at")}),
            reason TEXT NOT NULL CHECK (reason IN (
                'kept', 'disposed', 'lost', 'entered_in_error', 'split', 'other')),
            note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
            {_item_link()}
        )"""
    )


def _item_details(connection: sqlite3.Connection) -> None:
    """v19: what an item is, its condition, accessories, and warranty, with serials kept apart."""
    connection.execute(
        f"""CREATE TABLE item_details (
            inventory_internal_id INTEGER PRIMARY KEY,
            category TEXT NOT NULL CHECK (length(category) BETWEEN 1 AND 40),
            brand TEXT NOT NULL DEFAULT '' CHECK (length(brand) <= 60),
            model TEXT NOT NULL DEFAULT '' CHECK (length(model) <= 120),
            part_number TEXT NOT NULL DEFAULT '' CHECK (length(part_number) <= 60),
            attributes_json TEXT NOT NULL DEFAULT '{{}}' CHECK (json_valid(attributes_json)),
            condition TEXT CHECK (condition IS NULL OR condition IN (
                'new', 'open_box', 'used_tested', 'used_untested', 'for_parts')),
            cosmetic_grade TEXT CHECK (cosmetic_grade IS NULL OR cosmetic_grade IN (
                'like_new', 'good', 'fair', 'poor')),
            condition_notes TEXT NOT NULL DEFAULT '' CHECK (length(condition_notes) <= 2000),
            included_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(included_json)),
            missing_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(missing_json)),
            warranty_status TEXT CHECK (warranty_status IS NULL OR warranty_status IN (
                'active', 'expired', 'none')),
            warranty_expires_on TEXT CHECK (
                {_optional("warranty_expires_on", _date_check("warranty_expires_on"))}),
            warranty_transferable INTEGER CHECK (
                warranty_transferable IS NULL OR warranty_transferable IN (0, 1)),
            warranty_note TEXT NOT NULL DEFAULT '' CHECK (length(warranty_note) <= 500),
            updated_at TEXT NOT NULL CHECK ({_timestamp_check("updated_at")}),
            {_item_link()}
        )"""
    )
    # Serial numbers have their own table so no query for listing, export, or history text can
    # pick one up by accident. Their keys are never used again after a removal, so an old page
    # cannot reveal or remove another number.
    connection.execute(
        f"""CREATE TABLE item_serials (
            internal_id INTEGER PRIMARY KEY AUTOINCREMENT,
            inventory_internal_id INTEGER NOT NULL,
            label TEXT NOT NULL DEFAULT '' CHECK (length(label) <= 60),
            serial_number TEXT NOT NULL CHECK (length(serial_number) BETWEEN 1 AND 100),
            created_at TEXT NOT NULL CHECK ({_timestamp_check("created_at")}),
            UNIQUE (inventory_internal_id, serial_number),
            {_item_link()}
        )"""
    )


def _listings_and_offers(connection: sqlite3.Connection) -> None:
    """v20: listings the user keeps on any marketplace, their price history, and offers."""
    _sequence(connection, "listing_id_sequence")
    connection.execute(
        f"""CREATE TABLE marketplace_listings (
            internal_id INTEGER PRIMARY KEY,
            listing_id TEXT NOT NULL UNIQUE,
            inventory_internal_id INTEGER NOT NULL,
            platform TEXT NOT NULL CHECK (length(platform) BETWEEN 1 AND 60),
            url TEXT CHECK (url IS NULL OR length(url) BETWEEN 1 AND 2000),
            asking_price_cents INTEGER NOT NULL CHECK (asking_price_cents >= 0),
            buyer_shipping_cents INTEGER CHECK (
                buyer_shipping_cents IS NULL OR buyer_shipping_cents >= 0),
            listed_on TEXT NOT NULL CHECK ({_date_check("listed_on")}),
            ended_on TEXT CHECK ({_optional("ended_on", _date_check("ended_on"))}),
            end_reason TEXT CHECK (end_reason IS NULL OR end_reason IN (
                'sold', 'ended', 'expired', 'removed')),
            sale_internal_id INTEGER,
            note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
            created_at TEXT NOT NULL CHECK ({_timestamp_check("created_at")}),
            updated_at TEXT NOT NULL CHECK ({_timestamp_check("updated_at")}),
            CHECK ((ended_on IS NULL) = (end_reason IS NULL)),
            CHECK (ended_on IS NULL OR ended_on >= listed_on),
            CHECK (end_reason IS NOT 'sold' OR sale_internal_id IS NOT NULL),
            {_item_link()},
            FOREIGN KEY (sale_internal_id) REFERENCES sales(internal_id) ON DELETE RESTRICT
        )"""
    )
    connection.execute(
        "CREATE INDEX marketplace_listings_by_item ON marketplace_listings (inventory_internal_id)"
    )
    connection.execute(
        f"""CREATE TABLE listing_prices (
            internal_id INTEGER PRIMARY KEY,
            listing_internal_id INTEGER NOT NULL,
            price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
            effective_on TEXT NOT NULL CHECK ({_date_check("effective_on")}),
            recorded_at TEXT NOT NULL CHECK ({_timestamp_check("recorded_at")}),
            FOREIGN KEY (listing_internal_id) REFERENCES marketplace_listings(internal_id)
                ON DELETE RESTRICT
        )"""
    )
    connection.execute(
        "CREATE INDEX listing_prices_by_listing ON listing_prices (listing_internal_id)"
    )
    _sequence(connection, "offer_id_sequence")
    connection.execute(
        f"""CREATE TABLE listing_offers (
            internal_id INTEGER PRIMARY KEY,
            offer_id TEXT NOT NULL UNIQUE,
            inventory_internal_id INTEGER NOT NULL,
            listing_internal_id INTEGER,
            platform TEXT NOT NULL CHECK (length(platform) BETWEEN 1 AND 60),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            status TEXT NOT NULL CHECK (status IN (
                'open', 'countered', 'accepted', 'declined', 'expired', 'withdrawn')),
            counter_cents INTEGER CHECK (counter_cents IS NULL OR counter_cents > 0),
            received_on TEXT NOT NULL CHECK ({_date_check("received_on")}),
            decided_on TEXT CHECK ({_optional("decided_on", _date_check("decided_on"))}),
            note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
            created_at TEXT NOT NULL CHECK ({_timestamp_check("created_at")}),
            updated_at TEXT NOT NULL CHECK ({_timestamp_check("updated_at")}),
            CHECK (status != 'countered' OR counter_cents IS NOT NULL),
            {_item_link()},
            FOREIGN KEY (listing_internal_id) REFERENCES marketplace_listings(internal_id)
                ON DELETE RESTRICT
        )"""
    )
    connection.execute(
        "CREATE INDEX listing_offers_by_item ON listing_offers (inventory_internal_id)"
    )


def _market_research(connection: sqlite3.Connection) -> None:
    """v21: prospective purchases, comparable prices, and the values adopted from them."""
    _sequence(connection, "prospect_id_sequence")
    connection.execute(
        f"""CREATE TABLE prospects (
            internal_id INTEGER PRIMARY KEY,
            prospect_id TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 500),
            fields_json TEXT NOT NULL CHECK (json_valid(fields_json)),
            status TEXT NOT NULL CHECK (status IN ('watching', 'passed', 'bought')),
            note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 2000),
            inventory_internal_id INTEGER,
            created_at TEXT NOT NULL CHECK ({_timestamp_check("created_at")}),
            updated_at TEXT NOT NULL CHECK ({_timestamp_check("updated_at")}),
            decided_at TEXT CHECK ({_optional("decided_at", _timestamp_check("decided_at"))}),
            CHECK ((status = 'bought') = (inventory_internal_id IS NOT NULL)),
            {_item_link()}
        )"""
    )
    _sequence(connection, "comparable_id_sequence")
    # A comparable belongs to one prospect or one item, never both. Buying a prospect moves its
    # comparables to the new item.
    connection.execute(
        f"""CREATE TABLE market_comparables (
            internal_id INTEGER PRIMARY KEY,
            comparable_id TEXT NOT NULL UNIQUE,
            prospect_internal_id INTEGER,
            inventory_internal_id INTEGER,
            evidence_type TEXT NOT NULL CHECK (evidence_type IN ('sold', 'active_asking')),
            price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
            buyer_shipping_cents INTEGER CHECK (
                buyer_shipping_cents IS NULL OR buyer_shipping_cents >= 0),
            currency TEXT NOT NULL CHECK (length(currency) = 3 AND currency = upper(currency)),
            event_date TEXT CHECK ({_optional("event_date", _date_check("event_date"))}),
            observed_on TEXT NOT NULL CHECK ({_date_check("observed_on")}),
            condition TEXT NOT NULL CHECK (length(condition) BETWEEN 1 AND 40),
            marketplace TEXT NOT NULL DEFAULT '' CHECK (length(marketplace) <= 200),
            title TEXT NOT NULL DEFAULT '' CHECK (length(title) <= 500),
            url TEXT CHECK (url IS NULL OR length(url) BETWEEN 1 AND 2000),
            notes TEXT NOT NULL DEFAULT '' CHECK (length(notes) <= 2000),
            adjustment_bps INTEGER NOT NULL DEFAULT 0
                CHECK (adjustment_bps BETWEEN -10000 AND 100000),
            adjustment_cents INTEGER NOT NULL DEFAULT 0,
            adjustment_note TEXT NOT NULL DEFAULT '' CHECK (length(adjustment_note) <= 200),
            excluded INTEGER NOT NULL DEFAULT 0 CHECK (excluded IN (0, 1)),
            origin TEXT NOT NULL CHECK (origin IN ('manual', 'import')),
            created_at TEXT NOT NULL CHECK ({_timestamp_check("created_at")}),
            updated_at TEXT NOT NULL CHECK ({_timestamp_check("updated_at")}),
            CHECK ((prospect_internal_id IS NULL) != (inventory_internal_id IS NULL)),
            FOREIGN KEY (prospect_internal_id) REFERENCES prospects(internal_id)
                ON DELETE RESTRICT,
            {_item_link()}
        )"""
    )
    connection.execute(
        "CREATE INDEX market_comparables_by_item ON market_comparables (inventory_internal_id)"
    )
    connection.execute(
        "CREATE INDEX market_comparables_by_prospect ON market_comparables (prospect_internal_id)"
    )
    # Values are adopted explicitly and never edited, so the history of what an item was thought
    # to be worth stays readable next to what it finally sold for.
    connection.execute(
        f"""CREATE TABLE market_values (
            internal_id INTEGER PRIMARY KEY,
            inventory_internal_id INTEGER NOT NULL,
            value_cents INTEGER NOT NULL CHECK (value_cents >= 0),
            range_low_cents INTEGER CHECK (range_low_cents IS NULL OR range_low_cents >= 0),
            range_high_cents INTEGER CHECK (range_high_cents IS NULL OR range_high_cents >= 0),
            basis TEXT NOT NULL CHECK (basis IN ('comparables', 'own_judgement')),
            confidence TEXT NOT NULL CHECK (confidence IN ('none', 'low', 'medium', 'high')),
            evidence_json TEXT NOT NULL CHECK (json_valid(evidence_json)),
            note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
            valued_on TEXT NOT NULL CHECK ({_date_check("valued_on")}),
            created_at TEXT NOT NULL CHECK ({_timestamp_check("created_at")}),
            CHECK (range_low_cents IS NULL OR range_high_cents IS NULL
                   OR range_low_cents <= range_high_cents),
            {_item_link()}
        )"""
    )
    connection.execute(
        "CREATE INDEX market_values_by_item ON market_values (inventory_internal_id, internal_id)"
    )
    connection.execute(
        """CREATE TRIGGER market_values_immutable_update BEFORE UPDATE ON market_values
        BEGIN SELECT RAISE(ABORT, 'recorded values are append-only'); END"""
    )
    connection.execute(
        """CREATE TRIGGER market_values_immutable_delete BEFORE DELETE ON market_values
        BEGIN SELECT RAISE(ABORT, 'recorded values are append-only'); END"""
    )


def _selling_assumptions(connection: sqlite3.Connection) -> None:
    """v22: editable fee profiles, per-item pricing inputs, platform texts, and demo marking."""
    connection.execute(
        f"""CREATE TABLE fee_profiles (
            internal_id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(name) BETWEEN 1 AND 80),
            platform TEXT NOT NULL CHECK (length(platform) BETWEEN 1 AND 60),
            percent_bps INTEGER NOT NULL CHECK (percent_bps BETWEEN 0 AND 10000),
            fixed_cents INTEGER NOT NULL CHECK (fixed_cents >= 0),
            minimum_cents INTEGER NOT NULL CHECK (minimum_cents >= 0),
            promoted_bps INTEGER NOT NULL CHECK (promoted_bps BETWEEN 0 AND 10000),
            payment_percent_bps INTEGER NOT NULL CHECK (payment_percent_bps BETWEEN 0 AND 10000),
            payment_fixed_cents INTEGER NOT NULL CHECK (payment_fixed_cents >= 0),
            on_buyer_shipping INTEGER NOT NULL CHECK (on_buyer_shipping IN (0, 1)),
            on_sales_tax INTEGER NOT NULL CHECK (on_sales_tax IN (0, 1)),
            buyer_tax_bps INTEGER CHECK (
                buyer_tax_bps IS NULL OR buyer_tax_bps BETWEEN 0 AND 10000),
            source_url TEXT NOT NULL DEFAULT '' CHECK (length(source_url) <= 500),
            checked_on TEXT CHECK ({_optional("checked_on", _date_check("checked_on"))}),
            note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 1000),
            created_at TEXT NOT NULL CHECK ({_timestamp_check("created_at")}),
            updated_at TEXT NOT NULL CHECK ({_timestamp_check("updated_at")})
        )"""
    )
    connection.execute(
        f"""CREATE TABLE item_pricing (
            inventory_internal_id INTEGER PRIMARY KEY,
            fee_profile_internal_id INTEGER,
            buyer_shipping_cents INTEGER CHECK (
                buyer_shipping_cents IS NULL OR buyer_shipping_cents >= 0),
            other_costs_cents INTEGER CHECK (other_costs_cents IS NULL OR other_costs_cents >= 0),
            target_profit_cents INTEGER CHECK (
                target_profit_cents IS NULL OR target_profit_cents >= 0),
            target_roi_bps INTEGER CHECK (
                target_roi_bps IS NULL OR target_roi_bps BETWEEN 0 AND 100000),
            updated_at TEXT NOT NULL CHECK ({_timestamp_check("updated_at")}),
            {_item_link()},
            FOREIGN KEY (fee_profile_internal_id) REFERENCES fee_profiles(internal_id)
                ON DELETE SET NULL
        )"""
    )
    connection.execute(
        f"""CREATE TABLE listing_platform_texts (
            inventory_internal_id INTEGER NOT NULL,
            platform TEXT NOT NULL CHECK (length(platform) BETWEEN 1 AND 60),
            title TEXT NOT NULL CHECK (length(title) <= 300),
            body TEXT NOT NULL CHECK (length(body) <= 10000),
            updated_at TEXT NOT NULL CHECK ({_timestamp_check("updated_at")}),
            PRIMARY KEY (inventory_internal_id, platform),
            {_item_link()}
        )"""
    )
    # A demonstration database says so itself, wherever it is copied or opened.
    connection.execute(
        """CREATE TABLE app_profile (
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            mode TEXT NOT NULL CHECK (mode IN ('live', 'demo'))
        )"""
    )
    connection.execute("INSERT INTO app_profile (singleton, mode) VALUES (1, 'live')")


def _buying_plans(connection: sqlite3.Connection) -> None:
    """v23: what the owner assumes about a possible purchase, to know what to pay at most.

    Amounts are in the currency of the prospect, and the assumptions are kept as they are typed.
    What follows from them is worked out on every view and never stored.
    """
    connection.execute(
        f"""CREATE TABLE prospect_plans (
            prospect_internal_id INTEGER PRIMARY KEY,
            assumptions_json TEXT NOT NULL CHECK (json_valid(assumptions_json)),
            fee_profile_internal_id INTEGER,
            target_profit_cents INTEGER CHECK (
                target_profit_cents IS NULL OR target_profit_cents >= 0),
            target_roi_bps INTEGER CHECK (
                target_roi_bps IS NULL OR target_roi_bps BETWEEN 0 AND 100000),
            updated_at TEXT NOT NULL CHECK ({_timestamp_check("updated_at")}),
            FOREIGN KEY (prospect_internal_id) REFERENCES prospects(internal_id)
                ON DELETE RESTRICT,
            FOREIGN KEY (fee_profile_internal_id) REFERENCES fee_profiles(internal_id)
                ON DELETE SET NULL
        )"""
    )


def _costs_before_a_return(connection: sqlite3.Connection) -> None:
    """v24: what a return found: the costs of the sale with their amounts, and what was given up.

    Only then can canceling the return tell whether a cost that had been confirmed is still the
    same. A return from before this version does not know, and ``NULL`` says so.
    """
    connection.execute(
        """ALTER TABLE sale_returns ADD COLUMN prior_costs_json TEXT
            CHECK (prior_costs_json IS NULL OR json_valid(prior_costs_json))"""
    )


def _sent_back_to_the_seller(connection: sqlite3.Connection) -> None:
    """v25: an item can also leave the stock because it was sent back to the seller.

    SQLite cannot change a rule of a table, so the table is written anew. No other table refers
    to it.
    """
    connection.execute(
        f"""CREATE TABLE item_archives_v25 (
            inventory_internal_id INTEGER PRIMARY KEY,
            archived_at TEXT NOT NULL CHECK ({_timestamp_check("archived_at")}),
            reason TEXT NOT NULL CHECK (reason IN (
                'kept', 'disposed', 'lost', 'sent_back', 'split', 'other', 'entered_in_error')),
            note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 500),
            {_item_link()}
        )"""
    )
    connection.execute(
        """INSERT INTO item_archives_v25 (inventory_internal_id, archived_at, reason, note)
        SELECT inventory_internal_id, archived_at, reason, note FROM item_archives"""
    )
    connection.execute("DROP TABLE item_archives")
    connection.execute("ALTER TABLE item_archives_v25 RENAME TO item_archives")


def _condition_of_a_value(connection: sqlite3.Connection) -> None:
    """v26: what condition an item was in when it was valued, because a value counts only for that.

    ``NULL`` means that nobody had said so by then. A value from before this version does not know.
    """
    connection.execute(
        """ALTER TABLE market_values ADD COLUMN condition TEXT
            CHECK (condition IS NULL OR length(condition) BETWEEN 1 AND 40)"""
    )


def _no_replaced_entries(connection: sqlite3.Connection) -> None:
    """v27: the tables that only grow also refuse ``INSERT OR REPLACE`` of a row that they have.

    SQLite deletes the old row for it without running the trigger that refuses a deletion.
    """
    for table, key, message in (
        ("item_events", "event_id", "item history is append-only"),
        ("market_values", "internal_id", "recorded values are append-only"),
    ):
        connection.execute(
            f"""CREATE TRIGGER {table}_immutable_insert BEFORE INSERT ON {table}
            WHEN EXISTS (SELECT 1 FROM {table} WHERE {key} = NEW.{key})
            BEGIN SELECT RAISE(ABORT, '{message}'); END"""
        )


def _costs_nobody_will_know(connection: sqlite3.Connection) -> None:
    """v28: costs of which the owner said that nobody will ever know them.

    They stay unknown in every result. Flipper only stops asking for them. A row belongs either to
    an item or to one of its sales, and names one part of what that cost.
    """
    connection.execute(
        f"""CREATE TABLE costs_never_known (
            internal_id INTEGER PRIMARY KEY,
            inventory_internal_id INTEGER,
            sale_internal_id INTEGER,
            part TEXT NOT NULL,
            noted_at TEXT NOT NULL CHECK ({_timestamp_check("noted_at")}),
            UNIQUE (inventory_internal_id, part),
            UNIQUE (sale_internal_id, part),
            CHECK (
                CASE WHEN sale_internal_id IS NULL
                THEN inventory_internal_id IS NOT NULL AND part IN (
                    'purchase_price', 'purchase_tax', 'inbound_shipping', 'trip_fuel', 'trip_other')
                ELSE inventory_internal_id IS NULL AND part IN (
                    'fees', 'shipping', 'refunds', 'adjustments') END),
            {_item_link()},
            FOREIGN KEY (sale_internal_id) REFERENCES sales(internal_id) ON DELETE RESTRICT
        )"""
    )


def _price_that_stays(connection: sqlite3.Connection) -> None:
    """v29: the day on which the owner looked at the price of a listing and left it as it was.

    ``NULL`` means that this has not happened since the current price took effect.
    """
    connection.execute(
        f"""ALTER TABLE marketplace_listings ADD COLUMN price_kept_on TEXT
            CHECK ({_optional("price_kept_on", _date_check("price_kept_on"))})"""
    )


MIGRATIONS: tuple[tuple[int, Migration], ...] = (
    (16, _item_history),
    (17, _item_costs),
    (18, _sale_corrections),
    (19, _item_details),
    (20, _listings_and_offers),
    (21, _market_research),
    (22, _selling_assumptions),
    (23, _buying_plans),
    (24, _costs_before_a_return),
    (25, _sent_back_to_the_seller),
    (26, _condition_of_a_value),
    (27, _no_replaced_entries),
    (28, _costs_nobody_will_know),
    (29, _price_that_stays),
)

CURRENT_SCHEMA_VERSION = MIGRATIONS[-1][0]


def apply_pending(connection: sqlite3.Connection, applied: set[int]) -> None:
    """Run every migration above that is not in ``applied``, inside the caller's transaction."""
    for version, migrate in MIGRATIONS:
        if version not in applied:
            migrate(connection)
            connection.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))
