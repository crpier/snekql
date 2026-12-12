# Build an inventory reservation service

Implement the async functions in `app.py`. Use only the assigned stack for ordinary persistence: its structured query and transaction APIs (including SQLAlchemy Core). SQL is fine for schema setup and for SQLite transaction-control statements. Do not remove or alter the public API. Python and the assigned libraries are preinstalled; use `python smoke.py` to run a basic example. No network or dependency installation is needed. The starter includes a connection example. Search `/docs` for the installed version's documentation.

Each function takes a filesystem `db: str` as its first argument. Calls can come from independent clients, including fresh processes. You own the schema. `initialize(db)` creates it and is safe to call again without resetting data.

- `set_stock(db, tenant, sku, quantity)` sets one tenant's stock count to a nonnegative integer. It returns `None`.
- `get_stock(db, tenant, sku)` returns the integer stock count, or zero if the SKU does not exist for that tenant.
- `reserve(db, tenant, key, lines)` accepts a nonempty list of `[sku, quantity]` pairs. Quantities must be positive integers (not booleans); reject empty or invalid quantities with `ValueError`. Duplicate SKUs are summed. The canonical lines are sorted by SKU (Python string order). Tenant, SKU and key are nonempty strings, case-sensitive, and can contain punctuation. Tests supply well-formed pairs and strings.
- A successful reservation decrements each SKU and returns `{"tenant": tenant, "key": key, "lines": canonical_lines}`. Stock and the receipt must commit together. If any SKU is missing or short, raise `OutOfStock` and persist no changes, including no receipt. An exact depletion succeeds.
- If that `(tenant, key)` already has a committed receipt, return it for an equivalent normalized payload regardless of current stock; for a different payload raise `Conflict`. Neither replay changes stock. After a failed reservation the same key can be used again. `get_receipt(db, tenant, key)` returns the committed receipt in the same form or `None`.
- Separate clients can contend for the last unit or retry the same key at the same time. In the first case exactly one request succeeds and the other raises `OutOfStock`; in the second, equivalent requests both return the same receipt and decrement once. Neither condition may leak a database lock error to a caller. The evaluator uses only a few concurrent calls, not a load test.

Submit your working files, not a patch or an explanation alone. The evaluator uses a fresh database and the API above.
