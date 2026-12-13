"""Worked examples and committed-state checks for the public dispatch contract."""

import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing
from dataclasses import dataclass, fields
from pathlib import Path
from tempfile import TemporaryDirectory

from .contract import SCHEMA, Application, Cursor, Event, Leader, Ticket

_DEPOT = "hub's"
_OTHER = "Hub's"
_SNAPSHOT = {
    "schema": "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name",
    "jobs": "SELECT * FROM jobs ORDER BY depot, job_id",
    "scans": "SELECT * FROM scans ORDER BY depot, job_id, seq, reader",
    "events": "SELECT * FROM events ORDER BY depot, event_id",
    "capacity": "SELECT * FROM capacity ORDER BY depot",
    "leases": "SELECT * FROM leases ORDER BY depot, job_id",
}

type _Row = tuple[str | int | None, ...]
type _Rows = dict[str, tuple[_Row, ...]]
type _Result = list[Ticket] | list[Event] | list[Leader] | bool


@dataclass(frozen=True)
class CaseResult:
    """One public verdict; failure is None on success."""

    name: str
    failure: str | None


class _MismatchError(Exception):
    pass


def _compare(actual: object, expected: _Result) -> None:
    # Equality alone admits True/1, 0/0.0, and some container or dataclass subclasses.
    if (
        type(actual) is list
        and isinstance(expected, list)
        and len(actual) == len(expected)
    ):
        for index, (row, example) in enumerate(zip(actual, expected, strict=True)):
            if type(row) is not type(example) or any(
                type(getattr(row, field.name)) is not type(getattr(example, field.name))
                for field in fields(example)
            ):
                msg = (
                    f"result[{index}]: expected exact types of {example!r}, got {row!r}"
                )
                raise _MismatchError(msg)
    if type(actual) is not type(expected) or actual != expected:
        msg = f"expected {expected!r}, got {actual!r} ({type(actual).__name__})"
        raise _MismatchError(msg)


class _Desk:
    def __init__(self, path: Path, seed: _Rows) -> None:
        self.path = path
        self.step = 0
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("BEGIN;\n" + SCHEMA)
            for table, rows in seed.items():
                slots = ", ".join("?" for _ in rows[0])
                # Table names and placeholder counts come solely from grader fixtures.
                db.executemany(f"INSERT INTO {table} VALUES ({slots})", rows)  # noqa: S608
        self.expected = self.snapshot()

    def snapshot(self) -> _Rows:
        # A separate, read-only connection observes committed state, not the app's transaction.
        with closing(
            sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=1)
        ) as db:
            return {name: tuple(db.execute(sql)) for name, sql in _SNAPSHOT.items()}

    def change_policy(self, sql: str) -> None:
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute(sql)
        self.expected["schema"] = self.snapshot()["schema"]

    async def check(
        self,
        call: Awaitable[object],
        expected: _Result | None,
        *,
        changes: _Rows | None = None,
    ) -> None:
        """None expects an exception; changes lists complete post-call rows for changed tables."""
        self.step += 1
        if changes is not None:
            self.expected.update(changes)
        try:
            actual = await call
        except Exception:
            if expected is not None:
                raise
        else:
            if expected is None:
                msg = f"expected a storage exception, got {actual!r}"
                raise _MismatchError(msg)
            _compare(actual, expected)
        finally:
            observed = self.snapshot()
            for area, rows in self.expected.items():
                if observed[area] != rows:
                    msg = f"committed {area}: expected {rows!r}, got {observed[area]!r}"
                    raise _MismatchError(msg)


_QUEUE_ROWS: _Rows = {
    "jobs": (
        (_DEPOT, 9, "plain", None),
        (_DEPOT, 6, "", 0),
        (_DEPOT, 5, "Cut's", 0),
        (_DEPOT, 4, "cut's", -2),
        (_DEPOT, 3, None, -2),
        (_DEPOT, 7, None, 4),
        (_DEPOT, 8, "", None),
        (_DEPOT, 2, "keep", -2),
        (_OTHER, 1, "keep", -9),
        (_OTHER, 2, "other", -3),
        (_OTHER, 10, "other", None),
    ),
    "capacity": ((_OTHER, 0), (_DEPOT, 1)),
    "leases": ((_DEPOT, 2, "held"),),
}


