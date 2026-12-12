"""Optional field-level Json markers select decoded-payload JSON storage."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, ClassVar, Literal

from annotated_types import MinLen
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    Json,
    PlainSerializer,
    computed_field,
)
from snektest import Param, assert_eq, assert_raises, test

from snekql import sqlite
from snekql.errors import (
    ModelDeclarationError,
    ModelValidationError,
    ResultValidationError,
)
from tests.helpers import initialized_database


class Document[S = sqlite.Pending](sqlite.Model[S]):
    """A JSON marker wrapped in a nullable field annotation."""

    __row_type__: ClassVar[sqlite.ReadType[Document[sqlite.Row]]]

    id: Document.Col[int] = sqlite.Integer(primary_key=True)
    payload: Document.Col[Json[list[int]] | None] = sqlite.Text()


@test(mark="medium")
async def optional_json_round_trips_decoded_payload() -> None:
    """Adding None to a Json annotation does not require encoded JSON input."""

    async with await initialized_database(
        database=":memory:", models=[Document]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(sqlite.insert(Document(id=1, payload=[1, 2])))

        async with database.transaction() as tx:
            payload = await tx.fetch_one(sqlite.select(Document.payload))

    assert_eq(payload, [1, 2])


class InnerOptional[S = sqlite.Pending](sqlite.Model[S]):
    """The optional union may also be inside the field's Json marker."""

    __row_type__: ClassVar[sqlite.ReadType[InnerOptional[sqlite.Row]]]

    id: InnerOptional.Col[int] = sqlite.Integer(primary_key=True)
    payload: InnerOptional.Col[Json[list[int] | None]] = sqlite.Text()


