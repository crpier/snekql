import sqlite3
import sys
from contextlib import closing
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory

from anyio import run_process
from snektest import assert_eq, assert_in, test

from benchmarks.evolution import sqlalchemy_app
from benchmarks.evolution.contract import Layout, Notice
from benchmarks.evolution.grade import grade


class _Baseline:
    overdue = staticmethod(sqlalchemy_app.overdue)
    check_in = staticmethod(sqlalchemy_app.check_in)


class _DeletesAnonymousLoan(_Baseline):
    async def overdue(
        self, path: Path, layout: Layout, branch: str, today: int, limit: int
    ) -> list[Notice]:
        notices = await sqlalchemy_app.overdue(path, layout, branch, today, limit)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DELETE FROM loans WHERE member_id IS NULL")
        return notices


@test(mark="medium")
async def grade_rejects_a_correct_report_that_deletes_an_anonymous_loan() -> None:
    result = (await grade(_DeletesAnonymousLoan()))[0]

    assert result.failure is not None
    assert_in("first two overdue: loans", result.failure)
    assert_in("3, None, 2, None", result.failure)


class _OmitsAnonymousNotices(_Baseline):
    async def overdue(
        self, path: Path, layout: Layout, branch: str, today: int, limit: int
    ) -> list[Notice]:
        notices = await sqlalchemy_app.overdue(path, layout, branch, today, limit)
        return [notice for notice in notices if notice.member_name is not None]


@test(mark="medium")
async def grade_rejects_losing_anonymous_notices_past_the_page_boundary() -> None:
    result = (await grade(_OmitsAnonymousNotices()))[0]

    assert result.failure is not None
    assert_in("all overdue: expected", result.failure)
    assert_in("Notice(loan_id=3, due_day=2, member_name=None)", result.failure)


class _UsesMaximumDue(_Baseline):
    async def overdue(
        self, path: Path, layout: Layout, branch: str, today: int, limit: int
    ) -> list[Notice]:
        if layout == 1:
            return await sqlalchemy_app.overdue(path, layout, branch, today, limit)
        # Promote the maximum date in a private copy to simulate choosing it as latest.
        with TemporaryDirectory() as directory:
            copy = Path(directory) / "max-due.sqlite"
            with (
                closing(sqlite3.connect(path)) as source,
                closing(sqlite3.connect(copy)) as db,
                db,
            ):
                source.backup(db)
                db.execute("""
                    UPDATE revisions AS r SET seq = seq + 1000
                    WHERE due_day = (
                        SELECT MAX(due_day) FROM revisions
                        WHERE branch = r.branch AND loan_id = r.loan_id
                    )
                    """)
            return await sqlalchemy_app.overdue(copy, layout, branch, today, limit)


@test(mark="medium")
async def grade_rejects_maximum_due_instead_of_latest_revision() -> None:
    reports = {
        result.stage: result.failure for result in await grade(_UsesMaximumDue())
    }

    assert_eq(reports["layout 1: overdue"], None)
    failure = reports.get("layout 2: revisions")
    assert failure is not None
    assert_in("first two overdue: expected", failure)
    assert_in("Notice(loan_id=1, due_day=2, member_name='Alex')", failure)


class _AlsoClosesOtherBranches(_Baseline):
    async def check_in(
        self, path: Path, layout: Layout, branch: str, loan_id: int, day: int
    ) -> bool:
        closed = await sqlalchemy_app.check_in(path, layout, branch, loan_id, day)
        if closed:
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(
                    "UPDATE loans SET returned_day = ? WHERE branch <> ? AND loan_id = ?",
                    (day, branch, loan_id),
                )
        return closed


@test(mark="medium")
async def grade_rejects_a_successful_scan_that_also_closes_other_branches() -> None:
    reports = {
        result.stage: result.failure
        for result in await grade(_AlsoClosesOtherBranches())
    }

    for stage in ("layout 1: returns", "layout 2: returns"):
        failure = reports.get(stage)
        assert failure is not None
        assert_in("close overdue loan: loans", failure)
        assert_in('"O\'Reillyxy", 1, 1, 1, 0', failure)


class _OverwritesReturnDay(_Baseline):
    async def check_in(
        self, path: Path, layout: Layout, branch: str, loan_id: int, day: int
    ) -> bool:
        closed = await sqlalchemy_app.check_in(path, layout, branch, loan_id, day)
        if not closed:
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(
                    "UPDATE loans SET returned_day = ? WHERE branch = ? AND loan_id = ?",
                    (day, branch, loan_id),
                )
        return closed


@test(mark="medium")
async def grade_rejects_a_false_duplicate_scan_that_overwrites_the_return_day() -> None:
    reports = {
        result.stage: result.failure for result in await grade(_OverwritesReturnDay())
    }

    for stage in ("layout 1: returns", "layout 2: returns"):
        failure = reports.get(stage)
        assert failure is not None
        assert_in("duplicate scan: loans row 1", failure)
        assert_in("1, 1, 8, 0", failure)
        assert_in("1, 1, 8, 20", failure)


class _OnlyReturnsRevisedLoans(_Baseline):
    async def check_in(
        self, path: Path, layout: Layout, branch: str, loan_id: int, day: int
    ) -> bool:
        if layout == 2:
            with closing(sqlite3.connect(path)) as db:
                revision = db.execute(
                    "SELECT 1 FROM revisions WHERE branch = ? AND loan_id = ?",
                    (branch, loan_id),
                ).fetchone()
            if revision is None:
                return False
        return await sqlalchemy_app.check_in(path, layout, branch, loan_id, day)


