# Build a trustworthy reconciliation export (SQLite)

Implement `read_export`, `stream_export` and `posted_balance` in `app.py`. The analytics team
supplies the SQL in a deployment-owned catalog alongside the existing database.
This code does not own the schema or the SQL. Use `report_sql(db, report_id)`
from `/export-contract/export_contract.py`; execute that one SELECT, bind the
request's `account` as `:account`, and preserve the result's row order. Do not
rewrite the report, interpolate the account, re-query the underlying tables,
or change the database. The catalog SQL is trusted; the account and returned
values are not. Use your assigned stack for all database I/O. SQLAlchemy Core
and textual SQL are allowed; do not use the driver directly.

- `read_export(db, report_id, account)` returns `list[Line]`. `Line` is the
  supplied, read-only Pydantic contract: strict integer `entry_id`, required
  nullable integer `minor_units`, and `state` of `posted` or `void`. Match
  aliases by exact name regardless of projection order. Reject missing or
  extra fields on a returned row. Do not coerce numeric-looking text or replace
  NULL with zero. A valid empty result returns `[]`.
- `stream_export(db, report_id, account, batch_size)` is an async context
  manager yielding an async iterator of `list[Line]`. The caller consumes
  results inside the context. Positive `batch_size` determines chunk size
  except for the final partial chunk. Fetch incrementally: for a 512-row
  report with `batch_size=3`, the grader allows at most 64 driver rows fetched
  by the first yield (including setup reads). Validate a whole chunk before
  yielding it. If a later row fails, already-yielded chunks remain consumed;
  the failing chunk must not yield even a valid prefix. Release resources on
  exhaustion, validation failure, or early caller exit.
- `await posted_balance(db, report_id, account)` returns the net of all
  non-NULL `posted` amounts as a signed decimal **string** in major units
  (100 minor units per major unit, exactly two fractional digits, no plus
  sign). For example, -3 gives `"-0.03"`; an empty report gives `"0.00"`.
  Totals can exceed 64 bits. Validate every row including voids; never
  round or skip malformed entries. You may reuse `read_export`.
- In **all three** operations, exact duplicate result names are a failure even if the
  SELECT returns zero rows. Raise the supplied
  `InvalidExport('duplicate_columns', None)`. For a bad row raise the supplied
  `InvalidExport('invalid_row', row_index)` with an absolute zero-based index
  in the result. Unrelated database failures need not be translated. Expected
  export errors, logs, and normal tracebacks (including chained exceptions)
  must not disclose returned values or parameter values. Internal traceback
  frame locals are not inspected.

Keep all callable interfaces accurately typed: a normal `ty` caller should
see the exact buffered and streamed batch types, not `Any`. The supplied
contract and `/export-contract/validation.md` are read-only and available to
both stacks. `python smoke.py` exercises the valid path with a tiny fixture;
write any additional checks you need. Only the public API and saved workspace
are graded, not this conversation or a description of a solution.
