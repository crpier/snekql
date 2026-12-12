"""Shared SQLite dialect SQL fragments and query Dialect registration."""

lazy from typing import Any

lazy from snekql._explain_types import ExplainFormat
lazy from snekql._query_dialect import ExplainMode, QueryDialect
lazy from snekql._query_state import SelectState, WriteState
lazy from snekql.errors import QueryCompilationError
lazy from snekql.sqlite._explain import decode_explain
lazy from snekql.sqlite.identifiers import quote_identifier
lazy from snekql.storage import Attr

# Server-side ISO-8601 UTC timestamp, shared by the CurrentTimestamp DDL default,
# the migration-history applied_at default, and update-time server expressions so
# every server clock value uses one identical text format.
# Migration history retains its existing wire contract. User columns render below.
CURRENT_TIMESTAMP_SQL = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"


def current_timestamp_sql(column: Attr[Any, Any, Any, Any, Any]) -> str:
    """Render the database clock in the destination's canonical representation."""
    column.require_current_timestamp()
    return "strftime('%Y-%m-%dT%H:%M:%f', 'now') || '000Z'"


def _conflict_do_nothing_sql(targets: tuple[str, ...]) -> str:
    return f" ON CONFLICT ({', '.join(targets)}) DO NOTHING"


def _conflict_update_sql(targets: tuple[str, ...], assignments: str) -> str:
    return f" ON CONFLICT ({', '.join(targets)}) DO UPDATE SET {assignments}"


def _empty_insert_sql(quoted_table: str) -> str:
    return "INSERT INTO " + quoted_table + " DEFAULT VALUES"


def _encode_write_value(column: Attr[Any, Any, Any, Any, Any], value: object) -> object:
    """Writes must fit the destination; comparison bounds need not fit its precision."""
    return column.encode(value, backend="sqlite", write=True)


def _encode_column_value(
    column: Attr[Any, Any, Any, Any, Any],
    value: object,
) -> object:
    return column.encode(value, backend="sqlite")


def _inserted_value_sql(quoted_column: str) -> str:
    return f"excluded.{quoted_column}"


def _explain_sql(
    _state: SelectState | WriteState,
    sql: str,
    mode: ExplainMode,
    plan_format: ExplainFormat,
) -> str:
    """SQLite exposes query plans but no executing ANALYZE statement."""

    if mode == "analyze":
        msg = "SQLite does not support EXPLAIN ANALYZE"
        raise QueryCompilationError(msg)
    if plan_format != "native":
        msg = "SQLite does not support JSON query plans"
        raise QueryCompilationError(msg)
    return "EXPLAIN QUERY PLAN " + sql


SQLITE_QUERY_DIALECT = QueryDialect(
    supports_correlated_compound_derived_tables=True,
    char_length_function="LENGTH",
    conflict_do_nothing_sql=_conflict_do_nothing_sql,
    conflict_update_sql=_conflict_update_sql,
    current_timestamp_sql=current_timestamp_sql,
    empty_insert_sql=_empty_insert_sql,
    explain_sql=_explain_sql,
    decode_explain=decode_explain,
    encode_column_value=_encode_column_value,
    encode_write_value=_encode_write_value,
    encode_sum_value=_encode_column_value,
    inserted_value_sql=_inserted_value_sql,
    offset_only_limit_sql="LIMIT -1",
    placeholder="?",
    quote_identifier=quote_identifier,
    supports_delete_returning=True,
    supports_update_returning=True,
)
