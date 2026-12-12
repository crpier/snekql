"""SQLite storage type and value codec tests."""

from __future__ import annotations

import math
import uuid
import warnings
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Any, ClassVar, cast

from pydantic import BaseModel, Json, PlainSerializer, ValidationError
from snektest import assert_eq, assert_false, assert_raises, assert_true, test

import snekql
from snekql._model_materialization import decode_model_row, encode_model_row
from snekql.sqlite import (
    PENDING_GENERATION,
    Blob,
    CurrentTimestamp,
    DatetimeError,
    Duration,
    ExecutionError,
    Integer,
    LexicalDecimalWarning,
    LocalDatetime,
    Model,
    ModelDeclarationError,
    ModelValidationError,
    Pending,
    QueryConstructionError,
    ReadType,
    Real,
    ResultValidationError,
    Row,
    Text,
    UtcDatetime,
    insert,
    select,
)
from tests.helpers import SQLITE_CODEC, initialized_database


@test()
def v1_exposes_only_sqlite_first_storage_classes() -> None:
    """Text has no length option and Varchar is not a v1 storage class."""

    assert_false(hasattr(snekql, "Varchar"))
    with assert_raises(TypeError):
        _ = Text()(length=255)  # ty: ignore[call-non-callable]


@test()
def storage_classes_expose_sqlite_metadata() -> None:
    """Column Types map to the four SQLite storage classes; the Logical Type
    (the annotation) decides the Python value, not the constructor."""

    with warnings.catch_warnings():
        warnings.simplefilter("always")

        class StorageExample[S = Pending](Model[S]):
            """Table model pairing each storage class with a logical type."""

            __row_type__: ClassVar[ReadType[StorageExample[Row]]]

            integer_value: StorageExample.Col[int] = Integer(nullable=False)
            real_value: StorageExample.Col[float] = Real(nullable=False)
            text_value: StorageExample.Col[str] = Text(nullable=False)
            blob_value: StorageExample.Col[bytes] = Blob(nullable=False)
            json_value: StorageExample.Col[Json[dict[str, object]]] = Text(
                nullable=False
            )
            boolean_value: StorageExample.Col[bool] = Integer(nullable=False)
            datetime_value: StorageExample.Col[UtcDatetime] = Text(nullable=False)

    columns = StorageExample.__snekql_columns__

    assert_eq(columns["integer_value"].storage_class, "INTEGER")
    assert_eq(columns["real_value"].storage_class, "REAL")
    assert_eq(columns["text_value"].storage_class, "TEXT")
    assert_eq(columns["blob_value"].storage_class, "BLOB")
    assert_eq(columns["json_value"].storage_class, "TEXT")
    assert_eq(columns["boolean_value"].storage_class, "INTEGER")
    assert_eq(columns["datetime_value"].storage_class, "TEXT")


@test()
def bool_binding_preserves_bool_and_parses_binary_integers() -> None:
    """A ``Col[bool]`` over ``Integer()`` stores 0/1 while the model holds bools."""

    class FeatureFlag[S = Pending](Model[S]):
        """Table model with a boolean flag stored as INTEGER."""

        __row_type__: ClassVar[ReadType[FeatureFlag[Row]]]

        enabled: FeatureFlag.Col[bool] = Integer(nullable=False)

    enabled = FeatureFlag(enabled=True)
    disabled = cast(
        "FeatureFlag[Row]",
        decode_model_row(FeatureFlag, {"enabled": 0}, backend="sqlite"),
    )
    _, encoded_enabled = encode_model_row(enabled, backend="sqlite")

    assert encoded_enabled["enabled"] is True
    assert disabled.enabled is False

    plan = SQLITE_CODEC.compile_select_plan(select(FeatureFlag), cardinality="one")
    with assert_raises(ResultValidationError) as raised:
        plan.materialize([(2,)])
    assert_eq(raised.exception.path, ("enabled",))


