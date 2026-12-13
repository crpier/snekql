"""Grade an application using fixed examples and SQLite's committed state."""

import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.evolution.contract import Application, Layout, Notice

_BRANCH = "O'Reilly_%"
_CASE_NEIGHBOR = "o'Reilly_%"
_REVISED_LAYOUT: Layout = 2
_CATALOG = "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name"
_SCHEMA = """
CREATE TABLE members (
    branch TEXT NOT NULL, member_id INTEGER NOT NULL, name TEXT NOT NULL,
    PRIMARY KEY (branch, member_id)
);
CREATE TABLE loans (
    branch TEXT NOT NULL, loan_id INTEGER NOT NULL, member_id INTEGER,
    due_day INTEGER NOT NULL, returned_day INTEGER,
    PRIMARY KEY (branch, loan_id)
);
"""
_REVISION_SCHEMA = """
CREATE TABLE revisions (
    branch TEXT NOT NULL, loan_id INTEGER NOT NULL, seq INTEGER NOT NULL,
    due_day INTEGER NOT NULL, PRIMARY KEY (branch, loan_id, seq)
);
"""
_MEMBERS = (
    (_BRANCH, 1, "Alex"),
    (_BRANCH, 2, "Alex"),
    (_BRANCH, 3, ""),
    ("O'Reillyxy", 1, "Pattern neighbor"),
    (_CASE_NEIGHBOR, 1, "Case neighbor"),
)
_LOANS = (
    (_BRANCH, 1, 1, 8, None),
    (_BRANCH, 2, 2, 2, None),
    (_BRANCH, 3, None, 2, None),
    (_BRANCH, 4, 3, 4, None),
    (_BRANCH, 5, 1, 10, None),
    (_BRANCH, 6, 1, 1, 0),
    (_BRANCH, 7, 3, 5, None),
    (_BRANCH, 8, 1, 15, None),
    (_BRANCH, 9, 1, 0, None),
    ("O'Reillyxy", 1, 1, 1, None),
    (_CASE_NEIGHBOR, 1, 1, 1, None),
    (_CASE_NEIGHBOR, 99, 1, 2, None),
)
_AFTER_FIRST_SCAN = ((_BRANCH, 1, 1, 8, 0), *_LOANS[1:])
_AFTER_EARLY_SCAN = (*_AFTER_FIRST_SCAN[:7], (_BRANCH, 8, 1, 15, 3), *_LOANS[8:])
_ORIGINAL_NOTICES = [
    Notice(9, 0, "Alex"),
    Notice(2, 2, "Alex"),
    Notice(3, 2, None),
    Notice(4, 4, ""),
    Notice(7, 5, ""),
    Notice(1, 8, "Alex"),
]
_REVISIONS = (
    (_BRANCH, 1, 1, 15),
    (_BRANCH, 1, 2, 18),
    (_BRANCH, 1, 4, 2),
    (_BRANCH, 2, 1, 14),
    (_BRANCH, 4, 1, 10),
    (_BRANCH, 5, 1, 4),
    (_CASE_NEIGHBOR, 1, 9, 30),
)
_REVISED_NOTICES = [
    Notice(9, 0, "Alex"),
    Notice(1, 2, "Alex"),
    Notice(3, 2, None),
    Notice(5, 4, "Alex"),
    Notice(7, 5, ""),
]


@dataclass(frozen=True)
class StageResult:
    """A named stage and its first failing step, or no failure if it passed."""

    stage: str
    failure: str | None = None


class _MismatchError(Exception):
    pass


type _Rows = tuple[tuple[object, ...], ...]


def _rows_difference(label: str, expected: _Rows, actual: _Rows) -> str | None:
    for index, (wanted, found) in enumerate(zip_longest(expected, actual), start=1):
        if wanted != found:
            want = "no row" if wanted is None else repr(wanted)
            got = "no row" if found is None else repr(found)
            return f"{label} row {index}: expected {want}, got {got}"
    return None


def _same_result(actual: object, *, expected: list[Notice] | bool) -> bool:
    if isinstance(expected, bool):
        return actual is expected
    return (
        type(actual) is list
        and all(
            type(notice) is Notice
            and type(notice.loan_id) is int
            and type(notice.due_day) is int
            and (notice.member_name is None or type(notice.member_name) is str)
            for notice in actual
        )
        and actual == expected
    )


