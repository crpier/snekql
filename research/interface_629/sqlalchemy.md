Async SQLite with `import sqlalchemy as q`, `from sqlalchemy.ext.asyncio import create_async_engine`. ORM and Core allowed. Docs under /docs, e.g. orm/extensions/asyncio.rst.

```python
books = q.Table('books', q.MetaData(), q.Column('id', q.Integer, primary_key=True),
                q.Column('title', q.Text))
engine = create_async_engine(f'sqlite+aiosqlite:///{path}')
try:
    async with engine.begin() as tx:
        rows = (await tx.execute(q.select(books).where(books.c.id == 1).order_by(books.c.title))).all()
        await tx.execute(q.update(books).where(books.c.id == 1).values(title='X'))
finally:
    await engine.dispose()
```
Partial mappings OK. `q.select(books, authors).outerjoin(authors, books.c.author_id == authors.c.id)` yields flat rows (absent right values NULL); combine predicates with `&`/`|`, use `<=`, `.is_(None)`, `.limit(n)`. `.one()` requires exactly one row. For trusted SQL when allowed: `stmt = q.text(sql)`; `(await tx.execute(stmt, bindings)).mappings().all()` or `async with tx.stream(stmt, bindings) as result:` then `async for batch in result.mappings().partitions(n):`. For strict application validation use e.g. Pydantic `TypeAdapter(RowType).validate_python(dict(row), strict=True)`, catching `ValidationError`. Enumerate rows for zero-based positions.
