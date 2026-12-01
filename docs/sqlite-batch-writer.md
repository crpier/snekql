# Batch-write SQLite rows

Run this [complete async script](../examples/batch_writer.py) to import stock
counts and report selected storage bins above capacity. It uses a fresh in-memory
SQLite database, so no database server or setup files are needed.

## Run the recipe

Use Python 3.15 or newer in an environment with `snekql[aiosqlite]` installed. Save
the linked script as `batch_writer.py` and run `python batch_writer.py`, or run the
bundled copy directly from a POSIX shell:

```sh
python - <<'PY'
from importlib.resources import as_file, files
from runpy import run_path

script = files("snekql").joinpath("docs", "examples", "batch_writer.py")
with as_file(script) as path:
    run_path(str(path), run_name="__main__")
PY
```

Expected output:

```text
Over capacity: [('A1', 12), ('C1', 8)]
No selected bins: []
```

## Adapt the pattern

- **Model:** `__row_type__` declares `BinStock[sqlite.Row]` as the type returned
  by a whole-model read. Calling `BinStock(...)` creates a Pending value to write.
- **Write:** `db.transaction(mode="immediate")` reserves the SQLite writer at
  entry. `insert_many(...).on_conflict(...)` inserts new bins and uses
  `stock.to_inserted()` to replace just the stock count on an existing code.
  The following read runs after the writer block commits.
- **Filter:** Return no rows for an empty selection. Otherwise unpack the first
  code and pass `in_(first_code, *other_codes)` as separate values. Compare the
  two columns with `stock.gt_col(capacity)` so each bin uses its own capacity.

For details, see [models](models.md) and [transactions](transactions.md).