@test(mark="medium")
async def optional_json_construction_and_assignment_round_trip() -> None:
    """The outer optional writes SQL NULL; the inner optional writes JSON null."""

    async with await initialized_database(
        database=":memory:", models=[Document, InnerOptional]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(sqlite.insert(Document(id=1, payload=None)))
            await setup.execute(sqlite.insert(InnerOptional(id=1, payload=None)))

        async with database.transaction() as tx:
            assert_eq(await tx.fetch_one(sqlite.select(Document.payload)), None)
            assert_eq(await tx.fetch_one(sqlite.select(InnerOptional.payload)), None)
            assert_eq(
                await tx.fetch_one(
                    sqlite.select(Document.id.count()).where(Document.payload.is_null())
                ),
                1,
            )
            assert_eq(
                await tx.fetch_one(
                    sqlite.select(InnerOptional.id.count()).where(
                        InnerOptional.payload.is_null()
                    )
                ),
                0,
            )

        async with database.transaction() as tx:
            await tx.execute(
                sqlite.update(Document).set(Document.payload.to([3, 4])).all()
            )
            await tx.execute(
                sqlite.update(InnerOptional).set(InnerOptional.payload.to([3, 4])).all()
            )

        async with database.transaction() as tx:
            assert_eq(await tx.fetch_one(sqlite.select(Document.payload)), [3, 4])
            assert_eq(await tx.fetch_one(sqlite.select(InnerOptional.payload)), [3, 4])


@test(mark="fast")
def optional_json_retains_constraints_and_validator_order() -> None:
    """Removing a field marker preserves inner and outer Annotated metadata."""

    calls: list[str] = []

    def before(value: object) -> object:
        calls.append("before")
        return value

    def after(value: object) -> object:
        calls.append("after")
        return value

    class Constrained[S = sqlite.Pending](sqlite.Model[S]):
        """A constrained payload inside an optional JSON field wrapper."""

        __row_type__: ClassVar[sqlite.ReadType[Constrained[sqlite.Row]]]

        payload: Constrained.Col[
            Annotated[
                Json[Annotated[list[int], MinLen(1), BeforeValidator(before)]] | None,
                AfterValidator(after),
            ]
        ] = sqlite.Text()

    assert_eq(Constrained(payload=[1]).payload, [1])
    assert_eq(calls, ["before", "after"])
    with assert_raises(ModelValidationError):
        Constrained(payload=[])
    with assert_raises(ModelValidationError):
        Constrained.payload.to([])


@test(mark="medium")
async def optional_json_preserves_custom_serialization() -> None:
    """Field payload serializers keep their chosen JSON representation."""

    def ordered(value: list[int]) -> list[int]:
        return sorted(value)

    class Serialized[S = sqlite.Pending](sqlite.Model[S]):
        """A JSON list with a canonical order on the wire."""

        __row_type__: ClassVar[sqlite.ReadType[Serialized[sqlite.Row]]]

        payload: Serialized.Col[
            Json[Annotated[list[int], PlainSerializer(ordered)]] | None
        ] = sqlite.Text()

    async with await initialized_database(
        database=":memory:", models=[Serialized]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(sqlite.insert(Serialized(payload=[3, 1])))
        async with database.transaction() as tx:
            assert_eq(await tx.fetch_one(sqlite.select(Serialized.payload)), [1, 3])


@test(mark="medium")
async def nested_payload_json_items_round_trip() -> None:
    """Validated reads decode nested JSON strings back into logical values."""

    class Nested[S = sqlite.Pending](sqlite.Model[S]):
        """Nested JSON strings remain a payload-level Pydantic feature."""

        __row_type__: ClassVar[sqlite.ReadType[Nested[sqlite.Row]]]

        payload: Nested.Col[Json[list[Json[int]]] | None] = sqlite.Text()

    pending = Nested(payload=["1"])  # ty: ignore[invalid-argument-type]
    assert_eq(pending.payload, [1])
    with assert_raises(ModelValidationError):
        Nested(payload=[1])

    async with await initialized_database(
        database=":memory:", models=[Nested]
    ) as database:
        async with database.transaction() as tx:
            await tx.execute(sqlite.insert(pending))
        async with database.transaction() as tx:
            assert_eq(await tx.fetch_one(sqlite.select(Nested.payload)), [1])


@test(mark="medium")
async def round_trip_omits_computed_wire_fields_even_without_nested_json() -> None:
    """Legacy computed keys remain readable but are not part of new JSON bindings."""

    class Payload(BaseModel):
        n: int
        format: dict[str, str] = {"type": "json"}

        @computed_field
        @property
        def twice(self) -> int:
            return self.n * 2

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        id: sqlite.Col[int] = sqlite.Integer(primary_key=True)
        payload: sqlite.Col[Json[Payload]] = sqlite.Text()

    async with (
        await initialized_database(database=":memory:", models=[Entry]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(
            sqlite.raw(
                "INSERT INTO entry VALUES (1, ?)",
                params=(Payload(n=3).model_dump_json(),),
            )
        )
        await tx.execute(sqlite.insert(Entry(id=2, payload=Payload(n=3))))
        query = (
            sqlite.select(Entry.id)
            .where(Entry.payload.eq(Payload(n=3)))
            .order_by(Entry.id.asc())
        )
        assert_eq(await tx.fetch_all(query), [2])
        assert_eq(
            await tx.fetch_all(sqlite.select(Entry.payload).order_by(Entry.id.asc())),
            [Payload(n=3), Payload(n=3)],
        )


@test(mark="medium")
async def json_with_pydantic_field_alias_reads_its_own_stored_payload() -> None:
    """Accept alias-based input and decode the persisted field-name JSON."""

    class Payload(BaseModel):
        n: int = Field(alias="value")

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        payload: sqlite.Col[Json[Payload]] = sqlite.Text()

    payload = Payload(value=3)
    async with (
        await initialized_database(database=":memory:", models=[Entry]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(sqlite.insert(Entry(payload=payload)))
        assert_eq(await tx.fetch_one(sqlite.select(Entry.payload)), payload)
        assert_eq(
            await tx.fetch_one(sqlite.select(Entry.payload), parse="no"), '{"n":3}'
        )
        await tx.execute(
            sqlite.raw("UPDATE entry SET payload = ?", params=('{"value":3}',))
        )
        assert_eq(await tx.fetch_one(sqlite.select(Entry.payload)), payload)


@test(
    [
        Param[Literal["forbid", "allow"]]("forbid", name="forbid"),
        Param[Literal["forbid", "allow"]]("allow", name="allow"),
    ],
    mark="medium",
)
async def json_payload_omits_computed_keys_that_would_be_read_as_extra_input(
    extra: Literal["forbid", "allow"],
) -> None:
    class StrictRecord(BaseModel):
        model_config = ConfigDict(extra=extra, strict=True)
        at: datetime

        @computed_field
        @property
        def year(self) -> int:
            return self.at.year

    class OrdinaryRecord(BaseModel):
        n: int

        @computed_field
        @property
        def twice(self) -> int:
            return self.n * 2

    class Payload(BaseModel):
        strict_record: StrictRecord
        ordinary_record: OrdinaryRecord

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        payload: sqlite.Col[Json[Payload]] = sqlite.Text()

    value = Payload(
        strict_record=StrictRecord(at=datetime(2026, 1, 1, tzinfo=UTC)),
        ordinary_record=OrdinaryRecord(n=3),
    )
    async with (
        await initialized_database(database=":memory:", models=[Entry]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(sqlite.insert(Entry(payload=value)))
        query = sqlite.select(Entry.payload)
        assert_eq(await tx.fetch_one(query), value)
        assert_eq(
            await tx.fetch_one(query, parse="no"),
            '{"strict_record":{"at":"2026-01-01T00:00:00Z"},"ordinary_record":{"n":3}}',
        )


@test(mark="medium")
async def dataclass_json_round_trip_with_nested_json() -> None:
    @dataclass
    class Point:
        x: int
        labels: list[Json[int]]

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        payload: sqlite.Col[Json[Point]] = sqlite.Text()

    async with (
        await initialized_database(database=":memory:", models=[Entry]) as database,
        database.transaction() as tx,
    ):
        value = Point(x=1, labels=[2])
        await tx.execute(sqlite.insert(Entry(payload=value)))
        assert_eq(await tx.fetch_one(sqlite.select(Entry.payload)), value)
        assert_eq(
            await tx.fetch_one(sqlite.select(Entry.payload), parse="no"),
            '{"x":1,"labels":["2"]}',
        )


@test(mark="medium")
async def tagged_union_round_trip_uses_serialized_discriminator_key() -> None:
    class Cat(BaseModel):
        model_config = ConfigDict(serialize_by_alias=True)
        kind: Literal["cat"] = Field(serialization_alias="species")
        lives: int

    class Dog(BaseModel):
        model_config = ConfigDict(serialize_by_alias=True)
        kind: Literal["dog"] = Field(serialization_alias="species")
        tricks: int

    type Pet = Annotated[Cat | Dog, Field(discriminator="kind")]

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        id: sqlite.Col[int] = sqlite.Integer(primary_key=True)
        payload: sqlite.Col[Json[Pet]] = sqlite.Text()

    async with (
        await initialized_database(database=":memory:", models=[Entry]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(sqlite.insert(Entry(id=1, payload=Cat(kind="cat", lives=9))))
        await tx.execute(sqlite.insert(Entry(id=2, payload=Dog(kind="dog", tricks=2))))
        query = sqlite.select(Entry.payload).order_by(Entry.id.asc())
        assert_eq(
            await tx.fetch_all(query, parse="no"),
            ['{"species":"cat","lives":9}', '{"species":"dog","tricks":2}'],
        )
        assert_eq(
            await tx.fetch_all(query),
            [Cat(kind="cat", lives=9), Dog(kind="dog", tricks=2)],
        )
        await tx.execute(
            sqlite.raw(
                "UPDATE entry SET payload = ? WHERE id = 1",
                params=('{"kind":"cat","lives":8}',),
            )
        )
        assert_eq(await tx.fetch_one(query.limit(1)), Cat(kind="cat", lives=8))


@test(mark="medium")
async def nested_tagged_union_round_trip_uses_both_serialized_discriminator_keys() -> (
    None
):
    class Delivery(BaseModel):
        model_config = ConfigDict(serialize_by_alias=True, extra="forbid")
        days: int

    class Ground(Delivery):
        kind: Literal["parcel"] = Field(serialization_alias="family")
        rate: Literal["ground"] = Field(serialization_alias="service")

    class Overnight(Delivery):
        kind: Literal["parcel"] = Field(serialization_alias="family")
        rate: Literal["overnight"] = Field(serialization_alias="service")

    class Bicycle(Delivery):
        kind: Literal["courier"] = Field(serialization_alias="family")
        rate: Literal["bicycle"] = Field(serialization_alias="service")

    class Van(Delivery):
        kind: Literal["courier"] = Field(serialization_alias="family")
        rate: Literal["van"] = Field(serialization_alias="service")

    type Parcel = Annotated[Ground | Overnight, Field(discriminator="rate")]
    type Courier = Annotated[Bicycle | Van, Field(discriminator="rate")]
    type Dispatch = Annotated[Parcel | Courier, Field(discriminator="kind")]

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        id: sqlite.Col[int] = sqlite.Integer(primary_key=True)
        payload: sqlite.Col[Json[Dispatch]] = sqlite.Text()

    async with (
        await initialized_database(database=":memory:", models=[Entry]) as database,
        database.transaction() as tx,
    ):
        ground = Ground(kind="parcel", rate="ground", days=2)
        bicycle = Bicycle(kind="courier", rate="bicycle", days=1)
        await tx.execute(sqlite.insert(Entry(id=1, payload=ground)))
        await tx.execute(sqlite.insert(Entry(id=2, payload=bicycle)))
        query = sqlite.select(Entry.payload).order_by(Entry.id.asc())
        assert_eq(
            await tx.fetch_all(query, parse="no"),
            [
                '{"days":2,"family":"parcel","service":"ground"}',
                '{"days":1,"family":"courier","service":"bicycle"}',
            ],
        )
        assert_eq(await tx.fetch_all(query), [ground, bicycle])


@test(mark="medium")
async def json_round_trip_prefers_each_models_serialized_field_keys() -> None:
    class ByName(BaseModel):
        primary: int = Field(alias="a")
        a: int = Field(alias="b")

    class ByAlias(BaseModel):
        model_config = ConfigDict(serialize_by_alias=True)
        primary: int = Field(alias="a", serialization_alias="stored_primary")
        a: int = Field(alias="b", serialization_alias="stored_a")

    class Payload(BaseModel):
        names: list[ByName]
        aliases: list[ByAlias]

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        payload: sqlite.Col[Json[Payload]] = sqlite.Text()

    payload = Payload(names=[ByName(a=1, b=2)], aliases=[ByAlias(a=3, b=4)])
    async with (
        await initialized_database(database=":memory:", models=[Entry]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(sqlite.insert(Entry(payload=payload)))
        query = sqlite.select(Entry.payload)
        assert_eq(await tx.fetch_one(query), payload)
        assert_eq(
            await tx.fetch_one(query, parse="no"),
            '{"names":[{"primary":1,"a":2}],"aliases":[{"stored_primary":3,"stored_a":4}]}',
        )
        await tx.execute(
            sqlite.raw(
                "UPDATE entry SET payload = ?",
                params=('{"names":[{"primary":1,"a":2}],"aliases":[{"a":3,"b":4}]}',),
            )
        )
        assert_eq(await tx.fetch_one(query), payload)
        await tx.execute(
            sqlite.raw(
                "UPDATE entry SET payload = ?",
                params=(
                    '{"names":[{"primary":1,"a":2}],"aliases":[{"primary":3,"a":4}]}',
                ),
            )
        )
        assert_eq(await tx.fetch_one(query), payload)


@test(mark="fast")
def mixed_field_marker_unions_are_rejected() -> None:
    """A field cannot select different wire codecs for different union arms."""

    with assert_raises(ModelDeclarationError):

        class Mixed[S = sqlite.Pending](sqlite.Model[S]):
            """An ambiguous JSON-or-plain field declaration."""

            __row_type__: ClassVar[sqlite.ReadType[Mixed[sqlite.Row]]]

            payload: Mixed.Col[Json[list[int]] | str] = sqlite.Text(nullable=False)

        Mixed(payload=[1])


@test(mark="fast")
def explicit_json_payload_unions_remain_supported() -> None:
    """One marker around the entire union unambiguously selects JSON storage."""

    class Explicit[S = sqlite.Pending](sqlite.Model[S]):
        """Every alternative belongs to one JSON payload domain."""

        __row_type__: ClassVar[sqlite.ReadType[Explicit[sqlite.Row]]]

        payload: Explicit.Col[Json[list[int] | str]] = sqlite.Text(nullable=False)

    assert_eq(Explicit(payload=[1]).payload, [1])
    assert_eq(Explicit(payload="text").payload, "text")


@test(mark="medium")
async def sql_null_and_json_null_remain_distinct_on_the_wire() -> None:
    """A non-null payload inside an optional field does not admit JSON null."""

    class WireDocument[S = sqlite.Pending](sqlite.Model[S]):
        """A text view seeds externally supplied JSON null without a JSON codec."""

        __row_type__: ClassVar[sqlite.ReadType[WireDocument[sqlite.Row]]]

        __tablename__ = "document"
        id: WireDocument.Col[int] = sqlite.Integer(primary_key=True)
        payload: WireDocument.Col[str | None] = sqlite.Text()

    async with await initialized_database(
        database=":memory:", models=[Document]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(sqlite.insert(Document(id=1, payload=None)))
            await setup.execute(sqlite.insert(WireDocument(id=2, payload="null")))

        async with database.transaction() as tx:
            with assert_raises(ResultValidationError):
                await tx.fetch_all(
                    sqlite.select(Document.payload).order_by(Document.id.asc())
                )
            sql_null_ids = await tx.fetch_all(
                sqlite.select(Document.id).where(Document.payload.is_null())
            )
            wire = await tx.fetch_all(
                sqlite.select(WireDocument.payload).order_by(WireDocument.id.asc())
            )

    assert_eq(sql_null_ids, [1])
    assert_eq(wire, [None, "null"])


@test(mark="medium")
async def fetched_optional_json_keeps_payload_constraints() -> None:
    """Row validation honors retained metadata; unchecked decoding still works."""

    class Checked[S = sqlite.Pending](sqlite.Model[S]):
        """A constrained optional JSON payload."""

        __row_type__: ClassVar[sqlite.ReadType[Checked[sqlite.Row]]]

        payload: Checked.Col[Json[Annotated[list[int], MinLen(1)]] | None] = (
            sqlite.Text()
        )

    async with await initialized_database(
        database=":memory:", models=[Checked]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(
                sqlite.raw("INSERT INTO checked (payload) VALUES ('[]')")
            )

        async with database.transaction() as tx:
            with assert_raises(ResultValidationError):
                await tx.fetch_one(sqlite.select(Checked.payload))
            raw = await tx.fetch_one(sqlite.select(Checked.payload), parse="no")

    assert_eq(raw, "[]")


@test(mark="fast")
def inner_optional_json_accepts_decoded_python_values() -> None:
    """An optional payload inside Json accepts non-null Python values directly."""

    assert_eq(InnerOptional(id=1, payload=[1, 2]).payload, [1, 2])


@test(mark="fast")
def duplicate_serialized_json_keys_cannot_be_written() -> None:
    class Collision(BaseModel):
        model_config = ConfigDict(serialize_by_alias=True)
        a: int = Field(serialization_alias="same")
        b: int = Field(serialization_alias="same")

    with assert_raises(ModelDeclarationError):

        class Entry[S = sqlite.Pending](sqlite.Model[S]):
            __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
            payload: sqlite.Col[Json[Collision]] = sqlite.Text()

        sqlite.insert(Entry(payload=Collision(a=1, b=2))).compile()


@test(mark="medium")
async def external_aliases_cannot_silently_populate_two_fields_from_one_key() -> None:
    class Payload(BaseModel):
        primary: int = Field(alias="a")
        a: int = Field(alias="b")

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        payload: sqlite.Col[Json[Payload]] = sqlite.Text()

    async with (
        await initialized_database(database=":memory:", models=[Entry]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(
            sqlite.raw("INSERT INTO entry VALUES (?)", params=('{"a":1,"b":2}',))
        )
        assert_eq(await tx.fetch_one(sqlite.select(Entry.payload)), Payload(a=1, b=2))
        await tx.execute(
            sqlite.raw("UPDATE entry SET payload = ?", params=('{"a":1}',))
        )
        with assert_raises(ResultValidationError):
            await tx.fetch_one(sqlite.select(Entry.payload))
