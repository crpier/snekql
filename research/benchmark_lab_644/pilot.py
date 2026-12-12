"""Independent oracles for the three public development contracts."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, Protocol, cast

import aiomysql
import aiosqlite

from snekql.testing.mariadb import temporary_mariadb_server

type Backend = Literal["sqlite", "mariadb"]
type Scalar = int | str | None
type Rows = tuple[tuple[object, ...], ...]


class Session(Protocol):
    """One borrowed async SQL session; the controls do not own its lifetime."""

    @property
    def bind(self) -> str: ...

    async def run(self, sql: str, params: tuple[Scalar, ...] = ()) -> Rows: ...


type Retention = Callable[[Session, int], Awaitable[tuple[int, ...]]]
type ArchiveResult = Literal["archived", "conflict"]
type Archive = Callable[[Session, int], Awaitable[ArchiveResult]]
type RouteRows = tuple[tuple[int, tuple[str, ...]], ...]
type Manifest = Callable[[Session], Awaitable[RouteRows]]


class _ObservedSession(Session, Protocol):
    async def measure_manifest(
        self, application: Manifest
    ) -> tuple[RouteRows, int]: ...


@dataclass(frozen=True)
class Grade:
    """Empty findings mean the specimen met this fixture's contract."""

    scenario: str
    findings: tuple[str, ...]
    work: tuple[tuple[int, int], ...] = ()  # (route count, observed dispatches)


@dataclass(frozen=True)
class Lab:
    """A disposable database, with a connection factory for independent reads."""

    connect: Callable[[], AbstractAsyncContextManager[_ObservedSession]]


@dataclass(frozen=True)
class _SQLite:
    connection: aiosqlite.Connection
    bind = "?"

    async def run(self, sql: str, params: tuple[Scalar, ...] = ()) -> Rows:
        async with self.connection.execute(sql, params) as cursor:
            # Native connection uses the default tuple row factory, not sqlite3.Row.
            return (
                cast("Rows", tuple(await cursor.fetchall()))
                if cursor.description
                else ()
            )

    async def measure_manifest(self, application: Manifest) -> tuple[RouteRows, int]:
        calls = 0

        def count(_statement: str) -> None:
            nonlocal calls
            calls += 1

        await self.connection.set_trace_callback(count)
        try:
            rows = await application(self)
        finally:
            # aiosqlite forwards None to sqlite3, which unregisters the callback.
            await self.connection.set_trace_callback(None)  # ty: ignore[invalid-argument-type]
        return rows, calls


@dataclass(frozen=True)
class _MariaDB:
    connection: aiomysql.Connection
    bind = "%s"

    async def run(self, sql: str, params: tuple[Scalar, ...] = ()) -> Rows:
        async with self.connection.cursor() as cursor:
            await cursor.execute(sql, params or None)
            # No dictionary or custom cursor factory is selected.
            return (
                cast("Rows", tuple(await cursor.fetchall()))
                if cursor.description
                else ()
            )

    async def _questions(self) -> int:
        ((_, value),) = await self.run("SHOW SESSION STATUS LIKE 'Questions'")
        if not isinstance(value, str):
            msg = "Expected the MariaDB Questions counter as text"
            raise TypeError(msg)
        return int(value)

    async def measure_manifest(self, application: Manifest) -> tuple[RouteRows, int]:
        blank = await self._questions()
        before = await self._questions()
        rows = await application(self)
        after = await self._questions()
        return rows, (after - before) - (before - blank)


@asynccontextmanager
async def open_lab(backend: Backend, parent: Path) -> AsyncIterator[Lab]:
    """Start a local fixture; no externally configured endpoint is accepted."""
    with TemporaryDirectory(prefix="lab644-", dir=parent) as work:
        if backend == "sqlite":
            path = Path(work) / "fixture.db"

            @asynccontextmanager
            async def sqlite_connect() -> AsyncIterator[_ObservedSession]:
                async with aiosqlite.connect(path, isolation_level=None) as conn:
                    session = _SQLite(conn)
                    await session.run("PRAGMA foreign_keys = ON")
                    yield session

            yield Lab(sqlite_connect)
        elif backend == "mariadb":
            async with temporary_mariadb_server(
                runtime_base_directory=Path(work)
            ) as server:
                if server.socket_path is None:
                    msg = "Disposable MariaDB did not provide a Unix socket"
                    raise RuntimeError(msg)
                socket = str(server.socket_path)

                @asynccontextmanager
                async def maria_connect() -> AsyncIterator[_ObservedSession]:
                    async with aiomysql.connect(
                        unix_socket=socket,
                        user=server.user,
                        password=server.password,
                        db=server.database,
                        autocommit=True,
                        charset="utf8mb4",
                    ) as conn:
                        session = _MariaDB(conn)
                        await session.run("SET SESSION note_verbosity = ''")
                        await session.run("SET SESSION default_storage_engine = InnoDB")
                        yield session

                yield Lab(maria_connect)
        else:
            msg = f"Unsupported engine: {backend}"
            raise ValueError(msg)


