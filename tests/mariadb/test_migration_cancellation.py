"""Released MariaDB migrations preserve cancellation with uncertain lock state."""

import asyncio
from dataclasses import replace

from anyio import fail_after
from snektest import assert_eq, assert_raises, load_fixture, test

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
