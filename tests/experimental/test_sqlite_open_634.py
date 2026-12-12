"""Issue #634: distinguish a read transaction from a read-only file open."""

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from snektest import assert_eq, assert_raises, test

from research.sqlite_open_634.opening import reader, verified_writer
from snekql import sqlite as q


@test(mark="slow")
def measured_setup_keeps_sql_and_separates_worker_hops_from_statements() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "research.sqlite_open_634.measure", "--repeats", "3"],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )
    assert_eq(result.returncode, 0, msg=result.stderr)
    observed = json.loads(result.stdout)
    counts = observed["counts"]
    current, grouped = counts["current"], counts["worker"]
    assert_eq(current["initialize"]["statements"], grouped["initialize"]["statements"])
    assert current["initialize"]["dispatches"] > grouped["initialize"]["dispatches"]
    assert_eq(current["read"], grouped["read"])
    assert_eq(current["read"], counts["reader"]["read"])
    assert_eq(observed["files"]["current_delete"]["journal"], "wal")
    assert_eq(observed["files"]["reader_delete"]["journal"], "delete")
    assert_eq(observed["files"]["reader_wal"]["journal"], "wal")
    assert_eq(observed["files"]["missing_after_read_only_transaction"], True)
    assert_eq(observed["files"]["live"], {"reader": [8], "immutable_control": [7]})
    assert_eq(
        observed["files"]["second_connection"], {"write_rejected": True, "ids": [7]}
    )


def files(path: Path) -> list[Path]:
    return list(path.parent.iterdir())


@test(mark="medium")
async def missing_target_is_not_created_and_uri_characters_stay_literal() -> None:
    with TemporaryDirectory() as tmp:
        name = "a # %3f 雪.db" if os.name == "nt" else "a?mode=rwc# %3f 雪.db"
        path = Path(tmp) / name
        with assert_raises(sqlite3.OperationalError):
            async with reader(path):
                pass
        assert_eq(files(path), [])
        with closing(sqlite3.connect(path)) as db:
            db.executescript("CREATE TABLE t(x); INSERT INTO t VALUES (42)")
        before = path.read_bytes()
        async with reader(path) as connection:
            assert_eq(await connection.execute_fetchall("SELECT x FROM t"), [(42,)])
            assert_eq(
                await connection.execute_fetchall("PRAGMA journal_mode"), [("delete",)]
            )
            assert_eq(await connection.execute_fetchall("PRAGMA query_only"), [(1,)])
            # File mode, not the reversible PRAGMA, must protect the main database.
            await connection.execute_fetchall("PRAGMA query_only=OFF")
            with assert_raises(sqlite3.OperationalError):
                await connection.execute_fetchall("UPDATE t SET x=0")
        assert_eq(path.read_bytes(), before)
        assert_eq(files(path), [path])


@test(mark="medium")
async def live_wal_preserves_a_snapshot_then_observes_commits() -> None:
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "live.db"
        with closing(sqlite3.connect(path, isolation_level=None)) as writer:
            writer.executescript("""
                PRAGMA journal_mode=WAL;
                PRAGMA wal_autocheckpoint=0;
                CREATE TABLE t(x);
                INSERT INTO t VALUES (1);
                PRAGMA wal_checkpoint(TRUNCATE);
                UPDATE t SET x=2;
            """)
            async with reader(path) as connection:
                await connection.execute_fetchall("BEGIN")
                assert_eq(await connection.execute_fetchall("SELECT x FROM t"), [(2,)])
                writer.execute("UPDATE t SET x=3")
                assert_eq(await connection.execute_fetchall("SELECT x FROM t"), [(2,)])
                await connection.execute_fetchall("COMMIT")
                assert_eq(await connection.execute_fetchall("SELECT x FROM t"), [(3,)])


@test(mark="medium")
async def moving_the_checks_to_the_worker_retains_verification() -> None:
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "full.db"
        async with verified_writer(path, durability="full") as db:
            for name, value in [
                ("journal_mode", "wal"),
                ("synchronous", 2),
                ("foreign_keys", 1),
                ("busy_timeout", 5000),
                ("encoding", "UTF-8"),
            ]:
                assert_eq(await db.execute_fetchall(f"PRAGMA {name}"), [(value,)])
        async with verified_writer(path, durability="normal") as db:
            assert_eq(await db.execute_fetchall("PRAGMA synchronous"), [(1,)])
        other = Path(tmp) / "other.db"
        with closing(sqlite3.connect(other)) as con:
            con.executescript("PRAGMA encoding='UTF-16'; CREATE TABLE t(x)")
        with assert_raises(q.DatabaseRuntimeError):
            async with reader(other):
                pass
        with assert_raises(q.DatabaseRuntimeError):
            async with verified_writer(other, durability="normal"):
                pass
