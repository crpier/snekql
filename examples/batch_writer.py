"""Import SQLite stock counts and report selected bins above capacity."""

import asyncio
from collections.abc import Sequence
from typing import ClassVar

from snekql import sqlite


class BinStock[State = sqlite.Pending](sqlite.Model[State]):
    __row_type__: ClassVar[sqlite.ReadType[BinStock[sqlite.Row]]]
    code: sqlite.Col[str] = sqlite.Text(primary_key=True)
    stock: sqlite.Col[int] = sqlite.Integer(nullable=False)
    capacity: sqlite.Col[int] = sqlite.Integer(nullable=False)


MIGRATIONS = {
    "001_create_bin_stock": """
        CREATE TABLE bin_stock (
            code TEXT PRIMARY KEY NOT NULL,
            stock INTEGER NOT NULL,
            capacity INTEGER NOT NULL
        ) STRICT
    """,
}


async def over_capacity(
    tx: sqlite.Transaction, bin_codes: Sequence[str]
) -> list[tuple[str, int]]:
    if not bin_codes:
        return []
    first_code, *other_codes = bin_codes
    rows = await tx.fetch_all(
        sqlite.select(BinStock)
        .where(
            BinStock.code.in_(first_code, *other_codes),
            BinStock.stock.gt_col(BinStock.capacity),
        )
        .order_by(BinStock.code.asc())
    )
    return [(row.code, row.stock) for row in rows]


async def main() -> None:
    config = sqlite.Config(database=":memory:")
    async with await sqlite.Database.initialize(config) as db:
        await db.migrate(MIGRATIONS)
        async with db.transaction(mode="immediate") as tx:
            await tx.execute(sqlite.insert(BinStock(code="A1", stock=4, capacity=10)))
            await tx.execute(sqlite.insert(BinStock(code="B1", stock=15, capacity=10)))
            batch = [
                BinStock(code="A1", stock=12, capacity=10),
                BinStock(code="C1", stock=8, capacity=5),
                BinStock(code="D1", stock=5, capacity=5),
            ]
            await tx.execute(
                sqlite.insert_many(BinStock, batch).on_conflict(
                    BinStock.code,
                    action=sqlite.DoUpdate(BinStock.stock.to_inserted()),
                )
            )

        async with db.transaction(read_only=True) as tx:
            print("Over capacity:", await over_capacity(tx, ["A1", "C1", "D1"]))
            print("No selected bins:", await over_capacity(tx, []))


if __name__ == "__main__":
    asyncio.run(main())
