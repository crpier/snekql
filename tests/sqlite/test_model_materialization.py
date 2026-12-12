"""SQLite Table Model materialization tests."""

from __future__ import annotations

import warnings
from datetime import UTC, datetime
from typing import Annotated, ClassVar, cast

from pydantic import AfterValidator, Json, PositiveInt
from snektest import assert_eq, assert_raises, test

from snekql._model_materialization import decode_model_row, encode_model_row
from snekql._query_codec import DialectQueryCodec
from snekql.sqlite import (
    Integer,
    Model,
    ModelDeclarationError,
    Pending,
    QueryCompilationError,
    QueryConstructionError,
    ReadType,
    ResultValidationError,
    Row,
    Text,
    UtcDatetime,
    select,
)


@test(mark="fast")
def sqlite_model_materialization_uses_one_backend_codec_path() -> None:
    """SQLite Pending/Row Model conversion is handled by the materializer."""

    with warnings.catch_warnings():
        warnings.simplefilter("always")

        class Event[S = Pending](Model[S]):
            """SQLite model used by materialization seam tests."""

            __row_type__: ClassVar[ReadType[Event[Row]]]

            enabled: Event.Col[bool] = Integer(nullable=False)
            happened_at: Event.Col[UtcDatetime] = Text(nullable=False)
            payload: Event.Col[Json[dict[str, object]]] = Text(nullable=False)

    timestamp = UtcDatetime(datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC))
    pending_event = Event(
        enabled=True,
        happened_at=timestamp,
        payload={"ok": True},
    )
    model_class, encoded_row = encode_model_row(pending_event, backend="sqlite")
    fetched_event = cast(
        "Event[Row]",
        decode_model_row(
            Event,
            {
                "enabled": 0,
                "happened_at": "2026-01-02T03:04:05.678901Z",
                "payload": '{"ok":true}',
            },
            backend="sqlite",
        ),
    )

    assert_eq(model_class, Event)
    assert_eq(
        encoded_row,
        {
            "enabled": True,
            "happened_at": "2026-01-02T03:04:05.678901Z",
            "payload": '{"ok":true}',
        },
    )
    assert encoded_row["enabled"] is True
    assert fetched_event.enabled is False
    assert_eq(
        fetched_event.happened_at,
        UtcDatetime(datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)),
    )
    assert_eq(fetched_event.payload, {"ok": True})


@test(mark="fast")
def sqlite_model_materialization_validates_once_per_direction() -> None:
    """Binding a parsed field must not apply its input validator again."""

    def increment(value: int) -> int:
        return value + 1

    class Counter[S = Pending](Model[S]):
        __row_type__: ClassVar[ReadType[Counter[Row]]]

        count: Counter.Col[Annotated[int, AfterValidator(increment)]] = Integer()

    pending = Counter(count=1)
    assert_eq(pending.count, 2)
    _, encoded = encode_model_row(pending, backend="sqlite")
    assert_eq(encoded, {"count": 2})
    fetched = cast("Counter[Row]", decode_model_row(Counter, encoded, backend="sqlite"))
    assert_eq(fetched.count, 3)


@test(mark="fast")
def sqlite_model_materialization_asserts_database_row_shape() -> None:
    """SQLite model materialization treats row-shape mismatch as invariant failure."""

    class Event[S = Pending](Model[S]):
        """SQLite model used by row-shape checks."""

        __row_type__: ClassVar[ReadType[Event[Row]]]

        enabled: Event.Col[bool] = Integer(nullable=False)

    with assert_raises(QueryCompilationError):
        _ = decode_model_row(Event, {}, backend="sqlite")

    with assert_raises(QueryCompilationError):
        _ = decode_model_row(Event, {"enabled": 1, "extra": 2}, backend="sqlite")


@test(mark="fast")
def sqlite_model_materialization_validates_logical_types() -> None:
    """Materialization validates driver values against the logical type."""

    class Receipt[S = Pending](Model[S]):
        """SQLite model with a constrained logical type."""

        __row_type__: ClassVar[ReadType[Receipt[Row]]]

        amount: Receipt.Col[PositiveInt] = Integer(nullable=False)

    plan = DialectQueryCodec.for_backend("sqlite").compile_select_plan(
        select(Receipt), cardinality="one"
    )
    with assert_raises(ResultValidationError) as raised:
        plan.materialize([(-5,)])
    assert_eq(raised.exception.path, ("amount",))


@test(mark="fast")
def sqlite_model_materialization_can_skip_validation() -> None:
    """Unchecked materialization preserves field names and wire values."""

    class Receipt[S = Pending](Model[S]):
        """SQLite model with a constrained logical type."""

        __row_type__: ClassVar[ReadType[Receipt[Row]]]

        amount: Receipt.Col[PositiveInt] = Integer(nullable=False)

    fetched = decode_model_row(Receipt, {"amount": -5}, backend="sqlite", parse="no")
    assert_eq(fetched, {"amount": -5})


@test(mark="fast")
def model_materialization_rejects_non_model_inputs() -> None:
    """Encoding wraps the declaration error; decoding surfaces it directly."""

    class NotAModel:
        """Plain class without snekql column metadata."""

    with assert_raises(QueryConstructionError) as encode_error:
        _ = encode_model_row(NotAModel(), backend="sqlite")
    assert_eq(str(encode_error.exception), "insert requires a snekql model instance")

    with assert_raises(ModelDeclarationError) as decode_error:
        _ = decode_model_row(NotAModel, {}, backend="sqlite")
    assert_eq(str(decode_error.exception), "schema setup requires snekql table models")