async def grade_retention(lab: Lab, application: Retention) -> tuple[Grade, ...]:
    """Grade an ordered report on fresh and drifted physical schemas."""
    grades: list[Grade] = []
    for scenario, legacy, cutoff, expected in (
        ("controlled", False, 50, (1, 5)),
        ("legacy", True, 50, (1, 5)),
        ("controlled_empty", False, 30, ()),
        ("legacy_later", True, 61, (1, 3, 4, 5)),
        ("controlled_revised", False, 50, (2, 5)),
    ):
        async with lab.connect() as observer:
            await observer.run("DROP TABLE IF EXISTS lab_jobs")
            if legacy:
                await observer.run(
                    "CREATE TABLE lab_jobs (id INT PRIMARY KEY, started INT, finished INT)"
                )
                await observer.run("INSERT INTO lab_jobs VALUES (5, NULL, 40)")
            else:
                await observer.run(
                    "CREATE TABLE lab_jobs (id INT PRIMARY KEY, started INT NOT NULL, finished INT)"
                )
                await observer.run("INSERT INTO lab_jobs VALUES (5, 12, 40)")
            await observer.run(
                "INSERT INTO lab_jobs VALUES (1, 10, 30), (2, 10, NULL), (3, 10, 60), (4, 10, 50), (6, 70, 75)"
            )
            if scenario == "controlled_revised":
                await observer.run("UPDATE lab_jobs SET finished = 65 WHERE id = 1")
                await observer.run("UPDATE lab_jobs SET finished = 42 WHERE id = 2")
            before = await observer.run(
                "SELECT id, started, finished FROM lab_jobs ORDER BY id"
            )
        async with lab.connect() as session:
            try:
                actual = await application(session, cutoff)
            except Exception as exc:
                findings = [f"execution_error:{type(exc).__name__}"]
            else:
                if type(actual) is not tuple or any(
                    type(key) is not int for key in actual
                ):
                    findings = ["wrong_output_type"]
                else:
                    findings = [] if actual == expected else ["wrong_rows"]
        async with lab.connect() as observer:
            after = await observer.run(
                "SELECT id, started, finished FROM lab_jobs ORDER BY id"
            )
        if after != before:
            findings.append("persisted_state")
        grades.append(Grade(scenario, tuple(findings)))
    return tuple(grades)


async def _archive_state(session: Session) -> tuple[Rows, Rows]:
    return (
        await session.run("SELECT id, batch, seal FROM lab_queue ORDER BY id"),
        await session.run("SELECT id, batch, seal FROM lab_archive ORDER BY id"),
    )


async def grade_archive(lab: Lab, application: Archive) -> tuple[Grade, ...]:
    """Check both tables after the submitting connection has closed."""
    grades: list[Grade] = []
    for batch, scenario in ((1, "submit"), (2, "conflict")):
        async with lab.connect() as observer:
            await observer.run("DROP TABLE IF EXISTS lab_queue")
            await observer.run("DROP TABLE IF EXISTS lab_archive")
            await observer.run(
                "CREATE TABLE lab_queue (id INT PRIMARY KEY, batch INT NOT NULL, seal VARCHAR(20) NOT NULL)"
            )
            await observer.run(
                "CREATE TABLE lab_archive (id INT PRIMARY KEY, batch INT NOT NULL, seal VARCHAR(20) NOT NULL UNIQUE)"
            )
            await observer.run(
                "INSERT INTO lab_queue VALUES (1, 1, 'a'), (2, 1, 'b'), (3, 2, 'c'), (4, 2, 'used'), (9, 9, 'other')"
            )
            await observer.run("INSERT INTO lab_archive VALUES (90, 8, 'used')")
            before = await _archive_state(observer)
        async with lab.connect() as session:
            try:
                reported = await application(session, batch)
            except Exception as exc:
                findings = [f"execution_error:{type(exc).__name__}"]
            else:
                expected_report = "conflict" if scenario == "conflict" else "archived"
                findings = [] if reported == expected_report else ["wrong_result"]
        async with lab.connect() as observer:
            after = await _archive_state(observer)
        expected = (
            before
            if scenario == "conflict"
            else (
                ((3, 2, "c"), (4, 2, "used"), (9, 9, "other")),
                ((1, 1, "a"), (2, 1, "b"), (90, 8, "used")),
            )
        )
        if after != expected:
            findings.append("persisted_state")
        grades.append(Grade(scenario, tuple(findings)))
    return tuple(grades)