@test()
def decimal_text_preserves_serializer_output() -> None:
    """The column does not canonicalize a caller's string representation."""

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", LexicalDecimalWarning)

        class Price[S = Pending](Model[S]):
            __row_type__: ClassVar[ReadType[Price[Row]]]

            amount: Price.Col[
                Annotated[Decimal, PlainSerializer(str, return_type=str)]
            ] = Text(nullable=False)

    assert_eq([item.category for item in caught], [LexicalDecimalWarning])

    for text in ("1.500", "1E+2", "-0"):
        price = Price(amount=Decimal(text))
        assert_eq(str(price.amount), text)
        assert_eq(insert(price).compile().params, (text,))


@test()
def duration_encodes_to_integer_milliseconds() -> None:
    """Duration stores timedelta values as whole milliseconds."""

    class Timer[S = Pending](Model[S]):
        """Table model with duration storage."""

        __row_type__: ClassVar[ReadType[Timer[Row]]]

        elapsed: Timer.Col[Duration] = Integer(nullable=False)

    _, encoded_timer = encode_model_row(
        Timer(elapsed=timedelta(seconds=9)), backend="sqlite"
    )

    assert_eq(encoded_timer, {"elapsed": 9000})


@test()
def duration_decodes_integer_milliseconds() -> None:
    """Duration reads integer wire values as whole milliseconds."""

    class Timer[S = Pending](Model[S]):
        """Table model with duration storage."""

        __row_type__: ClassVar[ReadType[Timer[Row]]]

        elapsed: Timer.Col[Duration] = Integer(nullable=False)

    fetched = cast(
        "Timer[Row]",
        decode_model_row(Timer, {"elapsed": 9000}, backend="sqlite"),
    )

    assert_eq(fetched.elapsed, timedelta(seconds=9))


@test()
def duration_truncates_sub_millisecond_values() -> None:
    """Duration canonicalizes model values to whole milliseconds."""

    class Timer[S = Pending](Model[S]):
        """Table model with duration storage."""

        __row_type__: ClassVar[ReadType[Timer[Row]]]

        elapsed: Timer.Col[Duration] = Integer(nullable=False)

    timer = Timer(elapsed=timedelta(microseconds=1500))

    assert_eq(timer.elapsed, timedelta(milliseconds=1))


@test()
def duration_negative_values_round_trip_through_integer_milliseconds() -> None:
    """Duration stores negative timedeltas as negative milliseconds."""

    class Timer[S = Pending](Model[S]):
        """Table model with duration storage."""

        __row_type__: ClassVar[ReadType[Timer[Row]]]

        elapsed: Timer.Col[Duration] = Integer(nullable=False)

    _, encoded_timer = encode_model_row(
        Timer(elapsed=timedelta(seconds=-5)), backend="sqlite"
    )
    fetched = cast(
        "Timer[Row]",
        decode_model_row(Timer, encoded_timer, backend="sqlite"),
    )

    assert_eq(encoded_timer, {"elapsed": -5000})
    assert_eq(fetched.elapsed, timedelta(seconds=-5))


@test()
def duration_negative_sub_millisecond_values_truncate_down() -> None:
    """Negative Duration values truncate toward negative infinity."""

    class Timer[S = Pending](Model[S]):
        """Table model with duration storage."""

        __row_type__: ClassVar[ReadType[Timer[Row]]]

        elapsed: Timer.Col[Duration] = Integer(nullable=False)

    timer = Timer(elapsed=timedelta(microseconds=-500))

    assert_eq(timer.elapsed, timedelta(milliseconds=-1))


@test()
def duration_model_construction_accepts_integer_milliseconds() -> None:
    """Duration accepts raw integer milliseconds at model construction."""

    class Timer[S = Pending](Model[S]):
        """Table model with duration storage."""

        __row_type__: ClassVar[ReadType[Timer[Row]]]

        elapsed: Timer.Col[Duration] = Integer(nullable=False)

    timer = Timer(elapsed=cast("Any", 9000))

    assert_eq(timer.elapsed, timedelta(seconds=9))


