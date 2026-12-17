"""Strict integer comparison on an independent, scoped parcel fixture."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

from snektest import assert_eq, assert_raises, test

from research.candidate_lab_643 import builder, template_sql
from research.candidate_lab_643.core import (
    Dialect,
    QueryContractError,
    Read,
    require_integer,
)
from research.candidate_lab_643.filters import Sort
from research.candidate_lab_643.mapping import (
    Field,
    QueryMapping,
    ResultContract,
    Table,
)
from research.candidate_lab_643.runner import fetch_mariadb, fetch_sqlite
from snekql import mariadb, sqlite
from snekql.testing.mariadb import temporary_mariadb_server

_PARCEL = Table(
    "parcel",
    "p",
    (
        Field("warehouse_id", "integer"),
        Field("parcel_id", "integer"),
        Field("weight_g", "integer", nullable=True),
        Field("label", "text"),
    ),
    read_scope=("warehouse_id",),
    write_scope=("warehouse_id", "parcel_id"),
    writable=("label",),
)
_MAPPING = QueryMapping(_PARCEL)
_ID = ResultContract(
    (Field("parcel_id", "integer"),),
    lambda row: require_integer(row["parcel_id"], "result.parcel_id"),
)
_FIXTURE = {
    "001_parcel": """
    CREATE TABLE parcel (
        warehouse_id BIGINT NOT NULL, parcel_id BIGINT NOT NULL,
        weight_g BIGINT, label VARCHAR(40) NOT NULL,
        PRIMARY KEY (warehouse_id, parcel_id)
    );
    INSERT INTO parcel VALUES (12, 1, 3, 'below'), (12, 2, 4, 'at bound'),
                              (12, 3, 8, 'above'), (12, 4, NULL, 'unweighed'),
                              (13, 5, 1, 'other warehouse');
