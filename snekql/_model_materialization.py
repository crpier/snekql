"""Shared Table Model row encoding and fetched-row materialization."""

lazy from collections.abc import Mapping, Sequence
lazy from typing import Any, cast

lazy from snekql.errors import (
    ModelDeclarationError,
    ParseMode,
    QueryCompilationError,
    QueryConstructionError,
    _InvalidValueError,
)
lazy from snekql.model import require_model_columns
lazy from snekql.storage import PENDING_GENERATION, Attr, StorageBackend


def _require_insert_model(row: object) -> type[object]:
    model_class = row.__class__
    try:
        _ = require_model_columns(model_class)
    except ModelDeclarationError as error:
        msg = "insert requires a snekql model instance"
        raise QueryConstructionError(msg) from error
    return model_class


def encode_model_row(
    row: object,
    *,
    backend: StorageBackend,
) -> tuple[type[object], dict[str, object]]:
    """Encode a Pending Model into table metadata and backend row values."""

    model_class = _require_insert_model(row)
    encoded_row: dict[str, object] = {}
    for name, column in require_model_columns(model_class).items():
        value = getattr(row, name)
        if value is PENDING_GENERATION:
            continue
        encoded_row[name] = column.encode(value, backend=backend, write=True)
    return model_class, encoded_row


def decode_model_row(
    model: type[object],
    row: Mapping[str, object],
    *,
    backend: StorageBackend,
    parse: ParseMode = "default",
) -> object:
    """Materialize a Row Model from backend row values."""

    columns = require_model_columns(model)
    if row.keys() != columns.keys():
        msg = "database values do not match model columns"
        raise QueryCompilationError(msg)
    return decode_model_values(
        model,
        columns,
        tuple(row[name] for name in columns),
        backend=backend,
        parse=parse,
    )


def decode_model_values(
    model: type[object],
    columns: Mapping[str, Attr[Any, Any, Any, Any, Any]],
    values: Sequence[object],
    *,
    backend: StorageBackend,
    parse: ParseMode,
) -> object:
    """Decode an already resolved, ordered physical source without row mappings.

    Keep column decoding and normal attribute assignment: custom descriptors and
    model setters must not be bypassed by direct writes into instance storage.
    """
    if len(values) != len(columns):
        msg = "database values do not match model columns"
        raise QueryCompilationError(msg)
    if parse == "no":
        return dict(zip(columns, values, strict=True))
    model_instance = object.__new__(model)
    storage = cast(
        "dict[str, object]", object.__getattribute__(model_instance, "__dict__")
    )
    storage["_snekql_frozen"] = False
    storage["_snekql_state"] = "Row"
    for (name, column), value in zip(columns.items(), values, strict=True):
        try:
            setattr(
                model_instance, name, column.decode(value, backend=backend, parse=parse)
            )
        except Exception as error:
            raise _InvalidValueError(error, name) from None
    storage["_snekql_frozen"] = True
    return model_instance
