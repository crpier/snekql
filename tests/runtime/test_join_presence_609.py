"""LEFT JOIN presence is a SQL fact, not a result or schema assumption (#609)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import ClassVar

from pydantic import BaseModel
from snektest import assert_eq, assert_raises, load_fixture, test

from snekql import mariadb
from snekql import sqlite as db
from tests.helpers import initialized_database, provide_mariadb_server


class Anchor[S = db.Pending](db.Model[S]):
    __row_type__: ClassVar[db.ReadType[Anchor[db.Row]]]
    id: db.Col[int] = db.Integer(primary_key=True)


class Payload[S = db.Pending](db.Model[S]):
    __row_type__: ClassVar[db.ReadType[Payload[db.Row]]]
    x: db.Col[int] = db.Integer(nullable=True)


class Required[S = db.Pending](db.Model[S]):
    __tablename__ = "payload"
    __row_type__: ClassVar[db.ReadType[Required[db.Row]]]
    x: db.Col[int] = db.Integer(nullable=False)


@asynccontextmanager
async def null_payload() -> AsyncIterator[db.Transaction]:
    async with (
        await initialized_database(
            database=":memory:", models=[Anchor, Payload]
        ) as database,
        database.transaction() as tx,
    ):
        await tx.execute(db.raw("INSERT INTO anchor VALUES (1), (2)"))
        await tx.execute(db.raw("INSERT INTO payload VALUES (NULL)"))
        yield tx


@test(mark="medium")
async def schema_drift_does_not_hide_matched_null_rows() -> None:
    async with null_payload() as tx:
        query = (
            db.select(Anchor)
            .left_join(Required, on=Anchor.id.eq(1))
            .order_by(Anchor.id.asc())
        )
        assert_eq(
            await tx.fetch_all(query, parse="no"),
            [({"id": 1}, {"x": None}), ({"id": 2}, None)],
        )
        with assert_raises(db.ResultValidationError) as raised:
            await tx.fetch_all(query)
        assert_eq(raised.exception.path, (1, "x"))


class Out(BaseModel):
    id: int
    x: int | None


@test(mark="medium")
async def only_unmatched_rows_bypass_the_projected_source_contract() -> None:
    async with null_payload() as tx:
        query = (
            db.select(Anchor)
            .left_join(Payload, on=Anchor.id.eq(1))
            .project(Out, id=Anchor.id, x=Payload.x)
        )
        assert_eq(await tx.fetch_one(query.where(Anchor.id.eq(2))), Out(id=2, x=None))
        assert_eq(
            await tx.fetch_one(query.where(Anchor.id.eq(1)), parse="no"),
            {"id": 1, "x": None},
        )
        with assert_raises(db.MultipleResultsError):
            await tx.fetch_one(query)
        with assert_raises(db.ResultValidationError) as raised:
            await tx.fetch_all(query.order_by(Anchor.id.desc()))
        assert_eq((raised.exception.row_index, raised.exception.path), (1, ("x",)))
        with assert_raises(db.ResultValidationError):
            await tx.fetch_one(query.where(Anchor.id.eq(1)), parse="strict")


class Derived:
    """Independent query role for the joined results."""


@test(mark="medium")
async def cte_keeps_source_presence_separate_from_cte_row_presence() -> None:
    async with null_payload() as tx:
        identifier = Anchor.id.label("id")
        value = Payload.x.label("x")
        source = (
            db.select(Anchor)
            .left_join(Payload, on=Anchor.id.eq(1))
            .project(Out, id=identifier, x=value)
            .cte(Derived, name="joined")
        )
        query = db.select(source).where(source.column(identifier).eq(1))
        with assert_raises(db.ResultValidationError):
            await tx.fetch_one(query)
        assert_eq(await tx.fetch_one(query, parse="no"), {"id": 1, "x": None})
        assert_eq(
            await tx.fetch_one(
                db.select(source.column(value)).where(source.column(identifier).eq(2))
            ),
            None,
        )
        joined = db.select(Anchor).left_join(
            source, on=Anchor.id.eq_col(source.column(identifier))
        )
        with assert_raises(db.ResultValidationError) as raised:
            await tx.fetch_one(joined.where(Anchor.id.eq(1)))
        assert_eq(raised.exception.path, (1, "x"))
        assert_eq(
            (await tx.fetch_one(joined.where(Anchor.id.eq(2))))[1], Out(id=2, x=None)
        )


class OnlyX(BaseModel):
    x: int | None


@test(mark="medium")
async def collapsed_projection_keeps_one_row_and_validates_any_match() -> None:
    async with null_payload() as tx:
        query = (
            db.select(Anchor)
            .left_join(Payload, on=Anchor.id.eq(2))
            .project(OnlyX, x=Payload.x)
        )
        for collapsed in (
            query.distinct(),
            query.group_by(Payload.x),
            query.group_by(Anchor.id, Payload.x).distinct(),
        ):
            assert_eq(await tx.fetch_one(collapsed, parse="no"), {"x": None})
            with assert_raises(db.ResultValidationError):
                await tx.fetch_one(collapsed)


@test(mark="medium")
async def union_collapses_on_visible_fields_but_keeps_per_branch_presence() -> None:
    async with null_payload() as tx:
        query = (
            db.select(Anchor)
            .left_join(Payload, on=Anchor.id.eq(2))
            .project(OnlyX, x=Payload.x)
        )
        missing = query.where(Anchor.id.eq(1))
        present = db.select(Payload).project(OnlyX, x=Payload.x)
        assert_eq(await tx.fetch_one(missing.union(missing)), OnlyX(x=None))
        combined = missing.union_all(present)
        assert_eq(await tx.fetch_all(combined, parse="no"), [{"x": None}, {"x": None}])
        with assert_raises(db.ResultValidationError) as raised:
            await tx.fetch_all(combined)
        assert_eq(raised.exception.row_index, 1)
        distinct = missing.union(present).cte(Derived, name="combined")
        assert_eq(await tx.fetch_one(db.select(distinct), parse="no"), {"x": None})
        with assert_raises(db.ResultValidationError):
            await tx.fetch_one(db.select(distinct))


@test(mark="slow")
async def native_presence_does_not_change_distinct_or_union_equality() -> None:
    """The native window and grouping paths must collapse on visible values only."""

    class Parent[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Parent[mariadb.Row]]]
        id: mariadb.Col[int] = mariadb.Integer(primary_key=True)

    class Child[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Child[mariadb.Row]]]
        x: mariadb.Col[int] = mariadb.Integer()

    server = await load_fixture(provide_mariadb_server())
    async with (
        await initialized_database(server.config(), models=[Parent, Child]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(mariadb.raw("INSERT INTO parent VALUES (1), (2)"))
        await tx.execute(mariadb.raw("INSERT INTO child VALUES (NULL)"))
        joined = mariadb.select(Parent).left_join(Child, on=Parent.id.eq(2))
        query = joined.project(OnlyX, x=Child.x)
        missing = query.where(Parent.id.eq(1))
        assert_eq(await tx.fetch_one(missing), OnlyX(x=None))
        present = mariadb.select(Child).project(OnlyX, x=Child.x)
        combined = missing.union(present).cte(Derived, name="combined")
        for collapsed in (
            query.distinct(),
            query.group_by(Child.x),
            query.group_by(Parent.id, Child.x).distinct(),
            mariadb.select(combined),
        ):
            assert_eq(await tx.fetch_one(collapsed, parse="no"), {"x": None})
            with assert_raises(mariadb.ResultValidationError):
                await tx.fetch_one(collapsed)


@test(mark="fast")
def a_null_rejecting_join_reuses_its_comparison_column() -> None:
    joined = db.select(Anchor).left_join(
        Payload, on=Anchor.id.eq_col(Payload.x) & Anchor.id.gt(0)
    )
    projected = joined.project(Out, id=Anchor.id, x=Payload.x)
    for compiled in (joined.compile(), projected.compile()):
        assert 'LEFT JOIN "payload" ON' in compiled.sql
        assert "__snekql_present" not in compiled.sql
        assert_eq(compiled.params, (0,))


class Detail[S = db.Pending](db.Model[S]):
    __row_type__: ClassVar[db.ReadType[Detail[db.Row]]]
    key: db.Col[int] = db.Integer()
    x: db.Col[int] = db.Integer(nullable=True)


@test(mark="medium")
async def unselected_comparison_key_proves_presence_without_wrapping_the_table() -> (
    None
):
    async with (
        await initialized_database(
            database=":memory:", models=[Anchor, Detail]
        ) as database,
        database.transaction() as tx,
    ):
        await tx.execute(db.raw("INSERT INTO anchor VALUES (1), (2)"))
        await tx.execute(db.raw("INSERT INTO detail VALUES (1, NULL)"))
        query = (
            db.select(Anchor)
            .left_join(Detail, on=Detail.key.eq_col(Anchor.id))
            .project(OnlyX, x=Detail.x)
        )
        assert 'LEFT JOIN "detail" ON' in query.compile().sql
        assert_eq(await tx.fetch_one(query.where(Anchor.id.eq(2))), OnlyX(x=None))
        with assert_raises(db.ResultValidationError):
            await tx.fetch_one(query.where(Anchor.id.eq(1)))


@test(mark="medium")
async def joined_distinct_does_not_count_hidden_cte_evidence_as_payload() -> None:
    async with null_payload() as tx:
        source = (
            db.select(Anchor)
            .left_join(Payload, on=Anchor.id.eq(2))
            .project(OnlyX, x=Payload.x)
            .cte(Derived, name="joined")
        )
        query = db.select(Anchor).join(source, on=Anchor.id.eq(1)).distinct()
        assert_eq(await tx.fetch_one(query, parse="no"), ({"id": 1}, {"x": None}))
        with assert_raises(db.ResultValidationError):
            await tx.fetch_one(query)
