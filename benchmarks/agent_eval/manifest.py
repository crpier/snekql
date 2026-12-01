"""Greenfield receiving-manifest checks against an independently writable schema."""

import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from benchmarks.agent_eval.grade import (
    API,
    Check,
    Client,
    ContractMismatchError,
    _cases,
    _need,
)

TASK = "receiving_manifest"
CATALOG = [(7, 10), (7, 20), (7, 40), (8, 10), (8, 30)]


@contextmanager
def _database(data: Path, name: str) -> Iterator[sqlite3.Connection]:
    try:
        with closing(
            sqlite3.connect(data / f"{name}.db", isolation_level=None)
        ) as connection:
            connection.execute("PRAGMA foreign_keys=ON")
            yield connection
    except sqlite3.DatabaseError as exc:
        message = f"Independent SQLite operation failed: {exc}"
        raise ContractMismatchError(message) from exc


def _start(client: Client, data: Path, name: str) -> API:
    api = API(client, name)
    _need(api.one("install"), None)
    with _database(data, name) as con:
        con.executemany(
            "INSERT INTO catalog(site_id, product_no) VALUES (?, ?)", CATALOG
        )
    return api


def _lines(*rows: tuple[int, int]) -> list[dict[str, int]]:
    return [{"product_no": product, "qty": quantity} for product, quantity in rows]


def _contents(con: sqlite3.Connection) -> tuple[list[Any], list[Any]]:
    return (
        con.execute(
            "SELECT site_id, manifest_no FROM manifest ORDER BY 1, 2"
        ).fetchall(),
        con.execute(
            "SELECT site_id, manifest_no, product_no, qty FROM manifest_line ORDER BY 1, 2, 3"
        ).fetchall(),
    )


def _insert_line(
    con: sqlite3.Connection, row: tuple[int, int, int, int | None]
) -> None:
    con.execute(
        "INSERT INTO manifest_line (site_id, manifest_no, product_no, qty) VALUES (?, ?, ?, ?)",
        row,
    )


def _rejected(con: sqlite3.Connection, row: tuple[int, int, int, int | None]) -> None:
    try:
        _insert_line(con, row)
    except sqlite3.IntegrityError:
        return
    message = f"Database accepted invalid direct line {row!r}"
    raise ContractMismatchError(message)


def _require_key(con: sqlite3.Connection, table: str, expected: list[str]) -> None:
    rows = con.execute(
        "SELECT name, pk, [notnull] FROM pragma_table_info(?) WHERE pk > 0 ORDER BY pk",
        (table,),
    ).fetchall()
    _need(rows, [(name, ordinal, 1) for ordinal, name in enumerate(expected, 1)])


def _require_foreign_keys(con: sqlite3.Connection) -> None:
    keys: dict[int, list[tuple[str, str, str]]] = defaultdict(list)
    rows = con.execute(
        'SELECT id, "table", "from", "to" FROM pragma_foreign_key_list(\'manifest_line\') ORDER BY id, seq'
    )
    for id_, target, local, remote in rows:
        keys[id_].append((target, local, remote))
    _need(
        sorted(keys.values()),
        [
            [
                ("catalog", "site_id", "site_id"),
                ("catalog", "product_no", "product_no"),
            ],
            [
                ("manifest", "site_id", "site_id"),
                ("manifest", "manifest_no", "manifest_no"),
            ],
        ],
    )


