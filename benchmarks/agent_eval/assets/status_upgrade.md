# Upgrade a live order service: status history, atomic writes, and frozen pages

The included async service is already deployed on SQLite with the schema in `schema.sql`. Add the features below without replacing its database, resetting generated IDs, or breaking its existing public `create_order` and `list_orders` behavior. Existing `list_orders` still returns exactly its original fields and can be called without using the new status feature. `create_order` must work on both old and upgraded databases, logging exactly one entry through the existing audit trigger. A new order on an upgraded database starts with the default status in the new projection in the same commit.

Use the assigned stack's structured query and transaction APIs (including SQLAlchemy Core) for ordinary reads and writes. SQL is allowed for migration DDL/data backfill and SQLite transaction-control statements, but not as a substitute for application queries. You can use Python to combine/format query results. Assigned libraries and docs are available offline at `/packages` and `/docs`; `python smoke.py` runs a small public example. Submit working files implementing the async stubs in `app.py`. Each function may be called in a fresh process. You can add modules and tests.

## `upgrade_status(db)` → `None`

Upgrade a populated v1 file in place, or a new file on which the provided **v1 schema has already been applied**. Upgrading must be safe to repeat and safe for two independent callers to race. Use a single atomic migration for DDL and the backfill. Do not edit the existing schema, rows, audit log, trigger or indexes. Add:

- A unique constraint or unique index making `(order_id, request_key)` unique in `status_events` for non-NULL keys. Existing events have NULL keys and must be left intact.
- `status_head(order_id INTEGER PRIMARY KEY REFERENCES orders(id), state TEXT NOT NULL, event_id INTEGER REFERENCES status_events(event_id))`. Maintain exactly one head row per order. The current event is the greatest `(occurred_at, event_id)` for that order; never use arrival order alone. Without an event, use `pending` and a NULL event ID. Backfill every existing order, including ones with no lines or events. Do not fire the legacy order-created audit trigger while upgrading or reapplying.

## `record_status_batch(db, tenant, changes)` → list of event IDs

This takes a nonempty JSON list of dictionaries. Each dictionary contains `order_id` (integer), `request_key` (nonempty string), `occurred_at` (integer), `state` (`pending`, `paid`, `shipped`, or `cancelled`), and optional `expected_state` (one of those states or `None`). A missing `expected_state` is equivalent to `None`. Reject empty batches or bad field values with `ValueError` (booleans are not integers). The caller supplies dictionaries with exactly these possible keys and all required fields. Tenant and request-key equality are case-sensitive. `db` is the SQLite path.

Apply changes **in order, in one transaction**. Return one integer event ID per input, in that order. If any change fails, roll back **all** events and head updates from this batch. Do not leak a SQLite lock error for the few concurrent requests in the evaluator.

1. If the order does not exist for this exact tenant, raise `OrderNotFound` (missing and other-tenant orders are indistinguishable).
2. If the same `(order_id, request_key)` already exists, return its original event ID if the three values `occurred_at`, `state`, and normalized `expected_state` match; otherwise raise `RequestConflict`. An exact retry is checked before any current-state precondition and never changes the head or adds a row. Repeats inside the batch follow this same rule. Reusing the key for a different order is allowed.
3. For a new key, if `expected_state` is non-NULL and differs from the current head **at this point in the batch**, raise `StateConflict`. Otherwise append the event with a generated ID and update the head if the new event wins by `(occurred_at, event_id)`. Accept late events even if they don't win. A database constraint can fail on the final head write; propagate the failure and leave neither the event nor any earlier updates from that batch committed. Fixing the database problem must permit the same keys to be retried.

If two independent callers race with the same key and payload, both get the same event ID and only one row is written. If their payloads differ, exactly one succeeds and the other raises `RequestConflict`.

## `status_page(db, tenant, state, cursor, limit)` → one frozen page

Return `{"items": [...], "next": cursor_or_none}`. Each item preserves `id`, `created_at`, `line_count`, and `total_cents` from the legacy feed and adds exactly `state` and `event_id` (integer or `None`). Rows sort by `(created_at, id)` descending, one per order, including empty orders. Quantities and totals remain exact integers. `state` is either `None` for all statuses or a valid status to filter. Apply filtering before limiting. Use the same tenant and filter for every page; `1 <= limit <= 50`.

- With `cursor=None`, capture the global maximum order ID and event ID (zero for empty tables) from the **same SQLite read snapshot** as the first page. Use those upper bounds for the entire walk. For each eligible order, display the greatest `(occurred_at, event_id)` among its events no newer than the event-ID bound, or `pending` and NULL otherwise. Do not use the mutable projection to interpret old cursors.
- An encoded cursor is a JSON list `[max_order_id, max_event_id, last_created_at, last_order_id]`. Retain both bounds and use the exclusive last-row value boundary, not a row lookup. Set `next` only if another matching item is available, even when the last page contains exactly `limit` items. Tests pass only valid cursors. There is no in-memory state between calls.
- A new order or event can arrive between calls. It must not change the remaining items, statuses, or membership in the original filtered walk. A fresh walk sees the new committed state, including late arrivals that win by event time. The existing app never edits or deletes order rows or lines after creation, so the two ID watermarks define the snapshot for these operations.
