`from snekql import sqlite as q`; `from pydantic import Json`. Minimal public SQLite API:

```python
class Book(q.Record):
    __tablename__ = 'books'
    id: q.Col[int] = q.Integer(primary_key=True)
    title: q.Col[str] = q.Text()

rows = await q.read(path, q.select(Book).where(Book.id.eq(1)).order_by(Book.title.asc()))
async with q.transaction(path) as tx:
    await tx.execute(q.update(Book).set(Book.title.to('X')).where(Book.id.eq(1)))
```
Partial mappings OK. `q.select(Book).left_join(Author, on=Book.author_id.eq_col(Author.id))` yields pairs (right optional). Predicates `&`/`|`, `.lte(x)`, `.is_null()`; `.limit(n)`. `tx.fetch_all(stmt)` for shared transactions. `Record` is for concrete rows, not inserts. Annotations validate actual data independently of SQL nullability; `q.Col[Json[list[int]]] = q.Text()` parses JSON directly into a list, without `json.loads`.

When native SQL is allowed: `stmt = q.raw(sql, params=bindings, result=RowType)`; `await q.read(path, stmt, parse='strict')` or `async with q.stream(path, stmt, size=n, parse='strict') as batches:` then `async for batch in batches:`. One read-only transaction per call; closes on exit. Mapping duplicate names raise `q.RawResultShapeError`. `q.ResultValidationError.row_index` counts from zero across batches; bad batches are withheld. Docs: /docs (also covers older Model API).
