"""Disposable native fixtures: preflight observes, ordinary transactions execute."""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import aiomysql
from snektest import assert_eq, assert_raises, test

from research.candidate_lab_643 import explicit_sql, preflight, template_sql, visits
from research.candidate_lab_643.core import (
    Dialect,
    QueryContractError,
    Read,
    Row,
    Write,
    raw_read,
)
from research.candidate_lab_643.preflight import Prepared, sqlite_fixture_probe
from research.candidate_lab_643.runner import fetch_mariadb, fetch_sqlite
from snekql import mariadb, sqlite
from snekql.testing.mariadb import temporary_mariadb_server

_FIXTURE = {
    "001_probe_queue": """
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
                                 (8, 3, 'queued', 3, 5), (9, 1, 'queued', 70, 5);
    """
}
_TABLES = ("reviewer", "visit")
_OPTIONS = visits.QueueFilter(8, "queued", (1, None))


def _queue_dispatches(dialect: Dialect) -> tuple[Read[visits.VisitSummary], ...]:
    return tuple(
        author(dialect, _OPTIONS)
        for author in (visits.build_queue, visits.check_queue, explicit_sql.queue)
    )


def _update_dispatches(dialect: Dialect) -> tuple[Write, ...]:
    change = visits.PriorityChange(8, 1, 9)
    updates = tuple(
        author(dialect, change)
        for author in (
            visits.build_change,
            visits.check_change,
            explicit_sql.change_priority,
        )
    )
    assert all(
        (write.sql, write.params) == (updates[0].sql, updates[0].params)
        for write in updates
    )
    return updates


async def _prepare_updates(probe: preflight.FixtureProbe, method: str) -> None:
    for update in _update_dispatches(probe.dialect):
        observed = await probe.check(update)
        assert isinstance(observed, Prepared), observed
        assert_eq(observed.method, method)
        assert observed.catalog.column("reviewer", "display_name") is not None


async def _same_observation(probe: preflight.FixtureProbe) -> Prepared:
    queries = _queue_dispatches(probe.dialect)
    expected = (queries[0].sql, queries[0].params)
    snapshots: list[Prepared] = []
    for query in queries:
        assert_eq((query.sql, query.params), expected)
        observed = await probe.check(query)
        assert isinstance(observed, Prepared), observed
        snapshots.append(observed)
    assert all(result.catalog == snapshots[0].catalog for result in snapshots)
    return snapshots[0]


async def _negative_preparations(probe: preflight.FixtureProbe) -> None:
    dialect = probe.dialect
    marker = dialect.marker
    secret = "private'; quote"
    successful = await probe.check(
        raw_read(dialect, "SELECT " + marker + " AS value", (secret,), lambda row: row)
    )
    assert isinstance(successful, Prepared), successful
    for sql, location in (
        ("SELECT " + marker + ", " + marker, "binding"),
        ("SELECT " + marker + " +", "native.syntax"),
    ):
        refused = await probe.check(raw_read(dialect, sql, (secret,), lambda row: row))
        assert isinstance(refused, preflight.Finding), refused
        assert_eq((refused.kind, refused.location), ("invalid", location))
        assert secret not in repr(refused)
    unverified = await probe.check(
        raw_read(dialect, "SELECT 1; SELECT 2", (), lambda row: row)
    )
    assert isinstance(unverified, preflight.Finding), unverified
    assert_eq((unverified.kind, unverified.location), ("unverified", "admission"))


async def _schema_evolution(
    probe: preflight.FixtureProbe,
    migrate: Callable[[dict[str, str]], Awaitable[object]],
) -> None:
    original = await _same_observation(probe)
    expected = preflight.ColumnObservation(
        "reviewer", "display_name", "varchar(80)", False
    )
    assert original.catalog.compare(expected) is None
    query = _queue_dispatches(probe.dialect)[0]
    assert await probe.check_current(original, query) is None
    changed = replace(query, params=(8, "different status", 1))
    stale = await probe.check_current(original, changed)
    assert isinstance(stale, preflight.Finding), stale
    assert_eq((stale.kind, stale.location), ("stale", "evidence.statement"))

    renamed = _FIXTURE | {
        "002_rename_reviewer_name": "ALTER TABLE reviewer RENAME COLUMN display_name TO previous_name;"
    }
    await migrate(renamed)
    stale = await probe.check_current(original, query)
    assert isinstance(stale, preflight.Finding), stale
    assert_eq((stale.kind, stale.location), ("stale", "evidence.catalog"))
    removed = await probe.catalog()
    assert isinstance(removed, preflight.Catalog), removed
    assert removed.column("reviewer", "display_name") is None
    assert removed.column("reviewer", "previous_name") is not None
    for still_declared in _queue_dispatches(probe.dialect):
        assert_eq(
            (still_declared.sql, still_declared.params), (query.sql, query.params)
        )
        invalid = await probe.check(still_declared)
        assert isinstance(invalid, preflight.Finding), invalid
        assert_eq((invalid.kind, invalid.location), ("invalid", "native.name"))

    await migrate(
        renamed
        | {
            "003_replace_with_blob": "ALTER TABLE reviewer ADD COLUMN display_name BLOB;"
        }
    )
    compiled = await probe.check(query)
    assert isinstance(compiled, Prepared), compiled
    assert_eq(
        compiled.catalog.column("reviewer", "display_name"),
        preflight.ColumnObservation("reviewer", "display_name", "blob", True),
    )
    mismatch = compiled.catalog.compare(expected)
    assert isinstance(mismatch, preflight.Finding), mismatch
    assert_eq((mismatch.kind, mismatch.location), ("invalid", "catalog.shape"))


