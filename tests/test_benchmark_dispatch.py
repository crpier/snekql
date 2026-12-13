"""Calibrate the public grader with intentionally incomplete or wrong applications."""

# Test doubles deliberately ignore arguments outside the behavior being calibrated.

import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from snektest import Param, assert_eq, assert_in, test

from benchmarks.dispatch.contract import Application, Cursor, Event, Leader, Ticket
from benchmarks.dispatch.grade import grade


class _Stub:
    async def queue(
        self,
        path: Path,
        depot: str,
        excluded: tuple[str | None, ...],
        after: Cursor | None,
        limit: int,
    ) -> list[Ticket]:
        del path, depot, excluded, after, limit
        return []

    async def history(self, path: Path, depot: str, job_id: int) -> list[Event]:
        del path, depot, job_id
        return []

    async def leaders(self, path: Path, depot: str, limit: int) -> list[Leader]:
        del path, depot, limit
        return []

    async def claim(self, path: Path, depot: str, job_id: int, token: str) -> bool:
        del path, depot, job_id, token
        return False


async def _failures(app: Application) -> dict[str, str | None]:
    return {result.name: result.failure for result in await grade(app)}


class _WrongQueue(_Stub):
    async def queue(
        self,
        path: Path,
        depot: str,
        excluded: tuple[str | None, ...],
        after: Cursor | None,
        limit: int,
    ) -> list[Ticket]:
        del path, depot
        if excluded:
            # Simulate NOT IN without special handling for NULL.
            if None in excluded:
                return []
            return [Ticket(2, "keep", -2), Ticket(3, None, -2), Ticket(5, "Cut's", 0)]
        match after:
            case Cursor(-2, 3):
                return [Ticket(4, "cut's", -2), Ticket(5, "Cut's", 0)]
            case Cursor(4, 7):
                return [Ticket(8, "", None), Ticket(9, "plain", None)]
            case Cursor(0, 4):
                # Incorrectly require a current row with exactly this key.
                return []
            case _:
                return [Ticket(2, "keep", -2), Ticket(3, None, -2)][:limit]


@test(mark="medium")
async def test_queue_distinguishes_null_filters_and_cursor_boundaries() -> None:
    failures = await _failures(_WrongQueue())
    assert_in("call 2:", failures["queue_exclusions"] or "")
    assert_in("call 4:", failures["queue_seek_boundary"] or "")
    assert_in("Ticket(job_id=5", failures["queue_stale_cursor"] or "")


class _WrongHistory(_Stub):
    def __init__(self, variant: str) -> None:
        self.variant = variant

    async def history(self, path: Path, depot: str, job_id: int) -> list[Event]:
        keys = [
            key for key in ("depot", "job_id", "seq", "reader") if key != self.variant
        ]
        join = "JOIN" if self.variant == "inner" else "LEFT JOIN"
        on = " AND ".join(f"e.{key} = s.{key}" for key in keys)
        with closing(sqlite3.connect(path)) as db:
            return [
                Event(event_id, score)
                for event_id, score in db.execute(
                    f"SELECT e.event_id, s.score FROM events e {join} scans s ON {on} "
                    "WHERE e.depot = ? AND e.job_id = ? ORDER BY e.event_id",
                    (depot, job_id),
                )
            ]


@test(
    [Param(value=key, name=key) for key in ("depot", "job_id", "seq", "reader")],
    mark="medium",
)
async def test_every_scan_key_component_matters(omitted: str) -> None:
    failure = (await _failures(_WrongHistory(omitted)))["history_composite_join"]
    assert_in("call 1:", failure or "")


@test(mark="medium")
async def test_missing_scans_do_not_remove_events() -> None:
    failures = await _failures(_WrongHistory("inner"))
    assert failures["history_composite_join"] is None
    assert_in("score=None", failures["history_keeps_misses"] or "")


class _EventList(list[Event]):
    pass


class _HistoryTampering(_WrongHistory):
    async def history(self, path: Path, depot: str, job_id: int) -> list[Event]:
        rows = await _WrongHistory("inner").history(path, depot, job_id)
        match self.variant:
            case "list_subclass":
                return _EventList(rows)
            case "bool_score":
                return [
                    Event(row.event_id, False if row.score == 0 else row.score)
                    for row in rows
                ]
            case "schema":
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("CREATE INDEX forbidden_index ON jobs(route)")
            case "unrelated_row":
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("UPDATE jobs SET due = 50 WHERE depot <> ?", (depot,))
        return rows


@test(
    [
        Param(value=("list_subclass", "(_EventList)"), name="list_subclass"),
        Param(value=("bool_score", "expected exact types"), name="bool_score"),
        Param(value=("schema", "committed schema"), name="schema"),
        Param(value=("unrelated_row", "committed jobs"), name="unrelated_row"),
    ],
    mark="medium",
)
async def test_correct_read_values_are_not_enough(variant: tuple[str, str]) -> None:
    mode, diagnostic = variant
    failure = (await _failures(_HistoryTampering(mode)))["history_composite_join"]
    assert_in(diagnostic, failure or "")


class _WrongLeaders(_Stub):
    def __init__(self, variant: str) -> None:
        self.variant = variant

    async def leaders(self, path: Path, depot: str, limit: int) -> list[Leader]:
        del path, depot
        winners = [
            Leader(4, 11),
            Leader(5, 11),
            Leader(7, 8),
            Leader(3, 0),
            Leader(2, -3),
        ]
        if self.variant == "max_score":
            return [Leader(2, 100), *winners[:-1]][:limit]
        if self.variant == "wrong_reader":
            return [Leader(2, 90), *winners[:-1]][:limit]
        if self.variant == "early_limit" and limit <= 2:
            return [Leader(2, -3)]
        return winners[:limit]