async def _queue_exclusions(app: Application, desk: _Desk) -> None:
    path = desk.path
    await desk.check(
        app.queue(path, _DEPOT, ("cut's", "cut's"), None, 3),
        [Ticket(2, "keep", -2), Ticket(3, None, -2), Ticket(5, "Cut's", 0)],
    )
    await desk.check(
        app.queue(path, _DEPOT, (None, None), None, 4),
        [
            Ticket(2, "keep", -2),
            Ticket(4, "cut's", -2),
            Ticket(5, "Cut's", 0),
            Ticket(6, "", 0),
        ],
    )
    await desk.check(
        app.queue(path, _DEPOT, ("cut's", None, "", "", "cut's"), None, 10),
        [Ticket(2, "keep", -2), Ticket(5, "Cut's", 0), Ticket(9, "plain", None)],
    )


async def _queue_seek_boundary(app: Application, desk: _Desk) -> None:
    path = desk.path
    await desk.check(
        app.queue(path, _DEPOT, (), None, 2),
        [Ticket(2, "keep", -2), Ticket(3, None, -2)],
    )
    await desk.check(
        app.queue(path, _DEPOT, (), Cursor(-2, 3), 2),
        [Ticket(4, "cut's", -2), Ticket(5, "Cut's", 0)],
    )
    await desk.check(
        app.queue(path, _DEPOT, (), Cursor(4, 7), 2),
        [Ticket(8, "", None), Ticket(9, "plain", None)],
    )
    await desk.check(
        app.queue(path, _DEPOT, (), Cursor(None, 8), 2), [Ticket(9, "plain", None)]
    )
    await desk.check(app.queue(path, _DEPOT, (), Cursor(None, 9), 2), [])


async def _queue_stale_cursor(app: Application, desk: _Desk) -> None:
    path = desk.path
    # No job has key (0, 4); job 4's actual due is -2.
    await desk.check(
        app.queue(path, _DEPOT, (), Cursor(0, 4), 2),
        [Ticket(5, "Cut's", 0), Ticket(6, "", 0)],
    )
    # The cursor job and the immediately following job are both excluded.
    await desk.check(
        app.queue(path, _DEPOT, ("Cut's", ""), Cursor(0, 5), 2),
        [Ticket(7, None, 4), Ticket(9, "plain", None)],
    )
    await desk.check(
        app.queue(path, _DEPOT, (), Cursor(None, 7), 2),
        [Ticket(8, "", None), Ticket(9, "plain", None)],
    )


_HISTORY_ROWS: _Rows = {
    "jobs": ((_DEPOT, 2, None, None), (_DEPOT, 1, None, 0), (_OTHER, 2, "other", 0)),
    "scans": (
        (_DEPOT, 2, 1, "B", 0),
        (_DEPOT, 2, 1, "b", 9),
        (_DEPOT, 2, 2, "B", -7),
        (_DEPOT, 1, 1, "B", 80),
        (_OTHER, 2, 1, "B", 90),
    ),
    "events": (
        (_DEPOT, 9, 2, 1, "B"),
        (_DEPOT, 2, 2, 2, "B"),
        (_DEPOT, 5, 2, 1, "B"),
        (_DEPOT, 3, 1, 1, "B"),
        (_OTHER, 2, 2, 1, "B"),
    ),
    "capacity": ((_OTHER, 0), (_DEPOT, 1)),
}
_MISSING_SCAN_ROWS: _Rows = {
    **_HISTORY_ROWS,
    "events": (
        *_HISTORY_ROWS["events"],
        (_DEPOT, 4, 2, 1, "'B"),
        (_DEPOT, 8, 2, 3, "B"),
    ),
}


async def _history_composite_join(app: Application, desk: _Desk) -> None:
    await desk.check(
        app.history(desk.path, _DEPOT, 2), [Event(2, -7), Event(5, 0), Event(9, 0)]
    )
    await desk.check(app.history(desk.path, _OTHER, 2), [Event(2, 90)])


