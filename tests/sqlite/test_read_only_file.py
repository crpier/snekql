"""Read an existing SQLite file without selecting a new journal policy."""

import asyncio
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import ClassVar
from unittest.mock import patch

import aiosqlite
from snektest import Param, assert_eq, assert_raises, test

from snekql import sqlite as q
from snekql.experimental import migrations
from snekql.sqlite.runtime import SQLiteConnectionAdapter


class Book[S = q.Pending](q.Model[S]):
    __row_type__: ClassVar[q.ReadType[Book[q.Row]]]
    id: q.Col[int] = q.Integer(primary_key=True)
    title: q.Col[str] = q.Text(nullable=False)


_SCHEMA = "CREATE TABLE book (id INTEGER PRIMARY KEY, title TEXT NOT NULL) STRICT"


def _seed(path: Path) -> bytes:
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute(_SCHEMA)
        connection.execute("INSERT INTO book VALUES (1, 'first')")
    return path.read_bytes()


@test()
def reader_requires_a_file_without_writer_configuration() -> None:
    """Neither spelling of a private memory database can be opened as a file."""
    with assert_raises(q.DatabaseRuntimeError):
        q.ReadOnlyConfig(database=Path(":memory:"))
    with assert_raises(q.DatabaseRuntimeError):
        q.ReadOnlyConfig(database=":memory:")  # ty: ignore[invalid-argument-type]
    with assert_raises(TypeError):
        q.ReadOnlyConfig(database=Path("book.db"), durability="normal")  # ty: ignore[unknown-argument]
    with assert_raises(q.DatabaseRuntimeError):
        q.ReadOnlyConfig(database=Path("book.db"), pool_size=0)


@test(mark="medium")
async def missing_file_is_never_created() -> None:
    """Fail closed even with a writable directory."""
    with TemporaryDirectory() as root:
        path = Path(root) / "missing.db"
        with assert_raises(q.DatabaseRuntimeError):
            await q.Database.initialize(q.ReadOnlyConfig(database=path))
        assert_eq(list(path.parent.iterdir()), [])


@test(mark="medium")
async def read_and_verify_an_escaped_delete_journal_path() -> None:
    """Read the literal pathname, keep the main file and leave no sidecars."""
    with TemporaryDirectory() as root:
        filename = (
            "café %23#books.db" if os.name == "nt" else "café %23?mode=rwc#books.db"
        )
        path = Path(root) / filename
        before = _seed(path)
        async with await q.Database.initialize(q.ReadOnlyConfig(database=path)) as db:
            await db.verify([Book])
            async with db.transaction() as tx:
                assert_eq(await tx.fetch_one(q.select(Book.title)), "first")
                assert_eq(
                    await tx.fetch_one(q.raw("PRAGMA journal_mode")),
                    {"journal_mode": "delete"},
                )
                assert_eq(
                    await tx.fetch_one(q.raw("PRAGMA query_only")), {"query_only": 1}
                )
        assert_eq(path.read_bytes(), before)
        assert_eq(list(path.parent.iterdir()), [path])


@test(mark="medium")
async def writer_intent_is_rejected_without_taking_a_lease() -> None:
    """Reading history is safe; applying migrations and issuing commands are not."""
    with TemporaryDirectory() as root:
        path = Path(root) / "book.db"
        before = _seed(path)
        config = q.ReadOnlyConfig(database=path, pool_size=1)
        plan = {"one": "CREATE TABLE other(id INTEGER PRIMARY KEY) STRICT"}
        async with await q.Database.initialize(config) as db:
            assert not (await db.migration_status(plan)).history_present
            async with db.transaction() as tx:
                assert_eq(tx.read_only, True)
                with assert_raises(q.DatabaseRuntimeError):
                    db.transaction(read_only=False)
                with assert_raises(q.DatabaseRuntimeError):
                    db.transaction(mode="immediate")
                with assert_raises(q.DatabaseRuntimeError) as migration:
                    await db.migrate(plan)
                assert "read-only" in str(migration.exception)
                with assert_raises(q.DatabaseRuntimeError):
                    await tx.execute(q.delete(Book).where(Book.id.eq(1)))
                with assert_raises(q.DatabaseRuntimeError):
                    await tx.execute(q.raw("PRAGMA query_only=OFF"))
                assert_eq(await tx.fetch_one(q.select(Book.title)), "first")
            with assert_raises(migrations.PackageError):
                async with migrations.connect(config):  # ty: ignore[invalid-argument-type]
                    raise AssertionError
        assert_eq(path.read_bytes(), before)


