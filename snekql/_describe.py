"""Read-only snapshots of bound declarations, not live catalog observations."""

lazy from dataclasses import dataclass, field
lazy from typing import Any, Literal

lazy from snekql.defaults import LiteralDefault
lazy from snekql.model import Table, require_model_columns, require_model_table_name
lazy from snekql.storage import (
    PENDING_GENERATION,
    Attr,
    CurrentTimestamp,
    _extract_logical_type,
    _resolve_model_hint,
)

type DefaultKind = Literal["absent", "pending", "factory", "value"]
type ServerDefaultKind = Literal["absent", "null", "literal", "current_timestamp"]


@dataclass(frozen=True, slots=True)
class ColumnDescription:
    """Independent Python and SQL facts for a field, without its descriptor."""

    python_name: str
    sql_name: str
    annotation: object = field(repr=False)
    storage: str
    options: frozendict[str, int | str]
    nullable: bool
    primary_key: bool
    auto_increment: bool
    unique: bool
    index: bool
    generated: bool
    default_kind: DefaultKind
    server_default_kind: ServerDefaultKind
    server_default: object = field(repr=False)

    @property
    def required(self) -> bool:
        """Whether the constructor requires an explicit value."""
        return self.default_kind == "absent"


@dataclass(frozen=True, slots=True)
class ModelDescription:
    """The table name and its columns in declaration order."""

    table_name: str
    columns: frozendict[str, ColumnDescription]


def _default_kind(column: Attr[Any, Any, Any, Any, Any]) -> DefaultKind:
    if column.default_factory is not ...:
        return "factory"
    if column.default is PENDING_GENERATION:
        return "pending"
    return "absent" if column.default is ... else "value"


def _describe_column(
    model: type[Table[Any]], name: str, column: Attr[Any, Any, Any, Any, Any]
) -> ColumnDescription:
    options = {
        "length": column.text_length,
        "collation": column.text_collation,
        "precision": column.decimal_precision
        if column.decimal_precision is not None
        else column.datetime_precision,
        "scale": column.decimal_scale,
    }
    server = column.server_default
    kind: ServerDefaultKind = "absent"
    if isinstance(server, LiteralDefault):
        kind = "null" if server.value is None else "literal"
    elif server is CurrentTimestamp:
        kind = "current_timestamp"
    return ColumnDescription(
        python_name=name,
        sql_name=name,
        annotation=_extract_logical_type(_resolve_model_hint(model, name), name),
        storage=column.storage_type_name,
        options=frozendict({k: v for k, v in options.items() if v is not None}),
        nullable=column.nullable,
        primary_key=column.primary_key,
        auto_increment=column.auto_increment,
        unique=column.unique,
        index=column.index,
        generated=column.is_generated,
        default_kind=_default_kind(column),
        server_default_kind=kind,
        server_default=server.value if isinstance(server, LiteralDefault) else server,
    )


def describe(model: type[Table[Any]]) -> ModelDescription:
    """Inspect an ordered model declaration without calling factories or issuing SQL."""
    columns = require_model_columns(model)
    return ModelDescription(
        table_name=require_model_table_name(model),
        columns=frozendict(
            {
                name: _describe_column(model, name, column)
                for name, column in columns.items()
            }
        ),
    )
