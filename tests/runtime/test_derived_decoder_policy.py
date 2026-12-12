"""Derived reads retain source codecs without validating intermediate results."""

from typing import Annotated, Any, ClassVar, Literal, cast

from annotated_types import Ge
from pydantic import BaseModel, field_validator
from snektest import Param, assert_eq, assert_raises, test

from snekql import sqlite
from snekql.errors import ResultValidationError
from tests.helpers import initialized_database
from tests.query.test_column_protocol_dispatch import (
    PolicyOnlySqlReading,
    PolicySqlReading,
    SqlReading,
)
from tests.runtime.test_joined_row_shape import Anchor


class InnerRole:
    """First SQL definition."""


class OuterRole:
    """Second SQL definition."""


class AliasRole:
    """A consuming reference to the second definition."""


class Intermediate(BaseModel):
    value: int

    @field_validator("value")
    @classmethod
    def not_an_application_result(cls, _value: int) -> int:
        msg = "intermediate result validators must not run"
        raise ValueError(msg)


class Final(BaseModel):
    value: int

    @field_validator("value")
    @classmethod
    def application_transform(cls, value: int) -> int:
        return value + 1000


@test(
    [Param(kind, name=kind) for kind in ("dialect", "policy", "policy_only")],
    [Param(mode, name=mode) for mode in ("buffered", "streamed")],
    mark="medium",
)
async def nested_aliased_reads_retain_each_source_policy(kind: str, mode: str) -> None:
    model: Any = {
        "dialect": SqlReading,
        "policy": PolicySqlReading,
        "policy_only": PolicyOnlySqlReading,
    }[kind]
    async with (
        await initialized_database(database=":memory:", models=[model]) as db,
        db.transaction() as tx,
    ):
        await tx.execute(sqlite.insert(model(key=1, value=7)))
        token = model.value.label("value")
        inner = (
            sqlite.select(model)
            .project(Intermediate, value=token)
            .cte(InnerRole, name="inner_values")
        )
        outer = (
            sqlite.select(inner)
            .project(Final, value=inner.column(token))
            .cte(OuterRole, name="outer_values")
        )
        query = sqlite.select(sqlite.alias(outer, AliasRole, name="readings"))
        for parse in ("no", "default", "strict", "no"):
            if mode == "buffered":
                rows = await tx.fetch_all(query, parse=parse)
            else:
                async with tx.fetch_chunks(query, size=1, parse=parse) as chunks:
                    rows = [row async for chunk in chunks for row in chunk]
            expected = {
                "dialect": 1327,
                "policy": 1127 if parse == "default" else 1227,
                "policy_only": 1107 if parse == "default" else 1207,
            }[kind]
            if parse == "no":
                assert_eq(rows, [{"value": 7 if kind == "policy_only" else 27}])
            else:
                assert_eq([cast("Final", row).value for row in rows], [expected])


class Input[S = sqlite.Pending](sqlite.Model[S]):
    __row_type__: ClassVar[sqlite.ReadType[Input[sqlite.Row]]]
    value: Input.Col[Annotated[int, Ge(0)]] = sqlite.Integer()


@test([Param(mode, name=mode) for mode in ("buffered", "streamed")], mark="medium")
async def derived_query_reuse_does_not_retain_validation_policy(mode: str) -> None:
    async with (
        await initialized_database(database=":memory:", models=[Input]) as db,
        db.transaction() as tx,
    ):
        await tx.execute(sqlite.raw('INSERT INTO "input" (value) VALUES (-5)'))
        token = Input.value.label("value")
        definition = (
            sqlite.select(Input)
            .project(Intermediate, value=token)
            .cte(InnerRole, name="validated")
        )
        query = sqlite.select(definition).project(Final, value=definition.column(token))

        async def read(*, parse: Literal["default", "strict", "no"]) -> list[object]:
            if mode == "buffered":
                return list(await tx.fetch_all(query, parse=parse))
            async with tx.fetch_chunks(query, size=1, parse=parse) as chunks:
                return [row async for chunk in chunks for row in chunk]

        assert_eq(await read(parse="no"), [{"value": -5}])
        with assert_raises(ResultValidationError):
            await read(parse="default")
        assert_eq(await read(parse="no"), [{"value": -5}])


class NullableResult(BaseModel):
    value: int | None


class PeerRole:
    """An independent physical relation."""


