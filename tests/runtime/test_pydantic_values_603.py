"""Public declaration and binding behavior for the #603 value contracts."""

from datetime import UTC, datetime
from typing import Annotated, ClassVar

from pydantic import AfterValidator, Json, PlainSerializer, SerializationInfo, StrictInt
from snektest import assert_eq, assert_raises, test

from snekql import mariadb, sqlite
from snekql.errors import ModelValidationError


def _wire(value: int, info: SerializationInfo) -> str:
    return f"{info.mode}:{info.round_trip}:{value}"


type Increment = Annotated[
    int, AfterValidator(lambda value: value + 1), PlainSerializer(_wire)
]


class Record[S = sqlite.Pending](sqlite.Model[S]):
    __row_type__: ClassVar[sqlite.ReadType[Record[sqlite.Row]]]

    n: sqlite.Col[Increment] = sqlite.Text()
    strict: sqlite.Col[StrictInt] = sqlite.Integer(unique=True)


@test(mark="fast")
def application_and_query_inputs_validate_once_then_dump_in_round_trip_mode() -> None:
    record = Record(n="3", strict=1)  # ty: ignore[invalid-argument-type]
    assert_eq(record.n, 4)
    assert_eq(sqlite.insert(record).compile().params, ("python:True:4", 1))
    update = sqlite.update(Record).set(Record.n.to(4)).where(Record.n.eq(5))
    assert_eq(update.compile().params, ("python:True:5", "python:True:6"))
    query = sqlite.select(Record).where(Record.n.in_values([6, 7]))
    assert_eq(query.compile().params, ("python:True:7", "python:True:8"))
    with assert_raises(ModelValidationError):
        Record(n=0, strict=True)
    with assert_raises(ModelValidationError):
        sqlite.select(Record).where(Record.strict.eq(True)).compile()


type Encoded[T] = Json[T]


class Message[S = sqlite.Pending](sqlite.Model[S]):
    __row_type__: ClassVar[sqlite.ReadType[Message[sqlite.Row]]]

    body: sqlite.Col[Encoded[str]] = sqlite.Text()
    sql_null: sqlite.Col[Json[str] | None] = sqlite.Text()
    json_null: sqlite.Col[Json[str | None]] = sqlite.Text()
    nested: sqlite.Col[Json[Json[int]]] = sqlite.Text()


@test(mark="fast")
def json_application_values_and_driver_parameters_have_different_contracts() -> None:
    message = Message(
        body="hello",
        sql_null=None,
        json_null=None,
        nested="3",  # ty: ignore[invalid-argument-type]
    )
    assert_eq(message.body, "hello")
    assert_eq(message.nested, 3)
    assert_eq(sqlite.insert(message).compile().params, ('"hello"', None, "null", '"3"'))
    query = sqlite.select(Message).where(Message.body.eq("hello"))
    assert_eq(query.compile().params, ('"hello"',))
    with assert_raises(ModelValidationError):
        Message(body="hello", sql_null=None, json_null=None, nested=3)


@test(mark="fast")
def application_defaults_completion_and_nulls_use_the_python_contract() -> None:
    calls: list[int] = []

    def make_payload() -> dict[str, int]:
        calls.append(1)
        return {"n": 2}

    class Defaults[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Defaults[sqlite.Row]]]
        payload: sqlite.Col[Json[dict[str, Increment]]] = sqlite.Text(
            default_factory=make_payload
        )
        other: sqlite.Col[int | None] = sqlite.Integer(nullable=False, default=None)
        number: sqlite.Col[Increment] = sqlite.Text(default=5)

    assert_eq(calls, [])
    pending = Defaults()
    assert_eq(pending.payload, {"n": 3})
    assert_eq(pending.number, 6)
    assert_eq(pending.other, None)
    row = sqlite.complete(Defaults, payload={"n": 4}, other=None, number=6)
    assert_eq(row.payload, {"n": 5})
    assert_eq(row.number, 7)
    assert_eq(calls, [1])
    with assert_raises(ModelValidationError):
        Defaults(payload={}, number=None)  # ty: ignore[invalid-argument-type]


@test(mark="fast")
def batch_conflict_and_bounds_share_the_parameter_contract() -> None:
    batch = sqlite.insert_many(Record, [Record(n=1, strict=1), Record(n=2, strict=2)])
    statement = batch.on_conflict(Record.strict, action=sqlite.DoUpdate(Record.n.to(3)))
    assert_eq(
        statement.compile().params,
        ("python:True:2", 1, "python:True:3", 2, "python:True:4"),
    )
    bounds = sqlite.select(Record).where(Record.n.between(4, 5))
    assert_eq(bounds.compile().params, ("python:True:5", "python:True:6"))


@test(mark="fast")
def explicit_native_datetime_serializer_controls_the_parameter() -> None:
    def custom(_value: mariadb.UtcDatetime) -> str:
        return "custom"

    class Appointment[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Appointment[mariadb.Row]]]
        at: mariadb.Col[
            Annotated[mariadb.UtcDatetime, PlainSerializer(custom, return_type=str)]
        ] = mariadb.DateTime()

    value = mariadb.UtcDatetime(datetime(2026, 1, 1, tzinfo=UTC))
    assert_eq(mariadb.insert(Appointment(at=value)).compile().params, ("custom",))
    query = mariadb.select(Appointment.at).where(Appointment.at.eq(value))
    assert_eq(query.compile().params, ("custom",))
