# Defaults and nullability

**Declaration contract, 2026-12-12.** Part of the [interface design](design-checkpoint.md)
for #603 / draft #609, not a released version. The maintainer chose independent
Python and SQL defaults, SQL-style nullability, explicit pending defaults and the
initial backend lists. Timing, diagnostics and the detailed restrictions below
are decisions made under the delegated design brief. Backend support is conditional
on rendering and verification evidence, not just SQL syntax.

## Read one declaration at a time

These are field excerpts inside a lifecycle-generic model. `db` is the SQLite
namespace. A field without `nullable=False` in these examples permits SQL NULL
unless it is a key or identity with a stronger restriction.

```python
name: db.Col[str] = db.Text()
note: db.Col[str | None] = db.Text(nullable=False)
comment: db.Col[str | None] = db.Text(default=None)
state: db.Col[str] = db.Text(default="draft", server_default="queued")
source: db.Col[str] = db.Text(server_default="external")
ref: db.GenCol[str] = db.Text(default=db.PENDING_GENERATION, server_default="unknown")
```

- `name` is required. SQL NULL is allowed by the schema but fails a plain `str`
  read. `note` is also required; a caller can pass `None`, but a database enforcing
  NOT NULL will reject a bound SQL NULL. Neither direction merits a second snekql
  write check. `comment` is omittable and then defaults to Python `None`.
- `state` is `"draft"` on Python omission. INSERT binds that value. A different
  writer omitting the SQL column gets `"queued"`. `source` is required in Python
  despite its SQL default. In particular `default=False` does not declare SQL
  `DEFAULT 0`; verification is right to distinguish them.
- Omitting `ref` leaves it pending. INSERT leaves the column out, and the database
  supplies the fallback. An explicit string overrides it. No pending marker is
  ever bound, no SQL fallback is evaluated in Python, and no refresh is implicit.

## Presence and value rules

1. No Python default or factory means **required**. This includes `GenCol[T]`,
   nullable fields, identities and columns with SQL defaults. `GenCol` allows a
   pending marker; it does not make the argument optional. A trigger or another
   external mechanism can supply a value without appearing in the declaration.
2. Use either `default=value` or `default_factory=callable`, never both. Use a
   zero-argument factory for fresh mutable values. Run it once per omitted argument,
   never for explicit inputs or while inspecting the model, generating DDL or
   verifying the schema. Validate the selected Python value when constructing the
   object, before exposing a Pending instance. No speculative execution at import.
3. `default=db.PENDING_GENERATION` is the explicit omission policy for a generated
   value. Only `GenCol` accepts this marker; it is not an ordinary factory result
   or a database value. `Col[T]` exposes `T` in both states. `GenCol[T]` exposes
   `T | PENDING_GENERATION` in Pending and `T` in Row. Neither complete objects nor
   parsed query results can contain a pending marker.
4. Passing `None` is not omission. Validate and serialize concrete values as
   specified in the [checkpoint](design-checkpoint.md). A serialized `None`
   binds SQL NULL; JSON text `null` is a string. UPDATE changes only assigned
   columns. A SQL default is not an automatic UPDATE rule.
5. `nullable` accepts booleans only. Omitted on ordinary columns means SQL NULL
   permitted. `True` states that explicitly; `False` requests NOT NULL. Reject
   explicit `nullable=None`. Do not infer this setting from aliases, unions,
   `Annotated`, factory results or validators. Declaration resolution for logical
   typing remains necessary. Primary keys and identities retain non-null rules;
   don't use a logical `None` as an identity generator. Do not assume every SQLite
   key form provides identical physical enforcement.

## SQL omission belongs to the schema

Omitted `server_default` means **no declared SQL default**. Explicit
`server_default=None` means `DEFAULT NULL`. Keep the omitted state internal.
Allow either Python default channel alongside an independent SQL default.
SQL configuration never goes through application validators or serializers:

```python
status: db.Col[Literal["active", "paused"]] = db.Text(
    default="active", server_default="legacy"
)
```