@test()
def duration_milliseconds_respect_timedelta_limits() -> None:
    """The Python duration domain is narrower than a signed 64-bit integer."""

    class Timer[S = Pending](Model[S]):
        """Table model with duration storage."""

        __row_type__: ClassVar[ReadType[Timer[Row]]]

        elapsed: Timer.Col[Duration] = Integer(nullable=False)

    minimum = timedelta.min // timedelta(milliseconds=1)
    maximum = timedelta.max // timedelta(milliseconds=1)
    for boundary in (minimum, maximum):
        assert_eq(Timer.elapsed.encode(boundary, backend="sqlite"), boundary)
        assert_eq(
            Timer.elapsed.decode(boundary, backend="sqlite"),
            timedelta(milliseconds=boundary),
        )
    for overflow in (minimum - 1, maximum + 1, 2**63):
        with assert_raises(ModelValidationError):
            Timer.elapsed.encode(overflow, backend="sqlite")


@test()
def json_marker_binds_text_and_validates_driver_input() -> None:
    """Json accepts payloads on construction but requires JSON on reads."""

    class Event[S = Pending](Model[S]):
        """Table model with a JSON payload stored as TEXT."""

        __row_type__: ClassVar[ReadType[Event[Row]]]

        payload: Event.Col[Json[dict[str, object]]] = Text(nullable=False)

    event = Event(payload={"kind": "created", "count": 2})
    fetched = cast(
        "Event[Row]",
        decode_model_row(
            Event, {"payload": '{"kind":"created","count":2}'}, backend="sqlite"
        ),
    )
    _, encoded_event = encode_model_row(event, backend="sqlite")

    assert_eq(encoded_event, {"payload": '{"kind":"created","count":2}'})
    assert_eq(fetched.payload, {"kind": "created", "count": 2})
    with assert_raises(ValidationError):
        Event.payload.decode(event.payload, backend="sqlite")

    # Logical validation checks the annotated shape (dict[str, object]); JSON
    # serializability is a wire-codec concern, so a non-serializable value is
    # accepted at construction and rejected only when encoded for storage.
    not_serializable = Event(payload={"bad": {object()}})
    with assert_raises(ModelValidationError):
        _ = encode_model_row(not_serializable, backend="sqlite")

    plan = SQLITE_CODEC.compile_select_plan(select(Event), cardinality="one")
    with assert_raises(ResultValidationError) as raised:
        plan.materialize([("not json",)])
    assert_eq(raised.exception.path, ("payload",))


@test()
def json_marker_round_trips_rich_annotated_types() -> None:
    """``Json[T]`` encode/decode route through the column's pydantic adapter, so
    any type the annotation can validate also serializes and round-trips."""

    class Inner(BaseModel):
        x: int

    class ModelEvent[S = Pending](Model[S]):
        """Json column annotated with a pydantic model."""

        __row_type__: ClassVar[ReadType[ModelEvent[Row]]]

        payload: ModelEvent.Col[Json[Inner]] = Text(nullable=False)

    model_event = ModelEvent(payload=Inner(x=1))
    _, encoded_model = encode_model_row(model_event, backend="sqlite")
    assert_eq(encoded_model, {"payload": '{"x":1}'})
    fetched_model = cast(
        "ModelEvent[Row]",
        decode_model_row(ModelEvent, {"payload": '{"x":1}'}, backend="sqlite"),
    )
    assert_eq(fetched_model.payload, Inner(x=1))

    with warnings.catch_warnings():
        warnings.simplefilter("always")

        class WhenEvent[S = Pending](Model[S]):
            """Json column annotated with a datetime."""

            __row_type__: ClassVar[ReadType[WhenEvent[Row]]]

            when: WhenEvent.Col[Json[datetime]] = Text(nullable=False)

    moment = datetime(2026, 5, 31, 6, 30, 1, 987000, tzinfo=UTC)
    when_event = WhenEvent(when=moment)
    _, encoded_when = encode_model_row(when_event, backend="sqlite")
    assert_eq(encoded_when, {"when": '"2026-05-31T06:30:01.987000Z"'})
    fetched_when = cast(
        "WhenEvent[Row]",
        decode_model_row(
            WhenEvent, {"when": '"2026-05-31T06:30:01.987000Z"'}, backend="sqlite"
        ),
    )
    assert_eq(fetched_when.when, moment)


