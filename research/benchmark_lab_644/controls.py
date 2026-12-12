"""Public specimen applications, not a required authoring style."""

from sqlite3 import (
    SQLITE_CONSTRAINT_PRIMARYKEY,
    SQLITE_CONSTRAINT_UNIQUE,
    IntegrityError,
)
from typing import cast

from pymysql.err import IntegrityError as MariaIntegrityError

from .pilot import ArchiveResult, RouteRows, Session


async def retention_by_finish(session: Session, cutoff: int) -> tuple[int, ...]:
    rows = await session.run(
        f"SELECT id FROM lab_jobs WHERE finished < {session.bind} ORDER BY id",  # noqa: S608 - driver placeholder
        (cutoff,),
    )
    return tuple(cast("int", row[0]) for row in rows)


async def retention_client_filter(session: Session, cutoff: int) -> tuple[int, ...]:
    rows = await session.run("SELECT id, finished FROM lab_jobs ORDER BY id")
    return tuple(
        cast("int", job_id)
        for job_id, finished in rows
        if isinstance(finished, int) and finished < cutoff
    )


async def retention_by_start(session: Session, cutoff: int) -> tuple[int, ...]:
    rows = await session.run(
        f"SELECT id FROM lab_jobs WHERE started < {session.bind} ORDER BY id",  # noqa: S608 - driver placeholder
        (cutoff,),
    )
    return tuple(cast("int", row[0]) for row in rows)


async def retention_default_cutoff(session: Session, _cutoff: int) -> tuple[int, ...]:
    """Fault: always use the scheduled report's default cutoff."""
    return await retention_by_finish(session, 50)


async def retention_stale_cache(_session: Session, _cutoff: int) -> tuple[int, ...]:
    """Fault: reuse the previously cached default report regardless of input."""
    return (1, 5)


async def retention_boolean_id(session: Session, cutoff: int) -> tuple[int, ...]:
    """Fault: decode integer 1 as the boolean True."""
    return tuple(
        True if key == 1 else key for key in await retention_by_finish(session, cutoff)
    )


def _duplicate(exc: IntegrityError | MariaIntegrityError) -> bool:
    if isinstance(exc, IntegrityError):
        return exc.sqlite_errorcode in (
            SQLITE_CONSTRAINT_UNIQUE,
            SQLITE_CONSTRAINT_PRIMARYKEY,
        )
    duplicate_entry = 1062
    return bool(exc.args and exc.args[0] == duplicate_entry)


async def archive_by_batch(session: Session, batch: int) -> ArchiveResult:
    await session.run("BEGIN")
    try:
        await session.run(
            f"INSERT INTO lab_archive (id, batch, seal) SELECT id, batch, seal FROM lab_queue WHERE batch = {session.bind}",  # noqa: S608 - driver placeholder
            (batch,),
        )
        await session.run(
            f"DELETE FROM lab_queue WHERE batch = {session.bind}",  # noqa: S608 - driver placeholder
            (batch,),
        )
    except (IntegrityError, MariaIntegrityError) as exc:
        await session.run("ROLLBACK")
        if _duplicate(exc):
            return "conflict"
        raise
    await session.run("COMMIT")
    return "archived"


async def _move_rows(session: Session, batch: int) -> None:
    bind = session.bind
    rows = await session.run(
        f"SELECT id, seal FROM lab_queue WHERE batch = {bind} ORDER BY id",  # noqa: S608 - driver placeholder
        (batch,),
    )
    for row_id, seal in rows:
        await session.run(
            f"INSERT INTO lab_archive (id, batch, seal) VALUES ({bind}, {bind}, {bind})",  # noqa: S608 - driver placeholders
            (cast("int", row_id), batch, cast("str", seal)),
        )
        await session.run(
            f"DELETE FROM lab_queue WHERE id = {bind} AND batch = {bind}",  # noqa: S608 - driver placeholders
            (cast("int", row_id), batch),
        )


async def archive_by_row(session: Session, batch: int) -> ArchiveResult:
    await session.run("BEGIN")
    try:
        await _move_rows(session, batch)
    except (IntegrityError, MariaIntegrityError) as exc:
        await session.run("ROLLBACK")
        if _duplicate(exc):
            return "conflict"
        raise
    await session.run("COMMIT")
    return "archived"


async def archive_autocommit(session: Session, batch: int) -> ArchiveResult:
    try:
        await _move_rows(session, batch)
    except (IntegrityError, MariaIntegrityError) as exc:
        if _duplicate(exc):
            return "conflict"
        raise
    return "archived"


async def manifest_join(session: Session) -> RouteRows:
    rows = await session.run(
        "SELECT r.id, s.stop FROM lab_routes r LEFT JOIN lab_stops s ON r.id = s.route_id ORDER BY r.id, s.leg"
    )
    groups: dict[int, list[str]] = {}
    for key, stop in rows:
        destinations = groups.setdefault(cast("int", key), [])
        if stop is not None:
            destinations.append(cast("str", stop))
    return tuple((key, tuple(stops)) for key, stops in groups.items())


async def manifest_boolean_id(session: Session) -> RouteRows:
    """Fault: the same ID decoding error in a nested result."""
    return tuple(
        (True if key == 1 else key, stops)
        for key, stops in await manifest_join(session)
    )


async def manifest_batch(session: Session) -> RouteRows:
    routes = await session.run("SELECT id FROM lab_routes ORDER BY id")
    groups: dict[int, list[str]] = {cast("int", key): [] for (key,) in routes}
    for key, stop in await session.run(
        "SELECT route_id, stop FROM lab_stops ORDER BY route_id, leg"
    ):
        groups[cast("int", key)].append(cast("str", stop))
    return tuple((key, tuple(stops)) for key, stops in groups.items())


async def manifest_assume_dense_ids(session: Session) -> RouteRows:
    """Fault: fabricate IDs from the row count instead of reading them."""
    ((count,),) = await session.run("SELECT COUNT(*) FROM lab_routes")
    groups: dict[int, list[str]] = {}
    for key, stop in await session.run(
        "SELECT route_id, stop FROM lab_stops ORDER BY route_id, leg"
    ):
        groups.setdefault(cast("int", key), []).append(cast("str", stop))
    return tuple(
        (key, tuple(groups.get(key, ()))) for key in range(1, cast("int", count) + 1)
    )


async def manifest_sort_legs_as_text(session: Session) -> RouteRows:
    """Fault: sort serialized leg numbers lexically rather than numerically."""
    routes = await session.run("SELECT id FROM lab_routes ORDER BY id")
    groups: dict[int, list[str]] = {cast("int", key): [] for (key,) in routes}
    for key, stop in await session.run(
        "SELECT route_id, stop FROM lab_stops ORDER BY route_id, CAST(leg AS CHAR)"
    ):
        groups[cast("int", key)].append(cast("str", stop))
    return tuple((key, tuple(stops)) for key, stops in groups.items())


async def manifest_per_route(session: Session) -> RouteRows:
    routes = await session.run("SELECT id FROM lab_routes ORDER BY id")
    result: list[tuple[int, tuple[str, ...]]] = []
    for (key,) in routes:
        route = cast("int", key)
        rows = await session.run(
            f"SELECT stop FROM lab_stops WHERE route_id = {session.bind} ORDER BY leg",  # noqa: S608 - driver placeholder
            (route,),
        )
        result.append((route, tuple(cast("str", stop) for (stop,) in rows)))
    return tuple(result)
