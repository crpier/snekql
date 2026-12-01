"""Backend Dialect facts used by Query Builder SQL compilation."""

lazy from collections.abc import Callable
lazy from dataclasses import dataclass
lazy from typing import Any, Literal

lazy from snekql._explain_types import ExplainFormat, MariaDBQueryPlan, SQLiteQueryPlan
lazy from snekql._query_state import LockWait, SelectState, WriteState
lazy from snekql.errors import QueryCompilationError
lazy from snekql.storage import Attr

type QueryColumn = Attr[Any, Any, Any, Any, Any]
type ConflictDoNothingCompiler = Callable[[tuple[str, ...]], str]
type ConflictUpdateCompiler = Callable[[tuple[str, ...], str], str]
type InsertedValueRenderer = Callable[[str], str]
type ExplainMode = Literal["explain", "analyze"]
type ExplainSqlCompiler = Callable[
    [SelectState | WriteState, str, ExplainMode, ExplainFormat], str
]
type ExplainPlanDecoder = Callable[
    [tuple[str, ...], tuple[tuple[object, ...], ...], ExplainFormat],
    SQLiteQueryPlan | MariaDBQueryPlan | None,
]
type QueryValueEncoder = Callable[[QueryColumn, object], object]


@dataclass(frozen=True)
class QueryDialect:
    """Small Dialect seam for compiling shared query state into backend SQL."""

    conflict_do_nothing_sql: ConflictDoNothingCompiler
    conflict_update_sql: ConflictUpdateCompiler
    current_timestamp_sql: Callable[[QueryColumn], str]
    empty_insert_sql: Callable[[str], str]
    encode_column_value: QueryValueEncoder
    encode_sum_value: QueryValueEncoder
    encode_write_value: QueryValueEncoder
    inserted_value_sql: InsertedValueRenderer
    offset_only_limit_sql: str
    placeholder: str
    quote_identifier: Callable[[str], str]
    integer_literal_sql: Callable[[str], str] | None = None
    explain_sql: ExplainSqlCompiler | None = None
    decode_explain: ExplainPlanDecoder | None = None
    char_length_function: str | None = None
    for_update_sql: Callable[[LockWait], str] | None = None
    supports_delete_returning: bool = False
    supports_update_returning: bool = False
    buffers_select_on_execute: bool = False
    supports_correlated_compound_derived_tables: bool = False
    wrap_paginated_membership: bool = False


# Backend-family -> Dialect registry. The core stays dialect-blind (ADR 0004):
# it never imports a Backend Namespace, so each namespace registers its own
# Dialect here on import. This lets a built query render its own SQL for
# inspection by looking up the Dialect for its model's backend, without a
# Database having injected one.
_QUERY_DIALECTS: dict[str, QueryDialect] = {}


def register_query_dialect(backend: str, dialect: QueryDialect) -> None:
    """Register a backend family's query Dialect for SQL inspection."""

    _QUERY_DIALECTS[backend] = dialect


def query_dialect_for_backend(backend: str) -> QueryDialect:
    """Return the registered query Dialect for a backend family.

    Importing a Backend Namespace registers its Dialect, so a built query whose
    model belongs to that backend can always resolve one. A missing entry means
    the namespace was never imported, which cannot happen for a real query.
    """

    dialect = _QUERY_DIALECTS.get(backend)
    if dialect is None:
        msg = f"no query dialect registered for backend {backend!r}"
        raise QueryCompilationError(msg)
    return dialect
