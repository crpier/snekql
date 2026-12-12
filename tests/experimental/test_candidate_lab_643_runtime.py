"""The same application contract through real transaction and driver adapters."""

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from tempfile import TemporaryDirectory

from snektest import assert_eq, assert_raises, test

from research.candidate_lab_643 import builder, explicit_sql, template_sql
from research.candidate_lab_643.core import Dialect, QueryContractError, Read, Write
from research.candidate_lab_643.filters import Sort
from research.candidate_lab_643.runner import (
    execute_mariadb,
    execute_sqlite,
    fetch_mariadb,
    fetch_sqlite,
)
from research.candidate_lab_643.visits import PriorityChange, QueueFilter, VisitSummary
from snekql import mariadb, sqlite
from snekql.errors import ExecutionError
from snekql.testing.mariadb import temporary_mariadb_server

_MIGRATIONS = {
    "001_visit_queue": """
        CREATE TABLE reviewer (
            site_id BIGINT NOT NULL, reviewer_id BIGINT NOT NULL, display_name VARCHAR(80) NOT NULL,
            PRIMARY KEY (site_id, reviewer_id)
        );
        CREATE TABLE visit (
            site_id BIGINT NOT NULL, visit_id BIGINT NOT NULL, status VARCHAR(40) NOT NULL,
            priority BIGINT CHECK (priority >= 0), reviewer_id BIGINT,
            PRIMARY KEY (site_id, visit_id),
            FOREIGN KEY (site_id, reviewer_id) REFERENCES reviewer(site_id, reviewer_id)
        );
        INSERT INTO reviewer VALUES (8, 5, 'Ann''s desk'), (9, 5, 'Other desk');
        INSERT INTO visit VALUES (8, 1, 'queued', 1, 5), (8, 2, 'queued', NULL, NULL),
                                 (8, 3, 'paused', 7, 5), (9, 1, 'queued', 1, 5);
    """
}


type Queue = Callable[[Dialect, QueueFilter], Read[VisitSummary]]
type Change = Callable[[Dialect, PriorityChange], Write]


async def _exercise[Tx](
    dialect: Dialect,
    transaction: Callable[[], AbstractAsyncContextManager[Tx]],
    fetch: Callable[[Tx, Read[VisitSummary]], Awaitable[list[VisitSummary]]],
    execute: Callable[[Tx, Write], Awaitable[int]],
) -> None:
    authors: tuple[tuple[Queue, Change], ...] = (
        (builder.queue, builder.change_priority),
        (template_sql.queue, template_sql.change_priority),
        (explicit_sql.queue, explicit_sql.change_priority),
    )
    assigned, unassigned, other_site = (
        VisitSummary(1, "Ann's desk"),
        VisitSummary(2, None),
        VisitSummary(1, "Other desk"),
    )
    for queue, change in authors:
        async with transaction() as tx:
            filtered = queue(dialect, QueueFilter(8, "queued", (1, None), Sort.DESC))
            assert_eq(await fetch(tx, filtered), [unassigned, assigned])
            assert_eq(
                await fetch(tx, queue(dialect, QueueFilter(8))),
                [assigned, unassigned, VisitSummary(3, "Ann's desk")],
            )
            assert_eq(
                await fetch(tx, queue(dialect, QueueFilter(8, priorities=()))), []
            )
            assert_eq(
                await fetch(tx, queue(dialect, QueueFilter(8, priorities=(None,)))),
                [unassigned],
            )
            assert_eq(
                await fetch(tx, queue(dialect, QueueFilter(8, "queued' OR '1'='1"))), []
            )
        at_constraint = False
        with assert_raises(ExecutionError):
            async with transaction() as tx:
                assert_eq(
                    await execute(tx, change(dialect, PriorityChange(8, 1, 4))), 1
                )
                assert_eq(
                    await fetch(tx, queue(dialect, QueueFilter(8, priorities=(4,)))),
                    [assigned],
                )
                at_constraint = True
                await execute(
                    tx, change(dialect, PriorityChange(8, 2, -1))
                )  # DB CHECK, not compiler policy.
                at_constraint = False
        assert at_constraint
        async with transaction() as tx:
            assert_eq(
                await fetch(tx, queue(dialect, QueueFilter(8, priorities=(1,)))),
                [assigned],
            )
            assert_eq(
                await fetch(tx, queue(dialect, QueueFilter(8, priorities=(None,)))),
                [unassigned],
            )
            assert_eq(await execute(tx, change(dialect, PriorityChange(8, 1, 4))), 1)
        async with transaction() as tx:
            assert_eq(
                await fetch(tx, queue(dialect, QueueFilter(8, priorities=(4,)))),
                [assigned],
            )
            assert_eq(
                await fetch(tx, queue(dialect, QueueFilter(9, priorities=(1,)))),
                [other_site],
            )
            assert_eq(await execute(tx, change(dialect, PriorityChange(8, 1, 1))), 1)
    async with transaction() as tx:
        assert_eq(
            await fetch(tx, explicit_sql.queue_cte(dialect, 8)),
            [assigned, unassigned, VisitSummary(3, "Ann's desk")],
        )


@test()
async def real_sqlite_queue_reads_writes_and_rolls_back() -> None:
    with TemporaryDirectory(prefix="sqlite-643-") as temporary:
        path = Path(temporary) / "visits.sqlite3"
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_MIGRATIONS)
            await _exercise(
                Dialect.SQLITE, db.transaction, fetch_sqlite, execute_sqlite
            )


@test()
async def checked_projection_still_decodes_actual_legacy_storage() -> None:
    migration = _MIGRATIONS | {
        "002_legacy_blob": "UPDATE reviewer SET display_name = X'616C61726D' WHERE site_id = 8;"
    }
    async with await sqlite.Database.initialize(database=":memory:", pool_size=1) as db:
        await db.migrate(migration)
        options = QueueFilter(8, priorities=(1,))
        statement = template_sql.checked_queue(Dialect.SQLITE, options)
        async with db.transaction() as tx:
            assert_eq(
                await fetch_sqlite(tx, statement.structural),
                [{"visit_id": 1, "reviewer": b"alarm"}],
            )
            typed = (
                statement.into_summary(),
                builder.queue(Dialect.SQLITE, options),
                explicit_sql.queue(Dialect.SQLITE, options),
            )
            for query in typed:
                with assert_raises(QueryContractError) as caught:
                    await fetch_sqlite(tx, query)
                assert_eq(
                    (caught.exception.kind, caught.exception.location),
                    ("runtime", "result.reviewer"),
                )
                assert "alarm" not in str(caught.exception)


@test(mark="slow")
async def real_mariadb_queue_reads_writes_and_rolls_back() -> None:
    with TemporaryDirectory(prefix="maria-643-") as temporary:
        async with (
            temporary_mariadb_server(
                runtime_base_directory=Path(temporary), transports={"unix_socket"}
            ) as server,
            await mariadb.Database.initialize(server.config(pool_size=1)) as db,
        ):
            await db.migrate(_MIGRATIONS)
            await _exercise(
                Dialect.MARIADB, db.transaction, fetch_mariadb, execute_mariadb
            )
        assert server.socket_path is not None and not server.socket_path.exists()
    assert not server.data_directory.exists()
