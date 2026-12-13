"""Async SQLAlchemy Core application for the branch library."""

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib import import_module
from pathlib import Path

from sqlalchemy import (
    URL,
    ColumnElement,
    FromClause,
    Integer,
    Nullable,
    String,
    column,
    func,
    select,
    table,
    update,
)
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.util import preloaded

from benchmarks.evolution.contract import Layout, Notice

if sys.get_lazy_imports() == "all":
    # SQLAlchemy 2.1.1 preloads its registry before these modules have registered
    # their events and dependencies under forced lazy imports. Load them before
    # rerunning SQLAlchemy's preload pass for engine creation and compilation.
    import_module("sqlalchemy.pool.events")
    import_module("sqlalchemy.engine.events")
    import_module("sqlalchemy.sql.events")
    import_module("sqlalchemy.dialects.sqlite.aiosqlite")
    preloaded.import_prefix("sqlalchemy")

_loan_branch = column("branch", String)
_loan_id = column("loan_id", Integer)
_loan_member_id = column("member_id", Integer)
_loan_due_day = column("due_day", Integer)
_returned_day = column("returned_day", Integer)
_loans = table(
    "loans", _loan_branch, _loan_id, _loan_member_id, _loan_due_day, _returned_day
)

_member_branch = column("branch", String)
_member_id = column("member_id", Integer)
_member_name = column("name", String)
_members = table("members", _member_branch, _member_id, _member_name)

_revision_branch = column("branch", String)
_revision_loan_id = column("loan_id", Integer)
_revision_seq = column("seq", Integer)
_revision_due_day = column("due_day", Integer)
_revisions = table(
    "revisions", _revision_branch, _revision_loan_id, _revision_seq, _revision_due_day
)
_REVISION_LAYOUT: Layout = 2


def _engine(path: Path) -> AsyncEngine:
    url = URL.create("sqlite+aiosqlite", database=str(path.absolute()))
    return create_async_engine(url, connect_args={"autocommit": False})


@asynccontextmanager
async def _transaction(path: Path) -> AsyncIterator[AsyncConnection]:
    engine = _engine(path)
    try:
        async with engine.begin() as connection:
            yield connection
    finally:
        await engine.dispose()


async def overdue(
    path: Path, layout: Layout, branch: str, today: int, limit: int
) -> list[Notice]:
    source: FromClause = _loans
    due_day: ColumnElement[int] = _loan_due_day
    if layout == _REVISION_LAYOUT:
        same_loan = (_revision_branch == _loan_branch) & (_revision_loan_id == _loan_id)
        latest_seq = (
            select(func.max(_revision_seq))
            .where(same_loan)
            .correlate(_loans)
            .scalar_subquery()
        )
        source = source.outerjoin(_revisions, same_loan & (_revision_seq == latest_seq))
        due_day = func.coalesce(_revision_due_day, _loan_due_day)

    source = source.outerjoin(
        _members, (_member_branch == _loan_branch) & (_member_id == _loan_member_id)
    )
    effective_due_day = due_day.label("effective_due_day")
    query = (
        select(_loan_id, effective_due_day, Nullable(_member_name))
        .select_from(source)
        .where(
            _loan_branch == branch, _returned_day.is_(None), effective_due_day < today
        )
        .order_by(effective_due_day, _loan_id)
        .limit(limit)
    )
    async with _transaction(path) as connection:
        rows = await connection.execute(query)
        return [Notice(*row) for row in rows]


async def check_in(
    path: Path, layout: Layout, branch: str, loan_id: int, day: int
) -> bool:
    del layout  # Both layouts use the same loans table for returns.
    statement = (
        update(_loans)
        .where(_loan_branch == branch, _loan_id == loan_id, _returned_day.is_(None))
        .values({_returned_day: day})
    )
    async with _transaction(path) as connection:
        result = await connection.execute(statement)
        return result.rowcount == 1
