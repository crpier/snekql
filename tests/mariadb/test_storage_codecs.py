"""MariaDB storage codec and value family tests."""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Any, ClassVar, cast

from pydantic import BaseModel, Json, PlainSerializer, ValidationError
from snektest import (
    assert_eq,
    assert_isinstance,
    assert_raises,
    assert_true,
    load_fixture,
    test,
)

from snekql import mariadb
from snekql._model_materialization import decode_model_row, encode_model_row
from snekql.mariadb import (
    PENDING_GENERATION,
    CurrentTimestamp,
    ModelDeclarationError,
    ModelValidationError,
    Pending,
    Row,
    UtcDatetime,
    insert,
    select,
)
from tests.helpers import (
    TemporaryMariaDBServer,
    initialized_database,
    provide_mariadb_server,
)

UuidText = Annotated[uuid.UUID, PlainSerializer(str, return_type=str)]


def _config_from_server(server: TemporaryMariaDBServer) -> mariadb.Config:
    """Build a MariaDB config for the shared local test server."""

    return server.config()


@test()
def mariadb_storage_codecs_encode_and_decode_representative_values() -> None:
    """Binding and parsing follow the annotation, not the physical storage."""

    class Event[S = Pending](mariadb.Model[S]):
        """Model used to bind MariaDB descriptors for direct codec checks."""

        __row_type__: ClassVar[mariadb.ReadType[Event[Row]]]

        flag: Event.Col[bool] = mariadb.Boolean(nullable=False)
        payload: Event.Col[Json[dict[str, object]]] = mariadb.Json(nullable=False)
        plain: Event.Col[dict[str, object]] = mariadb.Json(nullable=False)
        happened_at: Event.Col[UtcDatetime] = mariadb.DateTime(nullable=False)

    timestamp = UtcDatetime(datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC))

    assert Event.flag.encode(True, backend="mariadb") is True
    assert Event.flag.decode(0, backend="mariadb") is False
    assert_eq(Event.plain.encode({"ok": True}, backend="mariadb"), {"ok": True})
    with assert_raises(ValidationError):
        Event.plain.decode('{"ok":true}', backend="mariadb")
    assert_eq(Event.payload.encode({"ok": True}, backend="mariadb"), '{"ok":true}')
    assert_eq(Event.payload.decode('{"ok":true}', backend="mariadb"), {"ok": True})
    assert_eq(
        Event.happened_at.encode(timestamp, backend="mariadb"),
        "2026-01-02 03:04:05.678901",
    )
    assert_eq(
        Event.happened_at.decode(
            datetime(2026, 1, 2, 3, 4, 5, 678000),  # noqa: DTZ001
            backend="mariadb",
        ),
        UtcDatetime(datetime(2026, 1, 2, 3, 4, 5, 678000, tzinfo=UTC)),
    )


@test()
def mariadb_duration_encodes_to_integer_milliseconds() -> None:
    """Duration stores timedelta values as whole milliseconds."""

    class Timer[S = Pending](mariadb.Model[S]):
        """Model binding a Duration descriptor for direct codec checks."""

        __row_type__: ClassVar[mariadb.ReadType[Timer[Row]]]

        elapsed: Timer.Col[mariadb.Duration] = mariadb.Integer(nullable=False)

    _, encoded_timer = encode_model_row(
        Timer(elapsed=timedelta(seconds=9)), backend="mariadb"
    )

    assert_eq(encoded_timer, {"elapsed": 9000})


@test()
def mariadb_duration_decodes_integer_milliseconds() -> None:
    """Duration reads integer wire values as whole milliseconds."""

    class Timer[S = Pending](mariadb.Model[S]):
        """Model binding a Duration descriptor for direct codec checks."""

        __row_type__: ClassVar[mariadb.ReadType[Timer[Row]]]

        elapsed: Timer.Col[mariadb.Duration] = mariadb.Integer(nullable=False)

    fetched = cast(
        "Timer[Row]",
        decode_model_row(Timer, {"elapsed": 9000}, backend="mariadb"),
    )

    assert_eq(fetched.elapsed, timedelta(seconds=9))


