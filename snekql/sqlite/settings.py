"""Required per-connection SQLite settings, applied and verified at open.

Every physical connection applies and verifies its configured policy before
entering the pool. File-backed databases use WAL with NORMAL synchronization by
default, or FULL synchronization when requested. In-memory databases retain
SQLite's native journal/synchronization behavior and have no crash durability.
Foreign-key enforcement, busy waiting, and UTF-8 verification apply to both.
"""

lazy import sqlite3
lazy from contextlib import closing
lazy from functools import partial
lazy from threading import Event
lazy from typing import TYPE_CHECKING, Literal

lazy from snekql._settings import ConnectionSetting, apply_connection_settings
lazy from snekql.sqlite._buffered_connection import BufferedConnection

if TYPE_CHECKING:
    lazy from aiosqlite import Connection

# Milliseconds a busy connection waits for a lock before failing. Chosen so a
# pool of writers serializes instead of surfacing transient lock contention.
SQLITE_BUSY_TIMEOUT_MS = 5000

_SQLITE_WAL_SETTING = ConnectionSetting(
    name="journal_mode",
    apply_statements=("PRAGMA journal_mode = WAL",),
    probe_sql="PRAGMA journal_mode",
    expected_value="wal",
    expectation="'wal'",
)
"""Both ordinary file-runtime policies use WAL; migrations admit journals separately."""


def _sqlite_synchronous_setting(
    durability: Literal["normal", "full"],
) -> ConnectionSetting:
    """Share synchronization policy without choosing journal mode or busy waiting."""
    level = "FULL" if durability == "full" else "NORMAL"
    value = 2 if durability == "full" else 1
    return ConnectionSetting(
        name="synchronous",
        apply_statements=(f"PRAGMA synchronous = {level}",),
        probe_sql="PRAGMA synchronous",
        expected_value=value,
        expectation=f"{value} ({level})",
    )


_QUERY_ONLY_SETTING = ConnectionSetting(
    name="query_only",
    apply_statements=("PRAGMA query_only = ON",),
    probe_sql="PRAGMA query_only",
    expected_value=1,
    expectation="1 (ON)",
)

SQLITE_FILE_CONNECTION_SETTINGS: tuple[ConnectionSetting, ...] = (
    _SQLITE_WAL_SETTING,
    _sqlite_synchronous_setting("normal"),
)

SQLITE_CONNECTION_SETTINGS: tuple[ConnectionSetting, ...] = (
    ConnectionSetting(
        name="foreign_keys",
        apply_statements=("PRAGMA foreign_keys = ON",),
        probe_sql="PRAGMA foreign_keys",
        expected_value=1,
        expectation="1 (ON)",
    ),
    ConnectionSetting(
        name="busy_timeout",
        apply_statements=(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}",),
        probe_sql="PRAGMA busy_timeout",
        expected_value=SQLITE_BUSY_TIMEOUT_MS,
        expectation=str(SQLITE_BUSY_TIMEOUT_MS),
    ),
    ConnectionSetting(
        name="encoding",
        probe_sql="PRAGMA encoding",
        expected_value="UTF-8",
        expectation="'UTF-8'",
    ),
)


class _SQLiteSettingsProbe:
    """Apply/verify probe backed by an aiosqlite connection."""

    def __init__(self, connection: Connection) -> None:
        self.connection: Connection = connection

    async def execute(self, sql: str) -> None:
        cursor = await self.connection.execute(sql)
        await cursor.close()

    async def fetch_value(self, sql: str) -> object:
        cursor = await self.connection.execute(sql)
        try:
            row = await cursor.fetchone()
        finally:
            await cursor.close()
        return row[0] if row is not None else None


def _setup_native(
    settings: tuple[ConnectionSetting, ...], stopped: Event, db: sqlite3.Connection
) -> None:
    """Run connectivity, settings and all cursor cleanup on the owning worker."""
    with closing(db.execute("SELECT 1")) as cursor:
        cursor.fetchone()
    for setting in settings:
        for statement in setting.apply_statements:
            if stopped.is_set():
                return
            db.execute(statement).close()
        if stopped.is_set():
            return
        with closing(db.execute(setting.probe_sql)) as cursor:
            row = cursor.fetchone()
        setting.verify(row[0] if row is not None else None, backend="sqlite")


async def apply_sqlite_connection_settings(
    connection: Connection,
    *,
    file_backed: bool,
    read_only: bool = False,
    durability: Literal["normal", "full"] = "normal",
) -> None:
    """Apply and verify the required PRAGMAs on one SQLite connection."""

    file_settings = SQLITE_FILE_CONNECTION_SETTINGS
    if read_only:
        file_settings = (_QUERY_ONLY_SETTING,)
    elif durability == "full":
        file_settings = (
            _SQLITE_WAL_SETTING,
            _sqlite_synchronous_setting(durability),
        )
    settings = (
        file_settings + SQLITE_CONNECTION_SETTINGS
        if file_backed
        else SQLITE_CONNECTION_SETTINGS
    )
    if isinstance(connection, BufferedConnection):
        # Cancelling an await does not cancel work already queued in SQLite.
        # Stop between statements; the opener queues close behind the callback.
        stopped = Event()
        try:
            await connection.run_setup(partial(_setup_native, settings, stopped))
        finally:
            stopped.set()
    else:
        probe = _SQLiteSettingsProbe(connection)
        await probe.fetch_value("SELECT 1")
        await apply_connection_settings(probe, settings, backend="sqlite")


__all__ = [
    "SQLITE_BUSY_TIMEOUT_MS",
    "SQLITE_CONNECTION_SETTINGS",
    "SQLITE_FILE_CONNECTION_SETTINGS",
    "apply_sqlite_connection_settings",
]