@test(
    [Param(context, name=context) for context in ("definition", "consumer")],
    [Param(mode, name=mode) for mode in ("buffered", "streamed")],
    mark="medium",
)
async def derived_null_extension_retains_each_query_scope(
    context: str, mode: str
) -> None:
    async with (
        await initialized_database(database=":memory:", models=[Input]) as db,
        db.transaction() as tx,
    ):
        await tx.execute(sqlite.insert_many(Input, [Input(value=1), Input(value=2)]))
        token = Input.value.label("value")
        peer = sqlite.alias(Input, PeerRole, name="peer")
        source = (
            sqlite.select(peer)
            .left_join(Input, on=peer.column(Input.value).eq(1) & Input.value.eq(1))
            .project(NullableResult, value=token)
            if context == "definition"
            else sqlite.select(Input)
            .where(Input.value.eq(1))
            .project(NullableResult, value=token)
        )
        inner = source.cte(InnerRole, name="inner_values")
        output = inner.column(token).label("value")
        outer = (
            sqlite.select(inner)
            .project(NullableResult, value=output)
            .cte(OuterRole, name="outer_values")
        )
        alias = sqlite.alias(outer, AliasRole, name="readings")
        query = (
            sqlite.select(alias)
            if context == "definition"
            else sqlite.select(Input)
            .left_join(alias, on=Input.value.eq(1))
            .project(NullableResult, value=alias.column(output))
        )
        if mode == "buffered":
            rows = await tx.fetch_all(query)
        else:
            async with tx.fetch_chunks(query, size=1) as chunks:
                rows = [row async for chunk in chunks for row in chunk]
        assert_eq(sorted((row.value for row in rows), key=lambda x: x or 0), [None, 1])


@test(
    [Param(kind, name=kind) for kind in ("dialect", "policy", "policy_only")],
    [Param(mode, name=mode) for mode in ("buffered", "streamed")],
    mark="medium",
)
async def joined_named_rows_keep_source_policy_and_missing_rows(
    kind: str, mode: str
) -> None:
    model: Any = {
        "dialect": SqlReading,
        "policy": PolicySqlReading,
        "policy_only": PolicyOnlySqlReading,
    }[kind]
    async with (
        await initialized_database(database=":memory:", models=[model]) as db,
        db.transaction() as tx,
    ):
        await tx.execute(
            sqlite.insert_many(model, [model(key=1, value=7), model(key=2, value=8)])
        )
        token = model.value.label("value")
        inner = (
            sqlite.select(model)
            .where(model.key.eq(1))
            .project(Intermediate, value=token)
            .cte(InnerRole, name="inner_values")
        )
        outer = (
            sqlite.select(inner)
            .project(Final, value=inner.column(token))
            .cte(OuterRole, name="outer_values")
        )
        alias = sqlite.alias(outer, AliasRole, name="readings")
        query = (
            sqlite.select(model)
            .left_join(alias, on=model.key.eq(1))
            .order_by(model.key.asc())
        )
        for parse in ("no", "default", "strict", "no"):
            if mode == "buffered":
                rows = await tx.fetch_all(query, parse=parse)
            else:
                async with tx.fetch_chunks(query, size=1, parse=parse) as chunks:
                    rows = [row async for chunk in chunks for row in chunk]
            expected = {
                "dialect": 1327,
                "policy": 1127 if parse == "default" else 1227,
                "policy_only": 1107 if parse == "default" else 1207,
            }[kind]
            if parse == "no":
                first, second = (7, 8) if kind == "policy_only" else (27, 28)
                assert_eq(
                    rows,
                    [
                        ({"key": 1, "value": first}, {"value": first}),
                        ({"key": 2, "value": second}, None),
                    ],
                )
                continue
            pairs = cast("Any", rows)
            assert_eq(
                [(a.key, None if b is None else b.value) for a, b in pairs],
                [(1, expected), (2, None)],
            )
            assert_eq(
                [a.value for a, _ in pairs],
                [7, 8] if kind == "policy_only" else [27, 28],
            )


@test([Param(mode, name=mode) for mode in ("buffered", "streamed")], mark="medium")
async def joined_named_query_reuses_current_column_validation(mode: str) -> None:
    async with (
        await initialized_database(database=":memory:", models=[Anchor, Input]) as db,
        db.transaction() as tx,
    ):
        await tx.execute(sqlite.insert(Anchor(id=1)))
        await tx.execute(sqlite.raw('INSERT INTO "input" (value) VALUES (-5)'))
        token = Input.value.label("value")
        inner = (
            sqlite.select(Input)
            .project(Intermediate, value=token)
            .cte(InnerRole, name="input_values")
        )
        outer = (
            sqlite.select(inner)
            .project(Final, value=inner.column(token))
            .cte(OuterRole, name="results")
        )
        query = sqlite.select(Anchor).join(outer, on=Anchor.id.eq(1))

        async def read(*, parse: Literal["default", "strict", "no"]) -> list[object]:
            if mode == "buffered":
                return list(await tx.fetch_all(query, parse=parse))
            async with tx.fetch_chunks(query, size=1, parse=parse) as chunks:
                return [row async for chunk in chunks for row in chunk]

        assert_eq(await read(parse="no"), [({"id": 1}, {"value": -5})])
        with assert_raises(ResultValidationError):
            await read(parse="default")
        assert_eq(await read(parse="no"), [({"id": 1}, {"value": -5})])
