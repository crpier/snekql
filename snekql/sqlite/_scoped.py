"""One SQLite transaction with caller-visible lifetime (#629 experiment)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from snekql.errors import QueryConstructionError
from snekql.query import _ExecutableSelect
from snekql.runtime import Database, Transaction, TransactionMode
from snekql.sqlite._raw import RawStatement
from snekql.sqlite.config import Config
from snekql.validation import PositiveInt


@asynccontextmanager
async def transaction(
    database: str | Path,
    *,
    mode: TransactionMode = "deferred",
    read_only: bool | None = None,
) -> AsyncIterator[Transaction[Literal["sqlite"]]]:
    """Open a one-connection database, commit on success and close on exit.

    This is for one-shot operations. For multiple transactions reuse a Database.
    Normal SQLite configuration applies, including WAL for file-backed databases.
    """
    config = Config(database=Path(database), pool_size=1)
    async with (
        await Database[Literal["sqlite"]].initialize(config) as opened,
        opened.transaction(mode=mode, read_only=read_only) as tx,
    ):
        yield tx


type _Read[Scope, T] = (
    _ExecutableSelect[Literal["sqlite"], Scope, Scope, T] | RawStatement[T]
)
type _Parse = Literal["default", "strict"]


def _checked(parse: _Parse) -> _Parse:
    if parse not in ("default", "strict"):
        msg = "one-shot reads require default or strict parsing"
        raise QueryConstructionError(msg)
    return parse


async def read[Scope, T](
    database: str | Path, query: _Read[Scope, T], *, parse: _Parse = "default"
) -> list[T]:
    """Fetch a list in a fresh read-only transaction. Not a sandbox for untrusted SQL."""
    _checked(parse)
    async with transaction(database, read_only=True) as tx:
        return await tx.fetch_all(query, parse=parse)


@asynccontextmanager
async def stream[Scope, T](
    database: str | Path,
    query: _Read[Scope, T],
    *,
    size: PositiveInt,
    parse: _Parse = "default",
) -> AsyncIterator[AsyncIterator[list[T]]]:
    """Hold a fresh read-only transaction and cursor until the stream context exits."""
    _checked(parse)
    async with (
        transaction(database, read_only=True) as tx,
        tx.fetch_chunks(query, size=size, parse=parse) as batches,
    ):
        yield batches
