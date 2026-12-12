# Optional JSON fields

Use Pydantic's `Json` in the annotation and choose storage separately: SQLite
`Text()`, or MariaDB `Text()`, `LongText()` or `Json()`.
See [JSON storage](storage.md#json-values).

## SQL NULL and JSON null

These fields have different input contracts on a parsed read:

```python
from pydantic import Json
from snekql import sqlite

# Inside a SQLite model:
tags: sqlite.Col[Json[list[int]] | None] = sqlite.Text(default=None)
choices: sqlite.Col[Json[list[int] | None]] = sqlite.Text(nullable=False)
```

- `tags` accepts SQL NULL or a JSON array, not the document `null`. Omitting
  it supplies Python `None`, which serializes here to SQL NULL.
- `choices` accepts a JSON array or the document `null`, not SQL NULL.
  It is required in Python. Passing `None` produces the four characters
  `null`, a valid document even in a NOT NULL column.
- `Json[list[int] | None] | None` can accept both forms on read. Once both
  have become Python `None`, the original representation is lost. The full
  annotation's serializer determines what a later write binds.

`.is_null()` tests SQL NULL only. With `parse="no"`, a driver returning
text exposes the distinction directly: `None` versus `"null"`.

## Application values and driver values

For `Json[T]`, supply a decoded `T` to construction, factories, assignments
and `complete`. For the arrays above, pass `[1, 2]`, not `"[1, 2]"`. On a
parsed read, Pydantic receives the driver value as input to `Json[T]`.
For `Json[str]`, the application supplies `"hello"` and the driver's JSON
document is `'"hello"'`. The representation is chosen by the declaration,
not by checking whether the value is a string.

Keep payload alternatives inside one field marker: `Json[list[int] | str]`,
not `Json[list[int]] | str`. A mixed representation is ambiguous. Other
`Annotated` metadata and nested markers retain their meaning. Round-trip
serialization normally omits computed fields. Test custom serializers,
aliases and discriminators against the actual stored document.

Builder projections receive parsed payloads; [raw SQL](raw-sql.md) contracts
receive driver rows. Declare a projected list as `list[int]`, but use
`Json[list[int]]` for JSON text in a raw result model.

[All guides](README.md)
