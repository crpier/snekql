"""Execution-local result contracts at public transaction boundaries (#603)."""

from traceback import format_exception
from typing import TYPE_CHECKING, ClassVar, Literal, assert_type

from pydantic import BaseModel, Field
from snektest import assert_eq, assert_raises, test

from snekql import sqlite as db
from tests.helpers import initialized_database


class Amount(BaseModel):
    amount: int


@test(mark="medium")
async def raw_result_uses_driver_mapping_and_per_call_policy() -> None:
    async with (
        await initialized_database(database=":memory:", models=[]) as database,
        database.transaction() as tx,
    ):
        query = db.raw("SELECT '42' AS amount", result=Amount)
        assert_eq(await tx.fetch_one(query), Amount(amount=42))
        unchecked = await tx.fetch_one(query, parse="no")
        assert_type(unchecked, db.Unparsed[Amount])
        assert_eq(unchecked, {"amount": "42"})
        with assert_raises(db.ResultValidationError) as raised:
            await tx.fetch_one(query, parse="strict")
        error = raised.exception
        assert_eq(
            (error.operation, error.parse, error.row_index), ("fetch_one", "strict", 0)
        )
        assert_eq(error.code, "int_type")
        assert_eq("input_value='42'" in "".join(format_exception(error)), False)
        assert_eq(error.__context__, None)
        assert_eq(await tx.fetch_one(query), Amount(amount=42))


if TYPE_CHECKING:

    async def raw_types(
        tx: db.Transaction, policy: Literal["default", "strict", "no"]
    ) -> None:
        query = db.raw("SELECT '42' AS amount", result=Amount)
        assert_type(
            await tx.fetch_one(query, parse=policy), Amount | db.Unparsed[Amount]
        )
        assert_type(
            await tx.fetch_one(db.raw("SELECT 1"), parse="no"), dict[str, object]
        )
        await tx.fetch_one(db.raw("SELECT 1"), parse="strict")  # ty: ignore[no-matching-overload]


class Entry[S = db.Pending](db.Model[S]):
    __row_type__: ClassVar[db.ReadType[Entry[db.Row]]]
    amount: db.Col[int] = db.Text()


