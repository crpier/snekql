"""Optional field-level Json markers select decoded-payload JSON storage."""

from __future__ import annotations

from typing import Annotated, ClassVar

from annotated_types import MinLen
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    Json,
    PlainSerializer,
)
from snektest import assert_eq, assert_raises, load_fixture, test

from snekql import mariadb
from snekql.errors import (
    ModelDeclarationError,
    ModelValidationError,
    ResultValidationError,
)
from tests.helpers import initialized_database, provide_mariadb_server


class Document[S = mariadb.Pending](mariadb.Model[S]):
    """A JSON marker wrapped in a nullable field annotation."""

    __row_type__: ClassVar[mariadb.ReadType[Document[mariadb.Row]]]

    id: Document.Col[int] = mariadb.Integer(primary_key=True)
    payload: Document.Col[Json[list[int]] | None] = mariadb.Json()


@test(mark="medium")
async def optional_json_round_trips_decoded_payload() -> None:
    """Adding None to a Json annotation does not require encoded JSON input."""

    server = await load_fixture(provide_mariadb_server())

    async with await initialized_database(
        server.config(), models=[Document]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(mariadb.insert(Document(id=1, payload=[1, 2])))

        async with database.transaction() as tx:
            payload = await tx.fetch_one(mariadb.select(Document.payload))

    assert_eq(payload, [1, 2])


@test(mark="medium")
async def native_json_round_trip_prefers_serialized_keys_over_colliding_aliases() -> (
    None
):
    class Payload(BaseModel):
        primary: int = Field(alias="a")
        a: int = Field(alias="b")

    class Entry[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Entry[mariadb.Row]]]
        payload: mariadb.Col[Json[Payload]] = mariadb.Json()

    server = await load_fixture(provide_mariadb_server())
    value = Payload(a=1, b=2)
    async with (
        await initialized_database(server.config(), models=[Entry]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(mariadb.insert(Entry(payload=value)))
        assert_eq(await tx.fetch_one(mariadb.select(Entry.payload)), value)
        assert_eq(
            await tx.fetch_one(mariadb.select(Entry.payload), parse="no"),
            '{"primary":1,"a":2}',
        )


class InnerOptional[S = mariadb.Pending](mariadb.Model[S]):
    """The optional union may also be inside the field's Json marker."""

    __row_type__: ClassVar[mariadb.ReadType[InnerOptional[mariadb.Row]]]

    id: InnerOptional.Col[int] = mariadb.Integer(primary_key=True)
    payload: InnerOptional.Col[Json[list[int] | None]] = mariadb.Json()


@test(mark="medium")
async def optional_json_construction_and_assignment_round_trip() -> None:
    """The outer optional writes SQL NULL; the inner optional writes JSON null."""

    server = await load_fixture(provide_mariadb_server())

    async with await initialized_database(
        server.config(), models=[Document, InnerOptional]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(mariadb.insert(Document(id=1, payload=None)))
            await setup.execute(mariadb.insert(InnerOptional(id=1, payload=None)))

        async with database.transaction() as tx:
            assert_eq(await tx.fetch_one(mariadb.select(Document.payload)), None)
            assert_eq(await tx.fetch_one(mariadb.select(InnerOptional.payload)), None)
            assert_eq(
                await tx.fetch_one(
                    mariadb.select(Document.id.count()).where(
                        Document.payload.is_null()
                    )
                ),
                1,
            )
            assert_eq(
                await tx.fetch_one(
                    mariadb.select(InnerOptional.id.count()).where(
                        InnerOptional.payload.is_null()
                    )
                ),
                0,
            )

        async with database.transaction() as tx:
            await tx.execute(
                mariadb.update(Document).set(Document.payload.to([3, 4])).all()
            )
            await tx.execute(
                mariadb.update(InnerOptional)
                .set(InnerOptional.payload.to([3, 4]))
                .all()
            )

        async with database.transaction() as tx:
            assert_eq(await tx.fetch_one(mariadb.select(Document.payload)), [3, 4])
            assert_eq(await tx.fetch_one(mariadb.select(InnerOptional.payload)), [3, 4])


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

    class Constrained[S = mariadb.Pending](mariadb.Model[S]):
        """A constrained payload inside an optional JSON field wrapper."""

        __row_type__: ClassVar[mariadb.ReadType[Constrained[mariadb.Row]]]

        payload: Constrained.Col[
            Annotated[
                Json[Annotated[list[int], MinLen(1), BeforeValidator(before)]] | None,
                AfterValidator(after),
            ]
        ] = mariadb.Json()

    assert_eq(Constrained(payload=[1]).payload, [1])
    assert_eq(calls, ["before", "after"])
    with assert_raises(ModelValidationError):
        Constrained(payload=[])
    with assert_raises(ModelValidationError):
        Constrained.payload.to([])


@test(mark="medium")
async def optional_json_preserves_custom_serialization() -> None:
    """Field payload serializers keep their chosen JSON representation."""

    server = await load_fixture(provide_mariadb_server())

    def ordered(value: list[int]) -> list[int]:
        return sorted(value)

    class Serialized[S = mariadb.Pending](mariadb.Model[S]):
        """A JSON list with a canonical order on the wire."""

        __row_type__: ClassVar[mariadb.ReadType[Serialized[mariadb.Row]]]

        payload: Serialized.Col[
            Json[Annotated[list[int], PlainSerializer(ordered)]] | None
        ] = mariadb.Json()

    async with await initialized_database(
        server.config(), models=[Serialized]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(mariadb.insert(Serialized(payload=[3, 1])))
        async with database.transaction() as tx:
            assert_eq(await tx.fetch_one(mariadb.select(Serialized.payload)), [1, 3])


@test(mark="fast")
def nested_payload_json_markers_are_not_stripped() -> None:
    """Only the field wire marker changes; nested Json items still parse strings."""

    class Nested[S = mariadb.Pending](mariadb.Model[S]):
        """Nested JSON strings remain a payload-level Pydantic feature."""

        __row_type__: ClassVar[mariadb.ReadType[Nested[mariadb.Row]]]

        payload: Nested.Col[Json[list[Json[int]]] | None] = mariadb.Json()

    assert_eq(Nested(payload=["1"]).payload, [1])  # ty: ignore[invalid-argument-type]
    with assert_raises(ModelValidationError):
        Nested(payload=[1])


@test(mark="slow")
async def nested_json_field_in_a_payload_model_round_trips() -> None:
    """Native JSON storage preserves the input form of a nested model field."""

    class Payload(BaseModel):
        count: Json[int]

    class NestedModel[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[NestedModel[mariadb.Row]]]
        payload: NestedModel.Col[Json[Payload]] = mariadb.Json()

    server = await load_fixture(provide_mariadb_server())
    async with await initialized_database(
        server.config(), models=[NestedModel]
    ) as database:
        async with database.transaction() as tx:
            await tx.execute(mariadb.insert(NestedModel(payload=Payload(count="3"))))
        async with database.transaction() as tx:
            payload = await tx.fetch_one(mariadb.select(NestedModel.payload))
            assert_eq(payload.count, 3)


@test(mark="fast")
def mixed_field_marker_unions_are_rejected() -> None:
    """A field cannot select different wire codecs for different union arms."""

    with assert_raises(ModelDeclarationError):

        class Mixed[S = mariadb.Pending](mariadb.Model[S]):
            """An ambiguous JSON-or-plain field declaration."""

            __row_type__: ClassVar[mariadb.ReadType[Mixed[mariadb.Row]]]

            payload: Mixed.Col[Json[list[int]] | str] = mariadb.Json(nullable=False)

        Mixed(payload=[1])


@test(mark="fast")
def explicit_json_payload_unions_remain_supported() -> None:
    """One marker around the entire union unambiguously selects JSON storage."""

    class Explicit[S = mariadb.Pending](mariadb.Model[S]):
        """Every alternative belongs to one JSON payload domain."""

        __row_type__: ClassVar[mariadb.ReadType[Explicit[mariadb.Row]]]

        payload: Explicit.Col[Json[list[int] | str]] = mariadb.Json(nullable=False)

    assert_eq(Explicit(payload=[1]).payload, [1])
    assert_eq(Explicit(payload="text").payload, "text")


@test(mark="medium")
async def sql_null_and_json_null_remain_distinct_on_the_wire() -> None:
    """A non-null payload inside an optional field does not admit JSON null."""

    server = await load_fixture(provide_mariadb_server())

    class WireDocument[S = mariadb.Pending](mariadb.Model[S]):
        """A text view seeds externally supplied JSON null without a JSON codec."""

        __row_type__: ClassVar[mariadb.ReadType[WireDocument[mariadb.Row]]]

        __tablename__ = "document"
        id: WireDocument.Col[int] = mariadb.Integer(primary_key=True)
        payload: WireDocument.Col[str | None] = mariadb.Text()

    async with await initialized_database(
        server.config(), models=[Document]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(mariadb.insert(Document(id=1, payload=None)))
            await setup.execute(mariadb.insert(WireDocument(id=2, payload="null")))

        async with database.transaction() as tx:
            with assert_raises(ResultValidationError):
                await tx.fetch_all(
                    mariadb.select(Document.payload).order_by(Document.id.asc())
                )
            sql_null_ids = await tx.fetch_all(
                mariadb.select(Document.id).where(Document.payload.is_null())
            )
            wire = await tx.fetch_all(
                mariadb.select(WireDocument.payload).order_by(WireDocument.id.asc())
            )

    assert_eq(sql_null_ids, [1])
    assert_eq(wire, [None, "null"])


@test(mark="medium")
async def fetched_optional_json_keeps_payload_constraints() -> None:
    """Row validation honors retained metadata; unchecked decoding still works."""

    server = await load_fixture(provide_mariadb_server())

    class Checked[S = mariadb.Pending](mariadb.Model[S]):
        """A constrained optional JSON payload."""

        __row_type__: ClassVar[mariadb.ReadType[Checked[mariadb.Row]]]

        payload: Checked.Col[Json[Annotated[list[int], MinLen(1)]] | None] = (
            mariadb.Json()
        )

    async with await initialized_database(
        server.config(), models=[Checked]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(
                mariadb.raw("INSERT INTO checked (payload) VALUES ('[]')")
            )

        async with database.transaction() as tx:
            with assert_raises(ResultValidationError):
                await tx.fetch_one(mariadb.select(Checked.payload))
            raw = await tx.fetch_one(mariadb.select(Checked.payload), parse="no")

    assert_eq(raw, "[]")


@test(mark="fast")
def inner_optional_json_accepts_decoded_python_values() -> None:
    """An optional payload inside Json accepts non-null Python values directly."""

    assert_eq(InnerOptional(id=1, payload=[1, 2]).payload, [1, 2])
