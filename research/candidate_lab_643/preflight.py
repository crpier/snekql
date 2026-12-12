"""Non-executing observations on the lab's disposable fixtures, not a dispatch gate."""

import sqlite3
from asyncio import to_thread
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path
from typing import Literal

import aiomysql
import aiosqlite
from pymysql.err import MySQLError

from research.candidate_lab_643.core import Dialect, Read, Write
from snekql.mariadb.settings import configure_mariadb_connection
from snekql.testing.mariadb import TemporaryMariaDBServer

type Dispatch[T] = Read[T] | Write
type Method = Literal["sqlite-explain", "mariadb-prepare"]
type FindingKind = Literal["invalid", "unverified", "stale"]


@dataclass(frozen=True)
class Finding:
    kind: FindingKind
    location: str
    expectation: str
    repair: str
    native_code: int | None = None


@dataclass(frozen=True)
class ColumnObservation:
    table: str
    name: str
    native_type: str
    catalog_nullable: bool


@dataclass(frozen=True)
class Catalog:
    columns: tuple[ColumnObservation, ...]

    def column(self, table: str, name: str) -> ColumnObservation | None:
        return next(
            (
                column
                for column in self.columns
                if (column.table, column.name) == (table, name)
            ),
            None,
        )

    def compare(self, expected: ColumnObservation) -> Finding | None:
        actual = self.column(expected.table, expected.name)
        if actual is None:
            return Finding(
                "invalid",
                "catalog.column",
                "the pinned column to exist",
                "Match the declared name to the fixture migration.",
            )
        if actual != expected:
            return Finding(
                "invalid",
                "catalog.shape",
                "the pinned native type and nullability flag",
                "Review the physical change and the result decoder.",
            )
        return None


@dataclass(frozen=True)
class Prepared:
    method: Method
    catalog: Catalog
    _dispatch: _Statement = field(repr=False)
    _session: object = field(repr=False)


type Observation = Prepared | Finding


@dataclass(frozen=True)
class _Statement:
    dialect: Dialect
    sql: str = field(repr=False)
    params: tuple[int | str | None, ...] = field(repr=False)
    is_read: bool


def _statement[T](dispatch: Dispatch[T]) -> _Statement:
    return _Statement(
        dispatch.dialect, dispatch.sql, dispatch.params, isinstance(dispatch, Read)
    )


def _gate(dialect: Dialect, dispatch: _Statement) -> Finding | None:
    if dispatch.dialect is not dialect:
        return Finding(
            "invalid",
            "backend",
            "the fixture's driver dialect",
            "Compile for the fixture's backend.",
        )
    first_word = dispatch.sql.lstrip().split(maxsplit=1)
    heads = {"SELECT", "WITH"} if dispatch.is_read else {"UPDATE"}
    if (
        not first_word
        or first_word[0].upper() not in heads
        or ";" in dispatch.sql
        or "\0" in dispatch.sql
    ):
        return Finding(
            "unverified",
            "admission",
            "one reviewed SELECT, WITH report, or UPDATE",
            "Use one of the pinned fixture statement forms.",
        )
    if any(type(value) not in (int, str, type(None)) for value in dispatch.params):
        return Finding(
            "unverified",
            "binding",
            "plain integer, string, or NULL values",
            "Normalize bindings before probing.",
        )
    return None


@dataclass(frozen=True)
class FixtureProbe:
    dialect: Dialect
    method: Method
    _observe: Callable[[], Awaitable[Catalog | Finding]] = field(repr=False)
    _prepare: Callable[[_Statement], Awaitable[Finding | None]] = field(repr=False)
    _session: object = field(default_factory=object, repr=False)
    versions: tuple[str, ...] = ()

    async def catalog(self) -> Catalog | Finding:
        return await self._observe()

    async def check[T](self, dispatch: Dispatch[T]) -> Observation:
        statement = _statement(dispatch)
        finding = _gate(self.dialect, statement)
        if finding is not None:
            return finding
        finding = await self._prepare(statement)
        if finding is not None:
            return finding
        catalog = await self.catalog()
        if isinstance(catalog, Finding):
            return catalog
        return Prepared(self.method, catalog, statement, self._session)

    async def check_current[T](
        self, previous: Prepared, dispatch: Dispatch[T]
    ) -> Finding | None:
        """Detect known changes; None is not a new preparation or a dispatch lease."""
        if previous._session is not self._session:  # noqa: SLF001 - opaque evidence is scoped to the issuing probe
            return Finding(
                "stale",
                "evidence.session",
                "the issuing probe session",
                "Prepare again on this fixture session.",
            )
        old = previous._dispatch  # noqa: SLF001 - compare the dispatch without inspecting its decoder
        incoming = _statement(dispatch)
        if old != incoming or tuple(map(type, old.params)) != tuple(
            map(type, incoming.params)
        ):
            return Finding(
                "stale",
                "evidence.statement",
                "the same SQL and bindings",
                "Prepare the actual dispatch again.",
            )
        observed = await self.catalog()
        if isinstance(observed, Finding):
            return observed
        if observed != previous.catalog:
            return Finding(
                "stale",
                "evidence.catalog",
                "unchanged sampled column facts",
                "Recheck the mapping and prepare against the new fixture revision.",
            )
        return None


