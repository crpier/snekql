"""Directional SQLite reservation-service port (issue #617)."""

from pathlib import Path
from shutil import copyfile
from typing import Any

from benchmarks.agent_eval.environment import ASSETS
from benchmarks.agent_eval.grade import (
    API,
    Check,
    Client,
    ContractMismatchError,
    _cases,
    _need,
    sqlite_fixture,
)

TASK = "library_port"
_SOURCE = {"snekql": "sqlalchemy", "sqlalchemy": "snekql"}
CONTROLS = (
    ("show_sent", {"legacy_cutover"}),
    ("replay_debits", {"durable_retry"}),
    ("split_outbox", {"atomic_rollback"}),
)

_TENANT = "East'Pier"
_OTHER = "east'pier"
_SKU = "H-08"
_KEY = "pick:11"
_STOCK = [(_TENANT, _SKU, 17), (_TENANT, "h-08", 2), (_OTHER, _SKU, 31)]
_RECEIPTS = [
    (71, _TENANT, _KEY, _SKU, 3),
    (83, _OTHER, _KEY, _SKU, 7),
    (94, _TENANT, "pick:9", "h-08", 1),
    (97, _TENANT, "pick:8", _SKU, 1),
]
_EVENTS = [(121, 94, 1), (131, 97, 0), (132, 83, 0), (149, 71, 0)]
_AUDIT = [(99, "Opening balance reconciled")]
_DB_SNAPSHOT = (
    "PRAGMA schema_version",
    "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name",
    "SELECT * FROM stock ORDER BY tenant, sku",
    "SELECT * FROM receipts ORDER BY id",
    "SELECT * FROM outbox ORDER BY id",
    "SELECT * FROM audit_notes ORDER BY id",
    "SELECT * FROM sqlite_sequence ORDER BY name",
    "PRAGMA foreign_key_check",
)


def _seed(data: Path, name: str, *, public: bool = False) -> None:
    stock, receipts, events = (
        ([("North", "AL-3", 11)], [(71, "North", "web-42", "AL-3", 2)], [(91, 71, 0)])
        if public
        else (_STOCK, _RECEIPTS, _EVENTS)
    )
    with sqlite_fixture(data, name) as con:
        con.executescript((ASSETS / "library_port_schema.sql").read_text())
        con.executemany("INSERT INTO stock VALUES (?, ?, ?)", stock)
        con.executemany("INSERT INTO receipts VALUES (?, ?, ?, ?, ?)", receipts)
        con.executemany("INSERT INTO outbox VALUES (?, ?, ?)", events)
        con.executemany("INSERT INTO audit_notes VALUES (?, ?)", _AUDIT)


def prepare(workspace: Path, stack: str) -> str:
    source = _SOURCE[stack]
    workspace.mkdir()
    copyfile(ASSETS / "library_port_app.py.txt", workspace / "app.py")
    copyfile(ASSETS / f"library_port-{source}.py.txt", workspace / "storage.py")
    copyfile(ASSETS / "library_port_schema.sql", workspace / "schema.sql")
    _seed(workspace, "deployed", public=True)
    prompt = (
        (ASSETS / "library_port.md").read_text().format(source=source, target=stack)
    )
    (workspace / "STARTER.md").write_text(prompt)
    return prompt


def reference(workspace: Path, stack: str, fault: str) -> None:
    if fault and fault not in dict(CONTROLS):
        raise ValueError(f"Unknown library port control: {fault}")  # noqa: EM102, TRY003
    store = (ASSETS / f"library_port-{stack}.py.txt").read_text()
    app = (ASSETS / "library_port_app.py.txt").read_text()
    if fault == "show_sent":
        predicate = {
            "snekql": ", Event.sent.eq(0)",
            "sqlalchemy": ", outbox.c.sent == 0",
        }[stack]
        store = _mutate(store, predicate, "")
    elif fault == "replay_debits":
        app = _mutate(
            app,
            "                return old\n            if not await store.has_stock",
            "                await store.debit(tenant, sku, quantity)\n                return old\n            if not await store.has_stock",
        )
    elif fault == "split_outbox":
        app = _mutate(
            app,
            "            await store.enqueue(receipt_id)",
            "        async with open_store(db, write=True) as store:\n            await store.enqueue(receipt_id)",
        )
    (workspace / "storage.py").write_text(store)
    (workspace / "app.py").write_text(app)


def _mutate(source: str, before: str, after: str) -> str:
    if source.count(before) != 1:
        raise ValueError("Library port control did not match exactly once")  # noqa: EM101, TRY003
    return source.replace(before, after)


def _snapshot(data: Path, name: str) -> list[list[tuple[Any, ...]]]:
    with sqlite_fixture(data, name) as con:
        return [con.execute(sql).fetchall() for sql in _DB_SNAPSHOT]


