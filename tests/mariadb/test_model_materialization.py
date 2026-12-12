"""MariaDB Table Model materialization tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, ClassVar, cast

from pydantic import AfterValidator, Json
from snektest import assert_eq, assert_raises, test

from snekql import mariadb
from snekql._model_materialization import decode_model_row, encode_model_row
from snekql.mariadb import Pending, Row, UtcDatetime, select
from tests.helpers import MARIADB_CODEC


@test(mark="fast")
def mariadb_model_materialization_uses_one_backend_codec_path() -> None:
    """MariaDB Pending/Row Model conversion is handled by the materializer."""

    class Event[S = Pending](mariadb.Model[S]):
        """MariaDB model used by materialization seam tests."""

        __row_type__: ClassVar[mariadb.ReadType[Event[Row]]]

        enabled: Event.Col[bool] = mariadb.Boolean(nullable=False)
        happened_at: Event.Col[UtcDatetime] = mariadb.DateTime(nullable=False)
        payload: Event.Col[Json[dict[str, object]]] = mariadb.Json(nullable=False)

    pending_event = Event(
        enabled=True,
        happened_at=UtcDatetime(datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)),
        payload={"ok": True},
    )
    model_class, encoded_row = encode_model_row(pending_event, backend="mariadb")
    fetched_event = cast(
        "Event[Row]",
        decode_model_row(
            Event,
            {
                "enabled": 0,
                "happened_at": datetime(2026, 1, 2, 3, 4, 5, 678901),  # noqa: DTZ001
                "payload": '{"ok":true}',
            },
            backend="mariadb",
        ),
    )

    assert_eq(model_class, Event)
    assert_eq(
        encoded_row,
        {
            "enabled": True,
            "happened_at": "2026-01-02 03:04:05.678901",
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
def mariadb_model_materialization_validates_once_per_direction() -> None:
    """Binding a parsed field must not apply its input validator again."""

    def increment(value: int) -> int:
        return value + 1

    class Counter[S = Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Counter[Row]]]

        count: Counter.Col[Annotated[int, AfterValidator(increment)]] = (
            mariadb.Integer()
        )

    pending = Counter(count=1)
    assert_eq(pending.count, 2)
    _, encoded = encode_model_row(pending, backend="mariadb")
    assert_eq(encoded, {"count": 2})
    fetched = cast(
        "Counter[Row]", decode_model_row(Counter, encoded, backend="mariadb")
    )
    assert_eq(fetched.count, 3)


@test(mark="fast")
def mariadb_model_materialization_asserts_database_row_shape() -> None:
    """MariaDB model materialization treats row-shape mismatch as invariant failure."""

    class Event[S = Pending](mariadb.Model[S]):
        """MariaDB model used by row-shape checks."""

        __row_type__: ClassVar[mariadb.ReadType[Event[Row]]]

        enabled: Event.Col[bool] = mariadb.Boolean(nullable=False)

    with assert_raises(mariadb.QueryCompilationError):
        _ = decode_model_row(Event, {}, backend="mariadb")

    with assert_raises(mariadb.QueryCompilationError):
        _ = decode_model_row(Event, {"enabled": 1, "extra": 2}, backend="mariadb")


@test(mark="fast")
def mariadb_select_materialization_asserts_database_row_shape() -> None:
    """MariaDB select materialization treats row-shape mismatch as invariant failure."""

    class User[S = Pending](mariadb.Model[S]):
        """MariaDB model used by row-shape materialization checks."""

        __row_type__: ClassVar[mariadb.ReadType[User[Row]]]

        email: User.Col[str] = mariadb.Text(nullable=False)

    query = select(User.email)

    with assert_raises(mariadb.QueryCompilationError):
        _ = MARIADB_CODEC.materialize_select_row(query, ())

    with assert_raises(mariadb.QueryCompilationError):
        _ = MARIADB_CODEC.materialize_select_row(query, ("a@example.com", "extra"))


@test(mark="fast")
def mariadb_min_max_decode_to_logical_type() -> None:
    """MIN/MAX over a MariaDB column decode through the column's full codec.

    F6's fix is backend-agnostic: the same wire->logical coercion that runs on
    SQLite must run on MariaDB too, so a ``datetime``/``bool`` aggregate carries
    its logical type rather than the raw driver wire value.
    """

    class Event[S = Pending](mariadb.Model[S]):
        """MariaDB model exercising MIN/MAX logical decoding."""

        __row_type__: ClassVar[mariadb.ReadType[Event[Row]]]

        enabled: Event.Col[bool] = mariadb.Boolean(nullable=False)
        happened_at: Event.Col[UtcDatetime] = mariadb.DateTime(nullable=False)

    earliest = MARIADB_CODEC.materialize_select_row(
        select(Event.happened_at.min()),
        (datetime(2026, 1, 2, 3, 4, 5, 678901),),  # noqa: DTZ001
    )
    flag = MARIADB_CODEC.materialize_select_row(select(Event.enabled.max()), (1,))

    assert_eq(earliest, UtcDatetime(datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)))
    assert flag is True