"""
}


def _scoped_selection(warehouse: int) -> builder.Select:
    return builder.select(_MAPPING, parcel_id=_PARCEL.col("parcel_id")).where_eq(
        _PARCEL.col("warehouse_id"), warehouse
    )


def _range_reads(
    dialect: Dialect, warehouse: int, limit: int
) -> tuple[Read[int], Read[int]]:
    built = (
        _scoped_selection(warehouse)
        .where_lt(_PARCEL.col("weight_g"), limit)
        .order_by(_PARCEL.col("parcel_id"), Sort.ASC)
        .compile(dialect, _ID)
    )
    checked = template_sql.check_select(
        dialect,
        _MAPPING,
        t"SELECT p.parcel_id AS parcel_id FROM parcel p WHERE p.warehouse_id = {warehouse} "
        t"AND p.weight_g < {limit} ORDER BY p.parcel_id ASC",
    ).into(_ID)
    marker = dialect.marker
    expected = f"SELECT p.parcel_id AS parcel_id FROM parcel p WHERE p.warehouse_id = {marker} AND p.weight_g < {marker} ORDER BY p.parcel_id ASC"
    for query in (built, checked):
        assert_eq((query.sql, query.params), (expected, (warehouse, limit)))
    return built, checked


@test()
def range_bounds_refuse_null_coercions_and_text_columns() -> None:
    dialect = Dialect.SQLITE
    for bad in (None, True, 4.5, "4 private"):
        with assert_raises(QueryContractError) as built:
            _scoped_selection(12).where_lt(
                _PARCEL.col("weight_g"), cast("int", bad)
            ).compile(dialect, _ID)
        with assert_raises(QueryContractError) as checked:
            template_sql.check_select(
                dialect,
                _MAPPING,
                t"SELECT p.parcel_id AS parcel_id FROM parcel p WHERE p.warehouse_id = {12} AND p.weight_g < {bad}",
            )
        for error in (built.exception, checked.exception):
            assert_eq(
                (error.kind, error.location, error.expectation),
                ("invalid", "range", "a non-null integer bound"),
            )
            assert "4 private" not in str(error)
        assert checked.exception.span is not None

    with assert_raises(QueryContractError) as built_text:
        _scoped_selection(12).where_lt(_PARCEL.col("label"), 4).compile(dialect, _ID)
    with assert_raises(QueryContractError) as checked_text:
        template_sql.check_select(
            dialect,
            _MAPPING,
            t"SELECT p.parcel_id AS parcel_id FROM parcel p WHERE p.warehouse_id = {12} AND p.label < {4}",
        )
    for error in (built_text.exception, checked_text.exception):
        assert_eq(
            (error.kind, error.location, error.expectation),
            ("invalid", "range", "a declared integer field"),
        )


@test()
def range_is_not_a_read_or_write_scope_guard() -> None:
    dialect = Dialect.SQLITE
    with assert_raises(QueryContractError) as built:
        builder.select(_MAPPING, parcel_id=_PARCEL.col("parcel_id")).where_lt(
            _PARCEL.col("warehouse_id"), 13
        ).compile(dialect, _ID)
    with assert_raises(QueryContractError) as checked:
        template_sql.check_select(
            dialect,
            _MAPPING,
            t"SELECT p.parcel_id AS parcel_id FROM parcel p WHERE p.warehouse_id < {13}",
        )
    for error in (built.exception, checked.exception):
        assert_eq((error.kind, error.location), ("invalid", "read.scope"))
    with assert_raises(QueryContractError) as write:
        template_sql.check_update(
            dialect,
            _PARCEL,
            t"UPDATE parcel SET label = {'new'} WHERE warehouse_id = {12} AND parcel_id < {2}",
        )
    assert_eq(
        (write.exception.kind, write.exception.location),
        ("unsupported", "UPDATE skeleton"),
    )


@test()
def checked_range_keeps_textual_bind_order_across_nullable_membership() -> None:
    checked = template_sql.check_select(
        Dialect.MARIADB,
        _MAPPING,
        t"SELECT p.parcel_id AS parcel_id FROM parcel p WHERE p.weight_g < {9} "
        t"AND (p.weight_g IN ({(3, 8)}) OR p.weight_g IS NULL) AND p.warehouse_id = {12} AND p.weight_g < {4}",
    )
    assert_eq(
        checked.structural.sql,
        "SELECT p.parcel_id AS parcel_id FROM parcel p WHERE p.weight_g < %s "
        "AND (p.weight_g IN (%s, %s) OR p.weight_g IS NULL) AND p.warehouse_id = %s AND p.weight_g < %s",
    )
    assert_eq(checked.structural.params, (9, 3, 8, 12, 4))


@test()
async def sqlite_range_excludes_boundary_null_and_other_warehouse() -> None:
    with TemporaryDirectory(prefix="range-643-") as temporary:
        async with await sqlite.Database.initialize(
            database=Path(temporary) / "parcel.sqlite3", pool_size=1
        ) as db:
            await db.migrate(_FIXTURE)
            async with db.transaction() as tx:
                for query in _range_reads(Dialect.SQLITE, 12, 4):
                    assert_eq(await fetch_sqlite(tx, query), [1])
                for query in _range_reads(Dialect.SQLITE, 12, 3):
                    assert_eq(await fetch_sqlite(tx, query), [])


@test(mark="slow")
async def mariadb_range_excludes_boundary_null_and_other_warehouse() -> None:
    with TemporaryDirectory(prefix="range-643-") as temporary:
        async with (
            temporary_mariadb_server(
                runtime_base_directory=Path(temporary), transports={"unix_socket"}
            ) as server,
            await mariadb.Database.initialize(server.config(pool_size=1)) as db,
        ):
            await db.migrate(_FIXTURE)
            async with db.transaction() as tx:
                for query in _range_reads(Dialect.MARIADB, 12, 4):
                    assert_eq(await fetch_mariadb(tx, query), [1])
                for query in _range_reads(Dialect.MARIADB, 12, 3):
                    assert_eq(await fetch_mariadb(tx, query), [])
