"""Independent contract groups. The participant process receives calls, not these tests."""

import json
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

Call = tuple[Any, ...]
Result = dict[str, Any]
type Client = Callable[..., list[Result]]
type Seed = Callable[[str], None]
type Rows = Sequence[tuple[Any, ...]]
type Snapshot = Callable[[str], tuple[Rows, Rows, Rows]]


class Case(Protocol):
    __name__: str

    def __call__(self) -> None: ...


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    detail: str = ""


class ContractMismatchError(Exception):
    """A submitted artifact did not satisfy an observable requirement."""


@contextmanager
def sqlite_fixture(data: Path, name: str) -> Iterator[sqlite3.Connection]:
    """Independent SQLite client for publishing and checking interchange fixtures."""
    try:
        with closing(
            sqlite3.connect(data / f"{name}.db", isolation_level=None)
        ) as connection:
            connection.execute("PRAGMA foreign_keys=ON")
            yield connection
    except sqlite3.DatabaseError as exc:
        message = f"Independent SQLite operation failed: {exc}"
        raise ContractMismatchError(message) from exc


def _need(actual: object, expected: object) -> None:
    if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
        message = f"expected {expected!r}; got {actual!r}"
        raise ContractMismatchError(message)


def _cases(*cases: Case) -> list[Check]:
    checks = []
    for case in cases:
        try:
            case()
        except ContractMismatchError as exc:
            checks.append(Check(case.__name__, passed=False, detail=str(exc)[:1500]))
        else:
            checks.append(Check(case.__name__, passed=True))
    return checks


@dataclass(frozen=True)
class API:
    client: Client
    db: str

    def one(self, *call: Any) -> Any:
        [actual] = self.client(self.db, call)
        if "result" not in actual:
            message = f"{call[0]}: {actual!r}"
            raise ContractMismatchError(message)
        return actual["result"]

    def error(self, expected: str, *call: Any) -> None:
        [actual] = self.client(self.db, call)
        _need(actual.get("error"), expected)

    def stock(self, tenant: str, sku: str, quantity: int) -> None:
        _need(self.one("get_stock", tenant, sku), quantity)


def instrument_sqlite(api: API, name: str, *args: Any, limits: dict[str, int]) -> Any:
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


def _inventory(api: API) -> None:
    _need(api.one("initialize"), None)
    _need(api.one("set_stock", "A'cme", "ink", 5), None)
    _need(api.one("set_stock", "A'cme", "paper", 9), None)
    _need(api.one("set_stock", "a'cme", "ink", 7), None)


def grade_reservations(client: Client) -> list[Check]:  # noqa: PLR0915 - independent contract groups
    tenant, other = "A'cme", "a'cme"

    def durable_replay_and_normalization() -> None:
        api = API(client, "durable")
        _inventory(api)
        receipt = {
            "tenant": tenant,
            "key": 'retry-"%',
            "lines": [["ink", 5], ["paper", 3]],
        }
        _need(
            api.one(
                "reserve",
                tenant,
                receipt["key"],
                [["paper", 3], ["ink", 2], ["ink", 3]],
            ),
            receipt,
        )
        _need(api.one("initialize"), None)
        _need(api.one("get_receipt", tenant, receipt["key"]), receipt)
        _need(api.one("reserve", tenant, receipt["key"], receipt["lines"]), receipt)
        api.error(
            "Conflict", "reserve", tenant, receipt["key"], [["ink", 4], ["paper", 3]]
        )
        api.stock(tenant, "ink", 0)
        api.stock(tenant, "paper", 6)
        _need(api.one("get_receipt", other, receipt["key"]), None)
        _need(
            api.one("reserve", other, receipt["key"], [["ink", 1]]),
            {"tenant": other, "key": receipt["key"], "lines": [["ink", 1]]},
        )
        api.stock(other, "ink", 6)

    def atomic_failure_and_key_reuse() -> None:
        api = API(client, "atomic")
        _inventory(api)
        api.error("OutOfStock", "reserve", tenant, "test", [["ink", 2], ["paper", 10]])
        api.stock(tenant, "ink", 5)
        api.stock(tenant, "paper", 9)
        _need(api.one("get_receipt", tenant, "test"), None)
        _need(
            api.one("reserve", tenant, "test", [["ink", 1]]),
            {"tenant": tenant, "key": "test", "lines": [["ink", 1]]},
        )
        api.error("OutOfStock", "reserve", tenant, "missing", [["unknown", 1]])
        api.stock(tenant, "unknown", 0)

    def invalid_quantities() -> None:
        api = API(client, "invalid")
        _inventory(api)
        for lines in (
            [],
            [["ink", 1], ["ink", 0]],
            [["ink", -1]],
            [["ink", True]],
            [["ink", 1.5]],
        ):
            api.error("ValueError", "reserve", tenant, "invalid", lines)
        api.stock(tenant, "ink", 5)
        _need(api.one("get_receipt", tenant, "invalid"), None)

    def concurrent_last_unit() -> None:
        api = API(client, "contend")
        _inventory(api)
        api.one("set_stock", tenant, "ink", 1)
        first, second = client(
            api.db,
            ("reserve", tenant, "left", [["ink", 1]]),
            ("reserve", tenant, "right", [["ink", 1]]),
        )
        for winner, loser, key, lost_key in (
            (first, second, "left", "right"),
            (second, first, "right", "left"),
        ):
            if "result" in winner:
                _need(loser.get("error"), "OutOfStock")
                receipt = {"tenant": tenant, "key": key, "lines": [["ink", 1]]}
                _need(winner["result"], receipt)
                _need(api.one("get_receipt", tenant, key), receipt)
                _need(api.one("get_receipt", tenant, lost_key), None)
                break
        else:
            _need([first, second], "one success and one OutOfStock")
        api.stock(tenant, "ink", 0)

    def concurrent_replay() -> None:
        api = API(client, "samekey")
        _inventory(api)
        first, second = client(
            api.db,
            ("reserve", tenant, "same", [["ink", 3]]),
            ("reserve", tenant, "same", [["ink", 1], ["ink", 2]]),
        )
        expected = {"result": {"tenant": tenant, "key": "same", "lines": [["ink", 3]]}}
        _need([first, second], [expected, expected])
        api.stock(tenant, "ink", 2)

    return _cases(
        durable_replay_and_normalization,
        atomic_failure_and_key_reuse,
        invalid_quantities,
        concurrent_last_unit,
        concurrent_replay,
    )


