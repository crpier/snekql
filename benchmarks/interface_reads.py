"""Local smoke timings for #603, not a cross-version performance comparison."""

import asyncio
from collections.abc import Awaitable, Callable
from statistics import median
from time import perf_counter_ns
from typing import Literal

from snekql import sqlite
from tests.fixtures.interface_items import Item
from tests.helpers import initialized_database

_ROWS = 1000


async def _time_read(read: Callable[[], Awaitable[int]]) -> float:
    """Time complete reads only, warming each query before collecting samples."""
    samples: list[int] = []
    for _ in range(12):
        start = perf_counter_ns()
        count = await read()
        samples.append(perf_counter_ns() - start)
        if count != _ROWS:
            msg = "incomplete read"
            raise RuntimeError(msg)
    return median(samples[1:]) / 1_000_000


async def _measure(tx: sqlite.Transaction, parse: Literal["default", "no"]) -> None:
    models = sqlite.select(Item)
    scalar = sqlite.select(Item.id)

    async def ids() -> int:
        return len(await tx.fetch_all(scalar, parse=parse))

    async def items() -> int:
        return len(await tx.fetch_all(models, parse=parse))

    async def batches() -> int:
        count = 0
        async with tx.fetch_chunks(models, size=100, parse=parse) as stream:
            async for batch in stream:
                count += len(batch)
        return count

    for read in (ids, items, batches):
        elapsed = await _time_read(read)
        print(f"{read.__name__} parse={parse} {_ROWS} rows: {elapsed:.3f} ms")


async def main() -> None:
    """Keep the same in-memory database, rows and open transaction for every read."""
    async with (
        await initialized_database(database=":memory:", models=[Item]) as database,
        database.transaction() as tx,
    ):
        await tx.execute(
            sqlite.insert_many(Item, [Item(payload={"x": n}) for n in range(_ROWS)])
        )
        await _measure(tx, "default")
        await _measure(tx, "no")


if __name__ == "__main__":
    asyncio.run(main())
