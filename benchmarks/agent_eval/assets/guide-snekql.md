# Querying an existing SQLite file with snekql

Suppose `book(id INTEGER PRIMARY KEY, title TEXT NOT NULL)` already exists.
Mapping it for reads does not require installing a schema. This function
accepts a filename and a bound value, and returns ordinary Python values:

```python
from pathlib import Path
from typing import ClassVar
from snekql import sqlite as db


class Book[S = db.Pending](db.Model[S]):
    __tablename__ = "book"
    __row_type__: ClassVar[db.ReadType[Book[db.Row]]]
    id: db.Col[int] = db.Integer(primary_key=True)
    title: db.Col[str] = db.Text(nullable=False)


async def titles(filename: str, minimum: int) -> list[str]:
    query = db.select(Book.title).where(Book.id.gte(minimum)).order_by(Book.id.asc())
    async with await db.Database.initialize(database=Path(filename)) as database:
        async with database.transaction() as tx:
            return await tx.fetch_all(query)
```

`db.select(Book)` returns model rows instead of titles. `Col[T]` describes
how to interpret returned values; Pydantic checks them by default. Storage
options describe the database. See `/docs/joins.md` and `/docs/results.md`
for combining tables and result shapes. Pydantic is also installed separately.