@test(
    [Param("installed", name="installed"), Param("fallback", name="fallback")],
    mark="medium",
)
async def native_protection_on_expansion_and_replacement(driver: str) -> None:
    """Every lease uses the same native URI, even after a driver refusal."""
    with TemporaryDirectory() as root:
        path = Path(root) / "book.db"
        before = _seed(path)
        version = aiosqlite.__version__ if driver == "installed" else "unknown"
        with (
            patch.object(aiosqlite, "__version__", version),
            patch.object(sqlite3, "connect", wraps=sqlite3.connect) as opens,
        ):
            async with (
                await q.Database.initialize(
                    q.ReadOnlyConfig(database=path, pool_size=2)
                ) as db,
                db.transaction() as tx,
            ):
                assert_eq(await tx.fetch_one(q.select(Book.id)), 1)
                for _ in range(2):
                    with assert_raises(q.ExecutionError):
                        async with db.transaction(read_only=True) as second:
                            assert_eq(
                                await second.fetch_one(q.raw("PRAGMA query_only")),
                                {"query_only": 1},
                            )
                            # Bypass the transaction API and disable the extra
                            # guard: the native handle must still reject DML.
                            adapter = second.require_connection()
                            assert isinstance(adapter, SQLiteConnectionAdapter)
                            async with adapter.connection.execute(
                                "PRAGMA query_only=OFF"
                            ):
                                pass
                            assert_eq(
                                await second.fetch_one(q.raw("PRAGMA query_only")),
                                {"query_only": 0},
                            )
                            await second.fetch_all(
                                q.raw("DELETE FROM book RETURNING id")
                            )
                assert_eq(opens.call_count, 3)
            # Discard cleanup may outlive transaction exit, but not shutdown.
            assert_eq(db.pool_stats().occupied, 0)
            for call in opens.call_args_list:
                assert_eq(call.kwargs["uri"], True)
                assert_eq(call.args[0], path.as_uri() + "?mode=ro")
        assert_eq(path.read_bytes(), before)


@test(mark="medium")
async def malformed_data_is_not_treated_as_missing() -> None:
    """Existing files still obey the declared logical result contract."""
    with TemporaryDirectory() as root:
        path = Path(root) / "legacy.db"
        with closing(sqlite3.connect(path, isolation_level=None)) as writer:
            writer.execute("CREATE TABLE book (id INTEGER, title TEXT)")
            writer.execute("INSERT INTO book VALUES (1, NULL)")
        async with (
            await q.Database.initialize(q.ReadOnlyConfig(database=path)) as db,
            db.transaction() as tx,
        ):
            with assert_raises(q.ResultValidationError):
                await tx.fetch_one_or_none(q.select(Book))


@test(mark="medium")
async def live_wal_preserves_snapshots_and_sees_new_commits() -> None:
    """An immutable connection would miss the committed, uncheckpointed update."""
    with TemporaryDirectory() as root:
        path = Path(root) / "book.db"
        _seed(path)
        with closing(sqlite3.connect(path, isolation_level=None)) as writer:
            writer.execute("PRAGMA journal_mode=WAL").close()
            writer.execute("UPDATE book SET title='second'")
            async with await q.Database.initialize(
                q.ReadOnlyConfig(database=path)
            ) as db:
                async with db.transaction() as tx:
                    assert_eq(await tx.fetch_one(q.select(Book.title)), "second")
                    writer.execute("UPDATE book SET title='third'")
                    assert_eq(await tx.fetch_one(q.select(Book.title)), "second")
                async with db.transaction() as tx:
                    assert_eq(await tx.fetch_one(q.select(Book.title)), "third")


@test(mark="medium")
async def wal_without_sidecars_never_falls_back_to_immutable() -> None:
    """A locked WAL directory can fail even though a DELETE database is readable."""
    with TemporaryDirectory() as root:
        directory = Path(root)
        path = directory / "book.db"
        _seed(path)
        with closing(sqlite3.connect(path)) as writer:
            writer.execute("PRAGMA journal_mode=WAL").close()
        assert_eq(await asyncio.to_thread(lambda: list(directory.iterdir())), [path])
        before = path.read_bytes()
        config = q.ReadOnlyConfig(database=path)
        if os.name == "posix" and os.geteuid() != 0:
            await asyncio.to_thread(directory.chmod, 0o500)
            try:
                with assert_raises(q.DatabaseRuntimeError):
                    async with (
                        await q.Database.initialize(config) as db,
                        db.transaction() as tx,
                    ):
                        await tx.fetch_one(q.select(Book.title))
            finally:
                await asyncio.to_thread(directory.chmod, 0o700)
        async with await q.Database.initialize(config) as db, db.transaction() as tx:
            assert_eq(
                await tx.fetch_one(q.raw("PRAGMA journal_mode")),
                {"journal_mode": "wal"},
            )
            assert_eq(await tx.fetch_one(q.select(Book.title)), "first")
        assert_eq(path.read_bytes(), before)
