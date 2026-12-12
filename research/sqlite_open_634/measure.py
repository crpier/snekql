"""Offline process-only comparison: python -m research.sqlite_open_634.measure."""

import argparse
import asyncio
import json
import platform
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from typing import Any, ClassVar, Literal
from unittest.mock import patch

import aiosqlite

from research.sqlite_open_634.opening import reader, verified_writer
from snekql import sqlite as q
from snekql.sqlite import pool, runtime

type Arm = Literal["current", "worker", "reader"]
ARMS: tuple[Arm, ...] = ("current", "worker", "reader")
_WARMUP = 6


class Item[S = q.Pending](q.Model[S]):
    __row_type__: ClassVar[q.ReadType[Item[q.Row]]]
    id: q.Col[int] = q.Integer(primary_key=True)


@contextmanager
def opening(arm: Arm) -> Iterator[None]:
    """Change only the opener in this single-purpose interpreter, including pool refill."""
    if arm == "current":
        yield
        return

    async def open_file(
        database_path: str, *, durability: Literal["normal", "full"]
    ) -> aiosqlite.Connection:
        path = Path(database_path)
        if arm == "reader":
            return await reader(path)
        return await verified_writer(path, durability=durability)

    with (
        patch.object(pool, "open_sqlite_connection", open_file),
        patch.object(runtime, "open_sqlite_connection", open_file),
    ):
        yield


@dataclass
class Work:
    statements: int = 0
    dispatches: int = 0
    opens: int = 0

    def take(self) -> dict[str, int]:
        result = {
            "statements": self.statements,
            "dispatches": self.dispatches,
            "opens": self.opens,
        }
        self.statements = self.dispatches = self.opens = 0
        return result


