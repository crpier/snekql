"""Result-contract checks on native fixtures before any application SELECT runs."""

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import assert_type

from snektest import assert_eq, assert_raises, test

from research.candidate_lab_643.core import (
    Dialect,
    IssueKind,
    QueryContractError,
    Read,
    Row,
    raw_read,
)
from research.candidate_lab_643.preflight import (
    Finding,
    FixtureProbe,
    Prepared,
    mariadb_fixture_probe,
    sqlite_fixture_probe,
)
from research.candidate_lab_643.result_preflight import ResultCheck, check_result
from research.candidate_lab_643.runner import fetch_mariadb, fetch_sqlite
from snekql import mariadb, sqlite
from snekql.testing.mariadb import temporary_mariadb_server

_MIGRATIONS = {
    "001_measurements": """
    CREATE TABLE calibration (
        id BIGINT NOT NULL PRIMARY KEY,
        caption VARCHAR(40) NOT NULL,
        memo VARCHAR(40)
    );
    CREATE TABLE instrument (
        id BIGINT NOT NULL PRIMARY KEY,
        reading BIGINT NOT NULL,
        coefficient DECIMAL(6,2) NOT NULL,
        calibration_id BIGINT,
        FOREIGN KEY (calibration_id) REFERENCES calibration(id)
    );
    INSERT INTO calibration VALUES (5, 'bench reference', 'lab note'), (6, 'field reference', NULL);
    INSERT INTO instrument VALUES (1, 21, 1.25, 5), (2, 55, 2.50, NULL), (3, 73, 3.75, 6);
"""
}
_TABLES = ("calibration", "instrument")
_REPORT = (
    "SELECT i.reading AS reading, c.caption AS calibration "
    "FROM instrument i LEFT JOIN calibration c ON i.calibration_id = c.id"
)


@dataclass(frozen=True)
class InstrumentCard:
    reading: int
    calibration: str | None


@dataclass(frozen=True)
class StrictCard:
    reading: int
    calibration: str


def _not_called(_row: Row) -> Row:
    msg = "Preflight must not decode a row."
    raise AssertionError(msg)


def _decode_card(row: Row) -> InstrumentCard:
    reading, caption = row["reading"], row["calibration"]
    if type(reading) is not int:
        raise QueryContractError(
            IssueKind.RUNTIME,
            "result.reading",
            "an exact integer",
            "Check the stored value and driver representation.",
        )
    if caption is not None and type(caption) is not str:
        raise QueryContractError(
            IssueKind.RUNTIME,
            "result.calibration",
            "text or NULL",
            "Check the stored value and driver representation.",
        )
    return InstrumentCard(reading, caption)


@test()
async def sqlite_nonnull_catalog_does_not_discharge_left_join_nullability() -> None:
    with TemporaryDirectory(prefix="result-643-") as temporary:
        path = Path(temporary) / "fixture.sqlite3"
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_MIGRATIONS)
            query = raw_read(Dialect.SQLITE, _REPORT, (), _not_called)
            async with sqlite_fixture_probe(path, _TABLES) as probe:
                observed = await check_result(probe, query, InstrumentCard)
                assert isinstance(observed, ResultCheck), observed
                assert_eq(observed.kind, "supported")
                optional = observed.facts[1]
                assert optional.column is not None
                assert not optional.column.catalog_nullable
                assert_eq(optional.null_evidence, "possible.left_join")
                assert_eq(
                    (optional.category, optional.category_basis),
                    ("str", "sqlite.declaration"),
                )

                strict = await check_result(
                    probe, query, StrictCard, prepared=observed.native
                )
                assert isinstance(strict, ResultCheck), strict
                assert_eq(strict.kind, "unknown")
                assert_eq(
                    [(f.kind, f.code, f.location) for f in strict.findings],
                    [("unknown", "result.nullability", "projection[2]")],
                )
                repair = strict.findings[0]
                assert (
                    repair.span is not None
                    and _REPORT[slice(*repair.span)] == "c.caption AS calibration"
                )
                assert "IS NOT NULL" in repair.repair
            async with db.transaction() as tx:
                rows = assert_type(
                    await fetch_sqlite(
                        tx, raw_read(Dialect.SQLITE, _REPORT, (), _decode_card)
                    ),
                    list[InstrumentCard],
                )
                assert_eq(
                    set(rows),
                    {
                        InstrumentCard(21, "bench reference"),
                        InstrumentCard(55, None),
                        InstrumentCard(73, "field reference"),
                    },
                )


