# Choose how values are stored

A column declaration answers two different questions:

```python
# Inside a SQLite model:
created_at: sqlite.Col[sqlite.UtcDatetime] = sqlite.Text()
```

`UtcDatetime` describes the Python value and how it is validated. `Text()` says
where SQLite stores it. Ordinary columns allow SQL NULL by default. See
[models](models.md) for nullability, Python defaults and generated fields.

## What reaches the driver

For a concrete column value, snekql validates the application input with
Pydantic, then passes the declared adapter's
`dump_python(value, mode="python", round_trip=True)` output unchanged to the
driver. This applies to inserts, batch writes, assignments, conflict updates,
comparison bounds and membership values. Binding does not run input validators
again. Raw SQL parameters are already driver inputs.

Python mode doesn't turn a plain dict into JSON text or make a UUID bindable.
Choose a serializer that returns a value your driver accepts. Successful
validation doesn't guarantee a lossless write, or even a successful bind.
On parsed reads the actual driver value goes to Pydantic, not through an
extra storage conversion. For example, an integer `1` normally parses as
`True` for `bool`, while `2` fails. See [read modes](results.md).

## Common choices

| Value you need | SQLite | MariaDB |
| --- | --- | --- |
| Integer | `Col[int] = Integer()` | `Col[int] = Integer()` |
| Floating-point number | `Col[float] = Real()` | `Col[float] = Real()` |
| Text | `Col[str] = Text()` | `Col[str] = Text(length=...)` |
| Bytes | `Col[bytes] = Blob()` | `Col[bytes] = Blob()` |
| Boolean | `Col[bool] = Integer()` | `Col[bool] = Boolean()` |
| Calendar date | `Col[DateText] = Text()` (below) | `Col[date] = Date()` |
| Local civil datetime | `Col[LocalDatetime] = Text()` | `Col[LocalDatetime] = DateTime()` |
| Timestamp ordered by instant | `Col[UtcDatetime] = Text()` | `Col[UtcDatetime] = DateTime()` |
| UUID text | `Col[UUIDText] = Text()` | `Col[UUIDText] = Text()` |
| JSON | `Col[Json[Payload]] = Text()` | `Col[Json[Payload]] = Json()` |
| Decimal | `Col[DecimalText] = Text()` (text equality only) | `Col[Decimal] = Decimal(precision, scale)` |

Import constructors and annotations from the matching backend. For MariaDB decimals,
the annotation is Python's `decimal.Decimal`; the constructor is
`mariadb.Decimal(...)`. In the JSON row, `Json[Payload]` is Pydantic's marker.

SQLite has only `Integer`, `Real`, `Text`, and `Blob` storage constructors.
MariaDB also offers native `Boolean`, `Date`, `DateTime`, `Decimal`, `Json`, `Uuid`, and
`LongText`. Picking a Python type does not give SQLite a missing native type.

Validation cannot make every pairing useful. Some mismatches fail only when
encoding a write or decoding a read. Pick a representation whose database
comparison rules match the queries you need.

## Dates and datetimes

For calendar dates stored as text, specify ISO serialization:

```python
from datetime import date
from typing import Annotated

from pydantic import PlainSerializer

DateText = Annotated[date, PlainSerializer(date.isoformat, return_type=str)]
```

For datetime values, choose the meaning explicitly:

```python
from datetime import UTC, datetime
from snekql.sqlite import LocalDatetime, UtcDatetime

occurred_at = UtcDatetime(datetime.now(UTC))
opens_at = LocalDatetime(datetime(2026, 10, 1, 9, 0))
```

`UtcDatetime` normalizes an aware input immediately and retains microseconds.
`LocalDatetime` keeps timezone-free civil fields without inventing an instant.
Both are immutable values exposing the standard datetime through `.datetime`.

UTC and local values cannot be compared to one another implicitly.
When using MariaDB `DateTime`, match the declared precision to your data;
do not assume that writing a higher-precision value will preserve it.

Use `ZonedDatetime` for a resolved instant whose exact IANA zone key or fixed
offset matters. Store it in `Text()` on either backend. Equality, membership, and
unique indexes work; chronological ordering, ranges, MIN, and MAX are rejected.
Anonymous `ZoneInfo` objects without a persistent key are rejected. The instant
must fit Python's UTC datetime range, even when the local datetime is valid.
A resolved zoned value is not a recurring schedule.

Read [dates and datetimes](temporal-contracts.md) for construction rules, canonical
formats, clocks and native ranges.

For elapsed time, choose the unit explicitly. For example, store integer
milliseconds in `Col[int] = Integer()` and convert in application code.

## Decimals: choose equality or numeric calculations

For exact SQLite decimal text, supply a serializer and calculate in Python:

