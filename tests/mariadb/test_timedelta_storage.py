"""Plain and explicitly serialized timedelta behavior over MariaDB Integer and Text columns."""

from __future__ import annotations

import warnings
from datetime import timedelta
from typing import Annotated, ClassVar

from pydantic import PlainSerializer, TypeAdapter, ValidationError
from snektest import assert_eq, assert_raises, load_fixture, test

from snekql import mariadb
from snekql.mariadb import (
    ExecutionError,
    LexicalDurationWarning,
    Pending,
    Row,
    insert,
    select,
)
from tests.helpers import initialized_database, provide_mariadb_server

_DURATION = TypeAdapter(timedelta)


def _iso_duration(value: timedelta) -> str:
    text = _DURATION.dump_python(value, mode="json")
    assert isinstance(text, str)
    return text


IsoDuration = Annotated[timedelta, PlainSerializer(_iso_duration, return_type=str)]


class IntegerDurationRow[S = Pending](mariadb.Model[S]):
    """Table declaring a timedelta over an Integer storage class."""

    __row_type__: ClassVar[mariadb.ReadType[IntegerDurationRow[Row]]]

    __tablename__ = "timedelta_integer_duration"

    id: IntegerDurationRow.Col[int] = mariadb.Integer(primary_key=True)
    elapsed: IntegerDurationRow.Col[IsoDuration] = mariadb.Integer(nullable=False)


@test()
def plain_timedelta_keeps_python_mode_on_integer_storage() -> None:
    """Without a serializer, neither integer units nor ISO text are inferred."""

    class Plain[S = Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Plain[Row]]]

        elapsed: Plain.Col[timedelta] = mariadb.Integer()

    value = timedelta(seconds=9, microseconds=1)
    assert_eq(insert(Plain(elapsed=value)).compile().params, (value,))
    with assert_raises(ValidationError):
        Plain.elapsed.decode("PT9S", backend="mariadb", parse="strict")


with warnings.catch_warnings():
    warnings.simplefilter("ignore", LexicalDurationWarning)

    class RoundTripRow[S = Pending](mariadb.Model[S]):
        """Text-stored timedelta table for round-trip checks."""

        __row_type__: ClassVar[mariadb.ReadType[RoundTripRow[Row]]]

        __tablename__ = "timedelta_text_roundtrip"

        id: RoundTripRow.Col[int] = mariadb.Integer(primary_key=True)
        elapsed: RoundTripRow.Col[IsoDuration] = mariadb.Text(nullable=False)

    class OrderedRow[S = Pending](mariadb.Model[S]):
        """Text-stored timedelta table for ordering checks."""

        __row_type__: ClassVar[mariadb.ReadType[OrderedRow[Row]]]

        __tablename__ = "timedelta_text_order"

        id: OrderedRow.Col[int] = mariadb.Integer(primary_key=True)
        elapsed: OrderedRow.Col[IsoDuration] = mariadb.Text(nullable=False)


@test(mark="medium")
async def strict_bigint_column_rejects_duration_text_at_insert() -> None:
    """STRICT_ALL_TABLES refuses duration text bound to a BIGINT column.

    Without strict mode MariaDB would coerce the text to 0 with a warning;
    the connection settings force the mismatch to fail loudly at write time.
    """

    server = await load_fixture(provide_mariadb_server())
    database = await initialized_database(server.config(), models=[IntegerDurationRow])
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

    server = await load_fixture(provide_mariadb_server())
    database = await initialized_database(server.config(), models=[RoundTripRow])
    try:
        async with database.transaction() as tx:
            await tx.execute(insert(RoundTripRow(id=1, elapsed=timedelta(seconds=9))))
            await tx.execute(insert(RoundTripRow(id=2, elapsed=timedelta(seconds=-5))))
            query = select(RoundTripRow.elapsed).order_by(RoundTripRow.id.asc())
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

    server = await load_fixture(provide_mariadb_server())
    database = await initialized_database(server.config(), models=[OrderedRow])
    try:
        async with database.transaction() as tx:
            await tx.execute(insert(OrderedRow(id=1, elapsed=timedelta(seconds=9))))
            await tx.execute(insert(OrderedRow(id=2, elapsed=timedelta(seconds=10))))
            await tx.execute(insert(OrderedRow(id=3, elapsed=timedelta(minutes=9))))
            await tx.execute(insert(OrderedRow(id=4, elapsed=timedelta(hours=1))))
            ordered_ids = await tx.fetch_all(
                select(OrderedRow.id).order_by(OrderedRow.elapsed.asc())
            )
    finally:
        await database.close()

    magnitude_order = [1, 2, 3, 4]
    assert_eq(ordered_ids, [2, 4, 3, 1])
    assert ordered_ids != magnitude_order