@test(
    [Param(value=variant, name=variant) for variant in ("max_score", "wrong_reader")],
    mark="medium",
)
async def test_leaders_use_latest_sequence_then_binary_reader(variant: str) -> None:
    failure = (await _failures(_WrongLeaders(variant)))["leaders_latest_scan"]
    assert_in("Leader(job_id=2, score=-3)", failure or "")


@test(mark="medium")
async def test_leaders_limit_is_after_deduplication_and_ranking() -> None:
    failures = await _failures(_WrongLeaders("early_limit"))
    assert failures["leaders_latest_scan"] is None
    assert_in("Leader(job_id=5, score=11)", failures["leaders_rank_before_limit"] or "")


class _WrongClaim(_Stub):
    def __init__(self, variant: str) -> None:
        self.variant = variant

    async def claim(self, path: Path, depot: str, job_id: int, token: str) -> bool:
        with closing(sqlite3.connect(path)) as db, db:
            if self.variant == "only_lease":
                db.execute(
                    "INSERT INTO leases VALUES (?, ?, ?)", (depot, job_id, token)
                )
                return True
            db.execute(
                "UPDATE capacity SET free = free - 1 WHERE depot = ?", ("hub's",)
            )
            return self.variant == "only_capacity"


@test(
    [
        Param(value=("only_lease", "capacity"), name="only_lease"),
        Param(value=("only_capacity", "leases"), name="only_capacity"),
    ],
    mark="medium",
)
async def test_success_must_commit_both_lease_and_capacity(
    variant: tuple[str, str],
) -> None:
    mode, table = variant
    failure = (await _failures(_WrongClaim(mode)))["claim_commits"]
    assert_in(f"committed {table}", failure or "")


@test(mark="medium")
async def test_each_decline_must_leave_even_other_depots_unchanged() -> None:
    no_op = await _failures(_Stub())
    changed = await _failures(_WrongClaim("decline_after_spending"))
    for case in (
        "claim_missing_job",
        "claim_no_capacity",
        "claim_already_leased",
        "claim_token_reused",
    ):
        assert no_op[case] is None
        assert_in("committed capacity", changed[case] or "")


class _TriggerControl(_Stub):
    """Only handles the worked trigger example, not the general Application contract."""

    def __init__(self, variant: str) -> None:
        self.variant = variant
        self.storage_errors: list[str] = []

    async def claim(self, path: Path, depot: str, job_id: int, token: str) -> bool:
        if self.variant == "always_raises":
            msg = "not implemented"
            raise NotImplementedError(msg)
        if (depot, job_id, token) != ("hub's", 2, "courier's"):
            return False
        try:
            with closing(sqlite3.connect(path)) as db, db:
                db.execute(
                    "UPDATE capacity SET free = free - 1 WHERE depot = ?", (depot,)
                )
                if self.variant == "partial_commit":
                    db.commit()
                db.execute(
                    "INSERT INTO leases VALUES (?, ?, ?)", (depot, job_id, token)
                )
        except sqlite3.IntegrityError as exc:
            self.storage_errors.append(str(exc))
            if self.variant == "swallows":
                return False
            raise
        return True


@test(mark="medium")
async def test_real_trigger_rollback_and_retry_can_pass() -> None:
    app = _TriggerControl("transactional")
    failures = await _failures(app)
    assert_eq(app.storage_errors, ["lease refused"])
    assert_eq(failures["claim_trigger_rollback_recovery"], None)


@test(
    [
        Param(value=("partial_commit", "committed capacity"), name="partial_commit"),
        Param(value=("swallows", "expected a storage exception"), name="swallows"),
        Param(
            value=("always_raises", "NotImplementedError: not implemented"),
            name="always_raises",
        ),
    ],
    mark="medium",
)
async def test_trigger_case_rejects_bad_failure_or_recovery(
    variant: tuple[str, str],
) -> None:
    mode, diagnostic = variant
    failure = (await _failures(_TriggerControl(mode)))[
        "claim_trigger_rollback_recovery"
    ] or ""
    assert_in(diagnostic, failure)
    assert failure.startswith("call 2:" if mode == "always_raises" else "call 1:")


@test(mark="slow")
def test_cli_compares_both_integrated_applications() -> None:
    run = subprocess.run(
        [sys.executable, "-X", "context_aware_warnings=1", "-m", "benchmarks.dispatch"],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert_eq(run.returncode, 0, msg=run.stdout + run.stderr)
    cases = (
        "queue_exclusions",
        "queue_seek_boundary",
        "queue_stale_cursor",
        "history_composite_join",
        "history_keeps_misses",
        "leaders_latest_scan",
        "leaders_rank_before_limit",
        "claim_commits",
        "reads_after_claim",
        "claim_missing_job",
        "claim_no_capacity",
        "claim_already_leased",
        "claim_token_reused",
        "claim_trigger_rollback_recovery",
    )
    lines = run.stdout.splitlines()
    for module in ("snekql_app", "sqlalchemy_app"):
        assert_eq(
            sorted(line for line in lines if line.startswith(f"{module}: ")),
            sorted(f"{module}: PASS {case}" for case in cases),
        )
