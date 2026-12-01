"""Released MariaDB migrations preserve cancellation with uncertain lock state."""

import asyncio
from dataclasses import replace

from anyio import fail_after
from snektest import Param, assert_eq, assert_raises, load_fixture, test

from snekql import mariadb
from tests.helpers import provide_mariadb_server


@test(mark="slow")
async def cancelling_a_blocked_migration_retires_its_session() -> None:
    """An interrupted wait remains cancellation and leaves the migration pending."""
    server = await load_fixture(provide_mariadb_server())
    initial = {
        "001": "CREATE TABLE audit_entry (id INT PRIMARY KEY, value INT) ENGINE=InnoDB",
        "002": "INSERT INTO audit_entry VALUES (1, 0)",
    }
    update = "UPDATE audit_entry SET value = 1 WHERE id = 1"
    migrations = {**initial, "003": update}
    active = mariadb.raw(
        "SELECT COUNT(*) AS active FROM information_schema.PROCESSLIST WHERE INFO = %s",
        params=(update,),
    )

    async with await mariadb.Database.initialize(
        replace(server.config(), pool_size=2)
    ) as database:
        await database.migrate(initial)
        async with database.transaction() as holder:
            await holder.fetch_one(
                mariadb.raw("SELECT value FROM audit_entry WHERE id = 1 FOR UPDATE")
            )
            task = asyncio.create_task(database.migrate(migrations))
            try:
                with fail_after(5):
                    while not (await holder.fetch_one(active))["active"]:  # noqa: ASYNC110 - observe the native statement, not a local event
                        await asyncio.sleep(0.01)
                    task.cancel()
                    with assert_raises(asyncio.CancelledError):
                        await task
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        assert_eq(database.pool_stats().discarded_connections, 1)
        assert_eq((await database.migration_status(migrations)).pending, ("003",))
        assert_eq((await database.migrate(migrations)).applied, ("003",))


@test([Param("status", name="status"), Param("verify", name="verify")], mark="slow")
async def cancelling_a_blocked_history_read_retires_its_session(method: str) -> None:
    """Driver cancellation during history inspection must reach the caller."""
    server = await load_fixture(provide_mariadb_server())
    migrations = {"001": "CREATE TABLE audit_entry (id INT PRIMARY KEY)"}
    active = mariadb.raw(
        "SELECT COUNT(*) AS active FROM information_schema.PROCESSLIST "
        "WHERE STATE = 'Waiting for table metadata lock' "
        "AND INFO LIKE '%snekql_migrations%'"
    )

    async with await mariadb.Database.initialize(
        server.config(pool_size=2)
    ) as database:
        await database.migrate(migrations)
        async with database.transaction() as holder:
            await holder.execute(mariadb.raw("LOCK TABLES snekql_migrations WRITE"))
            operation = (
                database.migration_status(migrations)
                if method == "status"
                else database.verify_migrations(migrations)
            )
            task = asyncio.create_task(operation)
            try:
                with fail_after(5):
                    while not (await holder.fetch_one(active))["active"]:  # noqa: ASYNC110 - observe the native query
                        await asyncio.sleep(0.01)
                    task.cancel()
                    with assert_raises(asyncio.CancelledError):
                        await task
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                await holder.execute(mariadb.raw("UNLOCK TABLES"))

        assert_eq(database.pool_stats().discarded_connections, 1)
        assert_eq((await database.migration_status(migrations)).applied, ("001",))
