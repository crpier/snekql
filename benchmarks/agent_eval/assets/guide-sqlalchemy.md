# Querying an existing SQLite file with SQLAlchemy

Suppose `book(id INTEGER PRIMARY KEY, title TEXT NOT NULL)` already exists.
Mapping it for reads does not require installing a schema. This function
accepts a filename and a bound value, and returns ordinary Python values:

```python
from sqlalchemy import URL, Column, Integer, MetaData, Table, Text, select
from sqlalchemy.ext.asyncio import create_async_engine

book = Table(
    "book",
    MetaData(),
    Column("id", Integer, primary_key=True),
    Column("title", Text, nullable=False),
)


async def titles(filename: str, minimum: int) -> list[str]:
    query = select(book.c.title).where(book.c.id >= minimum).order_by(book.c.id.asc())
    engine = create_async_engine(URL.create("sqlite+aiosqlite", database=filename))
    try:
        async with engine.connect() as conn:
            return list((await conn.scalars(query)).all())
    finally:
        await engine.dispose()
```

`select(book)` selects all columns. `await conn.execute(query)` returns a
result supporting `.mappings()` for dictionary-like rows. Column types
describe the database. See `/docs/tutorial/data_select.rst` and
`/docs/orm/extensions/asyncio.rst` for combining tables and result shapes.
Pydantic is also installed separately.
