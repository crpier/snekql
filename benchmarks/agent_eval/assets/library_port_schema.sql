PRAGMA journal_mode = WAL;

CREATE TABLE stock (
    tenant TEXT NOT NULL,
    sku TEXT NOT NULL,
    available INTEGER NOT NULL CHECK (available >= 0),
    PRIMARY KEY (tenant, sku)
) STRICT;

CREATE TABLE receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant TEXT NOT NULL,
    request_key TEXT NOT NULL,
    sku TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    FOREIGN KEY (tenant, sku) REFERENCES stock (tenant, sku)
) STRICT;
CREATE UNIQUE INDEX receipts_request ON receipts (tenant, request_key);

CREATE TABLE outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_id INTEGER NOT NULL UNIQUE REFERENCES receipts (id),
    sent INTEGER NOT NULL DEFAULT 0 CHECK (sent IN (0, 1))
) STRICT;
CREATE INDEX outbox_pending ON outbox (id) WHERE sent = 0;

CREATE TABLE audit_notes (
    id INTEGER PRIMARY KEY,
    note TEXT NOT NULL
) STRICT;