@dataclass(frozen=True)
class FilteredCard:
    reading: int
    calibration: str
    memo: str


async def _filtered(probe: FixtureProbe) -> tuple[Read[Row], Read[Row]]:
    select = (
        "SELECT i.reading AS reading, c.caption AS calibration, c.memo AS memo "
        "FROM instrument i LEFT JOIN calibration c ON i.calibration_id = c.id "
    )
    marker = probe.dialect.marker
    report = raw_read(
        probe.dialect,
        select + "WHERE c.memo IS NOT NULL AND i.reading = " + marker,
        (21,),
        lambda row: row,
    )
    observed = await check_result(probe, report, FilteredCard)
    assert isinstance(observed, ResultCheck), observed
    assert_eq(observed.kind, "supported")
    assert_eq(
        [fact.null_evidence for fact in observed.facts],
        ["excluded.where", "excluded.catalog+presence", "excluded.where"],
    )
    memo = observed.facts[2].column
    assert memo is not None and memo.catalog_nullable

    weaker = raw_read(
        probe.dialect,
        select + "WHERE c.caption IS NOT NULL AND i.reading = " + marker,
        (73,),
        lambda row: row,
    )
    observed = await check_result(probe, weaker, FilteredCard)
    assert isinstance(observed, ResultCheck), observed
    assert_eq(
        (observed.kind, observed.facts[2].null_evidence),
        ("unknown", "possible.catalog"),
    )
    assert_eq(
        [(f.code, f.location) for f in observed.findings],
        [("result.nullability", "projection[3]")],
    )
    return report, weaker


@test()
async def sqlite_explicit_filter_can_exclude_catalog_and_outer_join_nulls() -> None:
    with TemporaryDirectory(prefix="result-643-") as temporary:
        path = Path(temporary) / "fixture.sqlite3"
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_MIGRATIONS)
            async with sqlite_fixture_probe(path, _TABLES) as probe:
                filtered, weaker = await _filtered(probe)
            async with db.transaction() as tx:
                assert_eq(
                    await fetch_sqlite(tx, filtered),
                    [
                        {
                            "reading": 21,
                            "calibration": "bench reference",
                            "memo": "lab note",
                        }
                    ],
                )
                assert_eq(
                    await fetch_sqlite(tx, weaker),
                    [{"reading": 73, "calibration": "field reference", "memo": None}],
                )


@dataclass(frozen=True)
class Reading:
    reading: int


@test()
async def sqlite_does_not_infer_category_or_nulls_from_an_aggregate_alias() -> None:
    with TemporaryDirectory(prefix="result-643-") as temporary:
        path = Path(temporary) / "fixture.sqlite3"
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_MIGRATIONS)
            query = raw_read(
                Dialect.SQLITE,
                "SELECT MAX(i.reading) AS reading FROM instrument i",
                (),
                lambda row: row,
            )
            async with sqlite_fixture_probe(path, _TABLES) as probe:
                observed = await check_result(probe, query, Reading)
                assert isinstance(observed, ResultCheck), observed
                assert isinstance(observed.native, Prepared)
                assert_eq(observed.kind, "unknown")
                assert_eq(
                    [(f.label, f.category, f.null_evidence) for f in observed.facts],
                    [("reading", None, "unknown")],
                )
                assert_eq(
                    [(f.kind, f.code) for f in observed.findings],
                    [("unknown", "result.category"), ("unknown", "result.nullability")],
                )


@dataclass(frozen=True)
class Aggregate:
    raw_reading: int
    reading: int


@test()
async def sqlite_aggregate_can_null_extend_an_adjacent_direct_projection() -> None:
    with TemporaryDirectory(prefix="result-643-") as temporary:
        path = Path(temporary) / "fixture.sqlite3"
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_MIGRATIONS)
            query = raw_read(
                Dialect.SQLITE,
                "SELECT i.reading AS raw_reading, MAX(i.reading) AS reading FROM instrument i WHERE i.reading = ?",
                (1000,),
                lambda row: row,
            )
            async with sqlite_fixture_probe(path, _TABLES) as probe:
                observed = await check_result(probe, query, Aggregate)
                assert isinstance(observed, ResultCheck), observed
                assert_eq(observed.kind, "unknown")
                assert_eq(
                    [fact.null_evidence for fact in observed.facts],
                    ["unknown", "unknown"],
                )
                assert observed.facts[0].column is not None
                assert not observed.facts[0].column.catalog_nullable
            async with db.transaction() as tx:
                assert_eq(
                    await fetch_sqlite(tx, query),
                    [{"raw_reading": None, "reading": None}],
                )


