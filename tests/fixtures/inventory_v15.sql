-- Synthetic inventory written by Flipper's own code at database version 15, before the
-- resale lifecycle tables existed. test_schema_upgrade.py upgrades it.
BEGIN TRANSACTION;
CREATE TABLE inventory_attachments (
                        attachment_id TEXT PRIMARY KEY,
                        inventory_internal_id INTEGER NOT NULL,
                        original_filename TEXT NOT NULL
                            CHECK (length(original_filename) > 0),
                        stored_filename TEXT NOT NULL UNIQUE
                            CHECK (length(stored_filename) > 0
                                   AND instr(stored_filename, '/') = 0
                                   AND instr(stored_filename, char(92)) = 0),
                        media_type TEXT NOT NULL CHECK (length(media_type) > 0),
                        byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
                        category TEXT NOT NULL CHECK (category IN (
                            'product_photo', 'receipt', 'supporting_document', 'other'
                        )),
                        created_at TEXT NOT NULL
                            CHECK (length(created_at) = 20 AND substr(created_at, 11, 1) = 'T'
                                   AND substr(created_at, -1) = 'Z'),
                        FOREIGN KEY (inventory_internal_id)
                            REFERENCES inventory_items(internal_id) ON DELETE RESTRICT
                    );
INSERT INTO "inventory_attachments" VALUES('0000000000000000000000000000000a',1,'receipt.pdf','0000000000000000000000000000000a.pdf','application/pdf',100,'receipt','2026-09-02T08:00:00Z');
CREATE TABLE inventory_id_sequence (
                        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                        last_value INTEGER NOT NULL CHECK (last_value >= 0)
                    );
INSERT INTO "inventory_id_sequence" VALUES(1,21);
CREATE TABLE "inventory_items" (
                        internal_id INTEGER PRIMARY KEY,
                        inventory_id TEXT NOT NULL UNIQUE,
                        title TEXT NOT NULL CHECK (length(trim(title)) > 0),
                        source TEXT CHECK (source IS NULL OR length(trim(source)) > 0),
                        acquired_at TEXT CHECK (
                            acquired_at IS NULL OR date(acquired_at) = acquired_at),
                        acquisition_cost_cents INTEGER CHECK (
                            acquisition_cost_cents IS NULL OR acquisition_cost_cents >= 0),
                        quantity INTEGER NOT NULL CHECK (quantity > 0),
                        notes TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL
                            CHECK (status IN ('acquired', 'listed', 'sold', 'archived')),
                        marketplace TEXT,
                        marketplace_item_id TEXT,
                        marketplace_sku TEXT,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        listed_at TEXT CHECK (
                            listed_at IS NULL OR
                            (length(listed_at) = 20 AND substr(listed_at, 11, 1) = 'T'
                             AND substr(listed_at, -1) = 'Z')),
                        sold_at TEXT CHECK (
                            sold_at IS NULL OR
                            (length(sold_at) = 20 AND substr(sold_at, 11, 1) = 'T'
                             AND substr(sold_at, -1) = 'Z'))
                    );