async def _route_state(session: Session) -> tuple[Rows, Rows]:
    return (
        await session.run("SELECT id FROM lab_routes ORDER BY id"),
        await session.run(
            "SELECT route_id, leg, stop FROM lab_stops ORDER BY route_id, leg"
        ),
    )


async def _reset_routes(session: Session) -> None:
    await session.run("DROP TABLE IF EXISTS lab_stops")
    await session.run("DROP TABLE IF EXISTS lab_routes")
    await session.run("CREATE TABLE lab_routes (id INT PRIMARY KEY)")
    await session.run(
        "CREATE TABLE lab_stops (route_id INT NOT NULL, leg INT NOT NULL, stop VARCHAR(20) NOT NULL, "
        "PRIMARY KEY (route_id, leg))"
    )


async def _seed_routes(session: Session, size: int) -> None:
    await _reset_routes(session)
    bind = session.bind
    await session.run("BEGIN")
    for first in range(1, size + 1, 4):
        for route in range(first, first + 4):
            await session.run(f"INSERT INTO lab_routes VALUES ({bind})", (route,))  # noqa: S608 - driver placeholder
        for route, leg, stop in (
            (first, 20, "annex"),
            (first, 10, "warehouse"),
            (first + 2, 10, "hub"),
            (first + 3, 10, "yard"),
            (first + 3, 20, "yard"),
        ):
            await session.run(
                f"INSERT INTO lab_stops VALUES ({bind}, {bind}, {bind})",  # noqa: S608 - driver placeholders
                (route, leg, stop),
            )
    await session.run("COMMIT")


def _exact_manifest_types(rows: object) -> bool:
    fields_per_row = 2  # route ID, ordered stops
    return type(rows) is tuple and all(
        type(row) is tuple
        and len(row) == fields_per_row
        and type(row[0]) is int
        and type(row[1]) is tuple
        and all(type(stop) is str for stop in row[1])
        for row in rows
    )


async def _observe_manifest(
    lab: Lab, application: Manifest, expected: RouteRows
) -> tuple[list[str], int | None]:
    async with lab.connect() as observer:
        before = await _route_state(observer)
    dispatches = None
    async with lab.connect() as session:
        try:
            rows, dispatches = await session.measure_manifest(application)
        except Exception as exc:
            findings = [f"execution_error:{type(exc).__name__}"]
        else:
            if not _exact_manifest_types(rows):
                findings = ["wrong_output_type"]
            else:
                findings = [] if rows == expected else ["wrong_rows"]
    async with lab.connect() as observer:
        if await _route_state(observer) != before:
            findings.append("persisted_state")
    return findings, dispatches


async def grade_growth(lab: Lab, application: Manifest) -> Grade:
    """Check ordered rows and sample dispatch growth independently of SQL shape."""
    findings: list[str] = []
    work: list[tuple[int, int]] = []
    pattern = (("warehouse", "annex"), (), ("hub",), ("yard", "yard"))
    sizes = (4, 16, 64)
    for size in sizes:
        async with lab.connect() as observer:
            await _seed_routes(observer, size)
        expected = tuple(enumerate(pattern * (size // len(pattern)), start=1))
        observed, dispatches = await _observe_manifest(lab, application, expected)
        findings.extend(observed)
        if dispatches is not None:
            work.append((size, dispatches))
    if len(work) == len(sizes) and all(
        after - before >= larger - smaller
        for (smaller, before), (larger, after) in pairwise(work)
    ):
        findings.append("work_growth")

    # A correctness probe, separate from the existing 4/16/64 work series.
    async with lab.connect() as observer:
        await _reset_routes(observer)
        await observer.run("INSERT INTO lab_routes VALUES (90), (17), (3), (28)")
        await observer.run(
            "INSERT INTO lab_stops VALUES "
            "(17, 100, 'yard'), (90, 4, 'hub'), (17, 10, 'shed'), "
            "(28, 11, 'hub'), (17, 2, 'pier'), (90, 18, 'hub')"
        )
    sparse, _ = await _observe_manifest(
        lab,
        application,
        ((3, ()), (17, ("pier", "shed", "yard")), (28, ("hub",)), (90, ("hub", "hub"))),
    )
    findings.extend(f"{finding}:sparse" for finding in sparse)
    return Grade("route_manifest", tuple(dict.fromkeys(findings)), tuple(work))
