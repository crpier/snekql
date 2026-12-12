"""Physical opening: setup cost, proof of settings and cancellation (#637)."""

import asyncio
import sqlite3
import threading
from functools import partial
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

import aiosqlite
from anyio import fail_after
from snektest import Param, assert_eq, assert_raises, test

from snekql import sqlite


@test(mark="medium")
async def file_open_keeps_all_sql_without_per_cursor_queue_calls() -> None:
    statements: list[str] = []
    dispatches = 0
    execute = aiosqlite.Connection._execute

    async def counted(self: aiosqlite.Connection, *args: Any, **kwargs: Any) -> object:
        nonlocal dispatches
        dispatches += 1
        return await execute(self, *args, **kwargs)

    class Traced(sqlite3.Connection):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.set_trace_callback(statements.append)

    with (
        TemporaryDirectory() as directory,
        patch.object(sqlite3, "connect", partial(sqlite3.connect, factory=Traced)),
        patch.object(aiosqlite.Connection, "_execute", counted),
    ):
        async with await sqlite.Database.initialize(
            database=Path(directory) / "app.db"
        ):
            assert_eq(
                statements,
                [
                    "SELECT 1",
                    "PRAGMA journal_mode = WAL",
                    "PRAGMA journal_mode",
                    "PRAGMA synchronous = NORMAL",
                    "PRAGMA synchronous",
                    "PRAGMA foreign_keys = ON",
                    "PRAGMA foreign_keys",
                    "PRAGMA busy_timeout = 5000",
                    "PRAGMA busy_timeout",
                    "PRAGMA encoding",
                ],
            )
            if version("aiosqlite") == "0.22.1":
                assert_eq(dispatches, 1)


@test(
    [
        Param("connect", name="connect"),
        Param("SELECT 1", name="probe"),
        Param("PRAGMA encoding", name="verification"),
    ],
    mark="medium",
)
async def cancelled_initialization_closes_even_a_late_native_handle(stage: str) -> None:
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    closed = threading.Event()
    statements: list[str] = []

    def pause(point: str) -> None:
        if point == stage:
            loop.call_soon_threadsafe(started.set)
            if not release.wait(5):
                raise TimeoutError

    class Delayed(sqlite3.Connection):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            pause("connect")

        def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
            statements.append(sql)
            pause(sql)
            return super().execute(sql, parameters)

        def close(self) -> None:
            super().close()
            closed.set()

    with (
        TemporaryDirectory() as tmp,
        patch.object(sqlite3, "connect", partial(sqlite3.connect, factory=Delayed)),
    ):
        task = asyncio.create_task(
            sqlite.Database.initialize(database=Path(tmp) / "cancel.db")
        )
        try:
            with fail_after(2):
                await started.wait()
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
                await asyncio.sleep(0)
        finally:
            release.set()
        with fail_after(2), assert_raises(asyncio.CancelledError):
            await task
        assert closed.is_set()
        if stage != "PRAGMA encoding":
            assert "PRAGMA journal_mode = WAL" not in statements