@test()
async def sqlite_fixture_separates_stale_invalid_and_catalog_mismatch() -> None:
    with TemporaryDirectory(prefix="probe-643-") as temporary:
        path = Path(temporary) / "preflight.sqlite3"
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_FIXTURE)
            async with sqlite_fixture_probe(path, _TABLES) as probe:
                await _schema_evolution(probe, db.migrate)


@test()
async def sqlite_compiles_exact_scoped_update_without_changing_rows() -> None:
    with TemporaryDirectory(prefix="probe-643-") as temporary:
        path = Path(temporary) / "preflight.sqlite3"
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_FIXTURE)
            async with sqlite_fixture_probe(path, _TABLES) as probe:
                await _prepare_updates(probe, "sqlite-explain")
                await _same_observation(probe)
                await _negative_preparations(probe)
                overflow = await probe.check(
                    raw_read(
                        Dialect.SQLITE, "SELECT ? AS value", (2**80,), lambda row: row
                    )
                )
                assert isinstance(overflow, preflight.Finding), overflow
                assert_eq((overflow.kind, overflow.location), ("invalid", "binding"))
            async with db.transaction() as tx:
                assert_eq(
                    await fetch_sqlite(
                        tx,
                        explicit_sql.queue(
                            Dialect.SQLITE, visits.QueueFilter(8, priorities=(9,))
                        ),
                    ),
                    [],
                )
                assert_eq(
                    await fetch_sqlite(
                        tx,
                        explicit_sql.queue(
                            Dialect.SQLITE, visits.QueueFilter(8, priorities=(1,))
                        ),
                    ),
                    [visits.VisitSummary(1, "Ann's desk")],
                )


async def _report_preflight(
    probe: preflight.FixtureProbe,
) -> Read[explicit_sql.VisitLoad]:
    site, status = 8, "queued"
    template = (
        t"WITH scoped AS (SELECT site_id, reviewer_id, priority FROM visit WHERE site_id = {site} AND status = {status}) "
        t"SELECT r.display_name AS reviewer, COUNT(*) AS visit_count, SUM(v.priority) AS priority_sum "
        t"FROM scoped v LEFT JOIN reviewer r ON v.site_id = r.site_id AND v.reviewer_id = r.reviewer_id "
        t"GROUP BY r.reviewer_id, r.display_name ORDER BY r.reviewer_id ASC"
    )
    with assert_raises(QueryContractError) as caught:
        template_sql.check_select(probe.dialect, visits.MAPPING, template)
    assert_eq(
        (caught.exception.kind, caught.exception.location),
        ("unsupported", "SELECT skeleton"),
    )
    assert caught.exception.span is not None
    report = explicit_sql.queue_load(probe.dialect, site, status)
    assert_eq(
        (
            probe.dialect.marker.join(template.strings),
            tuple(hole.value for hole in template.interpolations),
        ),
        (report.sql, report.params),
    )
    observed = await probe.check(report)
    assert isinstance(observed, Prepared), observed
    # The catalog describes a base column, not OUTER JOIN or SUM result nullability.
    reviewer = observed.catalog.column("reviewer", "display_name")
    assert reviewer is not None and not reviewer.catalog_nullable
    return report


def _structural(report: Read[explicit_sql.VisitLoad]) -> Read[Row]:
    return Read(report.dialect, report.sql, report.params, lambda row: row)


@test()
async def native_sqlite_prepares_aggregate_report_outside_the_template_grammar() -> (
    None
):
    with TemporaryDirectory(prefix="probe-643-") as temporary:
        path = Path(temporary) / "preflight.sqlite3"
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_FIXTURE)
            async with sqlite_fixture_probe(path, _TABLES) as probe:
                report = await _report_preflight(probe)
                original = await probe.check(report)
                assert isinstance(original, Prepared), original
                async with db.transaction() as tx:
                    raw_rows = await fetch_sqlite(tx, _structural(report))
                    assert type(raw_rows[1]["priority_sum"]) is int
                    assert_eq(
                        await fetch_sqlite(tx, report),
                        [
                            explicit_sql.VisitLoad(None, 1, None),
                            explicit_sql.VisitLoad("Ann's desk", 2, 4),
                        ],
                    )

                await db.migrate(
                    _FIXTURE
                    | {
                        "002_legacy_value": "UPDATE visit SET priority = 1.5 WHERE site_id = 8 AND visit_id = 1;"
                    }
                )
                assert await probe.check_current(original, report) is None
                newer = await probe.check(report)
                assert isinstance(newer, Prepared), newer
                async with db.transaction() as tx:
                    raw_rows = await fetch_sqlite(tx, _structural(report))
                    assert type(raw_rows[1]["priority_sum"]) is float
                    with assert_raises(QueryContractError) as caught:
                        await fetch_sqlite(tx, report)
                    assert_eq(
                        (caught.exception.kind, caught.exception.location),
                        ("runtime", "result.priority_sum"),
                    )