def evaluate_manifest(client: Client, data: Path) -> list[Check]:
    def repeatable_install() -> None:
        api = _start(client, data, "install")
        with _database(data, api.db) as con:
            con.execute("INSERT INTO manifest(site_id, manifest_no) VALUES (7, 18)")
            _insert_line(con, (7, 18, 10, 4))
        _need(api.one("install"), None)
        with _database(data, api.db) as con:
            _need(
                con.execute(
                    "SELECT site_id, product_no FROM catalog ORDER BY 1, 2"
                ).fetchall(),
                CATALOG,
            )
            _need(_contents(con), ([(7, 18)], [(7, 18, 10, 4)]))

    def database_enforced_relationships() -> None:
        api = _start(client, data, "relational")
        with _database(data, api.db) as con:
            con.executemany(
                "INSERT INTO manifest(site_id, manifest_no) VALUES (?, ?)",
                [(7, 1), (8, 2)],
            )
            _insert_line(con, (7, 1, 10, 3))
            for row in (
                (7, 1, 30, 2),
                (7, 2, 20, 2),
                (7, 1, 10, 3),
                (7, 1, 20, 0),
                (7, 1, 20, None),
            ):
                _rejected(con, row)
            _insert_line(con, (8, 2, 30, 2))
            _require_key(con, "catalog", ["site_id", "product_no"])
            _require_key(con, "manifest", ["site_id", "manifest_no"])
            _require_key(con, "manifest_line", ["site_id", "manifest_no", "product_no"])
            _require_foreign_keys(con)

    def successful_writes_and_identity() -> None:
        api = _start(client, data, "identity")
        _need(api.one("receive", 7, 9, _lines((10, 2), (20, 4))), None)
        _need(api.one("receive", 8, 9, _lines((10, 3))), None)
        api.error("InvalidManifest", "receive", 7, 9, _lines((10, 7)))
        with _database(data, api.db) as con:
            _need(
                _contents(con),
                ([(7, 9), (8, 9)], [(7, 9, 10, 2), (7, 9, 20, 4), (8, 9, 10, 3)]),
            )

    def atomic_rejection_and_retry() -> None:
        api = _start(client, data, "atomic")
        for lines in (
            _lines((10, 5), (30, 4)),
            _lines((10, 3), (10, 2)),
            _lines((10, 0)),
            _lines((10, True)),
            [],
        ):
            api.error("InvalidManifest", "receive", 7, 9, lines)
            with _database(data, api.db) as con:
                _need(_contents(con), ([], []))
        with _database(data, api.db) as con:
            con.execute("""
                CREATE TRIGGER reject_valid_line BEFORE INSERT ON manifest_line
                WHEN NEW.site_id = 7 AND NEW.product_no = 20
                BEGIN SELECT RAISE(ABORT, 'fixture rejected eligible line'); END
                """)
        lines = _lines((10, 3), (20, 2))
        api.error("InvalidManifest", "receive", 7, 9, lines)
        with _database(data, api.db) as con:
            _need(_contents(con), ([], []))
            con.execute("DROP TRIGGER reject_valid_line")
        _need(api.one("receive", 7, 9, lines), None)
        with _database(data, api.db) as con:
            _need(_contents(con), ([(7, 9)], [(7, 9, 10, 3), (7, 9, 20, 2)]))

    def named_totals() -> None:
        api = _start(client, data, "report")
        with _database(data, api.db) as con:
            con.executemany(
                "INSERT INTO manifest(site_id,manifest_no) VALUES (?, ?)",
                [(7, 8), (8, 8), (7, 4)],
            )
            for row in (
                (7, 8, 10, 2**53 + 1),
                (7, 4, 10, 2),
                (7, 8, 20, 9),
                (8, 8, 10, 140),
                (8, 8, 30, 20),
            ):
                _insert_line(con, row)
        _need(
            api.one("totals", 7),
            [
                {"product_no": 10, "received_qty": 2**53 + 3},
                {"product_no": 20, "received_qty": 9},
                {"product_no": 40, "received_qty": 0},
            ],
        )
        _need(
            api.one("totals", 8),
            [
                {"product_no": 10, "received_qty": 140},
                {"product_no": 30, "received_qty": 20},
            ],
        )
        _need(api.one("totals", 11), [])

    return _cases(
        repeatable_install,
        database_enforced_relationships,
        successful_writes_and_identity,
        atomic_rejection_and_retry,
        named_totals,
    )
