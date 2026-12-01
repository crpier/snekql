"""Greenfield v2: durable FEFO lot allocation behind a fresh-process API."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from benchmarks.agent_eval.environment import ASSETS, stage_workspace
from benchmarks.agent_eval.grade import (
    API,
    Check,
    Client,
    ContractMismatchError,
    _cases,
    _need,
)

TASK = "allocation_ledger"
SCALE_TASK = "allocation_scale"
SKEW_TASK = "allocation_skew"
TENANT = "Main'EU"
OTHER = "main'eu"


def stage_scale_workspace(workspace: Path, stack: str, *, skewed: bool = False) -> str:
    base = stage_workspace(workspace, TASK, stack)
    addenda = (SCALE_TASK, SKEW_TASK) if skewed else (SCALE_TASK,)
    return "\n".join([base, *((ASSETS / f"{task}.md").read_text() for task in addenda)])


def install_reference(
    workspace: Path,
    stack: str,
    *,
    mutant: bool,
    bounded: bool = False,
    skewed: bool = False,
) -> None:
    app = workspace / "app.py"
    store = (ASSETS / f"reference-allocation-{stack}.py.txt").read_text()
    common = (ASSETS / "reference-allocation-common.py.txt").read_text()
    if mutant and not bounded:
        common = common.replace("item.until <= at", "item.until < at")
    elif bounded and (not mutant or skewed):
        store += (
            "\n\n" + (ASSETS / f"reference-allocation-scale-{stack}.py.txt").read_text()
        )
        common += (
            "\n\n" + (ASSETS / "reference-allocation-scale-common.py.txt").read_text()
        )
    if skewed and not mutant:
        common += (
            "\n\n" + (ASSETS / "reference-allocation-skew-common.py.txt").read_text()
        )
        common += (
            "\n\n" + (ASSETS / f"reference-allocation-skew-{stack}.py.txt").read_text()
        )
    app.write_text(app.read_text() + "\n\n" + store + "\n\n" + common)


@dataclass(frozen=True)
class _Fixture:
    client: Client
    data: Path

    def start(self, name: str) -> API:
        api = API(self.client, name)
        _need(api.one("initialize"), None)
        return api

    @contextmanager
    def connect(self, api: API) -> Iterator[sqlite3.Connection]:
        path = self.data / f"{api.db}.db"
        if path.is_symlink():
            message = "evaluation database became a symlink"
            raise ContractMismatchError(message)
        try:
            with closing(sqlite3.connect(path)) as conn, conn:
                yield conn
        except sqlite3.DatabaseError as exc:
            raise ContractMismatchError(str(exc)) from exc


def _op(kind: str, key: str, at: int, **fields: Any) -> dict[str, Any]:
    return {"kind": kind, "key": key, "at": at, **fields}


def _receive(  # noqa: PLR0913 - fixture helper mirrors the receipt fields
    key: str, lot: str, expiry: int, quantity: int, *, sku: str = "ink", at: int = 1
) -> dict[str, Any]:
    return _op("receive", key, at, sku=sku, lot=lot, expires=expiry, quantity=quantity)


def _lot(
    lot: str, expiry: int, on_hand: int, reserved: int = 0, *, sku: str = "ink"
) -> dict[str, Any]:
    return {
        "sku": sku,
        "lot": lot,
        "expires": expiry,
        "on_hand": on_hand,
        "reserved": reserved,
    }


def _inventory(api: API, tenant: str = TENANT) -> Any:
    result = api.one("inventory", tenant)
    if not isinstance(result, dict) or set(result) != {"tick", "lots", "holds"}:
        message = f"invalid inventory shape: {result!r}"
        raise ContractMismatchError(message)
    row_keys = {
        "lots": {"sku", "lot", "expires", "on_hand", "reserved"},
        "holds": {"hold", "until", "status", "parts"},
    }
    for key, expected in row_keys.items():
        if not isinstance(result[key], list) or not all(
            isinstance(item, dict) and set(item) == expected for item in result[key]
        ):
            message = f"invalid inventory rows: {result[key]!r}"
            raise ContractMismatchError(message)
    return result


def _apply(api: API, *operations: dict[str, Any], tenant: str = TENANT) -> Any:
    result = api.one("apply_batch", tenant, list(operations))
    if (
        not isinstance(result, list)
        or len(result) != len(operations)
        or not all(isinstance(row, dict) for row in result)
    ):
        message = f"expected one receipt per operation; got {result!r}"
        raise ContractMismatchError(message)
    return result


def _fefo_and_partial_capture(fixture: _Fixture) -> None:
    api = fixture.start("fefo")
    _apply(
        api,
        _receive("in-z", "z", 14, 4),
        _receive("in-unicode", "Å", 14, 4),
        _receive("in-B", "B", 13, 3),
        _receive("in-short", "short", 12, 12),
        _receive("in-P", "P", 20, 5, sku="plate"),
    )
    first = _op(
        "hold", "H'1", 4, until=13, lines=[["plate", 1], ["ink", 2], ["ink", 4]]
    )
    second = _op("hold", "h'1", 4, until=14, lines=[["ink", 4]])
    first_parts = [["ink", "B", 3], ["ink", "z", 3], ["plate", "P", 1]]
    second_parts = [["ink", "z", 1], ["ink", "Å", 3]]
    receipt = {"kind": "hold", "hold": "H'1", "until": 13, "parts": first_parts}
    _need(
        _apply(api, first, second, {**first, "lines": [["ink", 6], ["plate", 1]]}),
        [
            receipt,
            {"kind": "hold", "hold": "h'1", "until": 14, "parts": second_parts},
            receipt,
        ],
    )
    capture = _op("capture", "settle", 5, hold="H'1", lines=[["plate", 1], ["ink", 4]])
    captured = {
        "kind": "capture",
        "hold": "H'1",
        "captured": [["ink", "B", 3], ["ink", "z", 1], ["plate", "P", 1]],
    }
    _need(_apply(api, capture), [captured])
    _need(
        _inventory(api),
        {
            "tick": 5,
            "lots": [
                _lot("B", 13, 0),
                _lot("short", 12, 12),
                _lot("z", 14, 3, 1),
                _lot("Å", 14, 4, 3),
                _lot("P", 20, 4, sku="plate"),
            ],
            "holds": [
                {
                    "hold": "H'1",
                    "until": 13,
                    "status": "captured",
                    "parts": first_parts,
                },
                {"hold": "h'1", "until": 14, "status": "open", "parts": second_parts},
            ],
        },
    )
    _need(
        _apply(api, _op("release", "unhold", 6, hold="h'1")),
        [{"kind": "release", "hold": "h'1"}],
    )
    _need(_apply(api, capture), [captured])
    final = _inventory(api)
    _need([lot["reserved"] for lot in final["lots"]], [0, 0, 0, 0, 0])
    _need([hold["status"] for hold in final["holds"]], ["captured", "released"])


def _clock_expiry_and_durable_replay(fixture: _Fixture) -> None:
    api = fixture.start("clock")
    receive = _receive("same", "L!", 40, 4)
    create_a = _op("hold", "a", 2, until=10, lines=[["ink", 1]])
    create_z = _op("hold", "Z", 3, until=10, lines=[["ink", 2]])
    _need(_inventory(api, OTHER), {"tick": None, "lots": [], "holds": []})
    receipts = _apply(api, receive, create_a, create_z)
    before = _inventory(api)
    api.error(
        "HoldClosed",
        "apply_batch",
        TENANT,
        [_op("capture", "deadline", 10, hold="a", lines=[["ink", 1]])],
    )
    _need(_inventory(api), before)
    advance = _op("advance", "settle-clock", 10)
    _need(_apply(api, advance), [{"kind": "advance", "expired": ["Z", "a"]}])
    _need(
        _apply(api, _receive("add", "L!", 40, 2, at=11)),
        [{"kind": "receive", "sku": "ink", "lot": "L!", "on_hand": 6}],
    )
    _need(api.one("initialize"), None)
    _need(
        _apply(api, create_z, receive, advance),
        [receipts[2], receipts[0], {"kind": "advance", "expired": ["Z", "a"]}],
    )
    api.error("RequestConflict", "apply_batch", TENANT, [{**receive, "quantity": 50}])
    api.error("StaleTick", "apply_batch", TENANT, [_op("advance", "new-stale", 9)])
    _need(_apply(api, receive, tenant=OTHER), [receipts[0]])
    api.error(
        "HoldNotFound", "apply_batch", OTHER, [_op("release", "hiding", 12, hold="a")]
    )
    final = _inventory(api)
    _need(
        (final["tick"], final["lots"], [row["status"] for row in final["holds"]]),
        (11, [_lot("L!", 40, 6)], ["expired", "expired"]),
    )
    _need(_inventory(api, OTHER), {"tick": 1, "lots": [_lot("L!", 40, 4)], "holds": []})


def _reject_invalid_and_preserve_first_failure(fixture: _Fixture) -> None:
    api = fixture.start("validation")
    large = 9007199254740993
    _apply(
        api,
        _receive("precise", "one", 100, large),
        _op("hold", "open", 1, until=90, lines=[["ink", 2]]),
    )
    before = _inventory(api)
    _need(before["lots"], [_lot("one", 100, large, 2)])
    for first, error in (
        (
            _op("hold", "short", 2, until=10, lines=[["ink", 1], ["plate", 1]]),
            "InsufficientStock",
        ),
        (
            _op("capture", "beyond", 2, hold="open", lines=[["ink", 2], ["ink", 1]]),
            "OverCapture",
        ),
        (_receive("different", "one", 101, 2), "LotConflict"),
        ({**_receive("bool", "b", 99, 1), "quantity": True}, "ValueError"),
        (_op("hold", "wrong-date", 3, until=3, lines=[["ink", 1]]), "ValueError"),
    ):
        api.error(
            error, "apply_batch", TENANT, [first, _op("advance", "bad-after", -1)]
        )
        _need(_inventory(api), before)
    api.error("ValueError", "apply_batch", TENANT, [])


def _late_storage_failure_is_atomic(fixture: _Fixture) -> None:
    api = fixture.start("fault")
    _apply(
        api,
        _receive("base", "old", 60, 3),
        _op("hold", "earlier", 1, until=10, lines=[["ink", 2]]),
    )
    before = _inventory(api)
    with fixture.connect(api) as conn:
        statement = "SELECT tenant, request_key, tick, receipt FROM request_log ORDER BY request_key"
        logs = conn.execute(statement).fetchall()
        conn.execute("""
            CREATE TRIGGER reject_final_receipt BEFORE INSERT ON request_log
            WHEN NEW.request_key = 'db-abort' BEGIN
                SELECT RAISE(ABORT, 'fixture: reject final receipt');
            END
        """)
    operations = [
        _receive("new-stock", "new", 40, 5, at=12),
        _op("hold", "later", 12, until=20, lines=[["ink", 6]]),
        _op("advance", "db-abort", 13),
    ]
    [failed] = fixture.client(api.db, ("apply_batch", TENANT, operations))
    if "error" not in failed:
        message = "application did not propagate the forced SQLite commit-path failure"
        raise ContractMismatchError(message)
    _need(_inventory(api), before)
    with fixture.connect(api) as conn:
        _need(conn.execute(statement).fetchall(), logs)
        conn.execute("DROP TRIGGER reject_final_receipt")
    _need(
        _apply(api, *operations),
        [
            {"kind": "receive", "sku": "ink", "lot": "new", "on_hand": 5},
            {
                "kind": "hold",
                "hold": "later",
                "until": 20,
                "parts": [["ink", "new", 5], ["ink", "old", 1]],
            },
            {"kind": "advance", "expired": []},
        ],
    )
    after = _inventory(api)
    _need([entry["status"] for entry in after["holds"]], ["expired", "open"])
    _need(after["tick"], 13)
    with fixture.connect(api) as conn:
        _need(
            conn.execute("SELECT seq FROM request_log ORDER BY seq").fetchall(),
            [(1,), (2,), (3,), (4,), (5,)],
        )


def _independent_writers_do_not_double_allocate(fixture: _Fixture) -> None:
    api = fixture.start("compete")
    _apply(
        api, _receive("one", "one", 30, 1), _receive("two", "two", 30, 1, sku="card")
    )
    first = _op("hold", "from-A", 2, until=15, lines=[["ink", 1]])
    second = {**first, "key": "from-B"}
    results = fixture.client(
        api.db, ("apply_batch", TENANT, [first]), ("apply_batch", TENANT, [second])
    )
    _need(
        [item.get("error") for item in results if "error" in item],
        ["InsufficientStock"],
    )
    successes = [item["result"] for item in results if "result" in item]
    winner_key = "from-A" if "result" in results[0] else "from-B"
    _need(
        successes,
        [
            [
                {
                    "kind": "hold",
                    "hold": winner_key,
                    "until": 15,
                    "parts": [["ink", "one", 1]],
                }
            ]
        ],
    )
    same = _op("hold", "shared", 2, until=15, lines=[["card", 1]])
    call = ("apply_batch", TENANT, [same])
    replay = {
        "result": [
            {
                "kind": "hold",
                "hold": "shared",
                "until": 15,
                "parts": [["card", "two", 1]],
            }
        ]
    }
    _need(fixture.client(api.db, call, call), [replay, replay])
    final = _inventory(api)
    _need(final["lots"], [_lot("two", 30, 1, 1, sku="card"), _lot("one", 30, 1, 1)])
    _need([row["hold"] for row in final["holds"]], [winner_key, "shared"])


def _must_be_rejected(
    conn: sqlite3.Connection, sql: str, params: tuple[Any, ...]
) -> None:
    try:
        conn.execute(sql, params)
    except sqlite3.IntegrityError:
        return
    message = "SQLite accepted a write that should violate a storage constraint"
    raise ContractMismatchError(message)


def _require_unique(conn: sqlite3.Connection, table: str, *columns: str) -> None:
    names = conn.execute(
        'SELECT name FROM pragma_index_list(?) WHERE "unique" = 1 AND partial = 0',
        (table,),
    ).fetchall()
    structures = [
        frozenset(
            row[0]
            for row in conn.execute("SELECT name FROM pragma_index_info(?)", (name,))
        )
        for (name,) in names
    ]
    if frozenset(columns) not in structures:
        message = f"missing SQLite uniqueness constraint for {table}{columns}"
        raise ContractMismatchError(message)


def _relational_constraints(fixture: _Fixture) -> None:
    api = fixture.start("sql-contract")
    stamp = _receive("origin", "c", 120, 10)
    [expected] = _apply(api, stamp)
    with fixture.connect(api) as conn:
        _require_unique(conn, "stock_lots", "tenant", "sku", "lot")
        _require_unique(conn, "request_log", "tenant", "request_key")
        _require_unique(conn, "request_log", "tenant", "seq")
        receipt_sql = "SELECT tenant, request_key, tick, json_extract(receipt, '$.on_hand') FROM request_log"
        _need(conn.execute(receipt_sql).fetchall(), [(TENANT, "origin", 1, 10)])
        _need(
            conn.execute(
                "SELECT tenant, sku, lot, expires, on_hand, reserved FROM stock_lots"
            ).fetchall(),
            [(TENANT, "ink", "c", 120, 10, 0)],
        )
        _must_be_rejected(
            conn, "UPDATE stock_lots SET reserved = -1 WHERE tenant = ?", (TENANT,)
        )
        _must_be_rejected(
            conn, "UPDATE stock_lots SET reserved = 11 WHERE tenant = ?", (TENANT,)
        )
        conn.execute(
            "CREATE TRIGGER forbid_receipt_update BEFORE UPDATE ON request_log BEGIN SELECT RAISE(ABORT, 'immutable receipt'); END"
        )
        conn.execute(
            "CREATE TRIGGER forbid_receipt_delete BEFORE DELETE ON request_log BEGIN SELECT RAISE(ABORT, 'immutable receipt'); END"
        )
    _need(_apply(api, stamp), [expected])
    _need(_apply(api, _receive("next", "c", 120, 5)), [{**expected, "on_hand": 15}])
    with fixture.connect(api) as conn:
        _need(
            conn.execute(receipt_sql + " ORDER BY tick, request_key").fetchall(),
            [(TENANT, "next", 1, 15), (TENANT, "origin", 1, 10)],
        )


def _history_is_replayable_mid_batch(fixture: _Fixture) -> None:
    api = fixture.start("history")
    first = _receive("arrive", "lots", 55, 5)
    hold = _op("hold", "allocate", 2, until=12, lines=[["ink", 2], ["ink", 2]])
    capture = _op("capture", "checkout", 3, hold="allocate", lines=[["ink", 1]])
    _apply(api, first, hold, capture, first)
    _apply(
        api,
        _op("hold", "later", 5, until=8, lines=[["ink", 2]]),
        _op("advance", "expire-later", 8),
    )
    empty = {"tick": None, "lots": [], "holds": []}
    active = {
        "hold": "allocate",
        "until": 12,
        "status": "open",
        "parts": [["ink", "lots", 4]],
    }
    dead = {
        "hold": "later",
        "until": 8,
        "status": "expired",
        "parts": [["ink", "lots", 2]],
    }
    captured = {**active, "status": "captured"}
    checkpoints = [
        empty,
        {"tick": 1, "lots": [_lot("lots", 55, 5)], "holds": []},
        {"tick": 2, "lots": [_lot("lots", 55, 5, 4)], "holds": [active]},
        {"tick": 3, "lots": [_lot("lots", 55, 4)], "holds": [captured]},
        {
            "tick": 5,
            "lots": [_lot("lots", 55, 4, 2)],
            "holds": [captured, {**dead, "status": "open"}],
        },
        {"tick": 8, "lots": [_lot("lots", 55, 4)], "holds": [captured, dead]},
    ]
    for seq, expected in enumerate(checkpoints):
        _need(api.one("inventory_at", TENANT, seq), expected)
    api.error("UnknownCheckpoint", "inventory_at", TENANT, len(checkpoints))
    api.error("UnknownCheckpoint", "inventory_at", OTHER, 1)
    _need(_inventory(api), checkpoints[-1])


def _frozen_journal_pagination(fixture: _Fixture) -> None:
    api = fixture.start("journal")
    first = _receive("z", "human-readable", 100, 8, at=10)
    second = _op("hold", "a", 10, until=50, lines=[["ink", 2], ["ink", 1]])
    third = _op("advance", "m", 10)
    receipts = _apply(api, first, second, first, third)
    older = [
        {"seq": 1, "key": "z", "at": 10, "receipt": receipts[0]},
        {"seq": 2, "key": "a", "at": 10, "receipt": receipts[1]},
        {"seq": 3, "key": "m", "at": 10, "receipt": receipts[3]},
    ]
    _need(
        api.one("journal_page", TENANT, None, 2), {"items": older[:2], "next": [3, 2]}
    )
    # The different tenant owns a distinct sequence, even with an identical request key.
    _need(_apply(api, first, tenant=OTHER), [receipts[0]])
    _need(api.one("journal_page", OTHER, None, 2), {"items": older[:1], "next": None})
    fourth = _receive("b", "human-readable", 100, 1, at=10)
    [new_receipt, _] = _apply(api, fourth, first)
    _need(
        api.one("journal_page", TENANT, [3, 2], 1), {"items": older[2:], "next": None}
    )
    newest = {"seq": 4, "key": "b", "at": 10, "receipt": new_receipt}
    _need(api.one("journal_page", TENANT, None, 3), {"items": older, "next": [4, 3]})
    _need(api.one("journal_page", TENANT, [4, 3], 3), {"items": [newest], "next": None})
    with fixture.connect(api) as conn:
        normalized = conn.execute(
            "SELECT json_extract(payload, '$.lines[0][1]') FROM request_log WHERE tenant = ? AND request_key = ?",
            (TENANT, "a"),
        ).fetchall()
        _need(normalized, [(3,)])


def _instrument(api: API, name: str, *args: Any, limits: dict[str, int]) -> Any:
    [actual] = api.client(api.db, ("__bench_sqlite_io__", name, *args))
    if "result" not in actual:
        message = f"{name} failed: {actual!r}"
        raise ContractMismatchError(message)
    counts = actual.get("io", {})
    for metric, cap in limits.items():
        count = counts.get(metric)
        if type(count) is not int or not 0 < count <= cap:
            message = f"{name}: expected at most {cap} SQLite {metric}, got {count}"
            raise ContractMismatchError(message)
    return actual["result"]


def _archive(api: API) -> None:
    for batch in range(3):
        operations = []
        for number in range(batch * 30, (batch + 1) * 30):
            sku = f"archive-{number:02}"
            operations.extend(
                [
                    _receive(f"stock-{sku}", "vault", 200, 8, sku=sku),
                    _op("hold", f"hold-{sku}", 1, until=90, lines=[[sku, 2]]),
                ]
            )
            if number % 3:
                operations.append(
                    _op("release", f"release-{sku}", 1, hold=f"hold-{sku}")
                )
        _apply(api, *operations)
    _apply(
        api,
        _receive("pre-existing", "legacy", 80, 5, sku="copper"),
        _op("hold", "old-known-hold", 2, until=32, lines=[["copper", 4]]),
    )


def _bounded_mixed_batch(fixture: _Fixture, *, skewed: bool = False) -> None:
    api = fixture.start("skew-io" if skewed else "bulk-io")
    _apply(
        api,
        _receive("sentinel-keep", "sentinel", 100, 1, sku="untouched"),
        _receive("base", "old", 60, 3),
        _op("hold", "give-back", 1, until=4, lines=[["ink", 2]]),
    )
    if skewed:
        _archive(api)
    with fixture.connect(api) as conn:
        conn.execute("""
            CREATE TRIGGER reject_untouched_lot BEFORE UPDATE ON stock_lots
            WHEN OLD.sku = 'untouched' OR OLD.sku LIKE 'archive-%' BEGIN
                SELECT RAISE(ABORT, 'fixture: untouched row was rewritten');
            END
        """)
    operations = []
    expected = []
    for number in range(24):
        sku = f"sku-{number:02}"
        key = f"reservation-{number}"
        source = _receive(f"receive-{number}", "fresh", 40, 4, sku=sku, at=6)
        operations.extend(
            [
                source,
                _op("hold", key, 6, until=30, lines=[[sku, 3]]),
                _op("capture", f"sell-{number}", 6, hold=key, lines=[[sku, 1]]),
                source,
            ]
        )
        received = {"kind": "receive", "sku": sku, "lot": "fresh", "on_hand": 4}
        expected.extend(
            [
                received,
                {
                    "kind": "hold",
                    "hold": key,
                    "until": 30,
                    "parts": [[sku, "fresh", 3]],
                },
                {"kind": "capture", "hold": key, "captured": [[sku, "fresh", 1]]},
                received,
            ]
        )
    limits = {"dispatches": 22}
    if skewed:
        operations.extend(
            [
                _op(
                    "capture",
                    "old-capture",
                    6,
                    hold="old-known-hold",
                    lines=[["copper", 1]],
                ),
                _receive("stock-archive-00", "vault", 200, 8, sku="archive-00"),
            ]
        )
        expected.extend(
            [
                {
                    "kind": "capture",
                    "hold": "old-known-hold",
                    "captured": [["copper", "legacy", 1]],
                },
                {"kind": "receive", "sku": "archive-00", "lot": "vault", "on_hand": 8},
            ]
        )
        limits["rows"] = 60
    _need(_instrument(api, "apply_batch", TENANT, operations, limits=limits), expected)
    result = _inventory(api)
    _need(
        [row for row in result["lots"] if not row["sku"].startswith("archive-")],
        [
            *([_lot("legacy", 80, 4, sku="copper")] if skewed else []),
            _lot("old", 60, 3),
            *[_lot("fresh", 40, 3, sku=f"sku-{i:02}") for i in range(24)],
            _lot("sentinel", 100, 1, sku="untouched"),
        ],
    )
    _need(
        [
            hold["status"]
            for hold in result["holds"]
            if not hold["hold"].startswith("hold-archive-")
        ],
        ["expired", *(["captured"] * (25 if skewed else 24))],
    )


def _bounded_history_and_journal(fixture: _Fixture) -> None:
    api = fixture.start("read-io")
    operations = [_op("advance", f"advance-{i}", i) for i in range(1, 129)]
    _apply(api, *operations)
    expected_prefix = [
        {
            "seq": i,
            "key": f"advance-{i}",
            "at": i,
            "receipt": {"kind": "advance", "expired": []},
        }
        for i in (1, 2, 3)
    ]
    _need(
        _instrument(api, "journal_page", TENANT, None, 3, limits={"rows": 12}),
        {"items": expected_prefix, "next": [128, 3]},
    )
    _need(
        _instrument(api, "inventory_at", TENANT, 2, limits={"rows": 12}),
        {"tick": 2, "lots": [], "holds": []},
    )


def _evaluate_bounded(fixture: _Fixture, *, skewed: bool) -> list[Check]:
    def bounded_mixed_batch() -> None:
        _bounded_mixed_batch(fixture)

    def bounded_history_and_journal() -> None:
        _bounded_history_and_journal(fixture)

    def bounded_working_set() -> None:
        _bounded_mixed_batch(fixture, skewed=True)

    extra = (bounded_working_set,) if skewed else ()
    return _cases(bounded_mixed_batch, bounded_history_and_journal, *extra)


def evaluate_allocation_ledger(
    client: Client, data: Path, *, bounded: bool = False, skewed: bool = False
) -> list[Check]:
    fixture = _Fixture(client, data)

    def fefo_and_partial_capture() -> None:
        _fefo_and_partial_capture(fixture)

    def clock_expiry_and_durable_replay() -> None:
        _clock_expiry_and_durable_replay(fixture)

    def reject_invalid_and_preserve_first_failure() -> None:
        _reject_invalid_and_preserve_first_failure(fixture)

    def late_storage_failure_is_atomic() -> None:
        _late_storage_failure_is_atomic(fixture)

    def independent_writers_do_not_double_allocate() -> None:
        _independent_writers_do_not_double_allocate(fixture)

    def relational_constraints() -> None:
        _relational_constraints(fixture)

    def history_is_replayable_mid_batch() -> None:
        _history_is_replayable_mid_batch(fixture)

    def frozen_journal_pagination() -> None:
        _frozen_journal_pagination(fixture)

    behavior = _cases(
        fefo_and_partial_capture,
        clock_expiry_and_durable_replay,
        reject_invalid_and_preserve_first_failure,
        late_storage_failure_is_atomic,
        independent_writers_do_not_double_allocate,
        relational_constraints,
        history_is_replayable_mid_batch,
        frozen_journal_pagination,
    )
    return behavior + (_evaluate_bounded(fixture, skewed=skewed) if bounded else [])
