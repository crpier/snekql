"""The declared contract, rather than a storage codec, controls driver values."""

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, ClassVar
from uuid import UUID

from pydantic import BeforeValidator, Json, PlainSerializer
from snektest import assert_eq, assert_raises, load_fixture, test

from snekql import mariadb, sqlite
from snekql.errors import ExecutionError, ResultValidationError
from tests.helpers import initialized_database, provide_mariadb_server
from tests.runtime.test_pydantic_values_603 import Message


@test(mark="medium")
async def sqlite_json_has_distinct_application_and_driver_inputs() -> None:
    async with (
        await initialized_database(database=":memory:", models=[Message]) as database,
        database.transaction() as tx,
    ):
        message = Message(
            body="hello",
            sql_null=None,
            json_null=None,
            nested="3",  # ty: ignore[invalid-argument-type]
        )
        await tx.execute(sqlite.insert(message))
        query = sqlite.select(Message).where(Message.body.eq("hello"))
        row = await tx.fetch_one(query, parse="strict")
        assert_eq(row.body, "hello")
        assert_eq(row.nested, 3)
        assert_eq(
            await tx.fetch_one(query, parse="no"),
            {"body": '"hello"', "sql_null": None, "json_null": "null", "nested": '"3"'},
        )
        await tx.execute(
            sqlite.raw("UPDATE message SET body = 'hello', json_null = NULL")
        )
        with assert_raises(ResultValidationError):
            await tx.fetch_one(sqlite.select(Message.body))
        with assert_raises(ResultValidationError):
            await tx.fetch_one(sqlite.select(Message.json_null))


class Event[S = sqlite.Pending](sqlite.Model[S]):
    __row_type__: ClassVar[sqlite.ReadType[Event[sqlite.Row]]]

    instant: sqlite.Col[sqlite.UtcDatetime] = sqlite.Text()
    civil: sqlite.Col[sqlite.LocalDatetime] = sqlite.Text()
    elapsed: sqlite.Col[sqlite.Duration] = sqlite.Integer()
    identifier: sqlite.Col[Annotated[UUID, PlainSerializer(str, return_type=str)]] = (
        sqlite.Text()
    )
    alarm: sqlite.Col[
        Annotated[time, PlainSerializer(time.isoformat, return_type=str)]
    ] = sqlite.Text()
    amount: sqlite.Col[Annotated[Decimal, PlainSerializer(str, return_type=str)]] = (
        sqlite.Text()
    )


@test(mark="medium")
async def python_mode_temporal_and_explicit_serializers() -> None:
    instant = sqlite.UtcDatetime(datetime(2026, 1, 1, 1, 2, 3, 4, tzinfo=UTC))
    civil = sqlite.LocalDatetime(instant.datetime.replace(tzinfo=None))
    event = Event(
        instant=instant,
        civil=civil,
        elapsed=timedelta(milliseconds=5),
        identifier=UUID(int=1),
        alarm=time(8, 30),
        amount=Decimal("1.00"),
    )
    statement = sqlite.insert(event)
    assert_eq(
        statement.compile().params,
        (
            "2026-01-01T01:02:03.000004Z",
            "2026-01-01T01:02:03.000004",
            5,
            str(UUID(int=1)),
            "08:30:00",
            "1.00",
        ),
    )
    async with (
        await initialized_database(database=":memory:", models=[Event]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(statement)
        row = await tx.fetch_one(sqlite.select(Event))
        assert_eq(row.instant, instant)
        assert_eq(row.civil, civil)
        assert_eq(row.elapsed, event.elapsed)
        assert_eq(row.identifier, event.identifier)
        assert_eq(row.alarm, event.alarm)
        assert_eq(str(row.amount), "1.00")


@test(mark="medium")
async def unbindable_parameters_reach_the_driver_unchanged() -> None:
    class Plain[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Plain[sqlite.Row]]]
        payload: sqlite.Col[dict[str, int]] = sqlite.Text()

    statement = sqlite.insert(Plain(payload={"n": 1}))
    assert_eq(statement.compile().params, ({"n": 1},))
    async with (
        await initialized_database(database=":memory:", models=[Plain]) as database,
        database.transaction() as tx,
    ):
        with assert_raises(ExecutionError):
            await tx.execute(statement)


@test(mark="slow")
async def native_boolean_and_json_inputs() -> None:
    class Item[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Item[mariadb.Row]]]
        active: mariadb.Col[bool] = mariadb.Boolean()
        body: mariadb.Col[Json[str]] = mariadb.Json()

    server = await load_fixture(provide_mariadb_server())
    async with (
        await initialized_database(server.config(), models=[Item]) as database,
        database.transaction() as tx,
    ):
        statement = mariadb.insert(Item(active=True, body="hello"))
        assert statement.compile().params[0] is True
        await tx.execute(statement)
        row = await tx.fetch_one(mariadb.select(Item))
        assert row.active is True
        assert_eq(row.body, "hello")
        assert_eq(
            await tx.fetch_one(mariadb.select(Item.body), parse="strict"), "hello"
        )
        raw = await tx.fetch_one(mariadb.select(Item.active), parse="no")
        assert type(raw) is int
        with assert_raises(ResultValidationError):
            await tx.fetch_one(mariadb.select(Item.active), parse="strict")
        await tx.execute(mariadb.raw("UPDATE item SET active = 2"))
        with assert_raises(ResultValidationError):
            await tx.fetch_one(mariadb.select(Item.active))


@test(mark="slow")
async def datetime_contracts_only_interpret_native_fields_on_driver_input() -> None:
    seen: list[object] = []

    def observe(value: object) -> object:
        seen.append(value)
        return value

    class Appointment[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Appointment[mariadb.Row]]]
        instant: mariadb.Col[
            Annotated[mariadb.UtcDatetime, BeforeValidator(observe)]
        ] = mariadb.DateTime()
        local: mariadb.Col[mariadb.LocalDatetime] = mariadb.DateTime()

    instant = mariadb.UtcDatetime(datetime(2026, 1, 1, 1, 2, 3, 4, tzinfo=UTC))
    naive = instant.datetime.replace(tzinfo=None)
    local = mariadb.LocalDatetime(naive)
    with assert_raises(mariadb.ModelValidationError):
        Appointment(instant=naive, local=local)  # ty: ignore[invalid-argument-type]
    pending = Appointment(instant=instant, local=local)
    server = await load_fixture(provide_mariadb_server())
    async with (
        await initialized_database(server.config(), models=[Appointment]) as database,
        database.transaction() as tx,
    ):
        seen.clear()
        await tx.execute(mariadb.insert(pending))
        assert_eq(seen, [])
        result = await tx.fetch_one(mariadb.select(Appointment))
        assert_eq(seen, [naive])
        assert_eq(result.instant, instant)
        assert_eq(result.local, local)
        assert_eq(
            await tx.fetch_one(mariadb.select(Appointment), parse="no"),
            {"instant": naive, "local": naive},
        )
        assert_eq(seen, [naive])