@test(mark="medium")
async def grade_rejects_scans_that_cannot_close_a_loan_without_revisions() -> None:
    reports = {
        result.stage: result.failure
        for result in await grade(_OnlyReturnsRevisedLoans())
    }

    assert_eq(reports["layout 1: returns"], None)
    failure = reports["layout 2: returns"]
    assert failure is not None
    assert_in("close loan before due: expected True, got False", failure)


class _CachesBranch(_Baseline):
    def __init__(self) -> None:
        self.branches: dict[Path, str] = {}

    async def overdue(
        self, path: Path, layout: Layout, branch: str, today: int, limit: int
    ) -> list[Notice]:
        return await sqlalchemy_app.overdue(
            path, layout, self.branches.setdefault(path, branch), today, limit
        )


@test(mark="medium")
async def grade_rejects_reusing_the_previous_branch_on_the_same_database() -> None:
    reports = {result.stage: result.failure for result in await grade(_CachesBranch())}

    for stage in ("layout 1: overdue", "layout 2: revisions"):
        failure = reports[stage]
        assert failure is not None
        assert_in("case-neighbor branch: expected", failure)
        assert_in("member_name='Case neighbor'", failure)


class _CachesToday(_Baseline):
    def __init__(self) -> None:
        self.days: dict[Path, int] = {}

    async def overdue(
        self, path: Path, layout: Layout, branch: str, today: int, limit: int
    ) -> list[Notice]:
        return await sqlalchemy_app.overdue(
            path, layout, branch, self.days.setdefault(path, today), limit
        )


@test(mark="medium")
async def grade_rejects_reusing_the_previous_cutoff_instead_of_day_zero() -> None:
    reports = {result.stage: result.failure for result in await grade(_CachesToday())}

    for stage in ("layout 1: overdue", "layout 2: revisions"):
        failure = reports[stage]
        assert failure is not None
        assert_in("day zero cutoff: expected []", failure)


class _CachesOverdueNotices(_Baseline):
    def __init__(self) -> None:
        self.notices: dict[tuple[Path, Layout, str, int, int], list[Notice]] = {}

    async def overdue(
        self, path: Path, layout: Layout, branch: str, today: int, limit: int
    ) -> list[Notice]:
        key = (path, layout, branch, today, limit)
        if key not in self.notices:
            self.notices[key] = await sqlalchemy_app.overdue(*key)
        return self.notices[key]


@test(mark="medium")
async def grade_rejects_reusing_cached_notices_after_a_return() -> None:
    reports = {
        result.stage: result.failure for result in await grade(_CachesOverdueNotices())
    }

    assert_eq(reports["layout 1: overdue"], None)
    assert_eq(reports["layout 2: revisions"], None)
    for stage in ("layout 1: returns", "layout 2: returns"):
        failure = reports[stage]
        assert failure is not None, f"{stage} accepted a stale overdue list"
        assert_in("reread after close: expected", failure)


class _AddsIndexAfterReturn(_Baseline):
    async def overdue(
        self, path: Path, layout: Layout, branch: str, today: int, limit: int
    ) -> list[Notice]:
        notices = await sqlalchemy_app.overdue(path, layout, branch, today, limit)
        with closing(sqlite3.connect(path)) as db, db:
            if db.execute("SELECT 1 FROM loans WHERE returned_day = 3").fetchone():
                db.execute("CREATE INDEX due_report ON loans (due_day)")
        return notices


@test(mark="medium")
async def grade_detects_schema_changes_even_on_the_final_reread() -> None:
    reports = {
        result.stage: result.failure for result in await grade(_AddsIndexAfterReturn())
    }

    for stage in ("layout 1: returns", "layout 2: returns"):
        failure = reports[stage]
        assert failure is not None
        assert_in("reread at later day: schema", failure)
        assert_in("due_report", failure)


@test(mark="slow")
async def cli_replays_all_stages_for_both_built_in_applications() -> None:
    result = await run_process(
        [sys.executable, "-m", "benchmarks.evolution"],
        check=False,
        env={**environ, "PYTHON_CONTEXT_AWARE_WARNINGS": "1"},
    )

    assert_eq((result.returncode, result.stderr.decode()), (0, ""))
    stages = [
        "  PASS layout 1: overdue",
        "  PASS layout 2: revisions",
        "  PASS layout 1: returns",
        "  PASS layout 2: returns",
    ]
    assert_eq(
        result.stdout.decode().splitlines(),
        ["snekql_app", *stages, "sqlalchemy_app", *stages],
    )


@test(mark="slow")
async def cli_exits_nonzero_on_failure_and_still_grades_the_other_app() -> None:
    result = await run_process(
        [
            sys.executable,
            "-c",
            """
from runpy import run_module
from benchmarks.evolution import snekql_app
from tests.test_benchmark_evolution import _OmitsAnonymousNotices

snekql_app.overdue = _OmitsAnonymousNotices().overdue
run_module("benchmarks.evolution", run_name="__main__")
""",
        ],
        check=False,
        env={**environ, "PYTHON_CONTEXT_AWARE_WARNINGS": "1"},
    )

    assert_eq((result.returncode, result.stderr.decode()), (1, ""))
    output = result.stdout.decode()
    assert_in("  FAIL layout 1: overdue\n    all overdue: expected", output)
    assert_in("sqlalchemy_app\n  PASS layout 1: overdue", output)
