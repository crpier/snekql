"""#629 candidate controls: imported consumers and SQLite outcomes, not AST internals."""

import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import assert_type

from pydantic import BaseModel, Json
from snektest import assert_eq, assert_raises, test

from snekql import sqlite as db


class Cost(BaseModel):
    amount: int


@test(mark="fast")
def record_cannot_replace_the_guard_with_a_pending_initializer() -> None:
    with assert_raises(db.ModelDeclarationError):

        class Item(db.Record):
            id: db.GenCol[int] = db.Integer(
                primary_key=True, auto_increment=True, default=db.PENDING_GENERATION
            )

            def __init__(self) -> None:
                db.Model.__init__(self)


@test(mark="fast")
def a_record_is_not_a_factory_even_if_the_callable_type_is_erased() -> None:
    class Entry(db.Record):
        id = db.integer(primary_key=True)

    def make[T](factory: Callable[[], T]) -> T:
        return factory()

    with assert_raises(db.ModelValidationError):
        make(Entry)
    assert_eq(db.complete(Entry, id=1).id, 1)


@test(mark="fast")
def two_sources_of_column_authority_are_not_accepted() -> None:
    with assert_raises(db.ModelDeclarationError):

        class Ambiguous(db.Record):
            name: db.Col[str] = db.text()


@test(mark="medium")
async def constructor_owned_columns_preserve_contracts_and_scoped_writes() -> None:
    class Entry(db.Record):
        __tablename__ = "entry"
        id = db.integer(primary_key=True)
        name = db.text()
        labels = db.text(Json[list[int]])
        active = db.integer(bool)

    assert_eq(db.describe(Entry).columns["labels"].nullable, True)
    assert_eq(db.describe(Entry).columns["active"].annotation, bool)
    assert_eq(db.describe(Entry).columns["id"].nullable, False)
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "demo.db"
        with closing(sqlite3.connect(path)) as conn:
            conn.executescript(
                "CREATE TABLE entry(id INTEGER PRIMARY KEY, name TEXT, labels TEXT, active INTEGER); INSERT INTO entry VALUES(1,'first','[3]',1),(2,'next','[4]',0);"
            )
        async with db.transaction(path, mode="immediate") as tx:
            changed = await tx.execute(
                db.update(Entry)
                .set(Entry.labels.to([6]))
                .where(Entry.id.eq(1))
                .returning(Entry.name)
            )
            assert_type(changed, list[str])
            assert_eq(changed, ["first"])
        rows = await db.read(path, db.select(Entry).order_by(Entry.id.asc()))
        assert_type(rows, list[Entry])
        assert_type(rows[0].id, int)
        assert_type(rows[0].name, str)
        assert_type(rows[0].labels, list[int])
        assert_type(rows[0].active, bool)
        assert_eq([r.labels for r in rows], [[6], [4]])
        with assert_raises(db.ResultValidationError):
            await db.read(path, db.select(Entry), parse="strict")
        with closing(sqlite3.connect(path)) as conn:
            assert_eq(
                conn.execute("SELECT labels FROM entry ORDER BY id").fetchall(),
                [("[6]",), ("[4]",)],
            )


