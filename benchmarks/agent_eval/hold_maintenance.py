"""Independent fixtures for a small brownfield change to guarded writes."""

from pathlib import Path
from typing import Any

from benchmarks.agent_eval.environment import ASSETS
from benchmarks.agent_eval.grade import (
    API,
    Check,
    Client,
    _cases,
    _need,
    sqlite_fixture,
)

TASK = "hold_maintenance"
SUITE = "guarded-maintenance"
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
        # The receipt is not enough: each selected row must really be released.
        changed = [
            id_
            for site, id_, _, state in _snapshot(data, limited.db)
            if site == _SITE and id_ in (5, 81) and state == "released"
        ]
        _need(changed, [5, 81])
        cutoff = start("cutoff")
        _need(cutoff.one("expire_holds", _SITE, 5, 10), [81, 5, 24])

    def scoped_persistence() -> None:
        api = start("scoped")
        api.one("expire_holds", _SITE, 5, 1)
        _need(_snapshot(data, api.db), _after(81))
        api.one("expire_holds", _SITE, 5, 1)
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