@test(mark="medium")
async def complete_unchecked_rows_are_mappings_not_models() -> None:
    async with (
        await initialized_database(database=":memory:", models=[Entry]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(db.raw("INSERT INTO entry VALUES ('42')"))
        query = db.select(Entry)
        raw = await tx.fetch_one(query, parse="no")
        assert_type(raw, db.Unparsed[Entry[db.Row]])
        assert_eq(type(raw), dict)
        assert_eq(raw, {"amount": "42"})
        assert_eq((await tx.fetch_one(query)).amount, 42)
        with assert_raises(db.ResultValidationError) as raised:
            await tx.fetch_one(query, parse="strict")
        assert_eq(raised.exception.path, ("amount",))
        assert_eq(raised.exception.__context__, None)
        assert_eq(await tx.fetch_one(db.select(Entry.amount), parse="no"), "42")


if TYPE_CHECKING:

    async def consumer(
        tx: db.Transaction, policy: Literal["default", "strict", "no"]
    ) -> None:
        query = db.select(Entry)
        assert_type(await tx.fetch_one(query, parse="strict"), Entry[db.Row])
        raw = await tx.fetch_one(query, parse="no")
        _ = raw.amount  # ty: ignore[unresolved-attribute]
        db.insert(raw)  # ty: ignore[invalid-argument-type]
        assert_type(
            await tx.fetch_one(db.select(Entry.amount), parse="no"), db.Unparsed[int]
        )
        assert_type(
            await tx.fetch_one(query, parse=policy),
            Entry[db.Row] | db.Unparsed[Entry[db.Row]],
        )


@test(mark="medium")
async def failed_batch_closes_stream_without_publishing_partial_rows() -> None:
    async with (
        await initialized_database(database=":memory:", models=[Entry]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(
            db.raw("INSERT INTO entry VALUES ('1'), ('2'), ('3'), ('secret-value')")
        )
        query = db.select(Entry.amount).order_by(Entry.amount.asc())
        async with tx.fetch_chunks(query, size=2) as stream:
            assert_eq(await anext(stream), [1, 2])
            with assert_raises(db.ResultValidationError) as raised:
                await anext(stream)
            error = raised.exception
            assert_eq(
                (error.operation, error.row_index, error.path),
                ("fetch_chunks", 3, (0,)),
            )
            assert_eq("secret-value" in "".join(format_exception(error)), False)
            with assert_raises(StopAsyncIteration):
                await anext(stream)
        with assert_raises(db.ResultValidationError) as buffered:
            await tx.fetch_all(query)
        assert_eq(buffered.exception.row_index, 3)
        with assert_raises(db.MultipleResultsError):
            await tx.fetch_one(query, parse="strict")
        assert_eq(
            await tx.fetch_all(query, parse="no"), ["1", "2", "3", "secret-value"]
        )
        assert_eq(
            await tx.fetch_one_or_none(
                db.select(Entry).where(Entry.amount.eq(100)), parse="no"
            ),
            None,
        )


if TYPE_CHECKING:

    async def batches(
        tx: db.Transaction, policy: Literal["default", "strict", "no"]
    ) -> None:
        query = db.select(Entry)
        assert_type(
            await tx.fetch_all(query, parse=policy),
            list[Entry[db.Row]] | list[db.Unparsed[Entry[db.Row]]],
        )
        assert_type(
            tx.fetch_chunks(query, size=2, parse=policy),
            db.ChunkStream[Entry[db.Row]] | db.ChunkStream[db.Unparsed[Entry[db.Row]]],
        )
        assert_type(
            await tx.fetch_one_or_none(query, parse="no"),
            db.Unparsed[Entry[db.Row]] | None,
        )
        assert_type(
            await tx.fetch_all(db.raw("", result=Amount), parse="no"),
            list[db.Unparsed[Amount]],
        )
        assert_type(
            await tx.fetch_all(db.raw("", row_mode="tuple"), parse="no"),
            list[tuple[object, ...]],
        )


@test(mark="medium")
async def returning_failure_does_not_decide_transaction_outcome() -> None:
    async with await initialized_database(
        database=":memory:", models=[Entry]
    ) as database:
        insert = db.insert(Entry(amount=7))
        async with database.transaction() as tx:
            with assert_raises(db.ResultValidationError) as raised:
                await tx.execute(insert.returning(), parse="strict")
            assert_eq(
                (raised.exception.operation, raised.exception.path),
                ("execute", ("amount",)),
            )
            with assert_raises(db.QueryConstructionError):
                await tx.execute(insert, parse="default")  # ty: ignore[no-matching-overload]
        with assert_raises(db.ResultValidationError):
            async with database.transaction() as tx:
                await tx.execute(insert.returning(Entry.amount), parse="strict")
        async with database.transaction() as tx:
            assert_eq(await tx.fetch_all(db.select(Entry.amount)), [7])
            assert_eq(await tx.execute(insert.returning(), parse="no"), {"amount": "7"})
            assert_eq(
                await tx.execute(db.insert_many(Entry, []).returning(), parse="no"), []
            )
            assert_eq(
                await tx.execute(
                    db.delete(Entry).all().returning(Entry.amount), parse="no"
                ),
                ["7", "7"],
            )


if TYPE_CHECKING:

    async def writes(
        tx: db.Transaction, policy: Literal["default", "strict", "no"]
    ) -> None:
        insert = db.insert(Entry(amount=1))
        assert_type(await tx.execute(insert.returning(), parse="strict"), Entry[db.Row])
        assert_type(
            await tx.execute(insert.returning(), parse="no"), db.Unparsed[Entry[db.Row]]
        )
        assert_type(
            await tx.execute(insert.returning(Entry.amount), parse=policy),
            int | db.Unparsed[int],
        )
        many = db.insert_many(Entry, []).returning()
        assert_type(
            await tx.execute(many, parse="no"), list[db.Unparsed[Entry[db.Row]]]
        )
        assert_type(
            await tx.execute(many, parse=policy),
            list[Entry[db.Row]] | list[db.Unparsed[Entry[db.Row]]],
        )
        assert_type(
            await tx.execute(
                db.delete(Entry).all().returning(Entry.amount), parse="no"
            ),
            list[db.Unparsed[int]],
        )
        await tx.execute(db.delete(Entry).all(), parse="no")  # ty: ignore[no-matching-overload]
        await tx.execute(db.raw(""), parse="strict")  # ty: ignore[no-matching-overload]


class Positive(BaseModel):
    amount: int = Field(gt=0)


@test(mark="medium")
async def destination_failure_paths_only_use_declared_names_and_slots() -> None:
    async with (
        await initialized_database(database=":memory:", models=[Entry]) as database,
        database.transaction() as tx,
    ):
        query = db.select(Entry).project(Positive, amount=Entry.amount)
        insert = db.insert(Entry(amount=-1)).returning_as(Positive, amount=Entry.amount)
        assert_eq(await tx.execute(insert, parse="no"), {"amount": "-1"})
        assert_eq(await tx.fetch_one(query, parse="no"), {"amount": "-1"})
        with assert_raises(db.ResultValidationError) as raised:
            await tx.fetch_one(query)
        assert_eq(raised.exception.path, ("amount",))
        assert_eq(raised.exception.code, "greater_than")
        with assert_raises(db.ResultValidationError) as mapped:
            await tx.fetch_one(db.raw("SELECT -1 AS amount", result=Positive))
        assert_eq(mapped.exception.path, ("amount",))
        with assert_raises(db.ResultValidationError) as keyed:
            await tx.fetch_one(
                db.raw("SELECT 'x' AS private_key", result=dict[str, int])
            )
        assert_eq(keyed.exception.path, ())
        with assert_raises(db.ResultValidationError) as positional:
            await tx.fetch_one(
                db.raw("SELECT 'x'", row_mode="tuple", result=tuple[int])
            )
        assert_eq(positional.exception.path, (0,))


class Score[S = db.Pending](db.Model[S]):
    __row_type__: ClassVar[db.ReadType[Score[db.Row]]]
    value: db.Col[int] = db.Integer(nullable=True)


@test(mark="medium")
async def aggregate_does_not_truncate_invalid_integer_totals() -> None:
    async with (
        await initialized_database(database=":memory:", models=[]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(db.raw("CREATE TABLE score(value INTEGER)"))
        await tx.execute(db.raw("INSERT INTO score VALUES (1.25)"))
        total = db.select(Score.value.sum())
        assert_eq(await tx.fetch_one(total, parse="no"), 1.25)
        with assert_raises(db.ResultValidationError):
            await tx.fetch_one(total)
        with assert_raises(db.ResultValidationError):
            await tx.fetch_one(total, parse="strict")


@test(mark="medium")
async def unchecked_join_hides_presence_witness_and_preserves_a_present_null() -> None:
    async with (
        await initialized_database(
            database=":memory:", models=[Entry, Score]
        ) as database,
        database.transaction() as tx,
    ):
        await tx.execute(db.raw("INSERT INTO entry VALUES ('1'), ('2')"))
        await tx.execute(db.raw("INSERT INTO score VALUES (NULL)"))
        query = (
            db.select(Entry)
            .left_join(Score, on=Entry.amount.eq(1))
            .order_by(Entry.amount.asc())
        )
        rows = await tx.fetch_all(query, parse="no")
        assert_type(rows, list[db.Unparsed[tuple[Entry[db.Row], Score[db.Row] | None]]])
        assert_eq(rows, [({"amount": "1"}, {"value": None}), ({"amount": "2"}, None)])
        with assert_raises(db.ResultValidationError) as raised:
            await tx.fetch_all(query)
        assert_eq(raised.exception.path, (1, "value"))
        assert_eq((await tx.explain(query)).backend, "sqlite")
