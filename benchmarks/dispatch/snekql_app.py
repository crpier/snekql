"""SQLite implementation of the dispatch desk application."""

from asyncio import to_thread
from json import dumps
from math import inf
from pathlib import Path

from benchmarks.dispatch.contract import Cursor, Event, Leader, Ticket
from snekql import sqlite

_SQLITE_INT_MAX = (1 << 63) - 1


def _integer_key(value: int) -> int | float:
    # Only keys outside SQLite's INTEGER range need sentinels. Keep all other
    # keys as integers so that equal timestamps can be resolved by job ID.
    if value > _SQLITE_INT_MAX:
        return inf
    if value < -_SQLITE_INT_MAX - 1:
        return -inf
    return value


async def _read[RowT](path: Path, statement: sqlite.RawStatement[RowT]) -> list[RowT]:
    config = sqlite.ReadOnlyConfig(database=await to_thread(path.absolute), pool_size=1)
    async with await sqlite.Database.initialize(config) as db, db.transaction() as tx:
        return await tx.fetch_all(statement)


async def queue(
    path: Path,
    depot: str,
    excluded: tuple[str | None, ...],
    after: Cursor | None,
    limit: int,
) -> list[Ticket]:
    after_due = after.due if after is not None else None
    # The null flag sorts undated jobs last; COALESCE lets their IDs break ties.
    return await _read(
        path,
        sqlite.raw(
            """
            SELECT job_id, route, due
            FROM jobs
            WHERE depot = :depot
              AND NOT EXISTS (
                  SELECT 1 FROM json_each(:excluded) AS omitted
                  WHERE omitted.value IS jobs.route COLLATE BINARY
              )
              AND (
                  :after_id IS NULL
                  OR (due IS NULL, COALESCE(due, 0), job_id)
                     > (:after_due IS NULL, COALESCE(:after_due, 0), :after_id)
              )
            ORDER BY due ASC NULLS LAST, job_id
            LIMIT :limit
            """,
            params={
                "depot": depot,
                "excluded": dumps(excluded),
                "after_due": _integer_key(after_due) if after_due is not None else None,
                "after_id": _integer_key(after.job_id) if after is not None else None,
                "limit": min(limit, _SQLITE_INT_MAX),
            },
            result=Ticket,
        ),
    )


async def history(path: Path, depot: str, job_id: int) -> list[Event]:
    if not 1 <= job_id <= _SQLITE_INT_MAX:
        return []
    return await _read(
        path,
        sqlite.raw(
            """
            SELECT e.event_id, s.score
            FROM events AS e
            LEFT JOIN scans AS s
              ON s.depot = e.depot AND s.job_id = e.job_id
             AND s.seq = e.seq AND s.reader = e.reader
            WHERE e.depot = :depot AND e.job_id = :job_id
            ORDER BY e.event_id
            """,
            params={"depot": depot, "job_id": job_id},
            result=Event,
        ),
    )


async def leaders(path: Path, depot: str, limit: int) -> list[Leader]:
    return await _read(
        path,
        sqlite.raw(
            """
            WITH ranked_scans AS (
                SELECT job_id, score, ROW_NUMBER() OVER (
                    PARTITION BY job_id ORDER BY seq DESC, reader COLLATE BINARY
                ) AS scan_rank
                FROM scans
                WHERE depot = :depot
            )
            SELECT job_id, score
            FROM ranked_scans
            WHERE scan_rank = 1
            ORDER BY score DESC, job_id
            LIMIT :limit
            """,
            params={"depot": depot, "limit": min(limit, _SQLITE_INT_MAX)},
            result=Leader,
        ),
    )


async def claim(path: Path, depot: str, job_id: int, token: str) -> bool:
    if not 1 <= job_id <= _SQLITE_INT_MAX:
        return False
    params = {"depot": depot, "job_id": job_id, "token": token}
    reserve = sqlite.raw(
        """
        UPDATE capacity
        SET free = free - 1
        WHERE depot = :depot AND free > 0
          AND EXISTS (SELECT 1 FROM jobs WHERE depot = :depot AND job_id = :job_id)
          AND NOT EXISTS (SELECT 1 FROM leases WHERE depot = :depot AND job_id = :job_id)
          AND NOT EXISTS (SELECT 1 FROM leases WHERE depot = :depot AND token = :token)
        """,
        params=params,
    )
    create = sqlite.raw(
        "INSERT INTO leases (depot, job_id, token) VALUES (:depot, :job_id, :token)",
        params=params,
    )
    config = sqlite.Config(database=await to_thread(path.absolute), pool_size=1)
    async with (
        await sqlite.Database.initialize(config) as db,
        db.transaction(mode="immediate") as tx,
    ):
        if await tx.execute(reserve) == 0:
            return False
        await tx.execute(create)
    return True
