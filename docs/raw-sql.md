# Raw SQL

Already have the SQL you want? Pass it to `raw` and run it on the same transaction
as your builder queries. This is also the route for features the builder does
not support, such as window functions.

Keep the SQL text trusted and bind user values as parameters. `raw` passes native
driver parameters through: it does not rewrite placeholders, encode values using
model columns, or decode results using those columns. For typed rows, chunk streaming, and
redacted failure handling, run the [validated raw-read example](validated-raw-reads.md).

```python
import asyncio

from snekql import sqlite as sql


async def main() -> None:
    async with await sql.Database.initialize(database=":memory:") as database:
        statement = sql.raw("SELECT :value AS answer", params={"value": 42})
        async with database.transaction() as transaction:
            print(await transaction.fetch_one(statement))  # {'answer': 42}


asyncio.run(main())
```

Import `RawStatement[RowT]` from the same backend to annotate statements passed
between application functions. The alias preserves backend identity. There is no
root-level `snekql.raw` or separate command factory.

See [reporting recipes](reporting.md) for tested CTE, recursive traversal,
ranking-window, and UNION examples on SQLite and MariaDB.

## Consumption

Every Transaction call executes the statement anew. A statement can be reused
across transactions of the same backend.

| Method | Required first result | Result |
| --- | --- | --- |
| `execute` | No result columns | Native `int` rowcount, including negative sentinels |
| `fetch_all` | Result columns | List of rows |
| `fetch_one` | Result columns | Exactly one row |
| `fetch_one_or_none` | Result columns | One row, or `None` when absent |
| `fetch_chunks(..., size=N)` | Result columns | Existing `ChunkStream`, yielding lists of rows |

Mapping mode is the default. Without a contract it returns `dict[str, object]` using driver column
names as keys. Aliases are preserved exactly. Duplicate names raise
`RawResultShapeError`, even when there are no rows.

Use `row_mode="tuple"` for structural `tuple[object, ...]` rows in column order.
Duplicate names are allowed in tuple mode. Both modes check row width against metadata.
There is no scalar extraction or automatic value decoding.

A zero-row result is valid for `fetch_all`, `fetch_one_or_none`, and streaming.
`fetch_one` raises `NoResultError` for zero rows. Capped reads raise
`MultipleResultsError` for excess rows. They request at most two rows, but this
does not bound connector buffering or server execution.

Use streaming within its owning task and context:

```python
statement = sql.raw("SELECT :value AS answer", params={"value": 42})
async with database.transaction() as transaction:
    async with transaction.fetch_chunks(statement, size=100) as chunks:
        async for chunk in chunks:
            print(chunk)
```

The stream holds the Transaction lock until context exit. Failed raw streams
complete their cursor before propagating ordinary result errors and cannot
resume. Earlier chunks remain consumed; a failed chunk is not partially yielded.

Without `result=`, both the default fetch and `parse="no"` return these
structural rows. Strict parsing requires a result contract. Use `execute`
for commands with no result, not for fetching RETURNING rows from raw SQL.

## Result contracts

