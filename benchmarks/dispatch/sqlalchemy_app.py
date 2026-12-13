"""Dispatch desk queries and lease transactions using async SQLAlchemy Core."""

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib import import_module
from pathlib import Path

from sqlalchemy import (
    URL,
    Integer,
    Nullable,
    String,
    and_,
    column,
    func,
    or_,
    select,
    table,
    type_coerce,
)
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool
from sqlalchemy.util import preloaded

from .contract import Cursor, Event, Leader, Ticket

if sys.get_lazy_imports() == "all":
    # SQLAlchemy's event registration and preload registry rely on eager imports.
    import_module("sqlalchemy.pool.events")
    import_module("sqlalchemy.engine.events")
    import_module("sqlalchemy.sql.events")
    import_module("sqlalchemy.dialects.sqlite.aiosqlite")
    preloaded.import_prefix("sqlalchemy")

_job_id = column("job_id", Integer)
_job_route = column("route", String)
_job_due = column("due", Integer)
_jobs = table("jobs", column("depot", String), _job_id, _job_route, _job_due)

_scan_score = column("score", Integer)
_scans = table(
    "scans",
    column("depot", String),
    column("job_id", Integer),
    column("seq", Integer),
    column("reader", String),
    _scan_score,
)

_event_id = column("event_id", Integer)
_events = table(
    "events",
    column("depot", String),
    _event_id,
    column("job_id", Integer),
    column("seq", Integer),
    column("reader", String),
)

_free = column("free", Integer)
_capacity = table("capacity", column("depot", String), _free)
_leases = table(
    "leases",
    column("depot", String),
    column("job_id", Integer),
    column("token", String),
)


@asynccontextmanager
async def _transaction(path: Path) -> AsyncIterator[AsyncConnection]:
    engine = create_async_engine(
        URL.create("sqlite+aiosqlite", database=str(path)),
        connect_args={"autocommit": False},
        poolclass=NullPool,
    )
    try:
        async with engine.begin() as connection:
            yield connection
    finally:
        await engine.dispose()


async def queue(
    path: Path,
    depot: str,
    excluded: tuple[str | None, ...],
    after: Cursor | None,
    limit: int,
) -> list[Ticket]:
    statement = (
        select(_job_id, Nullable(_job_route), Nullable(_job_due))
        .where(_jobs.c.depot == depot)
        .order_by(_job_due.asc().nulls_last(), _job_id)
        .limit(limit)
    )
    routes = [route for route in excluded if route is not None]
    if None in excluded:
        statement = statement.where(_job_route.is_not(None))
        if routes:
            statement = statement.where(_job_route.not_in(routes))
    elif routes:
        statement = statement.where(
            or_(_job_route.is_(None), _job_route.not_in(routes))
        )

    if after is not None:
        if after.due is None:
            statement = statement.where(_job_due.is_(None), _job_id > after.job_id)
        else:
            statement = statement.where(
                or_(
                    _job_due.is_(None),
                    _job_due > after.due,
                    and_(_job_due == after.due, _job_id > after.job_id),
                )
            )

    async with _transaction(path) as connection:
        return [Ticket(*row) for row in await connection.execute(statement)]


async def history(path: Path, depot: str, job_id: int) -> list[Event]:
    exact_scan = and_(
        _scans.c.depot == _events.c.depot,
        _scans.c.job_id == _events.c.job_id,
        _scans.c.seq == _events.c.seq,
        _scans.c.reader == _events.c.reader,
    )
    statement = (
        select(_event_id, Nullable(_scan_score))
        .select_from(_events.outerjoin(_scans, exact_scan))
        .where(_events.c.depot == depot, _events.c.job_id == job_id)
        .order_by(_event_id)
    )
    async with _transaction(path) as connection:
        return [Event(*row) for row in await connection.execute(statement)]


async def leaders(path: Path, depot: str, limit: int) -> list[Leader]:
    scan_rank = func.row_number().over(
        partition_by=_scans.c.job_id,
        order_by=(_scans.c.seq.desc(), _scans.c.reader.asc()),
    )
    ranked = (
        select(_scans.c.job_id, _scan_score, scan_rank.label("scan_rank"))
        .where(_scans.c.depot == depot)
        .subquery()
    )
    job_id = type_coerce(ranked.c.job_id, Integer)
    score = type_coerce(ranked.c.score, Integer)
    statement = (
        select(job_id, score)
        .where(ranked.c.scan_rank == 1)
        .order_by(score.desc(), job_id)
        .limit(limit)
    )
    async with _transaction(path) as connection:
        return [Leader(*row) for row in await connection.execute(statement)]


async def claim(path: Path, depot: str, job_id: int, token: str) -> bool:
    job = select(_job_id).where(_jobs.c.depot == depot, _job_id == job_id)
    depot_leases = select(_leases.c.job_id).where(_leases.c.depot == depot)
    leased_job = depot_leases.where(_leases.c.job_id == job_id)
    used_token = depot_leases.where(_leases.c.token == token)
    reserve = (
        _capacity.update()
        .where(
            _capacity.c.depot == depot,
            _free > 0,
            job.exists(),
            ~leased_job.exists(),
            ~used_token.exists(),
        )
        .values(free=_free - 1)
        .returning(_free)
    )
    async with _transaction(path) as connection:
        if (await connection.execute(reserve)).scalar_one_or_none() is None:
            return False
        await connection.execute(
            _leases.insert().values(depot=depot, job_id=job_id, token=token)
        )
    return True
