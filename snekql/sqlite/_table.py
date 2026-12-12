"""Experimental single-mapping interface (#631)."""

lazy from collections.abc import Callable
lazy from typing import ClassVar, Literal, Self, cast

from snekql.sqlite.model import Model
lazy from snekql._query_state import InsertState, _InsertValues
lazy from snekql.errors import ModelValidationError
lazy from snekql.model import (
    _MODEL_BASE_MARKER,
    Row,
    _validated_inputs,
    require_model_table_name,
)
lazy from snekql.query import InsertQuery


class Table(Model[Row]):
    """One concrete result type. Build statements with Book.insert(title=...)."""

    __snekql_framework_base__: ClassVar[object] = _MODEL_BASE_MARKER
    __snekql_statement_inputs__: ClassVar[object] = _MODEL_BASE_MARKER

    @classmethod
    def __row_type__(cls) -> type[Self]:
        return cls

    def __new__(cls, **_values: object) -> Self:
        msg = f"use {cls.__name__}.insert(...) to create a statement, or complete for a snapshot"
        raise ModelValidationError(msg)

    def __reduce__(self) -> tuple[object, ...]:
        # Copy and pickle restore an existing snapshot, not application inputs.
        return (_allocate_snapshot, (type(self),), vars(self).copy())

    @classmethod
    def insert[T: Table, **P](
        cls: Callable[P, T], /, *args: P.args, **values: P.kwargs
    ) -> InsertQuery[Literal["sqlite"], T, T]:
        """Reuse the inferred keyword signature without constructing a partial row."""
        if args:
            msg = "insert requires named values"
            raise ModelValidationError(msg)
        model = cast("type[T]", cls)
        require_model_table_name(model)
        row = _InsertValues(model, frozendict(_validated_inputs(model, values)))
        return InsertQuery[Literal["sqlite"], T, T](
            InsertState(rows=(row,), destination=model)
        )


def _allocate_snapshot[T: Table](model: type[T]) -> T:
    return object.__new__(model)
