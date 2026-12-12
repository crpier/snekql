Async SQLite with `from snekql import sqlite as q`. Use this public API; docs under /docs, e.g. queries.md (older Model syntax there also works).

```python
class Book(q.Record):
    __tablename__ = 'books'
    id: q.Col[int] = q.Integer(primary_key=True)
    title: q.Col[str] = q.Text()

async with q.transaction(path) as tx:
    rows = await tx.fetch_all(q.select(Book).where(Book.id.eq(1)).order_by(Book.title.asc()))
    await tx.execute(q.update(Book).set(Book.title.to('X')).where(Book.id.eq(1)))
```
Partial mappings OK; Record is for concrete rows, not inserts. `q.select(Book).left_join(Author, on=Book.author_id.eq_col(Author.id))` yields pairs (right optional); combine predicates with `&`/`|`, use `.lte(x)`, `.is_null()`, `.limit(n)`. Values parse via Pydantic (e.g. `q.Col[Json[list[int]]]` with Text). `tx.fetch_one` requires exactly one row. For trusted SQL when allowed: `from snekql.sqlite.operation import query`; `stmt = query(sql, params=bindings, result=RowType)`; `await stmt.all(tx)` or `async with stmt.batches(tx, size=n) as batches:` then `async for batch in batches:`. Both accept `parse='strict'`; `q.ResultValidationError.row_index` is zero-based.