@test()
async def sqlite_preparation_does_not_evaluate_an_overflowing_expression() -> None:
    with TemporaryDirectory(prefix="result-643-") as temporary:
        path = Path(temporary) / "fixture.sqlite3"
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_MIGRATIONS)
            async with db.transaction() as tx:
                await tx.execute(
                    sqlite.raw(
                        "UPDATE instrument SET reading = -9223372036854775808 WHERE id = 1"
                    )
                )
            query = raw_read(
                Dialect.SQLITE,
                "SELECT ABS(i.reading) AS reading FROM instrument i WHERE i.id = ?",
                (1,),
                lambda row: row,
            )
            async with sqlite_fixture_probe(path, _TABLES) as probe:
                observed = await check_result(probe, query, Reading)
                assert isinstance(observed, ResultCheck), observed
                assert_eq(observed.kind, "unknown")
                assert_eq(
                    [f.code for f in observed.findings],
                    ["result.category", "result.nullability"],
                )
            with assert_raises(sqlite.ExecutionError):
                async with db.transaction() as tx:
                    await fetch_sqlite(tx, query)


async def _labels_and_unknown_shape(probe: FixtureProbe) -> None:
    for sql, code, location in (
        (
            "SELECT i.reading AS reading, i.id AS reading FROM instrument i",
            "result.duplicate_label",
            "projection[2]",
        ),
        (
            "SELECT i.reading AS measurement FROM instrument i",
            "result.labels",
            "projection",
        ),
    ):
        observed = await check_result(
            probe, Read(probe.dialect, sql, (), _not_called), Reading
        )
        assert isinstance(observed, ResultCheck), observed
        assert_eq(observed.kind, "invalid")
        assert_eq([(f.code, f.location) for f in observed.findings], [(code, location)])
        span = observed.findings[0].span
        assert span is not None and " AS " in sql[slice(*span)]
    marker = probe.dialect.marker
    dispatch = raw_read(
        probe.dialect,
        "SELECT i.reading AS reading FROM instrument i WHERE i.reading IS NOT NULL OR i.id = "
        + marker,
        (1,),
        _not_called,
    )
    unsupported = await check_result(probe, dispatch, Reading)
    assert isinstance(unsupported, ResultCheck), unsupported
    assert_eq(
        (unsupported.kind, unsupported.facts, unsupported.findings[0].code),
        ("unknown", (), "result.shape"),
    )


@test()
async def sqlite_detects_label_mismatches_without_executing_a_select() -> None:
    with TemporaryDirectory(prefix="result-643-") as temporary:
        path = Path(temporary) / "fixture.sqlite3"
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_MIGRATIONS)
            async with sqlite_fixture_probe(path, _TABLES) as probe:
                await _labels_and_unknown_shape(probe)


@dataclass(frozen=True)
class Coefficient:
    coefficient: Decimal


async def _decimal(probe: FixtureProbe) -> ResultCheck:
    query = raw_read(
        probe.dialect,
        "SELECT i.coefficient AS coefficient FROM instrument i WHERE i.id = "
        + probe.dialect.marker,
        (1,),
        _not_called,
    )
    check = await check_result(probe, query, Coefficient)
    assert isinstance(check, ResultCheck), check
    return check


@test()
async def sqlite_declaration_match_does_not_validate_legacy_storage_or_decimal_conversion() -> (
    None
):
    with TemporaryDirectory(prefix="result-643-") as temporary:
        path = Path(temporary) / "fixture.sqlite3"
        dialect = Dialect.SQLITE
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_MIGRATIONS)
            typed = raw_read(dialect, _REPORT + " WHERE i.id = ?", (1,), _decode_card)
            async with sqlite_fixture_probe(path, _TABLES) as probe:
                decimal = await _decimal(probe)
                assert_eq((decimal.kind, decimal.facts[0].category), ("unknown", None))
                before = await check_result(probe, typed, InstrumentCard)
                assert isinstance(before, ResultCheck), before
                assert_eq(before.kind, "supported")
                async with db.transaction() as tx:
                    assert_eq(
                        await fetch_sqlite(tx, typed),
                        [InstrumentCard(21, "bench reference")],
                    )
                    await tx.execute(
                        sqlite.raw("UPDATE instrument SET reading = 1.25 WHERE id = 1")
                    )
                after = await check_result(probe, typed, InstrumentCard)
                assert isinstance(after, ResultCheck), after
                assert_eq((after.kind, after.facts), ("supported", before.facts))
            async with db.transaction() as tx:
                with assert_raises(QueryContractError) as caught:
                    await fetch_sqlite(tx, typed)
                assert_eq(
                    (caught.exception.kind, caught.exception.location),
                    ("runtime", "result.reading"),
                )
                assert "1.25" not in str(caught.exception)
                raw = raw_read(
                    dialect,
                    "SELECT i.coefficient AS coefficient FROM instrument i WHERE i.id = ?",
                    (1,),
                    lambda row: row,
                )
                actual = await fetch_sqlite(tx, raw)
                assert_eq(actual, [{"coefficient": 1.25}])
                assert type(actual[0]["coefficient"]) is float


