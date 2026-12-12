"""#629 candidate controls: imported consumers and SQLite outcomes, not AST internals."""

import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import assert_type

from pydantic import Json
from snektest import assert_eq, assert_raises, test

from snekql import sqlite as db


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
