"""Thin adapters over the existing snekql transaction and structural raw fetch."""

from research.candidate_lab_643.core import Dialect, Read, Write
from snekql import mariadb, sqlite


async def fetch_sqlite[T](tx: sqlite.Transaction, read: Read[T]) -> list[T]:
    read.dialect.require(Dialect.SQLITE)
    rows = await tx.fetch_all(sqlite.raw(read.sql, params=read.params or None))
    return [read.decode(row) for row in rows]


async def fetch_mariadb[T](tx: mariadb.Transaction, read: Read[T]) -> list[T]:
    read.dialect.require(Dialect.MARIADB)
    rows = await tx.fetch_all(mariadb.raw(read.sql, params=read.params or None))
    return [read.decode(row) for row in rows]


async def execute_sqlite(tx: sqlite.Transaction, write: Write) -> int:
    write.dialect.require(Dialect.SQLITE)
    return await tx.execute(sqlite.raw(write.sql, params=write.params or None))


async def execute_mariadb(tx: mariadb.Transaction, write: Write) -> int:
    write.dialect.require(Dialect.MARIADB)
    return await tx.execute(mariadb.raw(write.sql, params=write.params or None))
