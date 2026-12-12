"""MariaDB JSON path operators: the first open-AST dialect expression (ADR 0004).

These exercise the core open-AST seam end to end through the MariaDB dialect:
``json_extract_int`` composes as a ``WHERE`` operand and as a typed ``SELECT``
projection, the core compiles it without naming the leaf, and materialization
decodes it through the leaf-owned ``__decode__``.
"""

from __future__ import annotations

from typing import ClassVar

from pydantic import Json
from snektest import assert_eq, assert_raises, test

from snekql import mariadb
from snekql.errors import ResultValidationError
from snekql.mariadb import Pending, Row, select
from tests.helpers import MARIADB_CODEC


class _Profiled[S = Pending](mariadb.Model[S]):
    """MariaDB model with a JSON column carrying the dialect operators."""

    __row_type__: ClassVar[mariadb.ReadType[_Profiled[Row]]]

    name: _Profiled.Col[str] = mariadb.Text(nullable=False)
    profile: _Profiled.JsonCol[Json[dict[str, object]]] = mariadb.Json(nullable=False)


@test(mark="fast")
def json_extract_int_renders_as_a_where_operand() -> None:
    """A JSON path operator composes as a predicate operand the core renders."""

    select_sql, select_params = MARIADB_CODEC.compile_select_sql(
        select(_Profiled.name).where(
            _Profiled.profile.json_extract_int("$.age").gt(18)
        ),
    )

    assert_eq(
        select_sql,
        "SELECT `name` FROM `_profiled` WHERE (JSON_EXTRACT(`profile`, %s) > %s)",
    )
    assert_eq(select_params, ("$.age", 18))


@test(mark="fast")
def json_extract_int_composes_with_core_predicates() -> None:
    """A dialect predicate composes with core predicates via ``&``."""

    combined = _Profiled.name.eq("ada") & _Profiled.profile.json_extract_int(
        "$.age",
    ).gt(18)
    select_sql, select_params = MARIADB_CODEC.compile_select_sql(
        select(_Profiled.name).where(combined),
    )

    where_clause = "WHERE ((`name` = %s) AND (JSON_EXTRACT(`profile`, %s) > %s))"
    expected = f"SELECT `name` FROM `_profiled` {where_clause}"
    assert_eq(select_sql, expected)
    assert_eq(select_params, ("ada", "$.age", 18))


@test(mark="fast")
def json_extract_int_renders_as_a_projection() -> None:
    """A JSON path operator projects in the select list via the projection seam."""

    select_sql, select_params = MARIADB_CODEC.compile_select_sql(
        select(_Profiled.profile.json_extract_int("$.age")),
    )

    assert_eq(
        select_sql,
        "SELECT JSON_EXTRACT(`profile`, %s) FROM `_profiled`",
    )
    assert_eq(select_params, ("$.age",))


@test(mark="fast")
def json_extract_int_binds_hostile_paths_as_values() -> None:
    """A path cannot escape JSON_EXTRACT into executable SQL."""

    hostile_path = "$.name') OR 1=1 --"
    select_sql, select_params = MARIADB_CODEC.compile_select_sql(
        select(_Profiled.name).where(
            _Profiled.profile.json_extract_int(hostile_path).gt(18)
        ),
    )

    assert_eq(
        select_sql,
        "SELECT `name` FROM `_profiled` WHERE (JSON_EXTRACT(`profile`, %s) > %s)",
    )
    assert_eq(select_params, (hostile_path, 18))


@test(mark="fast")
def json_extract_int_decodes_a_projected_value() -> None:
    """Materialization decodes the projected scalar through the leaf decode seam."""

    query = select(_Profiled.profile.json_extract_int("$.age"))
    decoded = MARIADB_CODEC.materialize_select_row(query, ("41",))

    assert_eq(decoded, 41)


@test(mark="fast")
def json_extract_int_decodes_a_missing_path_to_none() -> None:
    """A missing JSON path reaches the driver as SQL NULL; the optional result
    decodes it to ``None`` rather than raising on ``int(None)``.
    """

    query = select(_Profiled.profile.json_extract_int("$.age"))
    decoded = MARIADB_CODEC.materialize_select_row(query, (None,))

    assert_eq(decoded, None)


@test(mark="fast")
def json_extract_int_rejects_a_non_integer_value() -> None:
    """A present-but-non-integer JSON scalar is a declaration mismatch, raised
    as a clear error rather than a bare ``ValueError``.
    """

    query = select(_Profiled.profile.json_extract_int("$.age"))
    # The spec-enumerated non-integer JSON scalars: a string, a float, and a
    # JSON null literal (distinct from SQL NULL, which decodes to ``None``).
    plan = MARIADB_CODEC.compile_select_plan(query, cardinality="one")
    for raw in (b'"hello"', b"12.5", b"null"):
        with assert_raises(ResultValidationError):
            _ = plan.materialize([(raw,)])


@test(mark="fast")
def json_extract_int_decodes_in_a_heterogeneous_projection() -> None:
    """A core column and a dialect expression each decode through their own seam."""

    query = select(
        _Profiled.name,
        _Profiled.profile.json_extract_int("$.age"),
    )
    decoded = MARIADB_CODEC.materialize_select_row(query, ("ada", b"41"))

    assert_eq(decoded, ("ada", 41))