@test()
def mariadb_duration_truncates_sub_millisecond_values() -> None:
    """Duration canonicalizes model values to whole milliseconds."""

    class Timer[S = Pending](mariadb.Model[S]):
        """Model binding a Duration descriptor for direct codec checks."""

        __row_type__: ClassVar[mariadb.ReadType[Timer[Row]]]

        elapsed: Timer.Col[mariadb.Duration] = mariadb.Integer(nullable=False)

    assert_eq(
        Timer(elapsed=timedelta(microseconds=1500)).elapsed, timedelta(milliseconds=1)
    )


@test()
def mariadb_duration_negative_values_use_negative_integer_milliseconds() -> None:
    """Duration stores negative timedeltas as negative milliseconds."""

    class Timer[S = Pending](mariadb.Model[S]):
        """Model binding a Duration descriptor for direct codec checks."""

        __row_type__: ClassVar[mariadb.ReadType[Timer[Row]]]

        elapsed: Timer.Col[mariadb.Duration] = mariadb.Integer(nullable=False)

    encoded = Timer.elapsed.encode(timedelta(seconds=-5), backend="mariadb")

    assert_eq(encoded, -5000)
    assert_eq(Timer.elapsed.decode(encoded, backend="mariadb"), timedelta(seconds=-5))


@test()
def mariadb_duration_negative_sub_millisecond_values_truncate_down() -> None:
    """Negative Duration values truncate toward negative infinity."""

    class Timer[S = Pending](mariadb.Model[S]):
        """Model binding a Duration descriptor for direct codec checks."""

        __row_type__: ClassVar[mariadb.ReadType[Timer[Row]]]

        elapsed: Timer.Col[mariadb.Duration] = mariadb.Integer(nullable=False)

    assert_eq(
        Timer(elapsed=timedelta(microseconds=-500)).elapsed, timedelta(milliseconds=-1)
    )


@test()
def mariadb_duration_model_construction_accepts_integer_milliseconds() -> None:
    """Duration accepts raw integer milliseconds at model construction."""

    class Timer[S = Pending](mariadb.Model[S]):
        """Model binding a Duration descriptor for direct codec checks."""

        __row_type__: ClassVar[mariadb.ReadType[Timer[Row]]]

        elapsed: Timer.Col[mariadb.Duration] = mariadb.Integer(nullable=False)

    assert_eq(Timer(elapsed=cast("Any", 9000)).elapsed, timedelta(seconds=9))


@test()
def mariadb_duration_milliseconds_respect_timedelta_limits() -> None:
    """The Python duration domain is narrower than a signed 64-bit integer."""

    class Timer[S = Pending](mariadb.Model[S]):
        """Model binding a Duration descriptor for direct codec checks."""

        __row_type__: ClassVar[mariadb.ReadType[Timer[Row]]]

        elapsed: Timer.Col[mariadb.Duration] = mariadb.Integer(nullable=False)

    minimum = timedelta.min // timedelta(milliseconds=1)
    maximum = timedelta.max // timedelta(milliseconds=1)
    for boundary in (minimum, maximum):
        assert_eq(Timer.elapsed.encode(boundary, backend="mariadb"), boundary)
        assert_eq(
            Timer.elapsed.decode(boundary, backend="mariadb"),
            timedelta(milliseconds=boundary),
        )
    for overflow in (minimum - 1, maximum + 1, 2**63):
        with assert_raises(ModelValidationError):
            Timer.elapsed.encode(overflow, backend="mariadb")


@test()
def mariadb_decimal_bindings_use_declared_python_constraints() -> None:
    """SQL precision does not replace the declared input contract."""

    class Price[S = Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Price[Row]]]

        amount: Price.Col[Decimal] = mariadb.Decimal(5, 2, nullable=False)

    for value in (Decimal("999.99"), Decimal("1000.00"), Decimal("1.234")):
        assert_eq(insert(Price(amount=value)).compile().params, (value,))
    with assert_raises(ModelValidationError):
        Price(amount=Decimal("NaN"))