def _row(id_: int, ts: int, qty: int, cents: int) -> dict[str, int]:
    return {"id": id_, "created_at": ts, "line_count": qty, "total_cents": cents}


FEED_ORDERS = (
    (89, "SHOP'X", 120),
    (13, "SHOP'X", 120),
    (8, "SHOP'X", 120),
    (71, "SHOP'X", 119),
    (103, "SHOP'X", 80),
    (132, "shop'x", 121),
)
FEED_LINES = (
    (1, 89, 2, 45),
    (2, 89, 1, 45),
    (3, 8, 2, 123),
    (4, 71, 3, 0),
    (5, 103, 1, 9007199254740993),
    (6, 132, 2, 41),
)
_FEED = [
    _row(89, 120, 2, 135),
    _row(13, 120, 0, 0),
    _row(8, 120, 1, 246),
    _row(71, 119, 1, 0),
    _row(103, 80, 1, 9007199254740993),
]


def grade_order_feed(client: Client, seed: Seed, snapshot: Snapshot) -> list[Check]:
    tenant = "SHOP'X"

    def aggregation_and_isolation() -> None:
        name = "aggregate"
        seed(name)
        before = snapshot(name)
        api = API(client, name)
        _need(api.one("list_orders", tenant, None, 50), _FEED)
        _need(api.one("list_orders", "shop'x", None, 50), [_row(132, 121, 1, 82)])
        _need(snapshot(name), before)

    def keyset_pagination() -> None:
        for limit in (1, 3):
            name = f"page{limit}"
            seed(name)
            api = API(client, name)
            cursor = None
            for start in range(0, len(_FEED), limit):
                batch = api.one("list_orders", tenant, cursor, limit)
                _need(batch, _FEED[start : start + limit])
                cursor = [batch[-1]["created_at"], batch[-1]["id"]]
            _need(api.one("list_orders", tenant, cursor, limit), [])

    def value_boundary_and_newer_insert() -> None:
        name = "boundary"
        seed(name)
        api = API(client, name)
        _need(api.one("list_orders", tenant, None, 1), _FEED[:1])
        new_id = api.one("create_order", tenant, 140, [])
        _need(api.one("list_orders", tenant, [120, 89], 50), _FEED[1:])
        _need(api.one("list_orders", tenant, [120, 7], 50), _FEED[3:])
        _need(api.one("list_orders", tenant, None, 1), [_row(new_id, 140, 0, 0)])

    def legacy_write() -> None:
        name = "write"
        seed(name)
        api = API(client, name)
        _, _, before_schema = snapshot(name)
        new_id = api.one("create_order", "other", 60, [[2, 40], [4, 40]])
        _need(type(new_id).__name__, "int")
        orders, lines, schema = snapshot(name)
        _need(schema, before_schema)
        _need(sorted(orders), sorted([*FEED_ORDERS, (new_id, "other", 60)]))
        _need([row[2:] for row in lines if row[1] == new_id], [(2, 40), (4, 40)])
        _need([row for row in lines if row[1] != new_id], list(FEED_LINES))

    def unknown_tenant() -> None:
        name = "unknown"
        seed(name)
        _need(API(client, name).one("list_orders", "", None, 50), [])

    return _cases(
        aggregation_and_isolation,
        keyset_pagination,
        value_boundary_and_newer_insert,
        legacy_write,
        unknown_tenant,
    )
