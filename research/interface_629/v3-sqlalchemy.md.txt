`import sqlalchemy as q`; `from sqlalchemy.ext.asyncio import create_async_engine`; `from pydantic import TypeAdapter, ValidationError`. ORM and Core allowed. Minimal public SQLite API:

```python
books = q.Table('books', q.MetaData(), q.Column('id', q.Integer, primary_key=True), q.Column('title', q.Text), q.Column('metadata', q.Text))
engine = create_async_engine(f'sqlite+aiosqlite:///{path}')
try:
    async with engine.begin() as tx:
        rows = (await tx.execute(q.select(books).where(books.c.id == 1).order_by(books.c.title))).all()
        await tx.execute(q.update(books).where(books.c.id == 1).values(title='X'))
finally:
    await engine.dispose()
```
Partial mappings OK. `q.select(books, authors).outerjoin(authors, books.c.author_id == authors.c.id)` yields flat rows (absent right values NULL). Predicates `&`/`|`, `<=`, `.is_(None)`; `.limit(n)`. Validate JSON text with `TypeAdapter(dict[str, int]).validate_json(value, strict=True)` for a typed dictionary, without `json.loads`.

When native SQL is allowed: `stmt = q.text(sql)`; `(await tx.execute(stmt, bindings)).mappings().all()` or `async with tx.stream(stmt, bindings) as result:` then `async for batch in result.mappings().partitions(n):`. Check `result.keys()` for duplicates before mapping. `TypeAdapter(RowType).validate_python(dict(row), strict=True)` raises `ValidationError`; track zero-based row position across batches and validate before yielding. Docs: /docs.
