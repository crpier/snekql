# Add automatic expiration to the inventory maintenance service

Add `async expire_holds(db: str, site: str, cutoff: int, limit: int) -> list[int]`
to the existing `app.py`. The stock system already calls `release_holds` by
ID and has a separately approved `release_all_holds` maintenance command.
Keep their behavior working. `schema.sql` is the deployed contract; do not
change the schema or add a new persistence library.

For the requested site, release at most `limit` holds that are still `held`
and have `expires_at <= cutoff`. Oldest expiry comes first; break ties by
ascending `hold_id`. Return the IDs actually released in that order. IDs are
only unique within a site. Other holds retain all their fields.

Inputs are a nonempty case-sensitive site string, integer cutoff, and a
nonnegative integer limit. As with the existing scoped command, no work is
an empty list without issuing a write (including a zero limit). The inventory
scheduler already serializes maintenance jobs; simultaneous callers are not
part of this change.

Use the assigned library for database I/O. SQLAlchemy Core is allowed. As in
this codebase, use structured library statements for persistence rather than
raw SQL or a direct driver. `python smoke.py --starter` runs the legacy smoke
before the change; `python smoke.py` includes a basic expiration case.