@test()
def unchecked_json_materialization_returns_driver_text() -> None:
    """Unchecked materialization leaves JSON text untouched."""

    class Inner(BaseModel):
        x: int

    class ModelEvent[S = Pending](Model[S]):
        """Json column annotated with a pydantic model."""

        __row_type__: ClassVar[ReadType[ModelEvent[Row]]]

        payload: ModelEvent.Col[Json[Inner]] = Text(nullable=False)

    raw = decode_model_row(
        ModelEvent, {"payload": '{"x":1}'}, backend="sqlite", parse="no"
    )
    assert_eq(raw, {"payload": '{"x":1}'})


@test()
def utc_datetime_handles_sub_minute_offsets_without_losing_the_instant() -> None:
    """Normalization uses the full historical offset before canonical serialization."""

    class Event[S = Pending](Model[S]):
        __row_type__: ClassVar[ReadType[Event[Row]]]
        at: Event.Col[UtcDatetime] = Text()

    instant = UtcDatetime(
        datetime(
            2026,
            5,
            31,
            12,
            0,
            1,
            tzinfo=timezone(timedelta(hours=3, minutes=6, seconds=52)),
        )
    )

    assert_eq(
        insert(Event(at=instant)).compile().params, ("2026-05-31T08:53:09.000000Z",)
    )


@test()
def civil_datetime_text_does_not_invent_a_timezone() -> None:
    """An explicitly local value serializes civil fields at full precision."""

    class Event[S = Pending](Model[S]):
        __row_type__: ClassVar[ReadType[Event[Row]]]
        at: Event.Col[LocalDatetime] = Text()

    civil = LocalDatetime(datetime(2026, 5, 31, 12, 0, 1, 987654))  # noqa: DTZ001

    assert_eq(insert(Event(at=civil)).compile().params, ("2026-05-31T12:00:01.987654",))


@test()
def utc_datetime_normalizes_and_serializes_order_preserving_text() -> None:
    """UtcDatetime stores canonical UTC microsecond text over SQLite Text."""

    class Event[S = Pending](Model[S]):
        """Table model with canonical database timestamp storage."""

        __row_type__: ClassVar[ReadType[Event[Row]]]

        happened_at: Event.Col[UtcDatetime] = Text(nullable=False)

    source = datetime(
        2026,
        7,
        1,
        17,
        30,
        0,
        987654,
        tzinfo=timezone(timedelta(hours=5, minutes=30)),
    )
    event = Event(happened_at=UtcDatetime(source))
    _, encoded_event = encode_model_row(event, backend="sqlite")

    assert_eq(
        event.happened_at,
        UtcDatetime(datetime(2026, 7, 1, 12, 0, 0, 987654, tzinfo=UTC)),
    )
    assert_eq(encoded_event, {"happened_at": "2026-07-01T12:00:00.987654Z"})

    whole_second = Event(
        happened_at=UtcDatetime(datetime(2026, 7, 1, 12, 0, 0, tzinfo=UTC))
    )
    _, encoded_whole_second = encode_model_row(whole_second, backend="sqlite")
    assert_eq(encoded_whole_second, {"happened_at": "2026-07-01T12:00:00.000000Z"})

    fetched = cast(
        "Event[Row]",
        decode_model_row(
            Event,
            {"happened_at": "2026-07-01T12:00:00.987654Z"},
            backend="sqlite",
        ),
    )
    assert_eq(fetched.happened_at, event.happened_at)

    with assert_raises(DatetimeError):
        _ = UtcDatetime(datetime(2026, 7, 1, 12, 0, 0))  # noqa: DTZ001


