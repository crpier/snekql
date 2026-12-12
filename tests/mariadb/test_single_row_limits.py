"""Typed MariaDB cardinality reads need at most two rows from the server."""

from typing import ClassVar

from snektest import Param, assert_eq, assert_raises, load_fixture, test

from snekql import mariadb
from tests.helpers import initialized_database, provide_mariadb_server


@test(mark="slow")
async def cardinality_reads_bound_server_results_without_changing_query_identity() -> (
    None
):
    """Keep cardinality, pagination, and telemetry while reducing native buffering."""

    class Entry[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Entry[mariadb.Row]]]
        id: mariadb.Col[int] = mariadb.Integer(primary_key=True)

    events: list[mariadb.TelemetryEvent] = []
    server = await load_fixture(provide_mariadb_server())
    rows_sent = mariadb.raw("SHOW SESSION STATUS LIKE 'Rows_sent'")
    query = mariadb.select(Entry).order_by(Entry.id.asc())
    async with (
        await initialized_database(
            server.config(), models=[Entry], observer=events.append
        ) as database,
        database.transaction(isolation="read_committed") as tx,
    ):

        async def sent_count() -> int:
            value = (await tx.fetch_one(rows_sent))["Value"]
            assert isinstance(value, str)
            return int(value)

        await tx.execute(mariadb.insert_many(Entry, [Entry(id=i) for i in range(32)]))
        for selection in (query, query.offset(10), query.limit(16)):
            before = await sent_count()
            events.clear()
            with assert_raises(mariadb.MultipleResultsError):
                await tx.fetch_one(selection)
            fingerprints = [event.fingerprint for event in events]
            assert_eq(await sent_count() - before, 2)
            assert_eq(fingerprints, [selection.compile().fingerprint] * 4)

        before = await sent_count()
        with assert_raises(mariadb.MultipleResultsError):
            await tx.fetch_one_or_none(query.offset(2))
        assert_eq(await sent_count() - before, 2)

        assert_eq((await tx.fetch_one(query.limit(1).offset(10))).id, 10)
        assert_eq(await tx.fetch_one_or_none(query.limit(0)), None)
        assert_eq((await tx.fetch_one(query.offset(31))).id, 31)


@test([Param("one", name="one"), Param("optional", name="optional")], mark="slow")
async def serializable_cardinality_read_locks_all_matched_rows(method: str) -> None:
    """A plain SELECT can still be locking under native SERIALIZABLE isolation."""

    class Entry[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Entry[mariadb.Row]]]
        id: mariadb.Col[int] = mariadb.Integer(primary_key=True)

    server = await load_fixture(provide_mariadb_server())
    async with await initialized_database(
        server.config(pool_size=2), models=[Entry]
    ) as database:
        async with database.transaction() as tx:
            await tx.execute(
                mariadb.insert_many(Entry, [Entry(id=i) for i in range(1, 5)])
            )
        async with database.transaction(isolation="serializable") as reader:
            selection = (
                mariadb.select(Entry).where(Entry.id.gte(1)).order_by(Entry.id.asc())
            )
            with assert_raises(mariadb.MultipleResultsError):
                if method == "one":
                    await reader.fetch_one(selection)
                else:
                    await reader.fetch_one_or_none(selection)
            with assert_raises(mariadb.ExecutionError) as error:
                async with database.transaction(
                    isolation="read_committed"
                ) as contender:
                    await contender.fetch_one(
                        mariadb.select(Entry.id)
                        .where(Entry.id.eq(4))
                        .for_update(wait="nowait")
                    )
            failure = error.exception.failure
            assert_eq(failure.code if failure is not None else None, 1205)