Pass a Pydantic-compatible row declaration to `raw(..., result=...)`.
Each fetch chooses [how to parse it](results.md#choose-how-to-parse-a-result).
Run the examples with context-aware warnings enabled at Python startup:

```bash
PYTHON_CONTEXT_AWARE_WARNINGS=1 python app.py
# Alternatively: python -X context_aware_warnings=1 app.py
```

```python
import asyncio
from dataclasses import dataclass

from snekql import sqlite as sql


@dataclass
class CustomerTotal:
    customer_id: int
    total: int


async def main() -> None:
    statement = sql.raw(
        "SELECT :customer_id AS customer_id, :amount AS total",
        params={"customer_id": 1, "amount": "42"},
        result=CustomerTotal,
    )
    async with await sql.Database.initialize(database=":memory:") as database:
        async with database.transaction() as transaction:
            rows = await transaction.fetch_all(statement)  # list[CustomerTotal]
            print(rows)  # [CustomerTotal(customer_id=1, total=42)]


asyncio.run(main())
```

Here the default fetch parses the string `"42"` into the integer `42`.
With `await transaction.fetch_all(statement, parse="no")` the list instead
contains `{"customer_id": 1, "total": "42"}`, a plain dict marked statically
as `sql.Unparsed[CustomerTotal]`. With `parse="strict"`, Pydantic's Python
strict rules apply to the entire input, including the outer mapping: a
dataclass contract may require a dataclass instance rather than a dict.

Factory `result` accepts `TypeForm[T]` and returns `RawStatement[T]`.
Dataclasses, Pydantic models, TypedDicts, tuple annotations, unions, literals,
and `Annotated` constraints preserve their exact result types. A dynamically
selected valid row mode does not erase a declared type. Ordinary values such
as `42` are not type contracts and are rejected statically; runtime construction
still checks that Pydantic can build the declared validator.

For example, `result=Annotated[tuple[int], Field(min_length=1)]` with
`row_mode="tuple"` yields `RawStatement[tuple[int]]`, not an erased object result.
A type expression must describe the whole packaged mapping or tuple row, not
just one column's scalar value.

### Closed and extra-items TypedDict contracts

Python 3.15's native `typing.TypedDict` supports explicit extra-column policies:

```python
from typing import TypedDict
from snekql import sqlite as sql


class Answer(TypedDict, closed=True):
    answer: int


statement = sql.raw("SELECT 42 AS answer", result=Answer)
# fetch_one(statement) has type Answer; extra SQL columns fail validation.


class LabeledAnswer(TypedDict, extra_items=str):
    answer: int


labeled = sql.raw("SELECT 42 AS answer, 'kept' AS label", result=LabeledAnswer)
# Extra columns remain in the row and must validate as strings.
```

These contracts work on both backends. An open TypedDict remains open; closure
is opt-in, not a new global policy. Closed-contract failures use the same redacted
`ResultValidationError` as other failed value contracts.

For a parsed read, the whole mapping or tuple goes directly to Pydantic.
Required fields, aliases, defaults, extras, nullability, coercion, and
custom validators belong to the contract. There is no table-column
conversion. A field receiving JSON text should use Pydantic's `Json[T]`,
not the already decoded `T` used for a [builder projection](results.md).
A result contract validates fetched values. It proves neither SQL correctness
nor that the query returned the intended answer.

Mode is never inferred from the declaration. For positional validation, specify
both options:

```python
statement = sql.raw(
    "SELECT '42', NULL",
    row_mode="tuple",
    result=tuple[int, str | None],
)
```

With default mapping mode, that tuple declaration fails on an incompatible row.
A scalar declaration such as `int` does not extract a single column. Use a
one-field mapping or one-element tuple contract instead.

Empty results do not invoke row validators or establish compatibility with
the contract. Use a result that cannot itself be `None` with
`fetch_one_or_none`: its successful `None` means no row exists.

Validation runs synchronously outside the driver Operation Deadline. Large
buffered materialization retains cooperative checkpoints. Custom synchronous
validators can block the event loop; snekql does not interrupt or offload them.

### Validation failures

`ResultValidationError` identifies the operation, parse mode, zero-based
`row_index` across the fetch, and bounded failure information. Do not rely on
having a field name for arbitrary driver keys. Built-in diagnostics omit input
values and custom validator messages. A structural problem such as duplicate
mapping labels is a `RawResultShapeError`, even with `parse="no"`.

Metadata and cardinality checks precede validation. Buffered cursors complete
before row validation. Streams validate a whole chunk before yielding it; a bad
row prevents that entire chunk from being yielded. Earlier chunks remain
consumed. Failed streams are terminal, and indices reset for each execution.
Cleanup failure or timeout takes precedence over validation failure. Cancellation
and process-control exceptions retain their meaning.

Catching a validation error does not roll back SQL. A write with `RETURNING` can
still commit after a caught failure if cleanup established reusable state. Let
the error escape the Transaction to use its existing rollback lifecycle for
transactional effects. See the limitations below.

## Native parameters

| Backend | Named | Positional |
| --- | --- | --- |
| SQLite | `:name`, plus other native SQLite forms | `?` |
| MariaDB | `%(name)s` | `%s` |

Parameters accept a string-keyed mapping, a positional sequence, or `None`.
Mappings and sequences are shallow snapshots. Changing the original container's
membership or order cannot change execution; contained mutable values are not
copied and must not be mutated during execution. Strings, bytes, bytearray,
memoryview, generators, sets, and non-string mapping keys are rejected as
top-level parameter containers.

Omission and `params=None` omit the connector parameter argument. Explicit `{}`
and `()` remain supplied containers. This matters for aiomysql, which uses
client-side escaping and percent formatting, not server-side prepared statements:

```python
from snekql import mariadb

literal = mariadb.raw("SELECT '100%%' AS value")  # returns '100%%'
escaped = mariadb.raw("SELECT '100%%' AS value", params=())  # returns '100%'
named = mariadb.raw("SELECT %(value)s AS value", params={"value": "100%"})
```

Native binding errors are connector-defined. Snekql does not scan placeholders,
check unused parameters, or substitute identifiers. SQL text is stored verbatim
and is available deliberately through the read-only `.sql` attribute.

## Effects and cleanup

Result checks happen after execution. `execute` rejects any result columns,
including an empty rowset. Fetch methods reject a no-column command response.
Fetching a write with backend-supported `RETURNING` is allowed. These checks do
not prevent writes or make SQL read-only.

A caught shape, cardinality, or validation error does not undo a write. If cursor completion
established reusable state, the Transaction can continue and may commit that
write. An uncaught error uses the existing rollback lifecycle for transactional
effects. Timeout, cancellation during driver work, and uncertain cleanup make the
connection non-reusable.

Only one statement and one result are supported per operation. MariaDB can execute
multiple statements before snekql detects additional results. Completion checks
also apply to extra command responses and stored-routine trailing responses.
Detection fails with `RawResultShapeError` and discards unsafe connections without
loading the next result. A stream can yield earlier chunks before detection.
Neither detection nor disposal proves that side effects were prevented or rolled
back.

Transaction-control SQL and changes to runtime-dependent session settings are
unsupported. Transaction owns begin, commit, and rollback. There is no SQL parser
or verb allowlist. MariaDB DDL, routines, implicit commits, and nontransactional
storage can escape rollback guarantees.

## Diagnostics and trust

Only trusted text belongs in `raw`. Pass untrusted values as parameters. SQL or
identifier interpolation before calling the factory remains unsafe.

Default raw statement representations, package logs, errors, and normal exception
chains omit SQL text, parameter names and values, driver messages, and returned
column names or data. Native execution failures retain `ExecutionError` and
deadlines retain `DatabaseOperationTimeoutError`, with sanitized diagnostics.
Raw aiomysql cursors suppress server warning text without changing process-wide
warning filters. Parameter-visibility settings never enable raw SQL or driver
message visibility.

This covers package-controlled diagnostics. It does not hide frame locals or
source text from debuggers and traceback formatters, prevent deliberate private
inspection, or control external driver instrumentation and user code.

[All guides](README.md)
