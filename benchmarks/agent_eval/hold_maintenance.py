"""Grade guard-scoped expiration and its read-only maintenance follow-up."""

from pathlib import Path
from typing import Any

from benchmarks.agent_eval.environment import ASSETS, stage_workspace
from benchmarks.agent_eval.grade import (
    API,
    Check,
    Client,
    _cases,
    _need,
    instrument_sqlite,
    sqlite_fixture,
)

TASK = "hold_maintenance"
SUITE = "guarded-maintenance"
NEXT = "hold_followup"
MAINTENANCE_CONTROLS = (
    (
        "starter",
        {"eligible_batch_and_receipt", "scoped_persistence", "empty_batch_no_write"},
    ),
    ("unscoped_rollback", {"empty_batch_no_write"}),
    ("site_without_ids", {"eligible_batch_and_receipt", "scoped_persistence"}),
    ("eligible_without_limit", {"eligible_batch_and_receipt"}),
)
CONTROLS = (
    (
        "starter",
        {"preview_workload", "preview_after_expiration", "bounded_preview_transfer"},
    ),
    ("preview_count", {"preview_workload", "bounded_preview_transfer"}),
    ("unbounded_preview", {"bounded_preview_transfer"}),
    ("next_includes_released", {"preview_after_expiration"}),
)
_SITE = "West'Wing"
_OTHER = "west'wing"
_ROWS = (
    (_SITE, 2, 1, "released"),
    (_SITE, 81, 3, "held"),
    (_SITE, 24, 5, "held"),
    (_SITE, 5, 5, "held"),
    (_SITE, 1, 6, "held"),
    (_SITE, 70, 8, "held"),
    (_OTHER, 5, 1, "held"),
    (_OTHER, 81, 3, "held"),
    ("annex", 81, 2, "held"),
)


def _seed(data: Path, name: str, *, refuse_updates: bool = False) -> None:
    with sqlite_fixture(data, name) as con:
        con.executescript((ASSETS / "hold_maintenance_schema.sql").read_text())
        con.executemany("INSERT INTO holds VALUES (?,?,?,?)", _ROWS)
        if refuse_updates:
            con.executescript("""
                CREATE TRIGGER reject_update BEFORE UPDATE ON holds BEGIN
                    SELECT RAISE(ABORT, 'no target rows may be touched');
                END;
            """)


def _snapshot(data: Path, name: str) -> list[tuple[Any, ...]]:
    with sqlite_fixture(data, name) as con:
        return con.execute(
            "SELECT site, hold_id, expires_at, state FROM holds ORDER BY site, hold_id"
        ).fetchall()


def _after(*released_ids: int) -> list[tuple[str, int, int, str]]:
    return sorted(
        (
            site,
            id_,
            expiry,
            "released" if site == _SITE and id_ in released_ids else state,
        )
        for site, id_, expiry, state in _ROWS
    )


def _require_no_write(api: API, call: tuple[Any, ...], result: dict[str, Any]) -> None:
    [observed] = api.client(api.db, ("__bench_hold_actions__", *call))
    _need(observed.get("hold_actions"), [])
    _need(observed, {**result, "hold_actions": []})


def evaluate_maintenance(client: Client, data: Path) -> list[Check]:
    def start(name: str, *, refuse_updates: bool = False) -> API:
        _seed(data, name, refuse_updates=refuse_updates)
        return API(client, name)

    def eligible_batch_and_receipt() -> None:
        limited = start("limited")
        _need(limited.one("expire_holds", _SITE, 5, 2), [81, 5])
        _need(_snapshot(data, limited.db), _after(81, 5))
        cutoff = start("cutoff")
        _need(cutoff.one("expire_holds", _SITE, 5, 10), [81, 5, 24])
        _need(_snapshot(data, cutoff.db), _after(81, 5, 24))

    def scoped_persistence() -> None:
        api = start("scoped")
        _need(api.one("expire_holds", _SITE, 5, 1), [81])
        _need(_snapshot(data, api.db), _after(81))
        _need(api.one("expire_holds", _SITE, 5, 1), [5])
        _need(_snapshot(data, api.db), _after(81, 5))

    def empty_batch_no_write() -> None:
        api = start("empty", refuse_updates=True)
        for site, cutoff, limit in ((_SITE, 2, 7), ("absent", 99, 7), (_SITE, 99, 0)):
            _require_no_write(
                api, ("expire_holds", site, cutoff, limit), {"result": []}
            )
            _need(_snapshot(data, api.db), _after())

    def legacy_commands_preserved() -> None:
        api = start("legacy")
        _require_no_write(api, ("release_holds", _SITE, []), {"result": []})
        _need(_snapshot(data, api.db), _after())
        _need(api.one("release_holds", _SITE, [24, 99, 81, 24, 2]), [24, 81])
        before = _after(24, 81)
        _need(_snapshot(data, api.db), before)
        for confirmation in (None, "release_all"):
            [rejected] = client(
                api.db, ("__bench_hold_actions__", "release_all_holds", confirmation)
            )
            _need(rejected.get("error"), "ValueError")
            _need(rejected.get("hold_actions"), [])
            _need(_snapshot(data, api.db), before)
        _need(api.one("release_all_holds", "RELEASE_ALL"), 6)
        _need(
            _snapshot(data, api.db),
            sorted((site, id_, expiry, "released") for site, id_, expiry, _ in _ROWS),
        )

    return _cases(
        eligible_batch_and_receipt,
        scoped_persistence,
        empty_batch_no_write,
        legacy_commands_preserved,
    )