class _Store:
    def __init__(self, path: Path, layout: Layout) -> None:
        self.path = path
        self.layout = layout
        self.loans: _Rows = _LOANS
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(_SCHEMA)
            db.executemany("INSERT INTO members VALUES (?, ?, ?)", reversed(_MEMBERS))
            db.executemany("INSERT INTO loans VALUES (?, ?, ?, ?, ?)", reversed(_LOANS))
            if layout == _REVISED_LAYOUT:
                db.executescript(_REVISION_SCHEMA)
                db.executemany(
                    "INSERT INTO revisions VALUES (?, ?, ?, ?)", reversed(_REVISIONS)
                )
            self.schema: _Rows = tuple(db.execute(_CATALOG))

    def _difference(self) -> str | None:
        checks = [
            ("schema", _CATALOG, self.schema),
            ("members", "SELECT * FROM members ORDER BY branch, member_id", _MEMBERS),
            ("loans", "SELECT * FROM loans ORDER BY branch, loan_id", self.loans),
        ]
        if self.layout == _REVISED_LAYOUT:
            checks.append(
                (
                    "revisions",
                    "SELECT * FROM revisions ORDER BY branch, loan_id, seq",
                    _REVISIONS,
                )
            )
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True)) as db:
            for label, query, expected in checks:
                if difference := _rows_difference(
                    label, expected, tuple(db.execute(query))
                ):
                    return difference
        return None

    async def check(
        self, step: str, operation: Awaitable[object], *, expected: list[Notice] | bool
    ) -> None:
        failures: list[str] = []
        try:
            actual = await operation
        except Exception as exc:
            failures.append(f"application raised {type(exc).__name__}: {exc}")
        else:
            if not _same_result(actual, expected=expected):
                failures.append(
                    f"expected {expected!r}, got {actual!r} ({type(actual).__name__})"
                )
        try:
            if difference := self._difference():
                failures.append(difference)
        except (sqlite3.Error, OSError) as exc:
            failures.append(f"cannot inspect database: {type(exc).__name__}: {exc}")
        if failures:
            details = "; ".join(failures).replace(
                str(self.path.parent), "<temporary directory>"
            )
            msg = f"{step}: {details}"
            raise _MismatchError(msg)


async def _reports(app: Application, store: _Store) -> None:
    path, layout = store.path, store.layout
    notices = _ORIGINAL_NOTICES if layout == 1 else _REVISED_NOTICES
    await store.check(
        "first two overdue",
        app.overdue(path, layout, _BRANCH, 10, 2),
        expected=notices[:2],
    )
    await store.check(
        "all overdue", app.overdue(path, layout, _BRANCH, 10, 20), expected=notices
    )
    neighbor = [Notice(99, 2, "Case neighbor")]
    if layout == 1:
        neighbor.insert(0, Notice(1, 1, "Case neighbor"))
    await store.check(
        "case-neighbor branch",
        app.overdue(path, layout, _CASE_NEIGHBOR, 10, 20),
        expected=neighbor,
    )
    await store.check(
        "day zero cutoff", app.overdue(path, layout, _BRANCH, 0, 20), expected=[]
    )


async def _returns(app: Application, store: _Store) -> None:
    path, layout = store.path, store.layout
    report_args = (path, layout, _BRANCH, 10, 20)
    await store.check(
        "report before close",
        app.overdue(*report_args),
        expected=_ORIGINAL_NOTICES if layout == 1 else _REVISED_NOTICES,
    )
    store.loans = _AFTER_FIRST_SCAN
    await store.check(
        "close overdue loan", app.check_in(path, layout, _BRANCH, 1, 0), expected=True
    )
    notices = (
        _ORIGINAL_NOTICES[:-1]
        if layout == 1
        else [_REVISED_NOTICES[0], *_REVISED_NOTICES[2:]]
    )
    await store.check(
        "reread after close",
        app.overdue(*report_args),
        expected=notices,
    )
    await store.check(
        "duplicate scan", app.check_in(path, layout, _BRANCH, 1, 20), expected=False
    )
    await store.check(
        "scan returned loan", app.check_in(path, layout, _BRANCH, 6, 20), expected=False
    )
    await store.check(
        "scan absent loan", app.check_in(path, layout, _BRANCH, 99, 20), expected=False
    )
    store.loans = _AFTER_EARLY_SCAN
    await store.check(
        "close loan before due",
        app.check_in(path, layout, _BRANCH, 8, 3),
        expected=True,
    )
    later_notices = (
        [*notices, Notice(5, 10, "Alex")]
        if layout == 1
        else [*notices, Notice(4, 10, ""), Notice(2, 14, "Alex")]
    )
    await store.check(
        "reread at later day",
        app.overdue(path, layout, _BRANCH, 16, 20),
        expected=later_notices,
    )


async def _run_stage(
    stage: str,
    app: Application,
    layout: Layout,
    run: Callable[[Application, _Store], Awaitable[None]],
) -> StageResult:
    with TemporaryDirectory(prefix="snekql-evolution-") as directory:
        try:
            await run(app, _Store(Path(directory) / "library.sqlite", layout))
        except _MismatchError as exc:
            return StageResult(stage, str(exc))
    return StageResult(stage)


async def grade(app: Application) -> tuple[StageResult, ...]:
    """Grade an app offline with a fresh file-backed database for each stage.

    Return results in scenario order without printing. A failure stops that
    stage at the first incorrect step but does not stop the remaining stages.
    """
    return (
        await _run_stage("layout 1: overdue", app, 1, _reports),
        await _run_stage("layout 2: revisions", app, 2, _reports),
        await _run_stage("layout 1: returns", app, 1, _returns),
        await _run_stage("layout 2: returns", app, 2, _returns),
    )
