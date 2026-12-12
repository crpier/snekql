# Let dispatch preview the next hold expiration batch

Dispatch needs to size a site's expiration run before releasing any stock.
Add `async preview_expiration(db: str, site: str, cutoff: int, limit: int)` to
`app.py`. It should accept the same inputs as `expire_holds` and return a
plain dictionary with exactly these fields:

- `hold_ids`: the IDs the next expiration call would release, in the same
  order (oldest expiry first, then lowest ID), at most `limit`.
- `due_count`: the number of held rows at this site with expiry at or before
  `cutoff`, including any that won't fit in this batch.
- `next_expiry`: the earliest expiry strictly after `cutoff` among held rows
  at this site, or `None` if there is none.

A zero limit still gives dispatch both workload figures with an empty
`hold_ids` list. A missing site has no IDs, a zero count, and no next expiry.
Use the current stored hold state, so the preview reflects completed releases.
The report doesn't reserve or release anything and must not issue writes.
Large backlogs are normal: transfer only the requested preview IDs and the
small amount of summary data, not the whole backlog to count it in Python.

Keep `expire_holds`, `release_holds`, and the approved `release_all_holds`
working. `python smoke.py` exercises these existing commands. Do not change
`schema.sql`; simultaneous callers remain out of scope. Use the assigned
library for database I/O with structured statements. SQLAlchemy async Core
is allowed; do not use raw SQL or a direct driver for application persistence.
