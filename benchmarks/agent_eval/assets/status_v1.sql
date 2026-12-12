CREATE TABLE status_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    request_key TEXT,
    occurred_at INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending', 'paid', 'shipped', 'cancelled')),
    expected_state TEXT CHECK(expected_state IN ('pending', 'paid', 'shipped', 'cancelled'))
) STRICT;
CREATE INDEX legacy_status_order_time ON status_events (order_id, occurred_at, event_id);
CREATE TABLE order_audit (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    event TEXT NOT NULL
) STRICT;
CREATE INDEX unmanaged_audit_event ON order_audit (event);
CREATE TRIGGER unmanaged_order_audit AFTER INSERT ON orders BEGIN
    INSERT INTO order_audit (order_id, event) VALUES (NEW.id, 'created');
END;