@test()
def uuid_logical_type_round_trips_as_text_and_blocks_like() -> None:
    """Explicit serialization to text does not make UUID a string domain."""

    class Account[S = Pending](Model[S]):
        """Table model with a client-generated UUID primary key."""

        __row_type__: ClassVar[ReadType[Account[Row]]]

        id: Account.Col[Annotated[uuid.UUID, PlainSerializer(str, return_type=str)]] = (
            Text(primary_key=True, default_factory=uuid.uuid4)
        )

    value = uuid.UUID("12345678-1234-5678-1234-567812345678")
    account = Account(id=value)
    _, encoded = encode_model_row(account, backend="sqlite")
    assert_eq(encoded, {"id": str(value)})

    fetched = cast(
        "Account[Row]",
        decode_model_row(Account, {"id": str(value)}, backend="sqlite"),
    )
    assert_eq(fetched.id, value)
    with assert_raises(ValidationError):
        Account.id.decode(str(value), backend="sqlite", parse="strict")

    with assert_raises(QueryConstructionError):
        _ = Account.id.like("1234%")  # ty: ignore[no-matching-overload]


@test()
def external_value_failures_are_wrapped_in_model_validation_error() -> None:
    """Default factories and codecs do not leak third-party exceptions."""

    def broken_default() -> Json[dict[str, int]]:
        msg = "outside validation failure"
        raise ValueError(msg)

    class ExternalValue[S = Pending](Model[S]):
        """Table model with an external default provider."""

        __row_type__: ClassVar[ReadType[ExternalValue[Row]]]

        payload: ExternalValue.Col[Json[dict[str, int]]] = Text(
            default_factory=broken_default
        )

    with assert_raises(ModelValidationError):
        _ = ExternalValue()


@test()
def current_timestamp_default_declares_a_server_filled_generated_column() -> None:
    """The SQL clock and omission of a Pending field are independent choices."""

    class CreatedEvent[S = Pending](Model[S]):
        """Valid server-filled timestamp column stored as TEXT."""

        __row_type__: ClassVar[ReadType[CreatedEvent[Row]]]

        created_at: CreatedEvent.GenCol[UtcDatetime] = Text(
            default=PENDING_GENERATION, server_default=CurrentTimestamp
        )
        name: CreatedEvent.Col[str] = Text(nullable=False)

    column = CreatedEvent.__snekql_columns__["created_at"]
    assert_true(column.server_default is CurrentTimestamp)
    assert_true(column.default is PENDING_GENERATION)

    # Omittable at construction: the database supplies the value.
    pending = CreatedEvent(name="first")
    assert_true(pending.created_at is PENDING_GENERATION)

    # An explicit value is still accepted.
    fixed = UtcDatetime(datetime(2020, 1, 1, tzinfo=UTC))
    explicit = CreatedEvent(name="second", created_at=fixed)
    assert_eq(explicit.created_at, fixed)

    with assert_raises(ModelDeclarationError):

        class NonGeneratedTimestamp[S = Pending](Model[S]):
            """A pending default requires a generated column."""

            __row_type__: ClassVar[ReadType[NonGeneratedTimestamp[Row]]]

            created_at: NonGeneratedTimestamp.Col[UtcDatetime] = Text(  # ty: ignore[invalid-assignment]
                default=PENDING_GENERATION,
                server_default=CurrentTimestamp,
            )

    with assert_raises(ModelDeclarationError):

        class TimestampWithFactory[S = Pending](
            Model[S],
        ):
            """A pending default and Python factory cannot both control omission."""

            __row_type__: ClassVar[ReadType[TimestampWithFactory[Row]]]

            created_at: TimestampWithFactory.GenCol[UtcDatetime] = Text(  # ty: ignore[no-matching-overload]
                default=PENDING_GENERATION,
                server_default=CurrentTimestamp,
                default_factory=lambda: datetime(2026, 5, 31, tzinfo=UTC),
            )