The declaration is legal. An actual parsed read of `"legacy"` fails the `Literal`
contract. A schema match is not a successful data read. The same applies to a
non-null Python type over nullable storage with `server_default=None`.

### Initial supported forms

The lists are positive lists keyed by physical storage. Accept exact scalar kinds,
not arbitrary objects convertible to those kinds. Never infer SQL from a string:
`"CURRENT_TIMESTAMP"` is text, `db.CurrentTimestamp` is a clock expression.

| Backend | Storage | `server_default` value | SQL meaning |
| --- | --- | --- | --- |
| SQLite | `Integer()` | `int` in range or `bool` | Integer literal; booleans as 0 or 1 |
| SQLite | `Text()` | `str` | Quoted text, including encoded JSON |
| MariaDB | `Integer()` | `int` in range, not `bool` | Integer literal |
| MariaDB | `Boolean()` | `bool` | Backend boolean literal |
| MariaDB | `Text()` or `LongText()` | `str` | Quoted text within declared capacity |
| MariaDB | `Decimal(p, s)` | Exact finite `decimal.Decimal` | Exact decimal literal without rounding |
| MariaDB | `Json()` | Encoded JSON `str` | JSON document text without reserialization |
| Both | Eligible nullable non-key storage | `None` | SQL NULL, not a document |
| Both | Supported UTC timestamp storage | `db.CurrentTimestamp` | Database clock, never a Python factory |

- SQL NULL is a separate form, not a license to use other literals on that
  storage. Reject `DEFAULT NULL` with NOT NULL or a primary key. Reject explicit
  SQL defaults on auto-increment columns. Reject unsupported forms and conflicting
  configuration at declaration, before I/O, with `ModelDeclarationError`.
- Quote safely for each backend. Verify apostrophes, escapes, Unicode and embedded
  NUL explicitly; refuse a representation that cannot be safely rendered. Do not
  treat a similarly named SQL function as a quoted literal or vice versa.
- On MariaDB, `Decimal("12.30")` fits `Decimal(5, 2)`; `Decimal("12.301")` and
  `Decimal("1000")` do not. Allow insignificant trailing zeros, never round,
  overflow or convert through float. Require evidence that catalog normalization
  preserves the same exact number and verify the column's precision and scale
  separately. This is a check on fixed DDL, not all write parameters.
- For `Json()`, require a valid encoded document, not a Python dict/list. Check
  JSON syntax, not the application's payload type. `server_default="null"` and
  `server_default=None` are distinct. Do not reserialize or assume equivalence by
  rearranging keys or coercing numbers. On ordinary `Text()` a string is just
  text, even when a model uses a Pydantic JSON annotation.
- Restrict clocks to a supported UTC representation: canonical UTC text or
  MariaDB UTC `DateTime(precision=...)` under the required UTC session policy.
  Preserve backend precision and actual resolution; padding is not added clock
  accuracy. Require compatible UTC semantics, not just a column named `created`.
  `.to(db.CurrentTimestamp)` explicitly assigns the clock in an UPDATE. Neither
  use supplies a Python argument or guarantees a strict read succeeds.

No arbitrary SQL, UUID generators, float or binary literals, fixed temporal
literals or other functions. A backend accepting more expressions is not evidence
that snekql can safely declare and verify them.

## What verification means

Use the same physical facts for inspection, `scaffold` and `database.verify`.
Check actual SQL nullability, type, capacity, generation and declared SQL default,
not the success of application reads. Never run factories or scan data as part of
structural verification. A change to a declaration does not alter a live table,
rewrite applied history or grant ownership of the schema.

Distinguish **matched**, **drift** and **unchecked**. Unknown expressions are not
matches. If a catalog cannot distinguish an implicit NULL from explicit `DEFAULT
NULL`, report the limit rather than certify clause identity. Treat an unsupported
live default as a limitation, not permission to replace it. The draft supports
MariaDB exact Decimal and encoded JSON defaults: [driver checks](../tests/runtime/test_independent_defaults_603_mariadb.py)
exercise DDL, actual omission, catalog comparison and negative cases. The earlier
[typing experiment](../research/split_defaults_610/README.md) established none of
those database guarantees.
