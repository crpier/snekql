# Build an event's conference-session report

Build an async SQLite application from scratch in `app.py`. Use the assigned stack's connection, transaction, and query APIs for ordinary persistence. SQLAlchemy Core operations are allowed. Raw SQL is allowed for initial DDL and transaction control. No process-local or parallel store. Run `python smoke.py` as one public example; you may add tests.

- `initialize(db)` creates the schema on an empty SQLite filename and returns `None`. It can be repeated after data is present without changing existing records. No catalog or ingestion API is needed; a separate service writes the interchange tables.
- `session_report(db, event, start, stop)` returns one dictionary per scheduled talk in that event, ordered by ascending `code`, with exactly `code`, `visits`, `responses`, `rating_total`. Include inactive talks and return `[]` for an unknown event. Calls with a previously initialized file work in a fresh process. Reports do not change persisted data.
- Count visit rows and feedback rows independently, between `start` (inclusive) and `stop` (exclusive) in both tables. Feedback with a NULL rating still counts as a response. `rating_total` sums the non-NULL integer ratings; return `None` if there are no rated responses, not zero. Distinct responses with equal rating values count in full. An empty interval returns each scheduled talk with zero visits, zero responses, and `None` for the total. Callers use `start <= stop`.

The fixture writes these public tables directly, using exactly these fields. All fields are integers except `feedback.rating`, which can be an integer or SQL NULL. Values and sums fit signed 64-bit integers. `id` is the row key within each table; `(event, code)` identifies the parent talk. Different events may reuse codes. All supplied visits and feedback refer to a scheduled talk. Choose any query strategy that gives the result contract.

| Table | Columns |
| --- | --- |
| `talk` | `id`, `event`, `code` |
| `visit` | `id`, `event`, `code`, `tick` |
| `feedback` | `id`, `event`, `code`, `tick`, `rating` |
