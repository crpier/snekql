`from snekql import sqlite as q`; `from pydantic import Json`; `from pathlib import Path`; `from typing import ClassVar`. Minimal public SQLite API:

```python
class Book[S = q.Pending](q.Model[S]):
    __row_type__: ClassVar[q.ReadType[Book[q.Row]]]
    __tablename__ = 'books'
    id: q.Col[int] = q.Integer(primary_key=True)
    title: q.Col[str] = q.Text()

async with await q.Database.initialize(database=Path(path)) as db, db.transaction() as tx:
    rows = await tx.fetch_all(q.select(Book).where(Book.id.eq(1)).order_by(Book.title.asc()))
    await tx.execute(q.update(Book).set(Book.title.to('X')).where(Book.id.eq(1)))
```
Partial mappings OK. `q.select(Book).left_join(Author, on=Book.author_id.eq_col(Author.id))` yields pairs (right optional). Predicates `&`/`|`, `.lte(x)`, `.is_null()`; `.limit(n)`. Annotations validate actual data independently of SQL nullability; `q.Col[Json[list[int]]] = q.Text()` parses JSON directly into a list, without `json.loads`.

When native SQL is allowed: `stmt = q.raw(sql, params=bindings, result=RowType)`; `await tx.fetch_all(stmt, parse='strict')` or `async with tx.fetch_chunks(stmt, size=n, parse='strict') as batches:` then `async for batch in batches:`. Closes on exit. Mapping duplicate names raise `q.RawResultShapeError`. `q.ResultValidationError.row_index` counts from zero across batches; bad batches are withheld. Docs: /docs.