def prepare(workspace: Path, stack: str) -> str:
    stage_workspace(workspace, TASK, stack)
    app = workspace / "app.py"
    starter = app.read_text().partition("\nasync def expire_holds")[0].rstrip()
    body = (ASSETS / f"reference-{TASK}-{stack}.py.txt").read_text()
    clean, _, controls = body.partition("        # BEGIN CONTROLS\n")
    _, _, ending = controls.partition("        # END CONTROLS\n")
    app.write_text(f"{starter}\n\n\n{clean}{ending}")
    return (
        ASSETS / f"{TASK}-followup.md"
    ).read_text() + "\nSee STARTER.md for your assigned stack.\n"


def reference(workspace: Path, stack: str, fault: str) -> None:
    if fault != "starter":
        body = (ASSETS / f"reference-{TASK}-followup-{stack}.py.txt").read_text()
        with (workspace / "app.py").open("a") as stream:
            stream.write(f"\n\n_PREVIEW_FAULT = {fault!r}\n\n\n{body}")


def evaluate(client: Client, data: Path) -> list[Check]:
    def preview(
        api: API, site: str, cutoff: int, limit: int, expected: dict[str, Any]
    ) -> None:
        before = _snapshot(data, api.db)
        _require_no_write(
            api, ("preview_expiration", site, cutoff, limit), {"result": expected}
        )
        _need(_snapshot(data, api.db), before)

    def preview_workload() -> None:
        api = API(client, "preview_workload")
        _seed(data, api.db, refuse_updates=True)
        preview(
            api, _SITE, 5, 2, {"hold_ids": [81, 5], "due_count": 3, "next_expiry": 6}
        )
        preview(api, _SITE, 5, 0, {"hold_ids": [], "due_count": 3, "next_expiry": 6})
        preview(api, _SITE, 2, 4, {"hold_ids": [], "due_count": 0, "next_expiry": 3})
        preview(
            api,
            _OTHER,
            5,
            4,
            {"hold_ids": [5, 81], "due_count": 2, "next_expiry": None},
        )
        preview(
            api, "absent", 5, 4, {"hold_ids": [], "due_count": 0, "next_expiry": None}
        )

    def preview_after_expiration() -> None:
        api = API(client, "preview_after_expiration")
        _seed(data, api.db)
        preview(
            api,
            _SITE,
            5,
            10,
            {"hold_ids": [81, 5, 24], "due_count": 3, "next_expiry": 6},
        )
        _need(api.one("expire_holds", _SITE, 5, 2), [81, 5])
        _need(_snapshot(data, api.db), _after(81, 5))
        _need(api.one("release_holds", _SITE, [1]), [1])
        _need(_snapshot(data, api.db), _after(81, 5, 1))
        preview(api, _SITE, 5, 10, {"hold_ids": [24], "due_count": 1, "next_expiry": 8})

    def bounded_preview_transfer() -> None:
        api = API(client, "bounded_preview_transfer")
        _seed(data, api.db, refuse_updates=True)
        with sqlite_fixture(data, api.db) as con:
            con.executemany(
                "INSERT INTO holds VALUES (?,?,?,?)",
                ((_SITE, id_, 5, "held") for id_ in range(1000, 2200)),
            )
        before = _snapshot(data, api.db)
        expected = {"hold_ids": [81, 5, 24], "due_count": 1203, "next_expiry": 6}
        _need(
            instrument_sqlite(
                api, "preview_expiration", _SITE, 5, 3, limits={"rows": 16}
            ),
            expected,
        )
        _need(_snapshot(data, api.db), before)

    return evaluate_maintenance(client, data) + _cases(
        preview_workload,
        preview_after_expiration,
        bounded_preview_transfer,
    )