@test(mark="slow")
async def mariadb_does_not_confuse_server_placeholders_with_text_dispatch() -> None:
    dialect = Dialect.MARIADB
    bare = raw_read(dialect, "SELECT ? AS value", (), lambda row: row)
    secret = "private'? value"
    mixed_secret = "private mixed value"
    mixed = raw_read(
        dialect, "SELECT ? AS value, %s AS other", (mixed_secret,), lambda row: row
    )
    bound = raw_read(dialect, "SELECT %s AS value", (secret,), lambda row: row)
    literal = raw_read(
        dialect, "SELECT 'is this a slot?' AS value", (), lambda row: row
    )
    with TemporaryDirectory(prefix="probe-643-") as temporary:
        async with (
            temporary_mariadb_server(
                runtime_base_directory=Path(temporary), transports={"unix_socket"}
            ) as server,
            await mariadb.Database.initialize(server.config(pool_size=1)) as db,
        ):
            # Native compilation control only: PREPARE treats the fixed SQL as
            # a server-side bind template. Do not execute the prepared statement.
            assert server.socket_path is not None
            async with (
                aiomysql.connect(
                    unix_socket=str(server.socket_path),
                    user=server.user,
                    password=server.password,
                    db=server.database,
                    charset="utf8mb4",
                    autocommit=True,
                ) as connection,
                connection.cursor() as cursor,
            ):
                await cursor.execute("PREPARE marker_control FROM %s", (bare.sql,))
                await cursor.execute("DEALLOCATE PREPARE marker_control")

            # Separate ordinary transactions execute only these benign test constants.
            for query in (bare, mixed):
                with assert_raises(mariadb.ExecutionError) as caught:
                    async with db.transaction() as tx:
                        await fetch_mariadb(tx, query)
                assert caught.exception.failure is not None
                assert_eq(caught.exception.failure.code, 1064)
            async with db.transaction() as tx:
                assert_eq(await fetch_mariadb(tx, bound), [{"value": secret}])
                assert_eq(
                    await fetch_mariadb(tx, literal), [{"value": "is this a slot?"}]
                )

            async with preflight.mariadb_fixture_probe(server, ()) as probe:
                for query in (bare, mixed, bound, literal):
                    refused = await probe.check(query)
                    assert isinstance(refused, preflight.Finding), refused
                    assert_eq(
                        (refused.kind, refused.location),
                        ("unverified", "binding.marker"),
                    )
                    assert refused.native_code is None
                    for description in (repr(refused), str(refused)):
                        assert all(
                            text not in description
                            for text in (secret, mixed_secret, query.sql)
                        )


@test(mark="slow")
async def mariadb_prepares_driver_rendered_update_without_changing_rows() -> None:
    with TemporaryDirectory(prefix="probe-643-") as temporary:
        async with (
            temporary_mariadb_server(
                runtime_base_directory=Path(temporary), transports={"unix_socket"}
            ) as server,
            await mariadb.Database.initialize(server.config(pool_size=1)) as db,
        ):
            await db.migrate(_FIXTURE)
            update = _update_dispatches(Dialect.MARIADB)[0]
            async with preflight.mariadb_fixture_probe(server, _TABLES) as readonly:
                await _same_observation(readonly)
                await _negative_preparations(readonly)
                blocked = await readonly.check(update)
                assert isinstance(blocked, preflight.Finding), blocked
                assert_eq(
                    (blocked.kind, blocked.location, blocked.native_code),
                    ("unverified", "native.policy", 1792),
                )
            async with preflight.mariadb_fixture_probe(
                server, _TABLES, write_preparation=True
            ) as probe:
                await _prepare_updates(probe, "mariadb-prepare")
            async with db.transaction() as tx:
                assert_eq(
                    await fetch_mariadb(
                        tx,
                        explicit_sql.queue(
                            Dialect.MARIADB, visits.QueueFilter(8, priorities=(9,))
                        ),
                    ),
                    [],
                )
                assert_eq(
                    await fetch_mariadb(
                        tx,
                        explicit_sql.queue(
                            Dialect.MARIADB, visits.QueueFilter(8, priorities=(1,))
                        ),
                    ),
                    [visits.VisitSummary(1, "Ann's desk")],
                )
            async with preflight.mariadb_fixture_probe(server, _TABLES) as probe:
                report = await _report_preflight(probe)
                async with db.transaction() as tx:
                    raw_rows = await fetch_mariadb(tx, _structural(report))
                    assert type(raw_rows[1]["priority_sum"]) is Decimal
                    assert_eq(
                        await fetch_mariadb(tx, report),
                        [
                            explicit_sql.VisitLoad(None, 1, None),
                            explicit_sql.VisitLoad("Ann's desk", 2, 4),
                        ],
                    )
                await _schema_evolution(probe, db.migrate)
