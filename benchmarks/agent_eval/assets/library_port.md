Port an existing warehouse reservation service from **{source}** to **{target}**.
Only {target} is installed in this workspace and in evaluation. The source
implementation is provided as working code to read; it will not run here until
ported. The assigned library's docs are under /docs. Use its async query and
transaction APIs (SQLAlchemy Core or ORM is fine for that target); no direct
driver access or handwritten SQL for application persistence.

Keep the public async functions in app.py, including their signatures, result
shapes, and exception classes. Every call receives the path to an already
provisioned SQLite database. deployed.db is an example of a deployed database;
schema.sql documents its physical schema. Do not initialize, migrate, replace,
or seed databases from the application. Preserve existing rows, IDs, schema,
indexes and constraints, including objects not mapped by the application.

- get_receipt(db, tenant, key) returns the existing receipt or None.
  A receipt has id, tenant, key, sku, and quantity.
- pending_events(db, tenant) returns unsent events for that tenant, in increasing
  event ID order, as dictionaries with id and receipt_id.
- reserve(db, tenant, key, sku, quantity) returns a receipt. A new success
  decrements that SKU's available units and persists its receipt and pending
  event together. IDs are assigned by the database. A retry of the same request
  returns its prior receipt without changing stock or adding an event. A
  different payload under the same tenant and key raises Conflict. Unknown or
  insufficient stock raises OutOfStock. Non-positive or non-integer quantity
  raises ValueError. A database constraint rejection during a reservation
  raises WriteRejected. Failed reservations leave no partial changes.

Tenant, SKU and key comparisons are literal and case-sensitive. Example local
check after porting (uses the bundled database without modifying its rows):

    python -c "import asyncio, app; print(asyncio.run(app.get_receipt('deployed.db', 'North', 'web-42')))"
