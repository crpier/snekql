"""Branch library application using snekql's SQLite backend."""

from pathlib import Path

from benchmarks.evolution.contract import Layout, Notice
from snekql import sqlite as sql

_OPEN_LOANS = """
    WITH open_loans AS (
        SELECT l.loan_id, l.member_id,
"""
_REVISED_DUE_DAY = """
            COALESCE((
                SELECT r.due_day
                FROM revisions AS r
                WHERE r.branch = l.branch AND r.loan_id = l.loan_id
                ORDER BY r.seq DESC
                LIMIT 1
            ), l.due_day)
"""
_OVERDUE = """
            AS due_day
        FROM loans AS l
        WHERE l.branch = :branch AND l.returned_day IS NULL
    )
    SELECT l.loan_id, l.due_day, m.name AS member_name
    FROM open_loans AS l
    LEFT JOIN members AS m ON m.branch = :branch AND m.member_id = l.member_id
    WHERE l.due_day < :today
    ORDER BY l.due_day, l.loan_id
    LIMIT :limit
"""
_CHECK_IN = """
    UPDATE loans SET returned_day = :day
    WHERE branch = :branch AND loan_id = :loan_id AND returned_day IS NULL
"""


async def overdue(
    path: Path, layout: Layout, branch: str, today: int, limit: int
) -> list[Notice]:
    """List the branch's first open loans due before today."""
    due_day = "l.due_day" if layout == 1 else _REVISED_DUE_DAY
    statement = sql.raw(
        _OPEN_LOANS + due_day + _OVERDUE,
        params={"branch": branch, "today": today, "limit": limit},
        result=Notice,
    )
    config = sql.ReadOnlyConfig(database=path, pool_size=1)
    async with await sql.Database.initialize(config) as db, db.transaction() as tx:
        return await tx.fetch_all(statement)


async def check_in(
    path: Path, layout: Layout, branch: str, loan_id: int, day: int
) -> bool:
    """Record the first return of an open loan on either layout."""
    del layout  # Both layouts store returns in loans.
    statement = sql.raw(
        _CHECK_IN, params={"branch": branch, "loan_id": loan_id, "day": day}
    )
    config = sql.Config(database=path, pool_size=1)
    async with (
        await sql.Database.initialize(config) as db,
        db.transaction(mode="immediate") as tx,
    ):
        return await tx.execute(statement) == 1
