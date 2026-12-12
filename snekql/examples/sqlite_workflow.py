"""Run with Python 3.15+ and snekql[aiosqlite]. Uses a temporary file."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import ClassVar

from pydantic import BaseModel

from snekql import sqlite as q


class Book[S = q.Pending](q.Model[S]):
    __row_type__: ClassVar[q.ReadType[Book[q.Row]]]
    id: q.GenCol[int] = q.Integer(
        primary_key=True, auto_increment=True, default=q.PENDING_GENERATION
    )
    genre: q.Col[str] = q.Text(nullable=False)
    price: q.Col[int] = q.Integer(nullable=False)


class Total(BaseModel):
    genre: str
    copies: int


class Counts:
    """Role for the grouped result."""


class Rival:
    """Role for another book in the same genre."""


async def main(path: Path) -> None:
    # Only for this disposable example. Applications deploy migrations separately.
    async with await q.Database.initialize(database=path) as db:
        async with db.transaction() as tx:
            await tx.execute(
                q.raw("""CREATE TABLE book (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                genre TEXT NOT NULL, price INTEGER NOT NULL
            ) STRICT""")
            )
            created = await tx.execute(
                q.insert(Book(genre="art", price=12)).returning()
            )
            more = [
                Book(genre="art", price=8),
                Book(genre="art", price=8),
                Book(genre="music", price=15),
            ]
            await tx.execute(q.insert_many(Book, more))
        print("Created:", created.id)

        # Catch outside the transaction so the duplicate ID rolls back the update too.
        try:
            async with db.transaction() as tx:
                await tx.execute(
                    q.update(Book).set(Book.price.to(1)).where(Book.id.eq(created.id))
                )
                await tx.execute(q.insert(Book(id=created.id, genre="art", price=5)))
        except q.ExecutionError:
            print("Write failed; transaction rolled back")

        async with db.transaction() as tx:
            book = await tx.fetch_one_or_none(
                q.select(Book).where(Book.id.eq(created.id))
            )
            print("After rollback:", book.price if book is not None else None)
            page = (
                q.select(Book.id, Book.price)
                .where(Book.id.gt(created.id))
                .order_by(Book.id.asc())
                .limit(2)
            )
            print("Page:", await tx.fetch_all(page))

            # Need only the groups? Filter and rank them before fetching rows.
            copies = Book.id.count()
            popular = (
                q.select(Book.genre, copies)
                .group_by(Book.genre)
                .having(copies.gte(2))
                .order_by(copies.desc(), Book.genre.asc())
                .limit(10)
            )
            print("Popular genres:", await tx.fetch_all(popular))

            # Need the individual books? Join to the qualifying groups.
            genre = Book.genre.label("genre")
            totals = (
                q.select(Book)
                .project(Total, genre=genre, copies=copies.label("copies"))
                .group_by(Book.genre)
                .having(copies.gte(2))
                .cte(Counts, name="counts")
            )
            books = (
                q.select(Book.id)
                .join(totals, on=Book.genre.eq_col(totals.column(genre)))
                .order_by(Book.id.asc())
            )
            print("Books in popular genres:", await tx.fetch_all(books))

            # A cheapest book has no cheaper rival. Strict comparison keeps ties.
            rival = q.alias(Book, Rival, name="rival")
            cheaper = q.select(rival.column(Book.id)).where(
                rival.column(Book.genre).eq_col(Book.genre),
                rival.column(Book.price).lt_col(Book.price),
            )
            best = (
                q.select(Book.id).where(q.not_exists(cheaper)).order_by(Book.id.asc())
            )
            print("Cheapest per genre:", await tx.fetch_all(best))


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(main(Path(directory) / "books.db"))
