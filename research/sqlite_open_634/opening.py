"""SQLite file-only connector experiment. Not a pool or a supported runtime."""

import sqlite3
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Literal

from snekql._settings import ConnectionSetting
from snekql.errors import DatabaseRuntimeError
from snekql.sqlite._buffered_connection import BufferedConnection
from snekql.sqlite.settings import (
    _SQLITE_WAL_SETTING,
    SQLITE_CONNECTION_SETTINGS,
    _sqlite_synchronous_setting,
)

_QUERY_ONLY = ConnectionSetting(
    name="query_only",
    apply_statements=("PRAGMA query_only = ON",),
    probe_sql="PRAGMA query_only",
    expected_value=1,
)


def _verify(db: sqlite3.Connection, setting: ConnectionSetting) -> None:
    for statement in setting.apply_statements:
        db.execute(statement).close()
    with closing(db.execute(setting.probe_sql)) as cursor:
        row = cursor.fetchone()
    if not setting.matches(row[0] if row is not None else None):
        msg = f"SQLite connection setting {setting.name!r} did not take effect"
        raise DatabaseRuntimeError(msg)


def _configured(
    target: str, settings: Sequence[ConnectionSetting], *, uri: bool
) -> sqlite3.Connection:
    """Run on the driver thread before handing a connection back to the event loop."""
    db = sqlite3.connect(target, isolation_level=None, uri=uri)
    try:
        with closing(db.execute("SELECT 1")) as cursor:
            cursor.fetchone()
        for setting in settings:
            _verify(db, setting)
    except BaseException:
        db.close()
        raise
    return db


def reader(path: Path) -> BufferedConnection:
    """Keep SQLite locking and WAL visibility. Do not select or change journal mode."""
    target = path.absolute().as_uri() + "?mode=ro"
    settings = (_QUERY_ONLY, *SQLITE_CONNECTION_SETTINGS)
    return BufferedConnection(
        lambda: _configured(target, settings, uri=True), iter_chunk_size=64
    )


def verified_writer(
    path: Path, *, durability: Literal["normal", "full"]
) -> BufferedConnection:
    """Ordinary file policy, same statements and checks, inside one worker callback."""
    settings = (
        _SQLITE_WAL_SETTING,
        _sqlite_synchronous_setting(durability),
        *SQLITE_CONNECTION_SETTINGS,
    )
    return BufferedConnection(
        lambda: _configured(str(path), settings, uri=False), iter_chunk_size=64
    )