@test()
def nullable_column_round_trips_none_for_every_storage_class() -> None:
    """Optional types round-trip SQL NULL; plain str rejects it on reads."""

    class Profile[S = Pending](Model[S]):
        """Table model with one nullable column per SQLite storage class."""

        __row_type__: ClassVar[ReadType[Profile[Row]]]

        id: Profile.Col[int] = Integer(primary_key=True)
        count: Profile.Col[int | None] = Integer(nullable=True, default=None)
        rating: Profile.Col[float | None] = Real(nullable=True, default=None)
        nickname: Profile.Col[str | None] = Text(nullable=True, default=None)
        avatar: Profile.Col[bytes | None] = Blob(nullable=True, default=None)
        prefs: Profile.Col[Json[dict[str, int]] | None] = Text(
            nullable=True, default=None
        )

    profile = Profile(id=1)
    _, encoded = encode_model_row(profile, backend="sqlite")
    assert_eq(
        encoded,
        {
            "id": 1,
            "count": None,
            "rating": None,
            "nickname": None,
            "avatar": None,
            "prefs": None,
        },
    )

    fetched = cast(
        "Profile[Row]",
        decode_model_row(Profile, encoded, backend="sqlite"),
    )
    assert_true(fetched.count is None)
    assert_true(fetched.rating is None)
    assert_true(fetched.nickname is None)
    assert_true(fetched.avatar is None)
    assert_true(fetched.prefs is None)

    class Required[S = Pending](Model[S]):
        """Non-null column whose decode must reject a ``NULL`` from the driver."""

        __row_type__: ClassVar[ReadType[Required[Row]]]

        value: Required.Col[str] = Text(nullable=False)

    plan = SQLITE_CODEC.compile_select_plan(select(Required), cardinality="one")
    with assert_raises(ResultValidationError) as raised:
        plan.materialize([(None,)])
    assert_eq(raised.exception.path, ("value",))


@test()
def integer_binding_does_not_impose_signed_64_bit_limits() -> None:
    """Plain int binds unchanged both at and beyond the INTEGER limits."""

    class Counter[S = Pending](Model[S]):
        """Table model with a single INTEGER column."""

        __row_type__: ClassVar[ReadType[Counter[Row]]]

        value: Counter.Col[int] = Integer(nullable=False)

    for value in (-(2**63) - 1, -(2**63), 2**63 - 1, 2**63):
        counter = Counter(value=value)
        _, encoded = encode_model_row(counter, backend="sqlite")
        assert_eq(encoded, {"value": value})
        assert_eq(insert(counter).compile().params, (value,))


@test(mark="medium")
async def sqlite_storage_limits_apply_at_execution() -> None:
    """Boundary values persist, but one past a physical limit fails at execution."""

    class Limits[S = Pending](Model[S]):
        __row_type__: ClassVar[ReadType[Limits[Row]]]

        number: Limits.Col[int] = Integer()

    async with await initialized_database(
        database=":memory:", models=[Limits]
    ) as database:
        async with database.transaction() as tx:
            await tx.execute(insert(Limits(number=-(2**63))))
            await tx.execute(insert(Limits(number=2**63 - 1)))
            rows = await tx.fetch_all(select(Limits).order_by(Limits.number.asc()))
            assert_eq([row.number for row in rows], [-(2**63), 2**63 - 1])

        for invalid in (
            Limits(number=-(2**63) - 1),
            Limits(number=2**63),
        ):
            statement = insert(invalid)
            with assert_raises(ExecutionError) as raised:
                async with database.transaction() as tx:
                    await tx.execute(statement)
            assert_eq(raised.exception.params, statement.compile().params)