@test(mark="medium")
async def one_shot_reads_share_validation_and_withhold_bad_batches() -> None:
    class Entry(db.Record):
        __tablename__ = "entry"
        amount: db.Col[int] = db.Integer()

    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "demo.db"
        with closing(sqlite3.connect(path)) as conn:
            conn.executescript(
                "CREATE TABLE entry(amount INTEGER); INSERT INTO entry VALUES(1),(2),(3),('bad');"
            )
        stmt = db.raw("SELECT amount FROM entry ORDER BY rowid", result=Cost)
        query = db.select(Entry).where(Entry.amount.eq(1))
        rows = await db.read(path, query)
        assert_type(rows, list[Entry])
        assert_eq(rows[0].amount, 1)
        assert_type(
            await db.read(path, db.raw("SELECT 4 AS amount", result=Cost)), list[Cost]
        )
        with assert_raises(db.ResultValidationError) as failure:
            async with db.stream(path, stmt, size=2, parse="strict") as batches:
                batch = await anext(batches)
                assert_type(batch, list[Cost])
                assert_eq(batch, [Cost(amount=1), Cost(amount=2)])
                await anext(batches)
        assert_eq(failure.exception.row_index, 3)
        async with db.stream(path, query, size=1) as stream:
            assert_type(await anext(stream), list[Entry])
        with closing(sqlite3.connect(path, timeout=0)) as conn:
            assert_eq(conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
        with assert_raises(db.RawResultShapeError):
            await db.read(path, db.raw("SELECT 1 AS x, 2 AS x WHERE 0", result=Cost))
        with assert_raises(db.ExecutionError):
            await db.read(
                path, db.raw("DELETE FROM entry RETURNING amount", result=Cost)
            )
        with closing(sqlite3.connect(path)) as conn:
            assert_eq(conn.execute("SELECT count(*) FROM entry").fetchone(), (4,))


@test(mark="slow")
def record_consumer_rejects_pending_writes_and_wrong_values() -> None:
    root = Path(__file__).resolve().parents[1]
    lines = (
        (root / "research/interface_629/record_probe.py.txt").read_text().splitlines()
    )
    expected = [
        (i, s.split("# error: ")[1]) for i, s in enumerate(lines, 1) if "# error: " in s
    ]
    with TemporaryDirectory() as tmp:
        consumer = Path(tmp) / "consumer.py"
        consumer.write_text("\n".join(lines))
        run = subprocess.run(
            [
                sys.executable,
                "-m",
                "ty",
                "check",
                "--output-format",
                "concise",
                "--extra-search-path",
                str(root),
                str(consumer),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert_eq(run.returncode, 1)
        errors = [line for line in run.stdout.splitlines() if "error[" in line]
        assert_eq(len(errors), len(expected))
        for (number, code), diagnostic in zip(expected, errors, strict=True):
            assert (
                f"consumer.py:{number}:" in diagnostic
                and f"error[{code}]" in diagnostic
            ), diagnostic


@test(mark="medium")
async def complete_record_keeps_join_absence_distinct_from_invalid_payload() -> None:
    class Shelf(db.Record):
        __tablename__ = "shelf"
        id: db.Col[int] = db.Integer(primary_key=True)

    class Note(db.Record):
        __tablename__ = "note"
        shelf: db.Col[int] = db.Integer(primary_key=True)
        labels: db.Col[Json[list[str]]] = db.Text()

    query = (
        db.select(Shelf)
        .left_join(Note, on=Shelf.id.eq_col(Note.shelf))
        .order_by(Shelf.id.asc())
    )
    async with db.transaction(":memory:") as tx:
        await tx.execute(db.raw("CREATE TABLE shelf(id INTEGER PRIMARY KEY)"))
        await tx.execute(
            db.raw("CREATE TABLE note(shelf INTEGER PRIMARY KEY, labels TEXT)")
        )
        await tx.execute(db.raw("INSERT INTO shelf VALUES (1), (2)"))
        await tx.execute(db.raw("INSERT INTO note VALUES (2, '[\"new\"]')"))
        rows = await tx.fetch_all(query)
        assert_type(rows, list[tuple[Shelf, Note | None]])
        assert_eq(rows[0], (db.complete(Shelf, id=1), None))
        note = rows[1][1]
        assert note is not None
        assert_type(note.labels, list[str])
        assert_eq(note.labels, ["new"])
        assert_eq(db.is_complete(note), True)
        assert_eq(db.describe(Note).columns["labels"].nullable, True)
        await tx.execute(db.raw("UPDATE note SET labels = NULL"))
        with assert_raises(db.ResultValidationError):
            await tx.fetch_all(query)


@test(mark="medium")
async def scoped_transaction_commits_or_rolls_back_without_pool_setup() -> None:
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "demo.db"
        async with db.transaction(path, mode="immediate") as tx:
            assert_type(tx, db.Transaction)
            await tx.execute(db.raw("CREATE TABLE book (id INTEGER)"))
            await tx.execute(db.raw("INSERT INTO book VALUES (1)"))
        with assert_raises(ValueError):
            async with db.transaction(str(path)) as tx:
                await tx.execute(db.raw("INSERT INTO book VALUES (2)"))
                raise ValueError
        with closing(sqlite3.connect(path)) as conn:
            assert_eq(conn.execute("SELECT id FROM book").fetchall(), [(1,)])