```python
from decimal import Decimal
from typing import Annotated

from pydantic import PlainSerializer
from snekql import sqlite

DecimalText = Annotated[Decimal, PlainSerializer(str, return_type=str)]

# Inside a SQLite model:
amount: sqlite.Col[DecimalText] = sqlite.Text(nullable=False)
```

`Decimal("1.00")` binds as `"1.00"` without passing through a float.
Default parsing accepts decimal strings; strict parsing can reject them.
Equality, membership and unique indexes use **text** and collation rules:
`"1.0"` and `"1.00"` can differ. Use COUNT and SQL NULL tests, not ordering,
ranges, MIN/MAX, SUM/AVG or arithmetic on text-backed decimals.

On MariaDB, `amount: mariadb.Col[Decimal] = mariadb.Decimal(12, 2)` gives
numeric storage. It doesn't make every builder operation available. Check
scale and range in application code if rounding or overflow is unacceptable.
Comparison values use the same Pydantic contract as writes; the binder does
not quantize a bound to the SQL column's scale.

## JSON values

```python
from pydantic import Json
from snekql import mariadb, sqlite

# Inside a SQLite model:
payload: sqlite.Col[Json[dict[str, int]]] = sqlite.Text(nullable=False)

# Inside a MariaDB model:
payload: mariadb.Col[Json[dict[str, int]]] = mariadb.Json(nullable=False)
```

Supply a dictionary such as `{"x": 1}` for construction, assignments and
`complete`. The field's Pydantic `Json` annotation serializes the payload
to JSON text and parses the driver's text back into a dictionary. On MariaDB
you can also use `Text()` or `LongText()` storage.
See [SQL NULL versus JSON null](optional-json.md) for optional fields.

## UUIDs

Pick the representation explicitly. For UUID strings:

```python
from typing import Annotated
from uuid import UUID

from pydantic import PlainSerializer

UUIDText = Annotated[UUID, PlainSerializer(str, return_type=str)]
```

For a 16-byte Blob, use a serializer returning `value.bytes` and check the
byte order against [existing data](binary-uuid-migration.md). A version
constraint such as Pydantic's `UUID7` validates the UUID; it doesn't choose
the driver representation or rewrite a factory's output.

## Database defaults

To omit an application argument **and** let SQL fill the column, declare
both policies:

```python
created_at: sqlite.GenCol[sqlite.UtcDatetime] = sqlite.Text(
    nullable=False,
    default=sqlite.PENDING_GENERATION,
    server_default=sqlite.CurrentTimestamp,
)
```

`CurrentTimestamp` asks the database for the current UTC instant on
supported UTC storage. An explicit value overrides the default. SELECT
or RETURNING reads the generated value; the Pending object is unchanged.
See [literal server defaults](typing.md#literal-server-defaults) for SQL
literals and verification limits.

To refresh a timestamp during UPDATE, assign the marker explicitly:

```python
# Suppose Document.edited_at is a timestamp column.
query = (
    sqlite.update(Document)
    .set(
        Document.edited_at.to(sqlite.CurrentTimestamp),
    )
    .where(Document.id.eq(document_id))
)
```

This uses the database clock. SQLite has no automatic ON UPDATE equivalent here;
include the assignment in every update that should refresh the timestamp.

## Indexes and foreign keys

Use `unique=True` for a column-level unique index, or `index=True` for an ordinary
single-column index. Primary keys are already indexed. `index=True` cannot be
combined with `unique=True`, and primary-key columns reject those redundant flags.

Use `__indexes__` for multiple columns or an explicit name:

```python
from typing import ClassVar

from snekql import sqlite


class Contact[State = sqlite.Pending](sqlite.Model[State]):
    __row_type__: ClassVar[sqlite.ReadType[Contact[sqlite.Row]]]
    tenant_id: sqlite.Col[int] = sqlite.Integer(nullable=False)
    email: sqlite.Col[str] = sqlite.Text(nullable=False)

    __indexes__ = [
        sqlite.Index(tenant_id, email, unique=True),
    ]
```

An index does not change the live table by itself. Commit the corresponding SQL
in a [migration](migrations.md). Do not declare the same index twice through both
a column flag and `__indexes__`.

A scalar foreign key needs a target that is unique **on its own**. Being one part
of a composite primary key or multi-column unique index is not enough. Use a
[table-level foreign key](typing.md#table-level-foreign-key-constraints) when the
relationship depends on several columns. Do not make a field unique merely to
satisfy the checker if repeated values are legitimate.

The [declaration reference](typing.md) covers CHECK constraints, composite keys,
collations, partial indexes, and MariaDB prefix indexes. [Schema verification](schema-drift.md)
explains which of those facts snekql can check and which remain unchecked.

[All guides](README.md)