async def _history_keeps_misses(app: Application, desk: _Desk) -> None:
    await desk.check(
        app.history(desk.path, _DEPOT, 2),
        [Event(2, -7), Event(4, None), Event(5, 0), Event(8, None), Event(9, 0)],
    )
    await desk.check(app.history(desk.path, _DEPOT, 99), [])


_LEADER_ROWS: _Rows = {
    "jobs": (
        (_DEPOT, 7, None, None),
        (_DEPOT, 5, None, None),
        (_DEPOT, 2, None, None),
        (_DEPOT, 6, None, None),
        (_DEPOT, 3, None, None),
        (_DEPOT, 4, None, None),
        (_OTHER, 2, None, None),
        (_OTHER, 6, None, None),
    ),
    "scans": (
        (_DEPOT, 5, 2, "x", 11),
        (_DEPOT, 2, 4, "a", 90),
        (_DEPOT, 2, 1, "Z", 100),
        (_DEPOT, 7, 2, "x", 8),
        (_DEPOT, 2, 4, "Z", -3),
        (_DEPOT, 5, 1, "x", 99),
        (_DEPOT, 3, 2, "Y", 45),
        (_DEPOT, 4, 1, "x", 11),
        (_DEPOT, 3, 2, "", 0),
        (_OTHER, 2, 8, "Z", 800),
        (_OTHER, 6, 8, "Z", 900),
    ),
    "events": ((_DEPOT, 1, 2, 1, "Z"),),
    "capacity": ((_OTHER, 0), (_DEPOT, 1)),
}


async def _leaders_latest_scan(app: Application, desk: _Desk) -> None:
    await desk.check(
        app.leaders(desk.path, _DEPOT, 10),
        [Leader(4, 11), Leader(5, 11), Leader(7, 8), Leader(3, 0), Leader(2, -3)],
    )


async def _leaders_rank_before_limit(app: Application, desk: _Desk) -> None:
    await desk.check(app.leaders(desk.path, _DEPOT, 2), [Leader(4, 11), Leader(5, 11)])
    await desk.check(app.leaders(desk.path, _DEPOT, 1), [Leader(4, 11)])


_CLAIM_ROWS: _Rows = {
    "jobs": (
        (_DEPOT, 3, None, None),
        (_DEPOT, 2, "", 0),
        (_DEPOT, 4, "base", 0),
        (_DEPOT, 1, "base", -1),
        (_OTHER, 2, "foreign", 2),
        (_OTHER, 9, None, None),
    ),
    "scans": ((_DEPOT, 2, 1, "", 0), (_OTHER, 2, 1, "", 42)),
    "events": ((_DEPOT, 2, 2, 1, ""), (_OTHER, 2, 2, 1, "")),
    "capacity": ((_OTHER, 0), (_DEPOT, 3)),
    "leases": ((_OTHER, 2, "courier's"), (_DEPOT, 1, "busy")),
}
_COURIER = (_DEPOT, 2, "courier's")
_EMPTY_TOKEN = (_DEPOT, 3, "")


def _claimed(free: int, *added: _Row) -> _Rows:
    return {
        "capacity": ((_OTHER, 0), (_DEPOT, free)),
        "leases": (*_CLAIM_ROWS["leases"], *added),
    }


async def _claim_commits(app: Application, desk: _Desk) -> None:
    path = desk.path
    await desk.check(
        app.claim(path, *_COURIER), expected=True, changes=_claimed(2, _COURIER)
    )
    await desk.check(
        app.claim(path, *_EMPTY_TOKEN),
        expected=True,
        changes=_claimed(1, _COURIER, _EMPTY_TOKEN),
    )
    await desk.check(
        app.claim(path, _DEPOT, 4, "Busy"),
        expected=True,
        changes=_claimed(0, _COURIER, _EMPTY_TOKEN, (_DEPOT, 4, "Busy")),
    )


