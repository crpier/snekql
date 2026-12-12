CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    tenant TEXT NOT NULL,
    created_at INTEGER NOT NULL
) STRICT;
CREATE TABLE order_lines (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    unit_cents INTEGER NOT NULL CHECK(unit_cents >= 0)
) STRICT;
CREATE INDEX orders_tenant_time ON orders (tenant, created_at DESC, id DESC);
CREATE INDEX order_lines_order ON order_lines (order_id);
