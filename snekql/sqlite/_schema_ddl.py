"""SQLite schema DDL compilation and scaffold, free of the aiosqlite driver.

The model->DDL compilation and the public ``scaffold`` live here -- separate from
``snekql.sqlite.schema`` -- so importing the SQLite Backend Namespace exposes
``scaffold`` without importing ``aiosqlite``. The optional driver loads only when
a runtime is actually initialized (ADR 0004).
"""

lazy from typing import TYPE_CHECKING, Any

lazy from snekql._scaffold import (
    require_scaffold_models,
    scaffold_ddl,
    scaffold_statements,
)
lazy from snekql._schema_dialect import SchemaDialect
lazy from snekql._schema_shape import ColumnShape, IndexShape
lazy from snekql._server_defaults import (
    ClockDefaultShape,
    LiteralDefaultShape,
    render_literal_default,
)
lazy from snekql.defaults import LiteralDefault
lazy from snekql.sqlite._dialect_sql import current_timestamp_sql
lazy from snekql.sqlite.identifiers import quote_identifier
lazy from snekql.storage import CurrentTimestamp

if TYPE_CHECKING:
    lazy from collections.abc import Sequence

    lazy from snekql._schema_plan import PlannedColumn
    lazy from snekql.indexes import NormalizedIndex
lazy from snekql.sqlite.model import Model


def sqlite_type_affinity(declared_type: str) -> str:
    """Collapse a declared SQLite column type to its affinity class.

    SQLite assigns every column a *type affinity* from its declared type rather
    than storing the spelling, so ``INT``, ``INTEGER``, and ``BIGINT`` are the
    same column and ``VARCHAR(255)`` is ``TEXT``. Verification compares affinity,
    not spelling, so a migration author's benign type alias is not reported as
    drift; a genuine affinity change (``TEXT`` -> ``INTEGER``) still is. snekql
    only ever emits ``INTEGER``/``REAL``/``TEXT``/``BLOB``, each of which maps to
    its own affinity, so the model side is unchanged by this collapse.

    The rules are SQLite's documented affinity-determination order
    (https://www.sqlite.org/datatype3.html#determination_of_column_affinity).
    """

    upper = declared_type.upper()
    if "INT" in upper:
        return "INTEGER"
    if "CHAR" in upper or "CLOB" in upper or "TEXT" in upper:
        return "TEXT"
    if "BLOB" in upper or not upper:
        return "BLOB"
    if "REAL" in upper or "FLOA" in upper or "DOUB" in upper:
        return "REAL"
    return "NUMERIC"


def _requires_not_null(planned_column: PlannedColumn) -> bool:
    column = planned_column.column
    # A table-level composite PRIMARY KEY is always NOT NULL: a STRICT table
    # enforces it on every key column and PRAGMA table_info reports notnull, so
    # those columns are non-nullable regardless of the declared nullability.
    if planned_column.composite_pk:
        return True
    # A single-column primary key is NOT NULL under STRICT unless it is the
    # INTEGER rowid alias -- the one case SQLite leaves nullable on its own (and
    # PRAGMA table_info reports notnull=0). Every other single-column PK (TEXT,
    # BLOB, REAL) is reported notnull=1, so the DDL must emit NOT NULL to match.
    if column.primary_key:
        return bool(column.storage_class != "INTEGER")
    # The column DDL and the expected shape share this predicate to stay in
    # lockstep.
    return column.nullable is False


def _compile_column_definition(planned_column: PlannedColumn) -> str:
    column = planned_column.column
    parts = [quote_identifier(planned_column.name), column.storage_class]
    if column.text_collation is not None and column.text_collation != "BINARY":
        parts.append(f"COLLATE {column.text_collation}")
    # A composite primary key is rendered once as a table-level constraint, so its
    # member columns must not also carry an inline PRIMARY KEY.
    if column.primary_key and not planned_column.composite_pk:
        parts.append("PRIMARY KEY")
    if column.auto_increment:
        parts.append("AUTOINCREMENT")
    if _requires_not_null(planned_column):
        parts.append("NOT NULL")
    if column.server_default is CurrentTimestamp:
        parts.append(f"DEFAULT ({current_timestamp_sql(column)})")
    elif isinstance(column.server_default, LiteralDefault):
        parts.append(
            f"DEFAULT {render_literal_default(column.server_default, 'sqlite')}"
        )
    return " ".join(parts)


def _expected_column_shape(planned_column: PlannedColumn) -> ColumnShape:
    column = planned_column.column
    return ColumnShape(
        name=planned_column.name,
        storage_type=column.storage_class,
        nullable=not _requires_not_null(planned_column),
        primary_key=column.primary_key,
        auto_increment=column.auto_increment,
        server_default=(
            ClockDefaultShape("CurrentTimestamp")
            if column.server_default is CurrentTimestamp
            else LiteralDefaultShape("sqlite", column.server_default.value)
            if isinstance(column.server_default, LiteralDefault)
            else None
        ),
        collation=column.text_collation or "BINARY",
    )


def _expected_index_shape(index: NormalizedIndex) -> IndexShape:
    return IndexShape(
        column_names=index.column_names,
        name=index.name,
        unique=index.unique,
        partial=index.where is not None,
        where=index.where,
    )


SCHEMA_DIALECT = SchemaDialect(
    quote_identifier=quote_identifier,
    compile_column_definition=_compile_column_definition,
    expected_column_shape=_expected_column_shape,
    expected_index_shape=_expected_index_shape,
    normalize_foreign_key_action=lambda action: action or "NO ACTION",
    table_suffix="STRICT",
    verifies_foreign_keys=True,
)


def scaffold_sqlite_ddl(models: Sequence[type[Model[Any]]]) -> str:
    """Emit the initial CREATE TABLE (and index) DDL for SQLite models as text."""

    require_scaffold_models("sqlite", models)
    return scaffold_ddl(models, SCHEMA_DIALECT)


def scaffold_sqlite_statements(
    models: Sequence[type[Model[Any]]],
) -> list[tuple[str, str]]:
    """Return (label, DDL) statement pairs for SQLite model creation."""

    require_scaffold_models("sqlite", models)
    return scaffold_statements(models, SCHEMA_DIALECT)
