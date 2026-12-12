"""Plain and explicitly serialized timedelta behavior over SQLite Integer and Text columns."""

from __future__ import annotations

import warnings
from datetime import timedelta
from typing import Annotated, ClassVar, cast

from pydantic import PlainSerializer, TypeAdapter, ValidationError
from snektest import assert_eq, assert_raises, test

from snekql._model_materialization import decode_model_row, encode_model_row
from snekql.sqlite import (
    ExecutionError,
    Integer,
    LexicalDurationWarning,
    Model,
    Pending,
    ReadType,
    Row,
    Text,
    insert,
    select,
)
from tests.helpers import initialized_database

_DURATION = TypeAdapter(timedelta)


def _iso_duration(value: timedelta) -> str:
    text = _DURATION.dump_python(value, mode="json")
    assert isinstance(text, str)
    return text


IsoDuration = Annotated[timedelta, PlainSerializer(_iso_duration, return_type=str)]


class IntegerDurationRow[S = Pending](Model[S]):
    """Table declaring a timedelta over an Integer storage class."""

    __row_type__: ClassVar[ReadType[IntegerDurationRow[Row]]]

    id: IntegerDurationRow.Col[int] = Integer(primary_key=True)
    elapsed: IntegerDurationRow.Col[IsoDuration] = Integer(nullable=False)


@test()
def plain_timedelta_keeps_python_mode_on_integer_storage() -> None:
    """Without a serializer, neither integer units nor ISO text are inferred."""

    class Plain[S = Pending](Model[S]):
        __row_type__: ClassVar[ReadType[Plain[Row]]]

        elapsed: Plain.Col[timedelta] = Integer()

    value = timedelta(seconds=9, microseconds=1)
    assert_eq(insert(Plain(elapsed=value)).compile().params, (value,))
    with assert_raises(ValidationError):
        Plain.elapsed.decode("PT9S", backend="sqlite", parse="strict")


with warnings.catch_warnings():
    warnings.simplefilter("ignore", LexicalDurationWarning)

    class TextDurationRow[S = Pending](Model[S]):
        """Table declaring a timedelta over a Text storage class."""

        __row_type__: ClassVar[ReadType[TextDurationRow[Row]]]

        id: TextDurationRow.Col[int] = Integer(primary_key=True)
        elapsed: TextDurationRow.Col[IsoDuration] = Text(nullable=False)


@test()
def explicit_serializer_binds_iso_duration_text_even_over_integer() -> None:
    """The storage class does not override the declared serializer."""

    _, encoded = encode_model_row(
        IntegerDurationRow(id=1, elapsed=timedelta(seconds=9)),
        backend="sqlite",
    )

    assert_eq(encoded, {"id": 1, "elapsed": "PT9S"})


@test()
def negative_timedelta_encodes_as_sign_prefixed_duration_text() -> None:
    """A negative timedelta serializes with a leading sign on the text form."""

    _, encoded = encode_model_row(
        TextDurationRow(id=1, elapsed=timedelta(seconds=-5)),
        backend="sqlite",
    )

    assert_eq(encoded, {"id": 1, "elapsed": "-PT5S"})


@test()
def duration_text_decodes_back_to_timedelta() -> None:
    """Lax fetch decoding recovers the timedelta from duration text."""

    fetched = cast(
        "TextDurationRow[Row]",
        decode_model_row(
            TextDurationRow,
            {"id": 1, "elapsed": "PT9S"},
            backend="sqlite",
        ),
    )

    assert_eq(fetched.elapsed, timedelta(seconds=9))


@test()
def integer_database_value_decodes_as_whole_seconds() -> None:
    """Unlike Duration, Pydantic timedelta interprets integer input as seconds."""

    fetched = cast(
        "IntegerDurationRow[Row]",
        decode_model_row(
            IntegerDurationRow,
            {"id": 1, "elapsed": 9000},
            backend="sqlite",
        ),
    )

    assert_eq(fetched.elapsed, timedelta(seconds=9000))


@test(mark="medium")
async def strict_integer_column_rejects_duration_text_at_insert() -> None:
    """A snekql-created STRICT table refuses duration text bound to INTEGER.

    Type affinity would quietly store the text on a legacy non-STRICT table,
    but the scaffolded schema is STRICT, so the mismatch fails loudly at
    write time instead of lying about the declared storage.
    """

    database = await initialized_database(
        database=":memory:", models=[IntegerDurationRow]
    )
    try:
        statement = insert(IntegerDurationRow(id=1, elapsed=timedelta(seconds=9)))
        assert_eq(statement.compile().params, (1, "PT9S"))
        with assert_raises(ExecutionError):
            async with database.transaction() as tx:
                await tx.execute(statement)
    finally:
        await database.close()


@test(mark="medium")
async def text_column_round_trips_timedelta_values() -> None:
    """Duration text stored over Text decodes back to equal timedeltas."""

    database = await initialized_database(database=":memory:", models=[TextDurationRow])
    try:
        async with database.transaction() as tx:
            await tx.execute(
                insert(TextDurationRow(id=1, elapsed=timedelta(seconds=9)))
            )
            await tx.execute(
                insert(TextDurationRow(id=2, elapsed=timedelta(seconds=-5)))
            )
            query = select(TextDurationRow.elapsed).order_by(TextDurationRow.id.asc())
            assert_eq(await tx.fetch_all(query, parse="no"), ["PT9S", "-PT5S"])
            fetched = await tx.fetch_all(query)
    finally:
        await database.close()

    assert_eq(fetched, [timedelta(seconds=9), timedelta(seconds=-5)])


@test(mark="medium")
async def text_column_orders_durations_lexically_not_by_magnitude() -> None:
    """ORDER BY over duration text follows lexical, not logical, order.

    `'PT10S'` sorts before `'PT1H'`, which sorts before `'PT9M'` and `'PT9S'`,
    so ascending database order disagrees with the timedelta magnitudes.
    """

    database = await initialized_database(database=":memory:", models=[TextDurationRow])
    try:
        async with database.transaction() as tx:
            await tx.execute(
                insert(TextDurationRow(id=1, elapsed=timedelta(seconds=9)))
            )
            await tx.execute(
                insert(TextDurationRow(id=2, elapsed=timedelta(seconds=10)))
            )
            await tx.execute(
                insert(TextDurationRow(id=3, elapsed=timedelta(minutes=9)))
            )
            await tx.execute(insert(TextDurationRow(id=4, elapsed=timedelta(hours=1))))
            ordered_ids = await tx.fetch_all(
                select(TextDurationRow.id).order_by(TextDurationRow.elapsed.asc())
            )
    finally:
        await database.close()

    magnitude_order = [1, 2, 3, 4]
    assert_eq(ordered_ids, [2, 4, 3, 1])
    assert ordered_ids != magnitude_order
