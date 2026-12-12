SQLite reference · `from snekql import sqlite as q`; `from pydantic import Json`

```python
class Book(q.Record):
    __tablename__ = 'books'
    id = q.integer(primary_key=True)
    title = q.text()
    metadata = q.text(Json[dict[str, int]])

stmt = q.select(Book).where(Book.id.eq(1)).order_by(Book.title.asc())
rows = await q.read(path, stmt)
async with q.transaction(path) as tx:
    rows = await tx.fetch_all(stmt)
    await tx.execute(q.update(Book).set(Book.title.to('X')).where(Book.id.eq(1)))
```
Partial mappings; `integer()`/`text()` default to int/str. Pass a Python type to validate automatically (Json decodes text). SQL NULL must satisfy that type. Record describes concrete results, not inserts. `q.select(Book).left_join(Author, on=Book.author_id.eq_col(Author.id))` yields pairs (right optional). Predicates `&`/`|`, `.lte(x)`, `.is_null()`; `.limit(n)`.

Native SQL if allowed: `stmt = q.raw(sql, params=bindings, result=RowType)`. `await q.read(path, stmt, parse='strict')` or `async with q.stream(path, stmt, size=n, parse='strict') as batches:` then `async for batch in batches:`. One read-only transaction per call; closes on exit. Mapping duplicate names raise `q.RawResultShapeError`. `q.ResultValidationError.row_index` counts from zero across batches; bad batches are withheld. Docs: /docs (older Model API).
