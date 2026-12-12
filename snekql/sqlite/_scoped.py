"""One SQLite transaction with caller-visible lifetime (#629 experiment)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from snekql.runtime import Database, Transaction, TransactionMode
from snekql.sqlite.config import Config


@asynccontextmanager
async def transaction(
    database: str | Path, *, mode: TransactionMode = "deferred"
) -> AsyncIterator[Transaction[Literal["sqlite"]]]:
    """Open a one-connection database, commit on success and close on exit.

    This is for one-shot operations. For multiple transactions reuse a Database.
    Normal SQLite configuration applies, including WAL for file-backed databases.
    """
    config = Config(database=Path(database), pool_size=1)
    async with (
        await Database[Literal["sqlite"]].initialize(config) as opened,
        opened.transaction(mode=mode) as tx,
    ):
        yield tx
