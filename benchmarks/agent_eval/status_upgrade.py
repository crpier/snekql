"""Frozen v2 SQLite behavior contract exercised through separate app calls."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from benchmarks.agent_eval.environment import ASSETS, stage_workspace
from benchmarks.agent_eval.grade import (
    API,
    FEED_LINES,
    FEED_ORDERS,
    Check,
    Client,
    ContractMismatchError,
    _cases,
    _need,
    _row,
)

TASK = "status_upgrade"
TENANT = "SHOP'X"
OTHER = "shop'x"

_EVENTS = (
    (31, 89, 500, "paid"),
    (34, 89, 450, "cancelled"),
    (37, 89, 500, "shipped"),
    (40, 8, 400, "paid"),
    (50, 71, 600, "paid"),
    (51, 103, 600, "paid"),
    (99, 132, 100, "cancelled"),
)
_HEAD = [
    (8, "paid", 40),
    (13, "pending", None),
    (71, "paid", 50),
    (89, "shipped", 37),
    (103, "paid", 51),
    (132, "cancelled", 99),
]


def schema_v1() -> str:
    return (
        (ASSETS / "schema.sql").read_text()
        + "\n"
        + (ASSETS / "status_v1.sql").read_text()
    )


def stage_status_workspace(workspace: Path, stack: str) -> str:
    stage_workspace(workspace, "order_feed", stack)
    app = workspace / "app.py"
    legacy = app.read_text().split("async def list_orders", maxsplit=1)[0]
    fixed_feed = (ASSETS / f"reference-order_feed-{stack}.py.txt").read_text()
    app.write_text(legacy + fixed_feed + (ASSETS / "status_stubs.py.txt").read_text())
    (workspace / "schema.sql").write_text(schema_v1())
    (workspace / "smoke.py").write_text((ASSETS / f"smoke-{TASK}.py.txt").read_text())
    name = (
        "snekql"
        if stack == "snekql"
        else "SQLAlchemy ORM (async mapped models and AsyncSession)"
    )
    return (
        ASSETS / f"{TASK}.md"
    ).read_text() + f"\nYour assigned stack is {name}. See STARTER.md.\n"


def install_reference(workspace: Path, stack: str, *, mutant: bool) -> None:
    app = workspace / "app.py"
    store = (ASSETS / f"reference-status-{stack}.py.txt").read_text()
    common = (ASSETS / "reference-status-common.py.txt").read_text()
    if mutant:
        common = common.replace(
            "max_order, max_event, ts, order_id = cursor",
            "_, _, ts, order_id = cursor\n            max_order, max_event = await store.watermarks()",
        )
    app.write_text(app.read_text() + "\n\n" + store + "\n\n" + common)


@dataclass(frozen=True)
class _Fixture:
    client: Client
    data: Path

    @contextmanager
    def connect(self, name: str) -> Iterator[sqlite3.Connection]:
        path = self.data / f"{name}.db"
        _require(
            "evaluation database became a symlink", condition=not path.is_symlink()
        )
        with closing(sqlite3.connect(path)) as connection, connection:
            yield connection

    def seed(self, name: str, *, populated: bool = True) -> API:
        with self.connect(name) as conn:
            conn.executescript(schema_v1())
            if populated:
                conn.executemany("INSERT INTO orders VALUES (?, ?, ?)", FEED_ORDERS)
                conn.executemany(
                    "INSERT INTO order_lines VALUES (?, ?, ?, ?)", FEED_LINES
                )
                conn.executemany(
                    "INSERT INTO status_events (event_id, order_id, occurred_at, state) VALUES (?, ?, ?, ?)",
                    _EVENTS,
                )
        return API(self.client, name)

    def rows(self, name: str, sql: str) -> list[tuple[Any, ...]]:
        with self.connect(name) as conn:
            try:
                return conn.execute(sql).fetchall()
            except sqlite3.DatabaseError as exc:
                raise ContractMismatchError(str(exc)) from exc

    def head(self, api: API) -> list[tuple[Any, ...]]:
        return self.rows(
            api.db,
            "SELECT order_id, state, event_id FROM status_head ORDER BY order_id",
        )

    def events(self, api: API) -> list[tuple[Any, ...]]:
        return self.rows(api.db, "SELECT * FROM status_events ORDER BY event_id")

    def upgraded(self, name: str) -> API:
        api = self.seed(name)
        _need(api.one("upgrade_status"), None)
        return api

    def legacy(self, api: API) -> dict[str, list[tuple[Any, ...]]]:
        return {
            key: self.rows(api.db, statement)
            for key, statement in {
                "tables": "SELECT type, name, sql FROM sqlite_master WHERE name != 'sqlite_sequence' ORDER BY name",
                "orders": "SELECT * FROM orders ORDER BY id",
                "lines": "SELECT * FROM order_lines ORDER BY id",
                "events": "SELECT * FROM status_events ORDER BY event_id",
                "audit": "SELECT * FROM order_audit ORDER BY audit_id",
            }.items()
        }


def _require(detail: str, *, condition: bool) -> None:
    if not condition:
        raise ContractMismatchError(detail)


def _status_row(
    order: tuple[int, int, int, int], state: str, event_id: int | None
) -> dict[str, Any]:
    return {**_row(*order), "state": state, "event_id": event_id}


def _change(
    order: int, key: str, ts: int, state: str, expects: str | None = None
) -> dict[str, Any]:
    return {
        "order_id": order,
        "request_key": key,
        "occurred_at": ts,
        "state": state,
        "expected_state": expects,
    }


def _ids(api: API, tenant: str, *changes: dict[str, Any]) -> list[int]:
    ids = api.one("record_status_batch", tenant, list(changes))
    if (
        not isinstance(ids, list)
        or len(ids) != len(changes)
        or not all(type(value) is int for value in ids)
    ):
        message = f"expected one integer event ID per change; got {ids!r}"
        raise ContractMismatchError(message)
    return [int(value) for value in ids]


def _page(
    api: API,
    state: str | None,
    cursor: list[int] | None,
    limit: int,
    *,
    tenant: str = TENANT,
) -> Any:
    return api.one("status_page", tenant, state, cursor, limit)


def _upgrade_preserves_legacy(fixture: _Fixture) -> None:
    api = fixture.seed("upgrade")
    before = fixture.legacy(api)
    _need(api.one("upgrade_status"), None)
    _need(fixture.head(api), _HEAD)
    _need(api.one("upgrade_status"), None)
    _need(fixture.head(api), _HEAD)
    after = fixture.legacy(api)
    base_objects = {row[1] for row in before["tables"]}
    after["tables"] = [row for row in after["tables"] if row[1] in base_objects]
    _need(after, before)
    refs = fixture.rows(api.db, "PRAGMA foreign_key_list(status_head)")
    _need(
        sorted(row[2:5] for row in refs),
        [("orders", "order_id", "id"), ("status_events", "event_id", "event_id")],
    )
    with fixture.connect(api.db) as conn:
        statement = "INSERT INTO status_events(order_id, request_key, occurred_at, state) VALUES (89, 'constraint probe', 900, 'paid')"
        conn.execute(statement)
        try:
            conn.execute(statement)
        except sqlite3.IntegrityError:
            pass
        else:
            _need("duplicate accepted", "duplicate rejected by SQLite")


def _legacy_calls_on_both_versions(fixture: _Fixture) -> None:
    api = fixture.seed("legacy", populated=False)
    legacy = api.one("create_order", TENANT, 91, [[2, 17], [3, 17]])
    _need(type(legacy).__name__, "int")
    _need(api.one("list_orders", TENANT, None, 10), [_row(legacy, 91, 2, 85)])
    _need(api.one("upgrade_status"), None)
    current = api.one("create_order", TENANT, 93, [])
    _need(type(current).__name__, "int")
    _need(
        api.one("list_orders", TENANT, None, 10),
        [_row(current, 93, 0, 0), _row(legacy, 91, 2, 85)],
    )
    _need(fixture.head(api), [(legacy, "pending", None), (current, "pending", None)])
    _need(
        fixture.rows(
            api.db, "SELECT order_id, event FROM order_audit ORDER BY audit_id"
        ),
        [(legacy, "created"), (current, "created")],
    )
    fresh = fixture.seed("fresh", populated=False)
    _need(fresh.one("upgrade_status"), None)
    _need(_page(fresh, None, None, 1), {"items": [], "next": None})


def _ordered_events_and_idempotency(fixture: _Fixture) -> None:
    api = fixture.upgraded("ordered")
    late = _change(89, "K+'", 499, "paid", "shipped")
    tie = _change(89, "k+'", 500, "cancelled", "shipped")
    other_order = _change(13, "k+'", 500, "paid")
    late_id, tie_id, replay_id, other_id = _ids(
        api, TENANT, late, tie, late, other_order
    )
    _need(replay_id, late_id)
    _require(
        "new event IDs must follow legacy IDs in request order",
        condition=_EVENTS[-1][0] < late_id < tie_id < other_id,
    )
    implicit_none = {
        key: value for key, value in other_order.items() if key != "expected_state"
    }
    _need(_ids(api, TENANT, implicit_none), [other_id])
    _need(_ids(api, TENANT, tie, late), [tie_id, late_id])
    api.error(
        "RequestConflict",
        "record_status_batch",
        TENANT,
        [{**tie, "expected_state": None}],
    )
    api.error("OrderNotFound", "record_status_batch", OTHER, [tie])
    before = fixture.events(api)
    _need(len(before), len(_EVENTS) + 3)
    _need(
        fixture.head(api),
        [
            (8, "paid", 40),
            (13, "paid", other_id),
            (71, "paid", 50),
            (89, "cancelled", tie_id),
            (103, "paid", 51),
            (132, "cancelled", 99),
        ],
    )
    _need(api.one("upgrade_status"), None)
    _need(fixture.events(api), before)


def _rollback_and_retry(fixture: _Fixture) -> None:
    api = fixture.upgraded("rollback")
    start = fixture.head(api), fixture.events(api)
    valid = _change(13, "first", 700, "paid", "pending")
    last = _change(13, "last", 701, "shipped", "paid")
    for conflict, expected in (
        (_change(8, "later", 700, "cancelled", "pending"), "StateConflict"),
        (_change(132, "later", 200, "paid"), "OrderNotFound"),
        ({**last, "occurred_at": True}, "ValueError"),
    ):
        api.error(expected, "record_status_batch", TENANT, [valid, conflict])
        _need((fixture.head(api), fixture.events(api)), start)
    api.error("ValueError", "record_status_batch", TENANT, [])
    with fixture.connect(api.db) as conn:
        conn.execute("""
            CREATE TRIGGER fixture_fail_head BEFORE UPDATE ON status_head
            WHEN NEW.order_id = 13 AND NEW.state = 'shipped' BEGIN
                SELECT RAISE(ABORT, 'fixture: reject last head write');
            END
        """)
    [failed] = fixture.client(api.db, ("record_status_batch", TENANT, [valid, last]))
    _require(
        "the final database write failed but the batch reported success",
        condition="error" in failed,
    )
    _need((fixture.head(api), fixture.events(api)), start)
    with fixture.connect(api.db) as conn:
        conn.execute("DROP TRIGGER fixture_fail_head")
    first_id, last_id = _ids(api, TENANT, valid, last)
    _require(
        "retry did not return event IDs in write order", condition=first_id < last_id
    )
    _need(fixture.head(api)[1], (13, "shipped", last_id))


def _independent_callers(fixture: _Fixture) -> None:
    api = fixture.seed("race")
    _need(
        fixture.client(api.db, ("upgrade_status",), ("upgrade_status",)),
        [{"result": None}, {"result": None}],
    )
    change = _change(13, "racing", 900, "paid", "pending")
    call = ("record_status_batch", TENANT, [change])
    first, second = fixture.client(api.db, call, call)
    [event_id] = _ids(api, TENANT, change)
    _need([first, second], [{"result": [event_id]}, {"result": [event_id]}])
    before = fixture.events(api)
    one = _change(13, "other", 901, "shipped")
    two = {**one, "state": "cancelled"}
    first, second = fixture.client(
        api.db,
        ("record_status_batch", TENANT, [one]),
        ("record_status_batch", TENANT, [two]),
    )
    _need(sorted(["error" in first, "error" in second]), [False, True])
    loser = second if "result" in first else first
    _need(loser.get("error"), "RequestConflict")
    _need(len(fixture.events(api)), len(before) + 1)


def _freeze_snapshot_across_writes(fixture: _Fixture) -> None:
    api = fixture.upgraded("pages")
    initial = _page(api, "paid", None, 1)
    original_cursor = [132, 99, 120, 8]
    _need(
        initial,
        {"items": [_status_row((8, 120, 1, 246), "paid", 40)], "next": original_cursor},
    )
    new_id = api.one("create_order", TENANT, 90, [[9, 19]])
    _need(type(new_id).__name__, "int")
    new_head, inserted, _ = _ids(
        api,
        TENANT,
        _change(13, "now-eligible", 800, "paid"),
        _change(new_id, "new", 900, "paid"),
        _change(71, "remove-from-live-filter", 700, "cancelled", "paid"),
    )
    _need(
        _page(api, "paid", original_cursor, 2),
        {
            "items": [
                _status_row((71, 119, 1, 0), "paid", 50),
                _status_row((103, 80, 1, 9007199254740993), "paid", 51),
            ],
            "next": None,
        },
    )
    _need(
        _page(api, "paid", None, 50),
        {
            "items": [
                _status_row((13, 120, 0, 0), "paid", new_head),
                _status_row((8, 120, 1, 246), "paid", 40),
                _status_row((new_id, 90, 1, 171), "paid", inserted),
                _status_row((103, 80, 1, 9007199254740993), "paid", 51),
            ],
            "next": None,
        },
    )
    _need(
        _page(api, None, None, 1, tenant=OTHER),
        {"items": [_status_row((132, 121, 1, 82), "cancelled", 99)], "next": None},
    )


def evaluate_status_upgrade(client: Client, data: Path) -> list[Check]:
    fixture = _Fixture(client, data)

    def upgrade_preserves_legacy() -> None:
        _upgrade_preserves_legacy(fixture)

    def legacy_calls_on_both_versions() -> None:
        _legacy_calls_on_both_versions(fixture)

    def ordered_events_and_idempotency() -> None:
        _ordered_events_and_idempotency(fixture)

    def rollback_and_retry() -> None:
        _rollback_and_retry(fixture)

    def independent_callers() -> None:
        _independent_callers(fixture)

    def freeze_snapshot_across_writes() -> None:
        _freeze_snapshot_across_writes(fixture)

    return _cases(
        upgrade_preserves_legacy,
        legacy_calls_on_both_versions,
        ordered_events_and_idempotency,
        rollback_and_retry,
        independent_callers,
        freeze_snapshot_across_writes,
    )