def _sqlite_finding(exc: sqlite3.Error) -> Finding:
    message = str(exc)
    if message.startswith("Incorrect number of bindings supplied"):
        return Finding(
            "invalid",
            "binding",
            "one value per native slot",
            "Correct the parameter arity.",
        )
    if message.startswith(
        ("no such column:", "no such table:", "ambiguous column name:")
    ):
        return Finding(
            "invalid",
            "native.name",
            "visible tables and columns",
            "Check aliases and the target schema revision.",
        )
    if message.endswith("syntax error") or message == "incomplete input":
        return Finding(
            "invalid",
            "native.syntax",
            "SQLite syntax",
            "Review the statement for this dialect.",
        )
    return Finding(
        "unverified",
        "native",
        "a successful SQLite compilation",
        "Recheck fixture settings and supported statement forms.",
    )


async def _sqlite_prepare(
    connection: aiosqlite.Connection, dispatch: _Statement
) -> Finding | None:
    try:
        # The driver compiles the SQL and binds its actual positional tuple. Stepping
        # EXPLAIN emits virtual-machine instructions, not rows from the inner statement.
        async with connection.execute(
            "EXPLAIN " + dispatch.sql, dispatch.params
        ) as cursor:
            if await cursor.fetchone() is not None:
                return None
    except sqlite3.Error as exc:
        return _sqlite_finding(exc)
    except OverflowError, UnicodeError:
        return Finding(
            "invalid",
            "binding",
            "values representable by sqlite3",
            "Check integer bounds or text encoding.",
        )
    return Finding(
        "unverified",
        "native",
        "SQLite bytecode",
        "Check the fixture and statement form.",
    )


def _catalog_unverified() -> Finding:
    return Finding(
        "unverified",
        "catalog",
        "ordinary fixture tables with readable column metadata",
        "Check the fixture and selected tables.",
    )


async def _sqlite_catalog(
    connection: aiosqlite.Connection, tables: tuple[str, ...]
) -> Catalog | Finding:
    columns: list[ColumnObservation] = []
    try:
        for table in sorted(tables):
            async with connection.execute(
                "SELECT type FROM pragma_table_list WHERE schema = 'main' AND name = ?",
                (table,),
            ) as cursor:
                kind = await cursor.fetchone()
            if kind is None:
                continue
            if kind[0] != "table":
                return _catalog_unverified()
            async with connection.execute(
                "SELECT name, type, \"notnull\" FROM pragma_table_xinfo(?, 'main') ORDER BY cid",
                (table,),
            ) as cursor:
                for name, native_type, not_null in await cursor.fetchall():
                    if (
                        not isinstance(name, str)
                        or not isinstance(native_type, str)
                        or not_null not in (0, 1)
                    ):
                        return _catalog_unverified()
                    columns.append(
                        ColumnObservation(
                            table, name, native_type.lower(), not not_null
                        )
                    )
    except sqlite3.Error:
        return _catalog_unverified()
    return Catalog(tuple(columns))


@asynccontextmanager
async def sqlite_fixture_probe(
    path: Path, tables: tuple[str, ...]
) -> AsyncIterator[FixtureProbe]:
    """Use a dedicated read-only SQLite handle to an existing lab fixture."""
    uri = (await to_thread(path.resolve)).as_uri() + "?mode=ro"
    async with aiosqlite.connect(
        uri, uri=True, isolation_level=None, cached_statements=0
    ) as connection:
        async with connection.execute("PRAGMA foreign_keys = ON"):
            pass
        yield FixtureProbe(
            Dialect.SQLITE,
            "sqlite-explain",
            lambda: _sqlite_catalog(connection, tables),
            lambda dispatch: _sqlite_prepare(connection, dispatch),
            versions=(
                f"sqlite/{sqlite3.sqlite_version}",
                f"aiosqlite/{version('aiosqlite')}",
            ),
        )


class _QuietCursor(aiomysql.Cursor):
    async def _show_warnings(self, conn: object) -> None:
        # Do not let native warning text bypass the probe's redaction policy.
        del conn


_MARIADB_NAME_ERRORS = frozenset(
    {1052, 1054, 1146}
)  # ambiguous/unknown column, absent table
_MARIADB_SYNTAX_ERROR = 1064
_MARIADB_READ_ONLY = 1792


def _mariadb_finding(exc: MySQLError) -> Finding:
    arg = exc.args[0] if exc.args else None
    code = arg if type(arg) is int else None
    if code in _MARIADB_NAME_ERRORS:
        return Finding(
            "invalid",
            "native.name",
            "visible tables and columns",
            "Check aliases and the target schema revision.",
            code,
        )
    if code == _MARIADB_SYNTAX_ERROR:
        return Finding(
            "invalid",
            "native.syntax",
            "MariaDB syntax",
            "Review the statement for this dialect.",
            code,
        )
    if code == _MARIADB_READ_ONLY:
        return Finding(
            "unverified",
            "native.policy",
            "preparation permitted by session policy",
            "Keep this statement unverified under the read-only policy.",
            code,
        )
    return Finding(
        "unverified",
        "native",
        "a successful MariaDB PREPARE",
        "Check fixture privileges, version, or statement support.",
        code,
    )


