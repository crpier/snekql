"""Issue #631: a write plan is not a partially initialized result."""

import pickle
import re
import subprocess
import sys
from copy import copy, deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import assert_type

from pydantic import Json
from snektest import assert_eq, assert_raises, test

from snekql import sqlite as db


class Stored(db.Table):
    id: db.GenCol[int] = db.Integer(primary_key=True, default=db.PENDING_GENERATION)
    label: db.Col[str] = db.Text()


@test(mark="fast")
def snapshots_remain_complete_across_copy_and_pickle() -> None:
    row = db.complete(Stored, id=1, label="entry")
    restored = pickle.loads(pickle.dumps(row))  # noqa: S301 - trusted in-process bytes
    for other in (copy(row), deepcopy(row), restored):
        assert db.is_complete(other)
        assert_eq(row, other)
        assert_eq(other.id, 1)


@test(mark="fast")
def table_base_is_not_a_completed_snapshot_or_an_insert_target() -> None:
    with assert_raises(db.ModelDeclarationError):
        db.complete(db.Table)
    with assert_raises(db.ModelDeclarationError):
        db.Table.insert()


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
async def generated_values_validate_on_returning_and_write_failures_roll_back() -> None:
    class Entry(db.Table):
        __tablename__ = "entries"
        id: db.GenCol[int] = db.Integer(
            primary_key=True, auto_increment=True, default=db.PENDING_GENERATION
        )
        name: db.Col[str] = db.Text()
        status: db.GenCol[int] = db.Integer(default=db.PENDING_GENERATION)

    with TemporaryDirectory() as tmp:
        async with await db.Database.initialize(
            database=Path(tmp) / "app.db"
        ) as database:
            async with database.transaction() as tx:
                await tx.execute(
                    db.raw(
                        "CREATE TABLE entries (id INTEGER PRIMARY KEY, name TEXT UNIQUE, status INTEGER DEFAULT 'bad')"
                    )
                )
            with assert_raises(db.ResultValidationError):
                async with database.transaction() as tx:
                    await tx.execute(Entry.insert(name="example").returning())
            with assert_raises(db.ExecutionError):
                async with database.transaction() as tx:
                    entry = await tx.execute(
                        Entry.insert(name="ok", status=1).returning()
                    )
                    assert_type(entry, Entry)
                    assert_eq(entry.status, 1)
                    await tx.execute(Entry.insert(name="ok", status=1))
            async with database.transaction() as tx:
                assert_eq(await tx.fetch_all(db.select(Entry.id)), [])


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
