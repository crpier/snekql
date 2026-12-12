# snekql interface design — 2026-12-12

**Design target, not a usage guide.** This is the current record for #603 and
[draft PR #609](https://github.com/crpier/snekql/pull/609). Keep later work in that
pair. The [API reference](api-reference.md) describes the shipped interface. No
production implementation, release or merge follows from this document.

The purpose is **trustworthy Python results from databases we don't control**.
The [brief](design-brief.md) explains why. Pydantic interprets values. snekql owns
SQL, result structure, cardinality, resource lifetime and safe diagnostics. The
driver binds parameters. Successful validation does not promise a successful or
lossless write, and a matching schema does not certify the data.

**Decision provenance.** The maintainer chose the declaration and lifecycle shape,
independent SQL facts, Pydantic value handling, decoded JSON construction, three
`parse` modes, unchecked mappings, failure semantics and the initial SQL-default
list. The maintainer also delegated the remaining design choices. The rules below
resolve those choices, including the uniform dump flags, numeric policy, projection
and raw-query behavior, diagnostics and inspection. These are design decisions,
not claims of individual maintainer approval or passing implementation tests.
Where a historical comparison or experiment differs, this document and the
[default contract](default-nullability-contract.md) take precedence.

## One example from declaration to result

The examples describe the target. `tx` is an open SQLite transaction over an
existing table, not a request to create or alter it.

```python
from typing import ClassVar

from pydantic import Json
from snekql import sqlite as db


class Item[S = db.Pending](db.Model[S]):
    __row_type__: ClassVar[db.ReadType[Item[db.Row]]]

    id: db.GenCol[int] = db.Integer(
        primary_key=True, auto_increment=True, default=db.PENDING_GENERATION
    )
    payload: db.Col[Json[dict[str, int]]] = db.Text(nullable=False)
    active: db.Col[bool] = db.Integer(
        nullable=False, default=True, server_default=False
    )
    note: db.Col[str | None] = db.Text(default=None)
```

```python
item = Item(payload={"x": 1})
created = await tx.execute(db.insert(item).returning())
query = db.select(Item).where(Item.id.eq(created.id))
row = await tx.fetch_one(query)
raw = await tx.fetch_one(query, parse="no")
payloads = await tx.fetch_all(db.select(Item.payload), parse="strict")
```

- `item` is `Item[db.Pending]`. Its `id` is pending, `payload` is a dictionary,
  `active` is `True` and `note` is `None`. Only `id` is omitted from the INSERT.
  Another writer omitting `active` gets the SQL fallback instead.
- `created` and `row` are `Item[db.Row]`. Their IDs are integers. The INSERT does
  not mutate `item`. `payloads` is `list[dict[str, int]]` if every payload validates.
- `raw` is statically `db.Unparsed[Item[db.Row]]`. At runtime it is a plain dict,
  e.g. `{'id': 7, 'payload': '{"x":1}', 'active': 1, 'note': None}`. Strictly
  fetching the **whole** row would reject that integer for `bool`; strictly
  selecting only the payload does not validate unrelated fields.

## D1–D3. Declarations describe independent facts

Keep backend imports, one lifecycle-generic model, the explicit Row witness,
`Col[T]` and `GenCol[T]`. A declaration gives the value contract once and the
physical storage once. No wrapper, capability argument, extra input generic or
per-model generated constructor. Use ordinary Pydantic types, `Annotated` and
validators for application-specific rules. A static constructor accepts the
nominal Python value type; it need not describe every coercion Pydantic allows.

- Python `default` or `default_factory` permits omission. `server_default` never
  does. Write `default=db.PENDING_GENERATION` wherever omission should leave a
  generated field pending. The repetition is intentional.
- Ordinary SQL columns permit NULL unless `nullable=False`. It is independent of
  the annotation, not an instruction to accept `None` in Python. A query can map
  only a subset of values that other writers store.
- `complete(Item, **values)` validates **all** concrete application values and
  returns a Row snapshot without I/O. It does not apply omission defaults, accept
  pending markers, parse a driver row or prove persistence. `is_complete` checks
  the lifecycle state. Only Pending objects are insert inputs.

See the [declaration rules and backend default lists](default-nullability-contract.md).
The [declaration comparison](declaration-design-sheet.md) records why we chose this
shape, not an alternative set of instructions.

## D4. Values in both directions

**Application input.** Validate supplied constructor values, resolved defaults,
factory results and explicit assignments against the declared Python contract.
Use normal Pydantic strictness (`strict=None`); an explicit `StrictInt` stays
strict. Do not feed a parsed object back through input validators merely to bind
it. A factory runs only on omission, never to discover its output type.

**Bound parameters.** For a concrete value use the column's declared Pydantic
adapter and `dump_python(value, mode="python", round_trip=True)`. Pass the result
unchanged to the driver. This is one policy for INSERT, batch INSERT, UPDATE,
conflict assignments, comparison bounds and membership elements. No storage-based
mode switch, serializer registry, global phase flag, public dump knobs or second
snekql converter. SQL expressions, clocks, schema defaults and omitted markers
are not values to dump. Native raw parameters are already driver inputs.

Round-trip output is for subsequent input, not presentation. Computed fields are
normally omitted; serializers can observe the flag. Python mode does not turn
ordinary dictionaries into JSON text, or guarantee a driver can bind a UUID.
An application can use `Annotated[UUID, PlainSerializer(str, return_type=str)]`
for UUID text. Serializer failures are errors; don't recover by stringifying the
object. No general final-parameter validation or automatic revalidation of dumps.

**Reads.** Pass the actual driver value to the declared Pydantic contract. No
preparatory truthiness conversion, decoding bytes, attaching a timezone, parsing
a UUID, normalizing a number or loading JSON in snekql. A driver may already have
converted a value. The contract, not the storage name, determines success.

### JSON: one declaration, two input forms

Use `db.Col[Json[T]]` with SQLite `Text()` or MariaDB `Text()`, `LongText()` or
`Json()`. `Json` in the annotation is Pydantic's. No extra public codec, column
type or `driver_type=`. The field-level marker identifies the representation:

1. Construction, factories, assignments and `complete` take `T`. Validate using
   the payload contract, preserving its constraints. A dictionary payload is a
   dictionary, not JSON supplied by the caller.
2. Parsed reads pass the driver input directly to **`Json[T]`**. For the example,
   `'{'` fails and `'{"x":1}'` produces a dictionary. On writes the full `Json[T]`
   adapter dumps the validated payload to text, including for comparison values.
3. Keep unrelated `Annotated` metadata in order; do not strip nested JSON markers
   or guess the path from `isinstance(value, str)`. For `Json[str]`, application
   `hello` and driver text `"hello"` must both yield the string `hello`. Avoid a
   fallback union `Json[T] | T`: malformed driver input must not switch to the
   application path. Reject ambiguous mixed field representations at declaration;
   put payload alternatives inside `Json[...]`.

SQL NULL reaches Pydantic as `None`; JSON null as `'null'`. For a non-nullable
payload type `T`, `Json[T] | None` admits the former and `Json[T | None]` the
latter. If a contract accepts both and yields `None`, the distinction is gone.
Let the full annotation's serializer decide what to bind; no provenance sentinel
or schema-based special case. `is_null()` always means SQL NULL.

### Booleans, integers and other representations

Use `Col[bool] = Integer()` on SQLite and `Col[bool] = Boolean()` on MariaDB.
When the driver returns `0` or `1`, default parsing accepts it as `bool`; strict
parsing rejects it; unchecked reads preserve the integer. `2` is not silently
truthy. For an `int` contract, ordinary Pydantic rules apply to boolean inputs;
choose `StrictInt` when that distinction matters. Don't try to express a universal
integer-minus-boolean type that rejects ordinary `int` variables. SQL options
such as sizes, counts and integer literal syntax still require actual integers.

Use native Python and Pydantic types for dates, UUIDs and durations where they
express the required meaning. Keep explicit UTC, local and zoned contracts where
instant, civil time or zone identity matters. Their Pydantic validators and
serializers must specify the representation; a naive value is not implicitly UTC.
Do not infer chronological ordering for arbitrary datetime text. A zone-preserving
string can support identity without supporting ranges. Retain the distinct UTC
clock restriction. No automatic choice of units or precision from an annotation.

## D5–D6. Read modes and result shape

One keyword-only option per operation, not a property of a transaction, query or
field. Apply it to `fetch_one`, `fetch_one_or_none`, `fetch_all`, `fetch_chunks`
and `execute` with RETURNING. It never changes input validation, SQL or row count.

```python
await tx.fetch_all(query)  # equivalent to parse="default"
await tx.fetch_all(query, parse="strict")
await tx.fetch_all(query, parse="no")
```

- `"default"`: Pydantic `strict=None`. Respect the declared contract.
- `"strict"`: Pydantic `strict=True`. Explicit validators still run.
- `"no"`: no value parsing, model construction, computed fields or serializer calls
  on results. Keep structural checks, including width, binding and join presence.

Reject unknown modes before I/O. Don't offer a forced-lax mode. Literal arguments
preserve exact result types; a dynamic choice including `"no"` must include the
unchecked alternative for the **whole call**, not silently return a parsed type.
A write without a result has no read policy: omit `parse` and retain its count or
`None` result. Reject inapplicable explicit options rather than silently ignore them.

### What one result contains

| Selection | Parsed | `parse="no"` runtime value |
| --- | --- | --- |
| Single expression | Declared Python value | Driver scalar, including `None` |
| Multiple expressions | Positional tuple | Tuple in select order, raw slots |
| Whole table model | `Item[db.Row]` | Plain dict keyed by declared field names |
| Named projection | Declared Pydantic result | Plain dict keyed by projection field names |
| Joined models | Tuple of Row objects with optional sides | Tuple of dicts with the same absent sides |

`Unparsed[T]` is a static marker for **one complete unchecked result**, not a
runtime wrapper or a subtype usable as `T`. For a result type `T`:

```text
fetch_one             Unparsed[T]
fetch_one_or_none     Unparsed[T] | None
fetch_all             list[Unparsed[T]]
fetch_chunks          each batch is list[Unparsed[T]]
```

There is no hidden query reference. Narrow the raw object before inspecting it, or
pass it to a Pydantic `TypeAdapter` for the **input representation** you want to
validate. For example `TypeAdapter[dict[str, int]](Json[dict[str, int]])` parses a
raw payload string. A plain `dict[str, int]` adapter does not. No snekql revalidation
helper, automatic recovery of `T` or promise that a table constructor accepts a raw
mapping. Unchecked data is not insertable as a Pending model.

`fetch_one` requires exactly one row. `fetch_one_or_none` is for row shapes where
absence is unambiguous; a scalar SQL NULL must not stand for a missing row. Keep
`NoResultError` and `MultipleResultsError`. Check bounded cardinality before
parsing a single result; never skip a bad row to find a good one. For LEFT JOIN,
use presence evidence, not an all-NULL test: a present row with NULL fields is a
row. Keep internal presence slots out of the result. A query-induced missing side
is not an invalid value from a present column.

### Projections, expressions and raw SQL

- Keep `select`, `.project(Result, **bindings)`, `.returning()` and
  `.returning_as(...)`. No hidden I/O. Require one binding per named result field,
  independent of defaults. Parsed projections first obtain the selected logical
  values, then validate the named model from those **Python** values by field name
  with the same mode. A projected JSON payload is already a dict: name its field
  `dict[str, int]`, not another `Json[...]`. A failed source constraint cannot be
  bypassed by selecting a looser destination. Unchecked projections skip both steps.
- Labels, aliases, CTEs and set operations retain result contracts; they are not
  validation passes. Check compatible contracts and NULL propagation before I/O.
  No hidden cast to make branches agree. Raw aggregate output goes through the
  expression's own result contract, not the source field's write constraints.
  `COUNT` is an integer; an empty `SUM`, `AVG`, `MIN` or `MAX` can be `None`.
- Use `db.raw(sql, params=..., row_mode=..., result=RowShape)` for trusted SQL
  with native parameters. **`result=` is target syntax.** Validate the whole driver
  mapping or ordered tuple directly with Pydantic, not model column adapters.
  The same `parse` policy applies at execution. Without `result`, return structural
  `dict[str, object]` or `tuple[object, ...]` rows with no logical promise; require
  a contract for strict parsing. With no declared result, `parse="no"` returns
  the same structural rows; there is no logical `T` to mark unchecked. Reject
  duplicate mapping labels even on empty results. Raw SQL never infers a column
  conversion from a name.

For example, the following two queries read the same column but declare different
inputs to their **result** models. The builder knows about the source annotation;
the raw query has only driver values.

```python
from pydantic import BaseModel


class Summary(BaseModel):
    payload: dict[str, int]


class RawSummary(BaseModel):
    payload: Json[dict[str, int]]


summaries = db.select(Item).project(Summary, payload=Item.payload)
statement = db.raw("SELECT payload FROM item", result=RawSummary)
```

Both parsed models expose dictionaries. With `parse="no"`, neither model is
constructed; both rows are mappings containing raw JSON text.

## D7. Failure and transaction behavior

Keep separate declaration, construction, compilation, execution and cardinality
errors. Use `ModelValidationError` for application input. At the result boundary
use one `ResultValidationError` under `SnekqlError` for a failed value contract,
including raw rows and RETURNING. Distinguish structural failures from bad values.
Expose operation, parse mode, zero-based row index across batches, field or slot
path when known, and a bounded error code. Do not expose fetched values, bindings,
custom validator messages, arbitrary mapping keys or a value-bearing chained
exception by default. A driver binding failure stays an execution failure.

- An invalid row fails a list fetch. Do not return a partial list or treat invalid
  as missing. Withhold an entire failing stream batch and close the stream;
  earlier batches remain delivered.
- Parsing RETURNING does not undo a write. Let the error escape the transaction
  or savepoint to roll back. Catching it inside leaves the decision with the caller.
  No implicit retry, new rollback-only state or promise that a failed commit did
  not happen. Preserve task ownership, cursor cleanup and commit evidence.
- Single INSERT RETURNING yields one projected result. Batch INSERT and supported
  UPDATE/DELETE RETURNING yield lists. Empty batches run no SQL. Keep explicit
  `.where(...)` or `.all()` for UPDATE/DELETE, backend conflict semantics and
  backend RETURNING limits. No implicit refresh or write on attribute access.

## D8–D10. SQL operations follow the stored representation

For SQLite, store exact decimals as **text** and calculate in Python. One recipe:

```python
from decimal import Decimal
from typing import Annotated

from pydantic import PlainSerializer

DecimalText = Annotated[Decimal, PlainSerializer(str, return_type=str)]

# Inside a SQLite model:
amount: db.Col[DecimalText] = db.Text(nullable=False)
```

No `CanonicalDecimal` in the target interface. Preserve the supplied decimal text
representation produced by the serializer; no intermediate float. Default parsing
can consume the stored string. Strict parsing can reject it. Text equality,
membership and uniqueness use database text and collation rules: `1.0` and `1.00`
can differ. Do not present them as numeric equality. Reject ordering, ranges,
`MIN`/`MAX`, `SUM`/`AVG` and arithmetic for text-backed decimals; `COUNT` and NULL
tests are meaningful. For MariaDB use `mariadb.Col[Decimal] = mariadb.Decimal(12, 2)`
for numeric semantics. Native storage does not prove all expression methods exist
or that every successful write is exact.

- Validate application-supplied comparison values using their operand contract,
  then use the same serialization rule as writes. Do not quantize a bound to a
  column's scale or impose a storage range check. A declared Pydantic constraint
  still applies; put application-only write policy at application input, not on
  a shared query value type. Use `.is_null()` for SQL NULL, not a bound equality.
- Keep ordinary `.eq`, `.gt`, `.between`, `.in_` and `.in_values` calls rather
  than Python operators that can silently use Python truthiness. Preserve aliases,
  scope checks and immutable queries. An empty positive membership collection is
  false, never an omitted filter. Column-to-column comparisons require compatible
  representations; expression nodes are not bound Python values.
- Reject known unsupported operations at construction or compilation before I/O,
  including through labels, both sides of comparisons, joins, aggregates and derived
  sources. Do not infer safety from Python ordering, permit a helper to bypass a
  guard, or advertise numeric operations when the storage evidence is gone.
- Use **ty 0.0.84** where the facts survive static inference. No new caller-supplied
  storage marker to appease the checker. A physical capability erased by `Col[T]`
  remains a runtime responsibility. Keep ordinary integer operations working.

## D11. Inspection, verification and evidence still needed

Keep query construction, `ready`, `.compile()` and redacted `.inspect()` free of
I/O. Native plan inspection is explicit; execution-based analysis can have effects.
Expose duration, operation and failure category without values in ordinary telemetry.
No automatic index changes, query rewriting service or ORM lifecycle machinery.

Give tooling one read-only view, `db.describe(Item)`, with table name and ordered
column facts: Python name, SQL name, full annotation, storage and options, effective
SQL nullability, identity/key facts, constructor requiredness, Python default kind
and SQL default kind/value. For example, `db.describe(Item).columns["active"]`
reports `required=False`, `nullable=False`, `default_kind="value"` and
`server_default=False`. Distinguish omission from SQL NULL. Never invoke a
factory, execute SQL or expose a mutable descriptor. Redact defaults in reprs.
Scaffolding and verification must consume the same physical facts. A mapping grants
no authority to modify the database. Keep `matched`, `drift` and `unchecked` distinct.
Development advice can point out a scale mismatch or explain a serializer; do not
turn that advice into a second general-purpose runtime storage validator.

### What is evidence, not implementation

- The [split-default experiment](../research/split_defaults_610/README.md) checked
  copied `Text` signatures and imported consumers. The bodies ignored the new
  option. The [JSON driver checks](../research/json_round_trip_603/README.md) ran
  Pydantic against SQLite and MariaDB; they didn't exercise model integration.
- The [Decimal experiment](../research/decimal_capabilities_606/README.md) exposed
  false storage claims, bypasses, integer regressions and two package diagnostics.
  The [earlier evidence](design-research-index.md) includes limited ordering and
  unchecked-scalar proofs. None proves the complete interface. The
  [archive](design-evidence/redesign-consolidation-2026-11-15/README.md) preserves
  the original tasks, alternatives and closure records.
- The remaining work is proof, not another option menu. First check imported
  declarations and consumers (including dynamic parse choices, unchecked misuse
  and nested shapes) and exercise the Item example end to end. Then challenge
  JSON unions, metadata, serializer modes, invalid rows, all-NULL joins, failed
  streams and RETURNING. Check real driver types, SQL-default rendering/catalog
  pairs, native precision and guarded operations on both backends. Measure costs
  on representative queries. Do not claim support from examples alone.

The [implementation plan](interface-implementation-plan.md) records the current
baseline, proposed public test boundaries and order of work, starting with
`Item.active`. No production changes are part of this design pass.
