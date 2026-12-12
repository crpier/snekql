"""Issue #631: a write plan is not a partially initialized result."""

import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import assert_type

from pydantic import Json
from snektest import assert_eq, assert_raises, test

from snekql import sqlite as db


@test(mark="slow")
def typed_calls_keep_parameter_names_and_reject_misuse() -> None:
    source = Path(__file__).parent / "fixtures/single_631.py.txt"
    expected = [
        (str(i), line.split("# error: ")[1])
        for i, line in enumerate(source.read_text().splitlines(), 1)
        if "# error: " in line
    ]
    result = subprocess.run(
        [sys.executable, "-m", "ty", "check", "--output-format", "concise", source],
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert_eq(result.returncode, 1)
    assert_eq(
        re.findall(r"(?m)^.*?:(\d+):\d+: error\[([^\]]+)\]", result.stdout),
        expected,
        msg=result.stdout,
    )


@test(mark="fast")
def cannot_inject_pending_initializers_or_reinitialize_an_existing_row() -> None:
    with assert_raises(db.ModelDeclarationError):

        class Unsafe(db.Table):
            id: db.GenCol[int] = db.Integer(
                primary_key=True, default=db.PENDING_GENERATION
            )

            def __init__(self) -> None:
                db.Model.__init__(self)

    class Entry(db.Table):
        id: db.GenCol[int] = db.Integer(primary_key=True, default=db.PENDING_GENERATION)

    row = db.complete(Entry, id=1)
    with assert_raises(db.ModelValidationError):
        db.Model.__init__(row)
    assert_eq(row.id, 1)
    assert db.is_complete(row)


@test(mark="medium")
async def one_declaration_inserts_and_reads_without_leaking_a_draft() -> None:
    class Entry(db.Table):
        __tablename__ = "entries"
        id: db.GenCol[int] = db.Integer(
            primary_key=True, auto_increment=True, default=db.PENDING_GENERATION
        )
        data: db.Col[Json[list[int]]] = db.Text()
        copies: db.Col[int] = db.Integer(default=1, server_default=3)

    create = Entry.insert(data=[4])
    returning = create.returning()
    compiled = returning.compile()
    assert_eq(compiled.params, ("[4]", 1))
    assert '"id"' not in compiled.sql.split("RETURNING")[0]
    assert not any(isinstance(v, Entry) for v in create.state.rows)
    with assert_raises(db.ModelValidationError):
        Entry(data=[5])
    with TemporaryDirectory() as tmp:
        async with (
            await db.Database.initialize(database=Path(tmp) / "app.db") as database,
            database.transaction() as tx,
        ):
            await tx.execute(
                db.raw(
                    "CREATE TABLE entries (id INTEGER PRIMARY KEY, data TEXT, copies INTEGER DEFAULT 3)"
                )
            )
            record = await tx.execute(returning)
            assert_type(record, Entry)
            assert_type(record.id, int)
            assert_type(record.data, list[int])
            assert_eq((record.id, record.data, record.copies), (1, [4], 1))
            assert db.is_complete(record)
            again = await tx.fetch_one(db.select(Entry).where(Entry.id.eq(record.id)))
            assert_type(again, Entry)
            assert_eq(again, record)
            other = await tx.execute(Entry.insert(data=[7], id=42).returning(Entry.id))
            assert_type(other, int)
            assert_eq(other, 42)