@test()
def mariadb_json_codec_round_trips_rich_annotated_types() -> None:
    """MariaDB Json codec routes through the column's pydantic adapter, so rich
    annotated types serialize, validate, and round-trip symmetrically."""

    class Inner(BaseModel):
        x: int

    class RichEvent[S = Pending](mariadb.Model[S]):
        """Json column annotated with a pydantic model."""

        __row_type__: ClassVar[mariadb.ReadType[RichEvent[Row]]]

        payload: RichEvent.Col[Json[Inner]] = mariadb.Json(nullable=False)

    assert_eq(RichEvent.payload.encode(Inner(x=1), backend="mariadb"), '{"x":1}')
    assert_eq(RichEvent.payload.decode('{"x":1}', backend="mariadb"), Inner(x=1))
    # Json also accepts bytes; unchecked reads must not turn them into text.
    assert_eq(RichEvent.payload.decode(b'{"x":1}', backend="mariadb"), Inner(x=1))
    assert_eq(
        RichEvent.payload.decode(b'{"x":1}', backend="mariadb", parse="no"),
        b'{"x":1}',
    )


@test()
def mariadb_uuid_codec_round_trips_through_the_pydantic_scalar_path() -> None:
    """Native UUID storage alone does not stringify the Python value."""

    class Account[S = Pending](mariadb.Model[S]):
        """Model binding a native MariaDB Uuid descriptor."""

        __row_type__: ClassVar[mariadb.ReadType[Account[Row]]]

        account_id: Account.Col[UuidText] = mariadb.Uuid(nullable=False)
        plain: Account.Col[uuid.UUID] = mariadb.Uuid(nullable=False)

    value = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert_eq(Account.plain.encode(value, backend="mariadb"), value)
    assert_eq(Account.account_id.encode(value, backend="mariadb"), str(value))
    with assert_raises(ValidationError):
        Account.account_id.decode(str(value), backend="mariadb", parse="strict")
    assert_eq(Account.account_id.decode(str(value), backend="mariadb"), value)


@test()
def mariadb_datetime_codec_decodes_native_driver_datetimes() -> None:
    """The explicit native UTC contract interprets naive driver datetimes as UTC."""

    class Event[S = Pending](mariadb.Model[S]):
        """Model binding a MariaDB DateTime descriptor for direct codec checks."""

        __row_type__: ClassVar[mariadb.ReadType[Event[Row]]]

        happened_at: Event.Col[UtcDatetime] = mariadb.DateTime(nullable=False)

    naive = datetime(2026, 1, 2, 3, 4, 5, 678000)  # noqa: DTZ001
    assert_eq(
        Event.happened_at.decode(naive, backend="mariadb"),
        UtcDatetime(datetime(2026, 1, 2, 3, 4, 5, 678000, tzinfo=UTC)),
    )

    aware = datetime(
        2026, 1, 2, 3, 4, 5, 678000, tzinfo=timezone(timedelta(hours=5, minutes=30))
    )
    assert_eq(Event.happened_at.decode(aware, backend="mariadb"), UtcDatetime(aware))


@test()
def mariadb_datetime_codec_rejects_naive_datetimes_on_encode() -> None:
    """A native ``DateTime`` column stores UTC text with no offset. Encoding a
    naive datetime would force snekql to assume a timezone (previously the
    machine's local zone via ``astimezone``), so the same wall-clock value would
    land as a different instant depending on where the write ran. Reject naive
    input outright rather than guess; awareness is opt-in via the logical type."""

    class Event[S = Pending](mariadb.Model[S]):
        """Model binding a MariaDB DateTime descriptor for direct codec checks."""

        __row_type__: ClassVar[mariadb.ReadType[Event[Row]]]

        happened_at: Event.Col[UtcDatetime] = mariadb.DateTime(nullable=False)

    naive = datetime(2026, 1, 2, 3, 4, 5, 678000)  # noqa: DTZ001
    with assert_raises(ModelValidationError):
        _ = Event.happened_at.encode(naive, backend="mariadb")

    # Aware datetimes are unaffected: they carry the offset needed to reduce to a
    # single unambiguous UTC instant.
    aware = UtcDatetime(
        datetime(
            2026, 1, 2, 3, 4, 5, 678000, tzinfo=timezone(timedelta(hours=5, minutes=30))
        )
    )
    assert_eq(
        Event.happened_at.encode(aware, backend="mariadb"),
        "2026-01-01 21:34:05.678000",
    )