def evaluate(client: Client, data: Path) -> list[Check]:
    def start(name: str) -> API:
        _seed(data, name)
        return API(client, name)

    def legacy_cutover() -> None:
        api = start("legacy")
        before = _snapshot(data, api.db)
        _need(api.one("get_receipt", _TENANT, _KEY), _receipt(71, 3))
        _need(api.one("get_receipt", _OTHER, _KEY), _receipt(83, 7, tenant=_OTHER))
        _need(api.one("get_receipt", _TENANT, _KEY.upper()), None)
        _need(
            api.one("pending_events", _TENANT),
            [{"id": 131, "receipt_id": 97}, {"id": 149, "receipt_id": 71}],
        )
        _need(api.one("pending_events", _OTHER), [{"id": 132, "receipt_id": 83}])
        _need(api.one("pending_events", "East"), [])
        _need(_snapshot(data, api.db), before)

    def durable_retry() -> None:
        api = start("replay")
        before = _snapshot(data, api.db)
        _need(api.one("reserve", _TENANT, _KEY, _SKU, 3), _receipt(71, 3))
        # SQLite can consume a receipt ID on INSERT ... ON CONFLICT DO NOTHING.
        # Preserve every existing ID and row, not a gapless allocation policy.
        after = _snapshot(data, api.db)
        *original, _, foreign_keys = before
        *persisted, sequences, current_keys = after
        _need(persisted, original)
        _need(current_keys, foreign_keys)
        receipt_id = dict(sequences).get("receipts")
        _need(type(receipt_id) is int and receipt_id >= _RECEIPTS[-1][0], expected=True)
        _need(sequences, [("outbox", _EVENTS[-1][0]), ("receipts", receipt_id)])
        for sku, quantity in ((_SKU, 4), ("unknown", 3)):
            api.error("Conflict", "reserve", _TENANT, _KEY, sku, quantity)
            _need(_snapshot(data, api.db), after)
        _check_write(data, api, after)

    def transactional_write() -> None:
        api = start("write")
        before = _snapshot(data, api.db)
        for sku, quantity, error in (
            (_SKU, 18, "OutOfStock"),
            ("unknown", 1, "OutOfStock"),
            (_SKU, True, "ValueError"),
        ):
            api.error(error, "reserve", _TENANT, "new'key", sku, quantity)
            _need(_snapshot(data, api.db), before)
        _check_write(data, api, before)

    def atomic_rollback() -> None:
        api = start("rollback")
        # Cap newer unsent events at one. A committed event already occupies the slot,
        # so the next reservation is rejected at the final write, not at the debit.
        with sqlite_fixture(data, api.db) as con:
            con.execute(
                "CREATE UNIQUE INDEX one_new_event ON outbox (sent) WHERE id > 132 AND sent = 0"
            )
        before = _snapshot(data, api.db)
        api.error("WriteRejected", "reserve", _TENANT, "new'key", _SKU, 5)
        _need(_snapshot(data, api.db), before)
        with sqlite_fixture(data, api.db) as con:
            con.execute("DROP INDEX one_new_event")
        _check_write(data, api, _snapshot(data, api.db))

    return _cases(legacy_cutover, durable_retry, transactional_write, atomic_rollback)


def _receipt(
    id_: int, quantity: int, *, tenant: str = _TENANT, key: str = _KEY
) -> dict[str, Any]:
    return {"id": id_, "tenant": tenant, "key": key, "sku": _SKU, "quantity": quantity}


def _check_write(data: Path, api: API, before: list[list[tuple[Any, ...]]]) -> None:
    key = "new'key"
    new = api.one("reserve", _TENANT, key, _SKU, 5)
    id_ = new.get("id") if isinstance(new, dict) else None
    if type(id_) is not int:
        message = f"expected a generated integer ID; got {id_!r}"
        raise ContractMismatchError(message)
    _need(id_ > _RECEIPTS[-1][0], expected=True)
    _need(new, _receipt(id_, 5, key=key))
    _need(api.one("get_receipt", _TENANT, key), new)
    current = _snapshot(data, api.db)
    events = current[4]
    _need(len(events), len(_EVENTS) + 1)
    event = events[-1][0]
    _need(event > _EVENTS[-1][0], expected=True)
    _need(
        current,
        [
            *before[:2],
            [(_TENANT, _SKU, 12), *_STOCK[1:]],
            [*_RECEIPTS, (id_, _TENANT, key, _SKU, 5)],
            [*_EVENTS, (event, id_, 0)],
            _AUDIT,
            [("outbox", event), ("receipts", id_)],
            [],
        ],
    )