@contextmanager
def count() -> Iterator[Work]:
    """Count actual native SQL separately from aiosqlite queue calls. Never time the wrappers."""
    work = Work()
    connect = sqlite3.connect
    execute = aiosqlite.Connection._execute  # noqa: SLF001 - isolated driver measurement

    def statement(_sql: str) -> None:
        work.statements += 1

    def traced(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        db = connect(*args, **kwargs)
        if not isinstance(db, sqlite3.Connection):
            raise TypeError
        work.opens += 1
        db.set_trace_callback(statement)
        return db

    async def counted(
        connection: aiosqlite.Connection,
        fn: Callable[..., object],
        *args: Any,
        **kwargs: Any,
    ) -> object:
        work.dispatches += 1
        return await execute(connection, fn, *args, **kwargs)

    with (
        patch.object(sqlite3, "connect", traced),
        patch.object(aiosqlite.Connection, "_execute", counted),
    ):
        yield work


def seed(path: Path, *, wal: bool) -> None:
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL" if wal else "PRAGMA journal_mode=DELETE")
        db.executescript(
            "CREATE TABLE item(id INTEGER PRIMARY KEY); INSERT INTO item VALUES(7)"
        )


def snapshot(path: Path) -> dict[str, object]:
    info = path.read_bytes()
    return {
        "bytes": len(info),
        "header": info[18:20].hex(),
        "sidecars": sorted(
            p.name[len(path.name) :] for p in path.parent.glob(path.name + "-*")
        ),
    }


async def live_wal(path: Path) -> dict[str, list[int]]:
    seed(path, wal=True)
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE item SET id=8")
        # Negative control only. An immutable handle can miss committed WAL frames.
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as stale:
            control = [row[0] for row in stale.execute("SELECT id FROM item")]
        with opening("reader"):
            async with (
                await q.Database.initialize(database=path) as db,
                db.transaction() as tx,
            ):
                rows = await tx.fetch_all(q.select(Item.id))
    return {"reader": rows, "immutable_control": control}


async def additional_connection(path: Path) -> dict[str, object]:
    seed(path, wal=False)
    rejected = False
    with opening("reader"):
        async with await q.Database.initialize(database=path, pool_size=2) as db:
            # Keep the first lease checked out. Disabling query_only on a second
            # connection must not allow a write through the native file handle.
            async with db.transaction():
                try:
                    async with db.transaction(read_only=False) as tx:
                        await tx.execute(q.insert(Item(id=8)))
                except q.ExecutionError:
                    rejected = True
            async with db.transaction() as tx:
                rows = await tx.fetch_all(q.select(Item.id))
    return {"write_rejected": rejected, "ids": rows}


@contextmanager
def protected_file(root: Path, *, wal: bool) -> Iterator[Path]:
    root.mkdir()
    path = root / "item.db"
    seed(path, wal=wal)
    original = root.stat().st_mode
    root.chmod(0o500)
    try:
        yield path
    finally:
        root.chmod(original)


async def locked_directory(root: Path, *, wal: bool) -> dict[str, object]:
    """Probe actual filesystem constraints, not just connection flags."""
    with protected_file(root, wal=wal) as path:
        try:
            async with reader(path) as connection:
                rows = await connection.execute_fetchall("SELECT id FROM item")
        except sqlite3.Error as error:
            return {"error": error.sqlite_errorname}
        else:
            return {"rows": rows}


async def policies(root: Path) -> dict[str, object]:
    effects: dict[str, object] = {
        "live": await live_wal(root / "live.db"),
        "second_connection": await additional_connection(root / "second.db"),
    }
    if platform.system() == "Linux":
        effects["no_directory_write"] = {
            "delete": await locked_directory(root / "locked-delete", wal=False),
            "wal": await locked_directory(root / "locked-wal", wal=True),
        }
    target = root / "missing.db"
    async with (
        await q.Database.initialize(database=target) as db,
        db.transaction(read_only=True) as tx,
    ):
        await tx.fetch_all(q.raw("SELECT 1"))
    effects["missing_after_read_only_transaction"] = target.is_file()
    for arm in ("current", "reader"):
        for mode in ("delete", "wal"):
            key = f"{arm}_{mode}"
            path = root / f"{key}.db"
            seed(path, wal=mode == "wal")
            before = snapshot(path)
            with opening(arm):
                async with (
                    await q.Database.initialize(database=path) as db,
                    db.transaction(read_only=True) as tx,
                ):
                    rows = await tx.fetch_all(q.select(Item.id))
                    during = snapshot(path)
            after = snapshot(path)
            with closing(
                sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
            ) as native:
                journal = native.execute("PRAGMA journal_mode").fetchone()[0]
            effects[key] = {
                "before": before,
                "during": during,
                "after": after,
                "journal": journal,
                "rows": rows,
            }
    return effects


_SELECT = q.select(Item.id).where(Item.id.eq(7))


async def read(db: q.Database) -> None:
    async with db.transaction() as tx:
        rows = await tx.fetch_all(_SELECT)
    if rows != [7]:
        msg = "expected the same one-row result on every read"
        raise ValueError(msg)


async def counters(path: Path, arm: Arm) -> dict[str, dict[str, int]]:
    with opening(arm), count() as work:
        async with await q.Database.initialize(database=path) as db:
            init = work.take()
            await read(db)
            first = work.take()
            await read(db)
            reused = work.take()
        return {
            "initialize": init,
            "read": first,
            "reuse": reused,
            "close": work.take(),
        }


async def sample(path: Path, arm: Arm) -> dict[str, float]:
    with opening(arm):
        start = perf_counter_ns()
        async with await q.Database.initialize(database=path) as db:
            opened = perf_counter_ns()
            await read(db)
            first = perf_counter_ns()
        closed = perf_counter_ns()
        async with await q.Database.initialize(database=path) as reused:
            await read(reused)
            begin_reuse = perf_counter_ns()
            await read(reused)
            end_reuse = perf_counter_ns()
    return {
        "initialize": (opened - start) / 1000,
        "read": (first - opened) / 1000,
        "reuse": (end_reuse - begin_reuse) / 1000,
        "close": (closed - first) / 1000,
        "one_shot": (closed - start) / 1000,
    }


async def measure(root: Path, repeats: int) -> dict[str, object]:
    path = root / "sample.db"
    seed(path, wal=True)
    # This is a closed seed with no pending WAL. Only copy it while idle.
    counts = {
        arm: await counters(shutil.copyfile(path, root / f"count-{arm}.db"), arm)
        for arm in ARMS
    }
    samples: dict[Arm, list[dict[str, float]]] = {arm: [] for arm in ARMS}
    for i in range(repeats + _WARMUP):
        start = i % len(ARMS)
        for arm in ARMS[start:] + ARMS[:start]:
            fresh = shutil.copyfile(path, root / f"sample-{i}-{arm}.db")
            result = await sample(fresh, arm)
            if i >= _WARMUP:
                samples[arm].append(result)
    return {
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "aiosqlite": aiosqlite.__version__,
        "repeats": repeats,
        "counts": counts,
        "files": await policies(root),
        "median_us": {
            arm: {k: round(median(s[k] for s in rows), 2) for k in rows[0]}
            for arm, rows in samples.items()
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=120)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    with TemporaryDirectory() as folder:
        print(
            json.dumps(
                asyncio.run(measure(Path(folder).absolute(), args.repeats)),
                indent=2,
                sort_keys=True,
            )
        )