@test()
def mariadb_server_defaults_require_generated_datetime_columns() -> None:
    """CurrentTimestamp keeps the existing generated-column declaration rules."""

    with assert_raises(ModelDeclarationError):

        class BadEvent[S = Pending](mariadb.Model[S]):
            """Pending defaults require GenCol even with a SQL clock."""

            __row_type__: ClassVar[mariadb.ReadType[BadEvent[Row]]]

            created_at: BadEvent.Col[UtcDatetime] = mariadb.DateTime(  # ty: ignore[invalid-assignment]
                default=PENDING_GENERATION,
                server_default=CurrentTimestamp,
            )

    with assert_raises(ModelDeclarationError):

        class BadCounter[S = Pending](mariadb.Model[S]):
            """Invalid MariaDB model using auto increment outside a primary key."""

            __row_type__: ClassVar[mariadb.ReadType[BadCounter[Row]]]

            count: BadCounter.Col[int] = mariadb.Integer(auto_increment=True)


@test()
def mariadb_nullable_columns_round_trip_none_and_reject_required_nulls() -> None:
    """Optional types accept None; plain str rejects driver NULL."""

    class Profile[S = Pending](mariadb.Model[S]):
        """Model with a nullable column per representative MariaDB family."""

        __row_type__: ClassVar[mariadb.ReadType[Profile[Row]]]

        rating: Profile.Col[float | None] = mariadb.Real(nullable=True, default=None)
        nickname: Profile.Col[str | None] = mariadb.Text(nullable=True, default=None)
        prefs: Profile.Col[Json[dict[str, int]] | None] = mariadb.Json(
            nullable=True, default=None
        )
        flag: Profile.Col[bool | None] = mariadb.Boolean(nullable=True, default=None)
        seen_at: Profile.Col[UtcDatetime | None] = mariadb.DateTime(
            nullable=True, default=None
        )

    for column in (
        Profile.rating,
        Profile.nickname,
        Profile.prefs,
        Profile.flag,
        Profile.seen_at,
    ):
        assert_true(column.encode(None, backend="mariadb") is None)
        assert_true(column.decode(None, backend="mariadb") is None)

    class Required[S = Pending](mariadb.Model[S]):
        """Non-null column whose decode must reject a driver ``NULL``."""

        __row_type__: ClassVar[mariadb.ReadType[Required[Row]]]

        value: Required.Col[str] = mariadb.Text(nullable=False)

    with assert_raises(ValidationError):
        _ = Required.value.decode(None, backend="mariadb", parse="default")


@test()
def mariadb_integer_binding_does_not_impose_bigint_limits() -> None:
    """Plain int binds unchanged both at and beyond the BIGINT limits."""

    class Counter[S = Pending](mariadb.Model[S]):
        """Model with a single BIGINT column."""

        __row_type__: ClassVar[mariadb.ReadType[Counter[Row]]]

        value: Counter.Col[int] = mariadb.Integer(nullable=False)

    for value in (-(2**63) - 1, -(2**63), 2**63 - 1, 2**63):
        assert_eq(Counter.value.encode(value, backend="mariadb"), value)
        assert_eq(insert(Counter(value=value)).compile().params, (value,))


@test(mark="medium")
async def mariadb_storage_limits_apply_at_execution() -> None:
    """Boundary values persist, but one past a physical limit fails at execution."""

    class Limits[S = Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Limits[Row]]]
        __tablename__ = "codec_storage_limits"

        number: Limits.Col[int] = mariadb.Integer()
        label: Limits.Col[str] = mariadb.Text(default="")
        data: Limits.Col[bytes] = mariadb.Blob(default=b"")

    server = await load_fixture(provide_mariadb_server())
    async with await initialized_database(server.config(), models=[Limits]) as database:
        async with database.transaction() as tx:
            await tx.execute(insert(Limits(number=-(2**63))))
            await tx.execute(
                insert(Limits(number=2**63 - 1, label="x" * 255, data=b"x" * 65535))
            )
            rows = await tx.fetch_all(select(Limits).order_by(Limits.number.asc()))
            assert_eq([row.number for row in rows], [-(2**63), 2**63 - 1])
            assert_eq(rows[1].label, "x" * 255)
            assert_eq(rows[1].data, b"x" * 65535)

        for invalid in (
            Limits(number=-(2**63) - 1),
            Limits(number=2**63),
            Limits(number=0, label="x" * 256),
            Limits(number=0, data=b"x" * 65536),
        ):
            statement = insert(invalid)
            with assert_raises(mariadb.ExecutionError) as raised:
                async with database.transaction() as tx:
                    await tx.execute(statement)
            assert_eq(raised.exception.params, statement.compile().params)