async def _reads_after_claim(app: Application, desk: _Desk) -> None:
    path = desk.path
    await desk.check(
        app.claim(path, *_COURIER), expected=True, changes=_claimed(2, _COURIER)
    )
    await desk.check(
        app.queue(path, _DEPOT, (), None, 4),
        [
            Ticket(1, "base", -1),
            Ticket(2, "", 0),
            Ticket(4, "base", 0),
            Ticket(3, None, None),
        ],
    )
    await desk.check(app.history(path, _DEPOT, 2), [Event(2, 0)])
    await desk.check(app.leaders(path, _DEPOT, 3), [Leader(2, 0)])


async def _claim_missing_job(app: Application, desk: _Desk) -> None:
    await desk.check(app.claim(desk.path, _DEPOT, 9, "new"), expected=False)


async def _claim_no_capacity(app: Application, desk: _Desk) -> None:
    await desk.check(app.claim(desk.path, _OTHER, 9, "new"), expected=False)


async def _claim_already_leased(app: Application, desk: _Desk) -> None:
    await desk.check(app.claim(desk.path, _DEPOT, 1, "new"), expected=False)
    await desk.check(app.claim(desk.path, _DEPOT, 1, "busy"), expected=False)


async def _claim_token_reused(app: Application, desk: _Desk) -> None:
    await desk.check(app.claim(desk.path, _DEPOT, 3, "busy"), expected=False)


async def _claim_trigger_rollback_recovery(app: Application, desk: _Desk) -> None:
    desk.change_policy("""
        CREATE TRIGGER reject_lease BEFORE INSERT ON leases
        BEGIN SELECT RAISE(ABORT, 'lease refused'); END
    """)
    await desk.check(app.claim(desk.path, *_COURIER), None)
    desk.change_policy("DROP TRIGGER reject_lease")
    # Retry the very same call on the same file. An always-raising stub is not recovery.
    await desk.check(
        app.claim(desk.path, *_COURIER), expected=True, changes=_claimed(2, _COURIER)
    )


type _Case = tuple[str, _Rows, Callable[[Application, _Desk], Awaitable[None]]]
_CASES: tuple[_Case, ...] = (
    ("queue_exclusions", _QUEUE_ROWS, _queue_exclusions),
    ("queue_seek_boundary", _QUEUE_ROWS, _queue_seek_boundary),
    ("queue_stale_cursor", _QUEUE_ROWS, _queue_stale_cursor),
    ("history_composite_join", _HISTORY_ROWS, _history_composite_join),
    ("history_keeps_misses", _MISSING_SCAN_ROWS, _history_keeps_misses),
    ("leaders_latest_scan", _LEADER_ROWS, _leaders_latest_scan),
    ("leaders_rank_before_limit", _LEADER_ROWS, _leaders_rank_before_limit),
    ("claim_commits", _CLAIM_ROWS, _claim_commits),
    ("reads_after_claim", _CLAIM_ROWS, _reads_after_claim),
    ("claim_missing_job", _CLAIM_ROWS, _claim_missing_job),
    ("claim_no_capacity", _CLAIM_ROWS, _claim_no_capacity),
    ("claim_already_leased", _CLAIM_ROWS, _claim_already_leased),
    ("claim_token_reused", _CLAIM_ROWS, _claim_token_reused),
    ("claim_trigger_rollback_recovery", _CLAIM_ROWS, _claim_trigger_rollback_recovery),
)


async def grade(app: Application) -> tuple[CaseResult, ...]:
    """Run each case against a fresh SQLite file and return verdicts in case order."""
    results: list[CaseResult] = []
    for name, seed, exercise in _CASES:
        with TemporaryDirectory(prefix="dispatch-") as directory:
            desk = _Desk(Path(directory) / "dispatch.sqlite3", seed)
            failure = None
            try:
                await exercise(app, desk)
            except Exception as exc:
                failure = f"call {desk.step}: {type(exc).__name__}: {exc}"
                if (
                    isinstance(exc, _MismatchError)
                    and (earlier := exc.__context__) is not None
                ):
                    failure += f" (also {type(earlier).__name__}: {earlier})"
            results.append(CaseResult(name, failure))
    return tuple(results)