def _mariadb_wire(cursor: aiomysql.Cursor, dispatch: _Statement) -> str | Finding:
    # This pinned driver's execute uses the same formatting as mogrify.
    try:
        wire = cursor.mogrify(dispatch.sql, dispatch.params or None)
    except TypeError:
        return Finding(
            "invalid",
            "binding",
            "one value per driver slot",
            "Correct the format markers and parameter arity.",
        )
    except ValueError:
        return Finding(
            "unverified",
            "binding",
            "the pinned driver's positional format",
            "Check the placeholder style.",
        )
    if not isinstance(wire, str):
        return Finding(
            "unverified",
            "binding",
            "text from the pinned driver renderer",
            "Check the fixture driver and dispatch type.",
        )
    # PREPARE recognizes server-side '?' slots that COM_QUERY does not.
    # Do not try to distinguish slots from quoted text or comments.
    if "?" in wire:
        return Finding(
            "unverified",
            "binding.marker",
            "rendered text without a possible server bind marker",
            "Use driver slots for parameters; leave literal question-mark text unverified.",
        )
    return wire


async def _mariadb_prepare(
    connection: aiomysql.Connection, dispatch: _Statement
) -> Finding | None:
    try:
        async with connection.cursor(_QuietCursor) as cursor:
            wire = _mariadb_wire(cursor, dispatch)
            if isinstance(wire, Finding):
                return wire
            # PREPARE receives the exact inner SQL as data; never send it to EXECUTE.
            try:
                await cursor.execute("PREPARE candidate_lab_643_probe FROM %s", (wire,))
            except MySQLError as exc:
                return _mariadb_finding(exc)
            await cursor.execute("DEALLOCATE PREPARE candidate_lab_643_probe")
    except MySQLError:
        return Finding(
            "unverified",
            "native.session",
            "completion and cleanup of the preparation",
            "Discard the probe session and retry on the fixture.",
        )
    except UnicodeError:
        return Finding(
            "invalid",
            "binding",
            "text representable by the fixture charset",
            "Check text encoding.",
        )
    return None


async def _mariadb_catalog(
    connection: aiomysql.Connection, tables: tuple[str, ...]
) -> Catalog | Finding:
    columns: list[ColumnObservation] = []
    try:
        async with connection.cursor(_QuietCursor) as cursor:
            for table in sorted(tables):
                await cursor.execute(
                    "SELECT c.COLUMN_NAME, c.COLUMN_TYPE, c.IS_NULLABLE, t.ENGINE "
                    "FROM INFORMATION_SCHEMA.COLUMNS c JOIN INFORMATION_SCHEMA.TABLES t "
                    "ON t.TABLE_SCHEMA = c.TABLE_SCHEMA AND t.TABLE_NAME = c.TABLE_NAME "
                    "WHERE c.TABLE_SCHEMA = DATABASE() AND c.TABLE_NAME = %s ORDER BY c.ORDINAL_POSITION",
                    (table,),
                )
                for name, native_type, nullable, engine in await cursor.fetchall():
                    if (
                        not isinstance(name, str)
                        or not isinstance(native_type, str)
                        or nullable not in ("YES", "NO")
                        or engine != "InnoDB"
                    ):
                        return _catalog_unverified()
                    columns.append(
                        ColumnObservation(
                            table, name, native_type.lower(), nullable == "YES"
                        )
                    )
    except MySQLError:
        return _catalog_unverified()
    return Catalog(tuple(columns))


@asynccontextmanager
async def mariadb_fixture_probe(
    server: TemporaryMariaDBServer,
    tables: tuple[str, ...],
    *,
    write_preparation: bool = False,
) -> AsyncIterator[FixtureProbe]:
    """Use a dedicated Unix-socket session on the disposable, pinned MariaDB fixture."""
    if server.socket_path is None:
        msg = "The lab probe requires the fixture's private Unix socket."
        raise ValueError(msg)
    async with aiomysql.connect(
        unix_socket=str(server.socket_path),
        user=server.user,
        password=server.password,
        db=server.database,
        charset="utf8mb4",
        autocommit=True,
        connect_timeout=5,
    ) as connection:
        await configure_mariadb_connection(connection)
        async with connection.cursor(_QuietCursor) as cursor:
            await cursor.execute(
                "SET SESSION TRANSACTION READ WRITE"
                if write_preparation
                else "SET SESSION TRANSACTION READ ONLY"
            )
        server_version = str(connection.get_server_info())
        yield FixtureProbe(
            Dialect.MARIADB,
            "mariadb-prepare",
            lambda: _mariadb_catalog(connection, tables),
            lambda dispatch: _mariadb_prepare(connection, dispatch),
            versions=(
                f"mariadb/{server_version}",
                f"aiomysql/{version('aiomysql')}",
                f"pymysql/{version('pymysql')}",
            ),
        )