@test()
def mariadb_float_binding_preserves_non_finite_values() -> None:
    """Use FiniteFloat, not the physical column, to forbid NaN and infinity."""

    class Reading[S = Pending](mariadb.Model[S]):
        """Model with a single DOUBLE column."""

        __row_type__: ClassVar[mariadb.ReadType[Reading[Row]]]

        value: Reading.Col[float] = mariadb.Real(nullable=False)

    for value in (1.5, math.nan, math.inf, -math.inf):
        _, encoded = encode_model_row(Reading(value=value), backend="mariadb")
        bound = encoded["value"]
        assert isinstance(bound, float)
        if math.isnan(value):
            assert math.isnan(bound)
        else:
            assert_eq(bound, value)


@test()
def mariadb_json_codec_preserves_insertion_key_order() -> None:
    """The MariaDB Json wire codec keeps the payload's key order (no sorting) and
    round-trips nested values."""

    class Payload[S = Pending](mariadb.Model[S]):
        """Model with a free-form JSON object column."""

        __row_type__: ClassVar[mariadb.ReadType[Payload[Row]]]

        data: Payload.Col[Json[dict[str, object]]] = mariadb.Json(nullable=False)

    nested: dict[str, object] = {"b": 1, "a": {"d": [1, 2], "c": None}}
    encoded = Payload.data.encode(nested, backend="mariadb")
    assert_eq(encoded, '{"b":1,"a":{"d":[1,2],"c":null}}')
    assert_eq(Payload.data.decode(encoded, backend="mariadb"), nested)


@test()
def mariadb_boolean_codec_normalizes_driver_tinyint_to_bool() -> None:
    """Binding keeps bool; default parsing accepts the driver tinyint."""

    class Flagged[S = Pending](mariadb.Model[S]):
        """Model with a non-null and a nullable BOOLEAN column."""

        __row_type__: ClassVar[mariadb.ReadType[Flagged[Row]]]

        enabled: Flagged.Col[bool] = mariadb.Boolean(nullable=False)
        verified: Flagged.Col[bool | None] = mariadb.Boolean(
            nullable=True, default=None
        )

    assert Flagged.enabled.encode(True, backend="mariadb") is True
    assert Flagged.enabled.encode(False, backend="mariadb") is False

    for driver_value in (0, 1):
        decoded = Flagged.enabled.decode(driver_value, backend="mariadb")
        assert_isinstance(decoded, bool)
        assert_eq(decoded, bool(driver_value))

    assert_true(Flagged.verified.encode(None, backend="mariadb") is None)
    assert_true(Flagged.verified.decode(None, backend="mariadb") is None)


@test()
def mariadb_text_and_blob_binding_preserves_oversized_values() -> None:
    """Storage limits must not truncate or reject values during binding."""

    class Document[S = Pending](mariadb.Model[S]):
        """Model carrying length-bounded TEXT and BLOB columns plus JSON."""

        __row_type__: ClassVar[mariadb.ReadType[Document[Row]]]

        body: Document.Col[str] = mariadb.Text(nullable=False)
        raw: Document.Col[bytes] = mariadb.Blob(nullable=False)
        tags: Document.Col[Json[list[str]]] = mariadb.Json(nullable=False)

    # Boundary values encode unchanged.
    assert_eq(Document.body.encode("x" * 255, backend="mariadb"), "x" * 255)
    assert_eq(Document.raw.encode(b"\x00" * 65535, backend="mariadb"), b"\x00" * 65535)

    assert_eq(Document.body.encode("x" * 256, backend="mariadb"), "x" * 256)
    assert_eq(Document.raw.encode(b"\x00" * 65536, backend="mariadb"), b"\x00" * 65536)

    # JSON (LONGTEXT-backed) carries large payloads verbatim.
    big_tags = [f"tag-{i}" for i in range(10_000)]
    encoded = Document.tags.encode(big_tags, backend="mariadb")
    assert_eq(Document.tags.decode(encoded, backend="mariadb"), big_tags)