@test()
def float_binding_preserves_non_finite_values() -> None:
    """Use FiniteFloat, not the physical column, to forbid NaN and infinity."""

    class Reading[S = Pending](Model[S]):
        """Table model with a single REAL column."""

        __row_type__: ClassVar[ReadType[Reading[Row]]]

        value: Reading.Col[float] = Real(nullable=False)

    for value in (1.5, math.nan, math.inf, -math.inf):
        _, encoded = encode_model_row(Reading(value=value), backend="sqlite")
        bound = encoded["value"]
        assert isinstance(bound, float)
        if math.isnan(value):
            assert math.isnan(bound)
        else:
            assert_eq(bound, value)


@test()
def large_text_blob_and_json_values_round_trip_unchanged() -> None:
    """Large payloads are passed through the codec verbatim; SQLite imposes no
    practical size ceiling below its 1 GB default limit."""

    class Document[S = Pending](Model[S]):
        """Table model carrying sizable TEXT, BLOB, and JSON columns."""

        __row_type__: ClassVar[ReadType[Document[Row]]]

        body: Document.Col[str] = Text(nullable=False)
        raw: Document.Col[bytes] = Blob(nullable=False)
        tags: Document.Col[Json[list[str]]] = Text(nullable=False)

    body = "x" * 1_000_000
    raw = b"\x00\xff" * 500_000
    tags = [f"tag-{i}" for i in range(10_000)]
    document = Document(body=body, raw=raw, tags=tags)
    _, encoded = encode_model_row(document, backend="sqlite")

    fetched = cast(
        "Document[Row]",
        decode_model_row(Document, encoded, backend="sqlite"),
    )
    assert_eq(fetched.body, body)
    assert_eq(fetched.raw, raw)
    assert_eq(fetched.tags, tags)


@test()
def blob_parsing_uses_the_declared_bytes_contract() -> None:
    """Pydantic accepts bytearray by default but not memoryview."""

    class Attachment[S = Pending](Model[S]):
        """Table model with a single BLOB column."""

        __row_type__: ClassVar[ReadType[Attachment[Row]]]

        raw: Attachment.Col[bytes] = Blob(nullable=False)

    payload = b"\x00driver\xff"
    mutable = bytearray(payload)
    decoded = Attachment.raw.decode(mutable, backend="sqlite")
    assert_eq(decoded, payload)
    assert type(decoded) is bytes
    with assert_raises(ValidationError):
        Attachment.raw.decode(mutable, backend="sqlite", parse="strict")
    view = memoryview(payload)
    with assert_raises(ValidationError):
        Attachment.raw.decode(view, backend="sqlite")
    assert Attachment.raw.decode(view, backend="sqlite", parse="no") is view


@test()
def json_codec_preserves_insertion_key_order_and_nested_values() -> None:
    """The JSON wire codec keeps the payload's key order (no sorting) and
    faithfully round-trips arbitrarily nested objects and arrays."""

    class Payload[S = Pending](Model[S]):
        """Table model with a free-form JSON object column."""

        __row_type__: ClassVar[ReadType[Payload[Row]]]

        data: Payload.Col[Json[dict[str, object]]] = Text(nullable=False)

    nested: dict[str, object] = {
        "b": 1,
        "a": {"d": [1, 2, {"deep": True}], "c": None},
        "z": ["x", {"y": 2}],
    }
    _, encoded = encode_model_row(Payload(data=nested), backend="sqlite")

    # Keys serialize in insertion order ("b" before "a"), not sorted.
    assert_eq(
        encoded,
        {"data": '{"b":1,"a":{"d":[1,2,{"deep":true}],"c":null},"z":["x",{"y":2}]}'},
    )

    fetched = cast(
        "Payload[Row]",
        decode_model_row(Payload, encoded, backend="sqlite"),
    )
    assert_eq(fetched.data, nested)
