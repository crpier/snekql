"""SQLite decimal text retains the serializer's exact representation."""

from __future__ import annotations

from decimal import Decimal, Inexact, Rounded, localcontext
from typing import Annotated, ClassVar

from pydantic import PlainSerializer
from snektest import assert_eq, assert_raises, test

from snekql import sqlite
from tests.helpers import initialized_database

DecimalText = Annotated[Decimal, PlainSerializer(str, return_type=str)]


class Price[S = sqlite.Pending](sqlite.Model[S]):
    """SQL uniqueness is textual, just like equality and membership."""

    __row_type__: ClassVar[sqlite.ReadType[Price[sqlite.Row]]]

    id: sqlite.Col[int] = sqlite.Integer(primary_key=True)
    amount: sqlite.Col[DecimalText | None] = sqlite.Text(unique=True, nullable=True)


@test(mark="medium")
async def decimal_text_queries_compare_stored_representations() -> None:
    """Numerically equal spellings are distinct and SQL NULL is not a value."""

    async with (
        await initialized_database(database=":memory:", models=[Price]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(sqlite.insert(Price(id=1, amount=Decimal("1.50"))))
        await tx.execute(sqlite.insert(Price(id=2, amount=Decimal("1.500"))))
        await tx.execute(sqlite.insert(Price(id=3, amount=None)))
        ids = sqlite.select(Price.id)
        assert_eq(
            await tx.fetch_all(ids.where(Price.amount.eq(Decimal("1.500")))),
            [2],
        )
        assert_eq(
            await tx.fetch_all(ids.where(Price.amount.in_(Decimal("1.50")))),
            [1],
        )
        assert_eq(
            await tx.fetch_all(ids.where(Price.amount.in_values([Decimal("1.5")]))),
            [],
        )
        assert_eq(await tx.fetch_all(ids.where(Price.amount.is_null())), [3])
        assert_eq(await tx.fetch_one(sqlite.select(Price.amount.count())), 2)
        assert_eq(
            await tx.fetch_one(sqlite.select(Price.id.sum(), Price.id.max())),
            (6, 3),
        )


@test(mark="medium")
async def decimal_text_round_trip_preserves_high_precision() -> None:
    """Default parsing accepts text; strict parsing sees the actual driver value."""

    async with await initialized_database(
        database=":memory:", models=[Price]
    ) as database:
        text = "12345678901234567890.123456789012345678900"
        exact = Decimal(text)
        with localcontext(prec=6, Emax=9, Emin=-9) as context:
            context.traps[Inexact] = True
            context.traps[Rounded] = True
            async with database.transaction() as tx:
                await tx.execute(sqlite.insert(Price(id=1, amount=exact)))
            async with database.transaction() as tx:
                query = sqlite.select(Price.amount)
                assert_eq(str(await tx.fetch_one(query)), text)
                assert_eq(await tx.fetch_one(query, parse="no"), text)
                with assert_raises(sqlite.ResultValidationError):
                    await tx.fetch_one(query, parse="strict")