@test()
def mariadb_blob_parsing_uses_the_declared_bytes_contract() -> None:
    """Pydantic accepts bytearray by default but not memoryview."""

    class Attachment[S = Pending](mariadb.Model[S]):
        """Model with a single BLOB column."""

        __row_type__: ClassVar[mariadb.ReadType[Attachment[Row]]]

        raw: Attachment.Col[bytes] = mariadb.Blob(nullable=False)

    payload = b"\x00driver\xff"
    mutable = bytearray(payload)
    decoded = Attachment.raw.decode(mutable, backend="mariadb")
    assert_eq(decoded, payload)
    assert type(decoded) is bytes
    with assert_raises(ValidationError):
        Attachment.raw.decode(mutable, backend="mariadb", parse="strict")
    view = memoryview(payload)
    with assert_raises(ValidationError):
        Attachment.raw.decode(view, backend="mariadb")
    assert Attachment.raw.decode(view, backend="mariadb", parse="no") is view


@test(mark="medium")
async def mariadb_value_families_round_trip_through_runtime() -> None:
    """MariaDB round trips the initial value families through a live database."""

    server = await load_fixture(provide_mariadb_server())

    class Event[S = Pending](mariadb.Model[S]):
        """Model covering MariaDB value family round trips."""

        __row_type__: ClassVar[mariadb.ReadType[Event[Row]]]

        __tablename__ = "issue40_event_values"

        id: Event.GenCol[int] = mariadb.Integer(
            primary_key=True,
            auto_increment=True,
            default=PENDING_GENERATION,
        )
        account_id: Event.Col[UuidText] = mariadb.Uuid(nullable=False)
        amount: Event.Col[float] = mariadb.Real(nullable=False)
        content: Event.Col[bytes] = mariadb.Blob(nullable=False)
        created_at: Event.GenCol[UtcDatetime] = mariadb.DateTime(
            default=PENDING_GENERATION,
            server_default=CurrentTimestamp,
        )
        enabled: Event.Col[bool] = mariadb.Boolean(nullable=False)
        happened_at: Event.Col[UtcDatetime] = mariadb.DateTime(nullable=False)
        message: Event.Col[str] = mariadb.Text(nullable=False)
        payload: Event.Col[Json[dict[str, Any]]] = mariadb.Json(nullable=False)

    database = await initialized_database(_config_from_server(server), models=[Event])
    happened_at = UtcDatetime(datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC))
    account_id = uuid.uuid4()
    try:
        async with database.transaction() as tx:
            await tx.execute(
                insert(
                    Event(
                        account_id=account_id,
                        amount=12.5,
                        content=b"hello",
                        enabled=True,
                        happened_at=happened_at,
                        message="created",
                        payload={"count": 2, "ok": True},
                    )
                )
            )
            event = await tx.fetch_one(select(Event))
            raw = await tx.fetch_one(select(Event), parse="no")
            assert isinstance(raw, dict)
            assert type(raw["enabled"]) is int
            assert_eq(raw["enabled"], 1)
            assert_eq(raw["happened_at"], happened_at.datetime.replace(tzinfo=None))
            assert_eq(raw["payload"], '{"count":2,"ok":true}')
    finally:
        await database.close()

    assert_isinstance(event.id, int)
    assert_eq(event.account_id, account_id)
    assert_eq(event.amount, 12.5)
    assert_eq(event.content, b"hello")
    assert_isinstance(event.created_at, UtcDatetime)
    assert event.enabled is True
    assert_eq(event.happened_at, happened_at)
    assert_eq(event.message, "created")
    assert_eq(event.payload, {"count": 2, "ok": True})
