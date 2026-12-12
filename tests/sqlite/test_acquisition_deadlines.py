"""SQLite connection opening shares the transaction acquisition deadline."""

import asyncio
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import patch

import aiosqlite
from aiosqlite import Connection
from anyio import Event, TemporaryDirectory, fail_after, wait_all_tasks_blocked
from snektest import Param, assert_eq, assert_raises, test

from snekql import sqlite


@contextmanager
def _stalled_open(stalled_sql: str) -> Iterator[Event]:
    """Block real worker SQL, regardless of how the driver queues it."""
    started = Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    class Paused(sqlite3.Connection):
        def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
            if sql == stalled_sql:
                loop.call_soon_threadsafe(started.set)
                if not release.wait(5):
                    raise TimeoutError
            return super().execute(sql, parameters)

    with patch.object(sqlite3, "connect", partial(sqlite3.connect, factory=Paused)):
        try:
            yield started
        finally:
            release.set()


@test(
    [
        Param(value="SELECT 1", name="connectivity"),
        Param(value="PRAGMA journal_mode = WAL", name="settings"),
    ],
    mark="medium",
)
async def lazy_open_obeys_acquisition_deadline(stalled_sql: str) -> None:
    """A stalled connectivity probe times out without leaking admission capacity."""
    async with (
        TemporaryDirectory() as directory,
        await sqlite.Database.initialize(
            database=Path(directory) / "deadline.db", pool_size=2
        ) as database,
        database.transaction(),
    ):
        with _stalled_open(stalled_sql) as started, fail_after(1):
            with assert_raises(sqlite.PoolTimeoutError):
                async with database.transaction(timeout=0.05):
                    pass
            assert started.is_set()
            assert_eq(database.pool_stats().occupied, 2)
        with fail_after(1):
            async with database.transaction():
                pass


@test(mark="medium")
async def failed_cleanup_of_a_stalled_open_is_retried_at_shutdown() -> None:
    rejected: list[Connection] = []
    failed = Event()

    async def fail_close(connection: Connection) -> None:
        rejected.append(connection)
        failed.set()
        raise aiosqlite.OperationalError

    async with TemporaryDirectory() as directory:
        database = await sqlite.Database.initialize(
            database=Path(directory) / "retry.db", pool_size=2
        )
        try:
            async with database.transaction():
                with (
                    _stalled_open("SELECT 1"),
                    patch.object(Connection, "close", fail_close),
                ):
                    with assert_raises(sqlite.PoolTimeoutError):
                        async with database.transaction(timeout=0.05):
                            pass
                    with fail_after(2):
                        await failed.wait()
                        await wait_all_tasks_blocked()
                        assert_eq(database.pool_stats().occupied, 1)
                with assert_raises(sqlite.DatabaseClosingError):
                    database.transaction()
            await database.close()
            assert_eq(len(rejected), 1)
            with assert_raises(ValueError):
                await rejected[0].execute("SELECT 1")
        finally:
            await database.close()
            for handle in rejected:
                await handle.close()


@test(mark="medium")
async def timed_out_open_retains_capacity_until_cleanup_finishes() -> None:
    """Slow physical close cannot delay the caller or allow extra pool connections."""
    original_close = Connection.close
    close_started = Event()
    allow_close = Event()
    timed_out = Event()

    async def slow_close(connection: Connection) -> None:
        close_started.set()
        try:
            await allow_close.wait()
        finally:
            await original_close(connection)

    async with (
        TemporaryDirectory() as directory,
        await sqlite.Database.initialize(
            database=Path(directory) / "deadline.db", pool_size=2
        ) as database,
        database.transaction(),
    ):

        async def acquire_connection() -> None:
            with assert_raises(sqlite.PoolTimeoutError):
                async with database.transaction(timeout=0.05):
                    pass
            timed_out.set()

        with _stalled_open("SELECT 1"), patch.object(Connection, "close", slow_close):
            pending = asyncio.create_task(acquire_connection())
            try:
                with fail_after(1):
                    await close_started.wait()
                    await timed_out.wait()
                with assert_raises(sqlite.PoolTimeoutError):
                    async with database.transaction(timeout=0.05):
                        pass
            finally:
                allow_close.set()
                await pending
        with fail_after(1):
            async with database.transaction():
                pass


@test(
    [Param("installed", name="installed"), Param("fallback", name="fallback")],
    mark="medium",
)
async def native_cancellation_during_open_recovers_capacity(driver: str) -> None:
    """Cancelling the caller reaps its opening connection without stranding a slot."""
    async with (
        TemporaryDirectory() as directory,
        await sqlite.Database.initialize(
            database=Path(directory) / "deadline.db", pool_size=2
        ) as database,
        database.transaction(),
    ):

        async def acquire_connection() -> None:
            async with database.transaction():
                pass

        version = "999.0.0" if driver == "fallback" else aiosqlite.__version__
        with (
            patch.object(aiosqlite, "__version__", version),
            _stalled_open("SELECT 1") as started,
        ):
            pending = asyncio.create_task(acquire_connection())
            try:
                with fail_after(1):
                    await started.wait()
            finally:
                pending.cancel()
                with assert_raises(asyncio.CancelledError):
                    await pending
            assert_eq(database.pool_stats().occupied, 2)
        with fail_after(1):
            async with database.transaction():
                pass
