"""Schema verification must settle a cancelled worker operation before reuse."""

import asyncio
from collections.abc import Iterable
from threading import Event as ThreadEvent
from typing import ClassVar
from unittest.mock import patch

from aiosqlite import Connection, Cursor
from anyio import Event, fail_after, wait_all_tasks_blocked
from snektest import assert_eq, assert_raises, test

from snekql import sqlite


@test(mark="medium")
async def cancelling_verification_with_begin_queued_preserves_the_database() -> None:
    """The next transaction does not inherit a late BEGIN on the same connection."""

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        value: sqlite.Col[int] = sqlite.Integer()

    on_worker = Event()
    begin_queued = Event()
    resume_worker = ThreadEvent()
    loop = asyncio.get_running_loop()
    original_execute = Connection.execute
    blocker: asyncio.Task[Cursor] | None = None

    def block_worker() -> int:
        loop.call_soon_threadsafe(on_worker.set)
        assert resume_worker.wait(timeout=5)
        return 1

    async def execute(
        connection: Connection,
        sql: str,
        params: Iterable[object] | None = None,
    ) -> Cursor:
        nonlocal blocker
        if sql == "BEGIN" and blocker is None:
            await connection.create_function("block_worker", 0, block_worker)

            async def block() -> Cursor:
                return await original_execute(connection, "SELECT block_worker()")

            blocker = asyncio.create_task(block())
            await on_worker.wait()
            begin_queued.set()
        return await original_execute(connection, sql, params)

    async with await sqlite.Database.initialize(database=":memory:") as database:
        await database.migrate({"001": sqlite.scaffold([Entry])})
        with patch.object(Connection, "execute", execute):
            verification = asyncio.create_task(database.verify([Entry]))
            try:
                with fail_after(5):
                    await begin_queued.wait()
                    verification.cancel()
                    await wait_all_tasks_blocked()
                    # Native cancellation during lease cleanup must not abandon it.
                    verification.cancel()
                    await wait_all_tasks_blocked()
            finally:
                resume_worker.set()
            with assert_raises(asyncio.CancelledError):
                await verification
            assert blocker is not None
            await (await blocker).close()

        async with database.transaction(timeout=1) as tx:
            assert_eq(await tx.fetch_all(sqlite.select(Entry.value)), [])
        assert_eq(database.pool_stats().discarded_connections, 0)
