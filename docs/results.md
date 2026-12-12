# Parse results and give fields names

A query chooses the result shape. The fetch determines how to interpret the
driver values. For named results, use a Pydantic model rather than another
table declaration.

These examples use the `User` with `id` and `email` from
[getting started](getting-started.md).

## Choose how to parse a result

Choose `parse` on each fetch, including `fetch_chunks`, or on `execute` for
a write with RETURNING. Omit it on writes without a result.

```python
from snekql import sqlite

query = sqlite.select(User)
rows = await tx.fetch_all(query)  # same as parse="default"
strict_rows = await tx.fetch_all(query, parse="strict")
driver_rows = await tx.fetch_all(query, parse="no")
```

- `"default"` uses the declared Pydantic rules, including any strict fields.
- `"strict"` requests Pydantic strict validation. Explicit validators still
  run. For example, an integer `1` from SQLite normally parses as `True` for
  a `bool` field, but strict parsing rejects that integer.
- `"no"` skips value parsing and model construction. It keeps result structure,
  cardinality and join presence checks. Each element of `driver_rows` is a
  plain dict such as `{"id": 7, "email": "ada@example.com"}`, statically
  `sqlite.Unparsed[User[sqlite.Row]]`. It is not a Row or a Pending input.

With `parse="no"`, a single column stays a driver scalar; multiple columns
keep their tuple positions. Models and named projections become dicts keyed
by Python field names. Joined models become tuples of dicts with `None` for
absent sides. A present all-NULL side is not absent. See
[result typing](typing.md#query-result-shapes) for containers and
[raw SQL](raw-sql.md) for whole-row contracts.

A failed parse raises `ResultValidationError`. A buffered fetch returns no partial
list; a stream withholds the failing batch and closes, but earlier batches
remain delivered. A RETURNING error does not undo the write. Let it escape
the transaction or savepoint to roll back transactional changes.

## Named projections

Use a plain Pydantic `BaseModel` as a result model when positional tuples are
awkward or a query needs more than eight projected values. It is not a table
model and declares no storage, primary key, or schema.

```python
from pydantic import BaseModel
from snekql.sqlite import ClosedRead, Transaction, ready, select


class UserSummary(BaseModel):
    id: int
    email: str


def summaries() -> ClosedRead[UserSummary]:
    return ready(
        select(User).project(
            UserSummary,
            id=User.id,
            email=User.email,
        )
    )


async def load_summaries(transaction: Transaction) -> list[UserSummary]:
    return await transaction.fetch_all(summaries())
```

Each keyword names a result field. Its value says which column or expression
fills that field. You can use columns, aggregates, scalar subqueries, or supported
SQL expressions. Field names, not keyword order, determine where values go.

Named results do not have the eight-field limit of positional projections.
Database limits still apply.

## Joins and missing values

Build joins before calling `.project(...)`. Fields from the nullable side of a
LEFT JOIN must accept `None`, including alias columns whose physical storage is
NOT NULL. Filters do not refine that declared nullability. Named queries retain
`where`, `all`, `order_by`, `group_by`, `having`, `distinct`, `limit`, and `offset`.
They work with eager fetches and `fetch_chunks`. A named row containing a NULL
field remains distinguishable from no row in `fetch_one_or_none`.

## What is checked

Every declared result field needs exactly one binding, including fields with
Python defaults. Extra or missing bindings and labels differing only by case
are rejected. Labels are quoted SQL identifiers and use Python field names,
not Pydantic validation/serialization aliases. Table models and `RootModel`
are not named result models. A one-field named row is still a row object;
use a scalar select, not a named projection, for a scalar subquery.

Construction checks known types and query-induced nullability. Parsed reads
first apply each source contract, then validate the named model by field name
using those Python values in the same mode. A looser destination cannot bypass
a source constraint. For a `Json[dict[str, int]]` column, declare the result
field as `dict[str, int]`: its JSON was already parsed. With `parse="no"`
both steps are skipped and that field contains the original driver value.

## Named RETURNING results

Use `.returning_as(Result, **bindings)` on supported writes:

```python
query = sqlite.insert(User(email="ada@example.com")).returning_as(
    UserSummary,
    id=User.id,
    email=User.email,
)

# created = await tx.execute(query)  # UserSummary
```

Bindings must be columns of the written model. Named RETURNING has the same
validation and arity rules as named SELECT. A single insert returns one result
object. Bulk inserts and SQLite UPDATE/DELETE return lists. Empty bulk inserts
remain no-ops returning `[]`. Existing `DoUpdate` conflict actions work;
`DoNothing` still cannot be combined with RETURNING.

SQLite supports named INSERT, UPDATE, and DELETE RETURNING. MariaDB supports
named INSERT RETURNING; this library still rejects MariaDB UPDATE/DELETE
RETURNING before IO. On UPDATE/DELETE, a later `.returning(...)` replaces the
named contract with the usual scalar, tuple, or whole-model result.

A result model does not grant database permissions or make an internal field safe
to expose. Choose which fields belong in an HTTP response separately.

Next: [CTEs](ctes.md), [UNION](unions.md), or [result typing](typing.md#query-result-shapes).
[All guides](README.md)