@dataclass(frozen=True)
class WiderCard:
    reading: int | str
    calibration: str | None


@test(mark="slow")
async def mariadb_valid_preparation_can_contradict_typed_contract_after_schema_change() -> (
    None
):
    with TemporaryDirectory(prefix="result-643-") as temporary:
        dialect = Dialect.MARIADB
        async with (
            temporary_mariadb_server(
                runtime_base_directory=Path(temporary), transports={"unix_socket"}
            ) as server,
            await mariadb.Database.initialize(server.config(pool_size=1)) as db,
        ):
            await db.migrate(_MIGRATIONS)
            read = raw_read(dialect, _REPORT + " WHERE i.id = %s", (1,), _not_called)
            async with mariadb_fixture_probe(server, _TABLES) as probe:
                filtered, weaker = await _filtered(probe)
                await _labels_and_unknown_shape(probe)
                async with db.transaction() as tx:
                    assert_eq(
                        await fetch_mariadb(tx, filtered),
                        [
                            {
                                "reading": 21,
                                "calibration": "bench reference",
                                "memo": "lab note",
                            }
                        ],
                    )
                    assert_eq(
                        await fetch_mariadb(tx, weaker),
                        [
                            {
                                "reading": 73,
                                "calibration": "field reference",
                                "memo": None,
                            }
                        ],
                    )
                decimal = await _decimal(probe)
                assert_eq(
                    (
                        decimal.kind,
                        decimal.facts[0].category,
                        decimal.facts[0].category_basis,
                    ),
                    ("supported", "Decimal", "driver"),
                )
                before = await check_result(probe, read, InstrumentCard)
                assert isinstance(before, ResultCheck), before
                assert_eq(before.kind, "supported")
                assert_eq(before.facts[1].null_evidence, "possible.left_join")
                await db.migrate(
                    _MIGRATIONS
                    | {
                        "002_reading_as_text": "ALTER TABLE instrument MODIFY reading VARCHAR(30) NOT NULL;"
                    }
                )
                stale = await check_result(
                    probe, read, InstrumentCard, prepared=before.native
                )
                assert isinstance(stale, Finding), stale
                assert_eq((stale.kind, stale.location), ("stale", "evidence.catalog"))
                after = await check_result(probe, read, InstrumentCard)
                assert isinstance(after, ResultCheck), after
                assert_eq(after.kind, "invalid")
                assert_eq(
                    (after.facts[0].category, after.facts[0].category_basis),
                    ("str", "driver"),
                )
                assert_eq(
                    [(f.kind, f.code, f.location) for f in after.findings],
                    [("invalid", "result.category", "projection[1]")],
                )
                wider = await check_result(
                    probe, read, WiderCard, prepared=after.native
                )
                assert isinstance(wider, ResultCheck), wider
                assert_eq(wider.kind, "supported")
            async with db.transaction() as tx:
                untyped = raw_read(
                    dialect, _REPORT + " WHERE i.id = %s", (1,), lambda row: row
                )
                assert_eq(
                    await fetch_mariadb(tx, untyped),
                    [{"reading": "21", "calibration": "bench reference"}],
                )
                decimal_read = raw_read(
                    dialect,
                    "SELECT i.coefficient AS coefficient FROM instrument i WHERE i.id = %s",
                    (1,),
                    lambda row: row,
                )
                actual = await fetch_mariadb(tx, decimal_read)
                assert_eq(actual, [{"coefficient": Decimal("1.25")}])
                assert type(actual[0]["coefficient"]) is Decimal
