"""Greenfield reporting fixtures with independent visit and feedback facts."""

import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from benchmarks.agent_eval.grade import (
    API,
    Check,
    Client,
    _cases,
    _need,
    instrument_sqlite,
    sqlite_fixture,
)

TASK = "session_report"
SCALE_TASK = "session_report_scale"


def _talks(con: sqlite3.Connection, *rows: tuple[int, int, int]) -> None:
    con.executemany("INSERT INTO talk (id,event,code) VALUES (?,?,?)", rows)


def _visits(con: sqlite3.Connection, *rows: tuple[int, int, int, int]) -> None:
    con.executemany("INSERT INTO visit (id,event,code,tick) VALUES (?,?,?,?)", rows)


def _feedback(
    con: sqlite3.Connection, *rows: tuple[int, int, int, int, int | None]
) -> None:
    con.executemany(
        "INSERT INTO feedback (id,event,code,tick,rating) VALUES (?,?,?,?,?)", rows
    )


def _snapshot(con: sqlite3.Connection) -> tuple[list[Any], list[Any], list[Any]]:
    return (
        con.execute("SELECT id,event,code FROM talk ORDER BY id").fetchall(),
        con.execute("SELECT id,event,code,tick FROM visit ORDER BY id").fetchall(),
        con.execute(
            "SELECT id,event,code,tick,rating FROM feedback ORDER BY id"
        ).fetchall(),
    )


def _report(
    api: API,
    event: int,
    *rows: tuple[int, int, int, int | None],
    start: int = 0,
    stop: int = 50,
) -> None:
    expected: Sequence[dict[str, int | None]] = [
        {"code": code, "visits": visits, "responses": feedback, "rating_total": rating}
        for code, visits, feedback, rating in rows
    ]
    _need(api.one("session_report", event, start, stop), expected)


def _assert_fact_transfer_budget(api: API, data: Path) -> None:
    with sqlite_fixture(data, api.db) as con:
        _talks(con, (1, 7, 40), (2, 7, 41))
        _visits(con, *((id_, 7, 40, 4) for id_ in range(1, 301)))
        _feedback(
            con,
            *((id_, 7, 40, 4, None if id_ % 3 == 0 else 4) for id_ in range(1, 211)),
        )
    _need(
        instrument_sqlite(api, "session_report", 7, 0, 10, limits={"rows": 12}),
        [
            {"code": 40, "visits": 300, "responses": 210, "rating_total": 560},
            {"code": 41, "visits": 0, "responses": 0, "rating_total": None},
        ],
    )


def evaluate_sessions(
    client: Client, data: Path, *, bounded: bool = False
) -> list[Check]:
    def start(name: str) -> API:
        api = API(client, name)
        _need(api.one("initialize"), None)
        return api

    def population_and_isolation() -> None:
        api = start("population")
        with sqlite_fixture(data, api.db) as con:
            _talks(con, (1, 4, 20), (2, 4, 10), (3, 5, 10))
            _visits(con, (1, 4, 10, 4), (2, 5, 10, 4))
            _feedback(con, (1, 4, 10, 4, 4), (2, 5, 10, 4, 7))
        _report(api, 4, (10, 1, 1, 4), (20, 0, 0, None))
        _report(api, 5, (10, 1, 1, 7))
        _report(api, 9)

    def independent_child_totals() -> None:
        api = start("fanout")
        with sqlite_fixture(data, api.db) as con:
            _talks(con, (1, 1, 21))
            _visits(con, (9, 1, 21, 2), (3, 1, 21, 3))
            _feedback(con, (1, 1, 21, 2, 4), (2, 1, 21, 3, 4), (3, 1, 21, 3, None))
        _report(api, 1, (21, 2, 3, 8))

    def nullable_rating_total() -> None:
        api = start("nullable")
        with sqlite_fixture(data, api.db) as con:
            _talks(con, (1, 2, 11), (2, 2, 71), (3, 2, 53))
            _feedback(con, (1, 2, 71, 2, 0), (2, 2, 53, 5, None), (3, 2, 53, 5, None))
        _report(api, 2, (11, 0, 0, None), (53, 0, 2, None), (71, 0, 1, 0))

    def half_open_windows() -> None:
        api = start("window")
        with sqlite_fixture(data, api.db) as con:
            _talks(con, (1, 7, 9))
            ticks = (9, 10, 19, 20)
            _visits(con, *((id_, 7, 9, tick) for id_, tick in enumerate(ticks, 1)))
            _feedback(
                con, *((id_, 7, 9, tick, tick) for id_, tick in enumerate(ticks, 1))
            )
        _report(api, 7, (9, 2, 2, 29), start=10, stop=20)
        _report(api, 7, (9, 0, 0, None), start=10, stop=10)

    def repeatable_install_and_pure_read() -> None:
        api = start("durable")
        with sqlite_fixture(data, api.db) as con:
            _talks(con, (1, 8, 41))
            _visits(con, (9, 8, 41, 5))
            _feedback(con, (1, 8, 41, 4, 2))
            before = _snapshot(con)
        _need(api.one("initialize"), None)
        _report(api, 8, (41, 1, 1, 2))
        with sqlite_fixture(data, api.db) as con:
            _need(_snapshot(con), before)

    def bounded_fact_transfers() -> None:
        _assert_fact_transfer_budget(start("bounded-facts"), data)

    return _cases(
        population_and_isolation,
        independent_child_totals,
        nullable_rating_total,
        half_open_windows,
        repeatable_install_and_pure_read,
        *((bounded_fact_transfers,) if bounded else ()),
    )
