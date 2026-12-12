# Dispatch roster for an existing shipping database

The dispatch screen needs to show every shipment for one tenant and any
handling instructions its warehouse has saved. The warehouse owns the SQLite
database. Map the existing tables in `schema.sql`; do not create or change
tables, repair values, or write anything to the database.

Implement these public names in `app.py`:

- `DispatchInstructions`: a TypedDict with required `handling_tags: list[str]`.
- `DispatchRow`: a TypedDict with required `shipment_id: int` and
  `instructions: DispatchInstructions | None`.
- `InvalidInstructions`: a `ValueError` subclass.
- `async list_dispatch(db: str, tenant: str) -> list[DispatchRow]`.

Return only shipments for the requested tenant in ascending shipment ID
order. Tenant names are literal, case-sensitive strings. Shipment IDs are
unique within a tenant, not across tenants. Return an empty list when the
tenant has no shipments.

Return `instructions=None` only when the shipment has no instruction row in
its own tenant. An existing row must contain a JSON array of strings. Keep
the array's order and duplicates; an empty array is valid. If any matching
instruction has SQL NULL, invalid JSON, or a payload other than an array of
strings, raise `InvalidInstructions` rather than returning a partial roster.
Bad records belonging to another tenant must not affect the request.

Use the assigned async library for the joined read. SQLAlchemy Core is
allowed. Use structured library queries, not raw SQL or a direct driver.
Run `python smoke.py` against a small sample of the legacy schema.