INSERT INTO "inventory_items" VALUES(1,'Q0001','Example part 1','Example seller','2026-08-01',5000,1,'First line
Ümlaut','sold',NULL,NULL,NULL,'2026-12-22 12:49:03','2026-09-01T13:00:00Z','2026-10-05T17:30:00Z');
INSERT INTO "inventory_items" VALUES(2,'Q0002','Example part 2','Example seller','2026-08-02',2005,1,'','sold',NULL,NULL,NULL,'2026-12-22 12:49:03','2026-09-01T23:00:00Z','2026-11-01T17:30:00Z');
INSERT INTO "inventory_items" VALUES(3,'Q0003','Example part 3','Example seller','2026-08-03',7500,1,'','listed',NULL,NULL,NULL,'2026-12-22 12:49:03','2026-09-02T05:00:00Z',NULL);
INSERT INTO "inventory_items" VALUES(4,'Q0004','Example part 4','Example seller','2026-08-04',1010,1,'','archived',NULL,NULL,NULL,'2026-12-22 12:49:03',NULL,NULL);
INSERT INTO "inventory_items" VALUES(5,'Q0005','Example part 5','Example seller','2026-08-05',3333,2,'','acquired',NULL,NULL,NULL,'2026-12-22 12:49:03',NULL,NULL);
INSERT INTO "inventory_items" VALUES(6,'Q0006','Example part 6','Example seller','2026-08-06',1200,1,'','acquired',NULL,NULL,NULL,'2026-12-22 12:49:03',NULL,NULL);
INSERT INTO "inventory_items" VALUES(7,'Q0020','Adopted listing',NULL,NULL,NULL,1,'','sold','ebay','110000000001','Q0020','2026-12-22 12:49:03','2026-09-01T12:00:00Z','2026-11-20T17:30:00Z');
INSERT INTO "inventory_items" VALUES(8,'Q0021','Analyzed computer','Example seller','2026-08-07',40000,1,'','acquired',NULL,NULL,NULL,'2026-12-22 12:49:03',NULL,NULL);
CREATE TABLE listing_drafts (
                        inventory_internal_id INTEGER PRIMARY KEY,
                        title TEXT NOT NULL DEFAULT '' CHECK (length(title) <= 80),
                        description TEXT NOT NULL DEFAULT '' CHECK (length(description) <= 5000),
                        condition TEXT CHECK (
                            condition IS NULL
                            OR condition IN ('new', 'open_box', 'used', 'for_parts')),
                        defects TEXT NOT NULL DEFAULT '' CHECK (length(defects) <= 2000),
                        asking_price_cents INTEGER CHECK (
                            asking_price_cents IS NULL OR asking_price_cents >= 0),
                        minimum_offer_cents INTEGER CHECK (
                            minimum_offer_cents IS NULL OR minimum_offer_cents >= 0),
                        fee_rate_bps INTEGER CHECK (
                            fee_rate_bps IS NULL OR fee_rate_bps BETWEEN 0 AND 10000),
                        fixed_fee_cents INTEGER CHECK (
                            fixed_fee_cents IS NULL OR fixed_fee_cents >= 0),
                        shipping_cost_cents INTEGER CHECK (
                            shipping_cost_cents IS NULL OR shipping_cost_cents >= 0),
                        updated_at TEXT NOT NULL CHECK (
                            length(updated_at) = 20 AND substr(updated_at, 11, 1) = 'T'
                            AND substr(updated_at, -1) = 'Z'),
                        CHECK (minimum_offer_cents IS NULL OR asking_price_cents IS NULL
                               OR minimum_offer_cents <= asking_price_cents),
                        FOREIGN KEY (inventory_internal_id) REFERENCES inventory_items(internal_id)
                            ON DELETE RESTRICT
                    );
INSERT INTO "listing_drafts" VALUES(3,'Draft title','Body
line','used','Scratch',11999,10000,1325,30,1200,'2026-09-02T06:00:00Z');
CREATE TABLE research_snapshots (
                        internal_id INTEGER PRIMARY KEY,
                        snapshot_id TEXT NOT NULL UNIQUE
                            CHECK (length(snapshot_id) = 32 AND snapshot_id NOT GLOB '*[^0-9a-f]*'),
                        saved_at TEXT NOT NULL
                            CHECK (length(saved_at) = 20 AND substr(saved_at, 11, 1) = 'T'
                                   AND substr(saved_at, -1) = 'Z'),
                        opportunity_identity TEXT NOT NULL
                            CHECK (length(trim(opportunity_identity)) BETWEEN 1 AND 500),
                        source TEXT NOT NULL CHECK (length(trim(source)) BETWEEN 1 AND 100),
                        title TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 300),
                        category TEXT NOT NULL CHECK (length(trim(category)) BETWEEN 1 AND 100),
                        currency TEXT NOT NULL
                            CHECK (length(currency) = 3 AND currency = upper(currency)),
                        asking_price TEXT NOT NULL CHECK (length(asking_price) BETWEEN 1 AND 100),
                        expected_resale TEXT CHECK (
                            expected_resale IS NULL OR length(expected_resale) BETWEEN 1 AND 100),
                        expected_profit TEXT CHECK (
                            expected_profit IS NULL OR length(expected_profit) BETWEEN 1 AND 100),
                        inventory_internal_id INTEGER,
                        save_token TEXT NOT NULL UNIQUE
                            CHECK (length(save_token) = 32 AND save_token NOT GLOB '*[^0-9a-f]*'),
                        payload_json TEXT NOT NULL
                            CHECK (length(payload_json) BETWEEN 2 AND 262144),
                        FOREIGN KEY (inventory_internal_id) REFERENCES inventory_items(internal_id)
                            ON DELETE SET NULL
                    );
INSERT INTO "research_snapshots" VALUES(1,'c1dcbeb843534312a2bf19d962bcbfdc','2026-09-02T09:00:00Z','manual:example','estate-sale','Example snapshot','electronics','USD','20.25','80','50',6,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','{"assumptions":{},"comparables":[],"derived":{},"opportunity":{"title":"Example snapshot"},"schema_version":1,"source_facts":{}}');
CREATE TABLE sale_cost_id_sequence (
                        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                        last_value INTEGER NOT NULL CHECK (last_value >= 0)
                    );
INSERT INTO "sale_cost_id_sequence" VALUES(1,5);
CREATE TABLE sale_costs (
                        internal_id INTEGER PRIMARY KEY,
                        cost_id TEXT NOT NULL UNIQUE,
                        sale_internal_id INTEGER NOT NULL,
                        category TEXT NOT NULL CHECK (category IN (
                            'marketplace_fee', 'shipping_cost', 'refund', 'other_adjustment'
                        )),
                        amount_minor INTEGER NOT NULL CHECK (amount_minor >= 0),
                        amount_scale INTEGER NOT NULL CHECK (amount_scale BETWEEN 0 AND 9),
                        currency TEXT NOT NULL
                            CHECK (length(currency) = 3 AND currency = upper(currency)),
                        source TEXT NOT NULL CHECK (source IN ('manual', 'ebay_finances')),
                        note TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL
                            CHECK (length(created_at) = 20 AND substr(created_at, 11, 1) = 'T'
                                   AND substr(created_at, -1) = 'Z'), external_transaction_id TEXT, external_component_key TEXT, effect TEXT NOT NULL DEFAULT 'reduce' CHECK (effect IN ('reduce', 'increase')), related_cost_internal_id INTEGER REFERENCES sale_costs(internal_id) ON DELETE RESTRICT,
                        FOREIGN KEY (sale_internal_id) REFERENCES sales(internal_id)
                            ON DELETE RESTRICT
                    );
INSERT INTO "sale_costs" VALUES(1,'C000001',1,'marketplace_fee',1496,2,'USD','manual','Example fee','2026-09-01T15:00:00Z',NULL,NULL,'reduce',NULL);
INSERT INTO "sale_costs" VALUES(2,'C000002',1,'shipping_cost',895,2,'USD','manual','','2026-09-01T16:00:00Z',NULL,NULL,'reduce',NULL);
INSERT INTO "sale_costs" VALUES(3,'C000003',1,'other_adjustment',25,1,'USD','manual','','2026-09-01T17:00:00Z',NULL,NULL,'increase',NULL);
INSERT INTO "sale_costs" VALUES(4,'C000004',2,'marketplace_fee',61234,4,'USD','ebay_finances','','2026-09-02T01:00:00Z','example-tx','FVF','reduce',NULL);
CREATE TABLE sale_id_sequence (
                        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
                        last_value INTEGER NOT NULL CHECK (last_value >= 0)
                    );
INSERT INTO "sale_id_sequence" VALUES(1,3);
CREATE TABLE sale_reconciliation_confirmations (
                        sale_internal_id INTEGER NOT NULL,
                        category TEXT NOT NULL CHECK (category IN (
                            'fees', 'shipping', 'refunds', 'adjustments'
                        )),
                        confirmed_at TEXT NOT NULL,
                        PRIMARY KEY (sale_internal_id, category),
                        FOREIGN KEY (sale_internal_id) REFERENCES sales(internal_id)
                            ON DELETE RESTRICT
                    );
INSERT INTO "sale_reconciliation_confirmations" VALUES(1,'fees','2026-09-01T18:00:00Z');
INSERT INTO "sale_reconciliation_confirmations" VALUES(1,'shipping','2026-09-01T19:00:00Z');
INSERT INTO "sale_reconciliation_confirmations" VALUES(1,'refunds','2026-09-01T20:00:00Z');
INSERT INTO "sale_reconciliation_confirmations" VALUES(1,'adjustments','2026-09-01T21:00:00Z');
INSERT INTO "sale_reconciliation_confirmations" VALUES(2,'fees','2026-09-02T03:00:00Z');
CREATE TABLE sales (
                        internal_id INTEGER PRIMARY KEY,
                        sale_id TEXT NOT NULL UNIQUE,
                        inventory_internal_id INTEGER NOT NULL,
                        marketplace TEXT NOT NULL COLLATE NOCASE
                            CHECK (length(trim(marketplace)) > 0),
                        external_order_id TEXT NOT NULL
                            CHECK (length(trim(external_order_id)) > 0),
                        external_line_item_id TEXT NOT NULL
                            CHECK (length(trim(external_line_item_id)) > 0),
                        marketplace_sku TEXT NOT NULL
                            CHECK (length(marketplace_sku) > 0),
                        quantity INTEGER NOT NULL CHECK (quantity > 0),
                        gross_amount_minor INTEGER NOT NULL CHECK (gross_amount_minor >= 0),
                        gross_amount_scale INTEGER NOT NULL
                            CHECK (gross_amount_scale BETWEEN 0 AND 9),
                        currency TEXT NOT NULL
                            CHECK (length(currency) = 3 AND currency = upper(currency)),
                        sold_at TEXT NOT NULL
                            CHECK (length(sold_at) = 20 AND substr(sold_at, 11, 1) = 'T'
                                   AND substr(sold_at, -1) = 'Z'),
                        imported_at TEXT NOT NULL
                            CHECK (length(imported_at) = 20 AND substr(imported_at, 11, 1) = 'T'
                                   AND substr(imported_at, -1) = 'Z'), item_revenue_minor INTEGER, item_revenue_scale INTEGER, buyer_shipping_minor INTEGER, buyer_shipping_scale INTEGER, marketplace_tax_minor INTEGER, marketplace_tax_scale INTEGER, checkout_total_minor INTEGER, checkout_total_scale INTEGER,
                        FOREIGN KEY (inventory_internal_id)
                            REFERENCES inventory_items(internal_id),
                        UNIQUE (marketplace, external_order_id, external_line_item_id)
                    );
INSERT INTO "sales" VALUES(1,'S000001',1,'eBay','example-Q0001','1','Q0001',1,110,0,'USD','2026-10-05T17:30:00Z','2026-09-01T14:00:00Z',100,0,10,0,825,2,11825,2);
INSERT INTO "sales" VALUES(2,'S000002',2,'eBay','example-Q0002','1','Q0002',1,45555,3,'USD','2026-11-01T17:30:00Z','2026-09-02T00:00:00Z',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL);
INSERT INTO "sales" VALUES(3,'S000003',7,'eBay','example-Q0020','1','Q0020',1,75,0,'USD','2026-11-20T17:30:00Z','2026-09-02T04:00:00Z',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL);
CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
INSERT INTO "schema_migrations" VALUES(1,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(2,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(3,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(4,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(5,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(6,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(7,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(8,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(9,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(10,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(11,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(12,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(13,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(14,'2026-12-22 12:49:03');
INSERT INTO "schema_migrations" VALUES(15,'2026-12-22 12:49:03');
CREATE TABLE sourcing_travel (
                        inventory_internal_id INTEGER PRIMARY KEY,
                        round_trip_miles_minor INTEGER,
                        round_trip_miles_scale INTEGER,
                        fuel_cost_minor INTEGER,
                        fuel_cost_scale INTEGER,
                        additional_expense_minor INTEGER,
                        additional_expense_scale INTEGER,
                        travel_minutes INTEGER CHECK (
                            travel_minutes IS NULL OR travel_minutes >= 0),
                        note TEXT NOT NULL DEFAULT '' CHECK (length(note) <= 2000),
                        updated_at TEXT NOT NULL CHECK (
                            length(updated_at) = 20 AND substr(updated_at, 11, 1) = 'T'
                            AND substr(updated_at, -1) = 'Z'),
                        CHECK ((round_trip_miles_minor IS NULL) =
                               (round_trip_miles_scale IS NULL)),
                        CHECK (round_trip_miles_minor IS NULL OR
                               (round_trip_miles_minor >= 0 AND
                                round_trip_miles_scale BETWEEN 0 AND 9)),
                        CHECK ((fuel_cost_minor IS NULL) = (fuel_cost_scale IS NULL)),
                        CHECK (fuel_cost_minor IS NULL OR
                               (fuel_cost_minor >= 0 AND fuel_cost_scale BETWEEN 0 AND 9)),
                        CHECK ((additional_expense_minor IS NULL) =
                               (additional_expense_scale IS NULL)),
                        CHECK (additional_expense_minor IS NULL OR
                               (additional_expense_minor >= 0 AND
                                additional_expense_scale BETWEEN 0 AND 9)),
                        FOREIGN KEY (inventory_internal_id) REFERENCES inventory_items(internal_id)
                            ON DELETE RESTRICT
                    );
INSERT INTO "sourcing_travel" VALUES(1,125,1,31,1,1,0,45,'Toll','2026-09-01T22:00:00Z');
INSERT INTO "sourcing_travel" VALUES(5,NULL,NULL,405,2,NULL,NULL,NULL,'','2026-09-02T07:00:00Z');
CREATE TABLE valuation_snapshots (
                        internal_id INTEGER PRIMARY KEY,
                        inventory_internal_id INTEGER NOT NULL,
                        analyzed_at TEXT NOT NULL
                            CHECK (length(analyzed_at) = 20 AND substr(analyzed_at, 11, 1) = 'T'
                                   AND substr(analyzed_at, -1) = 'Z'),
                        currency TEXT NOT NULL
                            CHECK (length(currency) = 3 AND currency = upper(currency)),
                        estimated_market_value_minor INTEGER NOT NULL
                            CHECK (estimated_market_value_minor >= 0),
                        estimated_market_value_scale INTEGER NOT NULL
                            CHECK (estimated_market_value_scale BETWEEN 0 AND 9),
                        expected_resale_value_minor INTEGER NOT NULL
                            CHECK (expected_resale_value_minor >= 0),
                        expected_resale_value_scale INTEGER NOT NULL
                            CHECK (expected_resale_value_scale BETWEEN 0 AND 9),
                        asking_price_minor INTEGER NOT NULL CHECK (asking_price_minor >= 0),
                        asking_price_scale INTEGER NOT NULL
                            CHECK (asking_price_scale BETWEEN 0 AND 9),
                        ideal_buy_price_minor INTEGER NOT NULL CHECK (ideal_buy_price_minor >= 0),
                        ideal_buy_price_scale INTEGER NOT NULL
                            CHECK (ideal_buy_price_scale BETWEEN 0 AND 9),
                        estimated_gross_profit_minor INTEGER NOT NULL,
                        estimated_gross_profit_scale INTEGER NOT NULL
                            CHECK (estimated_gross_profit_scale BETWEEN 0 AND 9),
                        estimated_roi TEXT,
                        deal_score INTEGER NOT NULL,
                        pricing_method TEXT,
                        is_baseline INTEGER NOT NULL CHECK (is_baseline IN (0, 1)),
                        FOREIGN KEY (inventory_internal_id) REFERENCES inventory_items(internal_id)
                            ON DELETE RESTRICT
                    );
INSERT INTO "valuation_snapshots" VALUES(1,8,'2026-08-06T00:00:00Z','USD',650,0,600,0,450,0,380,0,200,0,'0.5',78,'component-estimator',1);
CREATE INDEX sales_inventory_internal_id ON sales (inventory_internal_id);
CREATE INDEX sale_costs_sale_internal_id ON sale_costs (sale_internal_id);
CREATE TRIGGER sale_cost_currency_matches_sale
                    BEFORE INSERT ON sale_costs
                    WHEN NEW.currency != (
                        SELECT currency FROM sales WHERE internal_id = NEW.sale_internal_id
                    )
                    BEGIN
                        SELECT RAISE(ABORT, 'sale cost currency must match sale currency');
                    END;
CREATE UNIQUE INDEX sale_costs_external_identity
                    ON sale_costs (source, external_transaction_id, external_component_key)
                    WHERE external_transaction_id IS NOT NULL;
CREATE TRIGGER sale_cost_external_identity_insert
                    BEFORE INSERT ON sale_costs
                    WHEN (NEW.source = 'manual' AND (
                              NEW.external_transaction_id IS NOT NULL OR
                              NEW.external_component_key IS NOT NULL
                          )) OR
                         (NEW.source = 'ebay_finances' AND (
                              NEW.external_transaction_id IS NULL OR
                              length(trim(NEW.external_transaction_id)) = 0 OR
                              NEW.external_component_key IS NULL OR
                              length(trim(NEW.external_component_key)) = 0
                          ))
                    BEGIN
                        SELECT RAISE(ABORT, 'invalid sale cost external identity');
                    END;
CREATE TRIGGER sale_cost_external_identity_update
                    BEFORE UPDATE OF source, external_transaction_id, external_component_key
                    ON sale_costs
                    WHEN (NEW.source = 'manual' AND (
                              NEW.external_transaction_id IS NOT NULL OR
                              NEW.external_component_key IS NOT NULL
                          )) OR
                         (NEW.source = 'ebay_finances' AND (
                              NEW.external_transaction_id IS NULL OR
                              length(trim(NEW.external_transaction_id)) = 0 OR
                              NEW.external_component_key IS NULL OR
                              length(trim(NEW.external_component_key)) = 0
                          ))
                    BEGIN
                        SELECT RAISE(ABORT, 'invalid sale cost external identity');
                    END;
CREATE UNIQUE INDEX sale_costs_one_external_reversal
                    ON sale_costs (related_cost_internal_id)
                    WHERE source = 'ebay_finances' AND effect = 'increase';
CREATE TRIGGER sale_cost_relationship_insert
                    BEFORE INSERT ON sale_costs
                    WHEN (NEW.effect = 'reduce' AND NEW.related_cost_internal_id IS NOT NULL) OR
                         (NEW.source = 'ebay_finances' AND NEW.effect = 'increase' AND
                          NEW.related_cost_internal_id IS NULL)
                    BEGIN
                        SELECT RAISE(ABORT, 'invalid sale cost relationship');
                    END;
CREATE INDEX valuation_snapshots_inventory ON valuation_snapshots (inventory_internal_id, internal_id);
CREATE UNIQUE INDEX valuation_snapshots_one_baseline ON valuation_snapshots (inventory_internal_id) WHERE is_baseline = 1;
CREATE TRIGGER valuation_snapshots_immutable_update
                    BEFORE UPDATE ON valuation_snapshots
                    BEGIN
                        SELECT RAISE(ABORT, 'valuation snapshots are immutable');
                    END;
CREATE TRIGGER valuation_snapshots_immutable_delete
                    BEFORE DELETE ON valuation_snapshots
                    BEGIN
                        SELECT RAISE(ABORT, 'valuation snapshots are immutable');
                    END;
CREATE INDEX inventory_attachments_inventory ON inventory_attachments (inventory_internal_id, created_at, attachment_id);
CREATE INDEX research_snapshots_saved_at ON research_snapshots (saved_at DESC, internal_id DESC);
CREATE INDEX research_snapshots_inventory ON research_snapshots (inventory_internal_id);
CREATE UNIQUE INDEX inventory_marketplace_sku
                    ON inventory_items (marketplace COLLATE NOCASE, marketplace_sku)
                    WHERE marketplace IS NOT NULL AND marketplace_sku IS NOT NULL;
CREATE UNIQUE INDEX inventory_ebay_item_id
                    ON inventory_items (marketplace_item_id)
                    WHERE marketplace = 'ebay' COLLATE NOCASE AND marketplace_item_id IS NOT NULL;
COMMIT;
