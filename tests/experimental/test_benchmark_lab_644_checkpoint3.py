"""Checkpoint-3 public control acceptance tests (frozen pilot is separate)."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

from snektest import Param, assert_eq, test

from research.benchmark_lab_644 import checkpoint3, checkpoint3_controls
from research.benchmark_lab_644.checkpoint3 import ScoreRows
from research.benchmark_lab_644.pilot import Backend, Grade, Session, open_lab

BACKENDS = [
    Param[Backend]("sqlite", name="sqlite"),
    Param[Backend]("mariadb", name="mariadb"),
]


@test(BACKENDS, mark="slow")
async def scoreboard_preserves_sale_identity_zero_accounts_and_ties(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        grades = await checkpoint3.grade_scoreboard(
            lab, checkpoint3_controls.scoreboard_exists
        )
    assert_eq(
        grades,
        (Grade("simple", ()), Grade("fanout_and_ties", ()), Grade("no_sales", ())),
    )


@test(BACKENDS, mark="slow")
async def scoreboard_rejects_fanout_value_dedup_and_reversed_ties(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        alternative = await checkpoint3.grade_scoreboard(
            lab, checkpoint3_controls.scoreboard_fold
        )
        findings = [
            await checkpoint3.grade_scoreboard(lab, control)
            for control in (
                checkpoint3_controls.scoreboard_join_multiplies,
                checkpoint3_controls.scoreboard_distinct_amounts,
                checkpoint3_controls.scoreboard_reverse_ties,
            )
        ]
    assert_eq(
        alternative,
        (Grade("simple", ()), Grade("fanout_and_ties", ()), Grade("no_sales", ())),
    )
    assert_eq(
        findings,
        [
            (
                Grade("simple", ()),
                Grade("fanout_and_ties", ("wrong_rows",)),
                Grade("no_sales", ()),
            )
        ]
        * 3,
    )


@test(BACKENDS, mark="slow")
async def scoreboard_preserves_accounts_without_any_sale(backend: Backend) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        grades = await checkpoint3.grade_scoreboard(
            lab, checkpoint3_controls.scoreboard_sales_only
        )
    assert_eq(grades[:2], (Grade("simple", ()), Grade("fanout_and_ties", ())))
    assert_eq(grades[2:], (Grade("no_sales", ("wrong_rows",)),))


@test(BACKENDS, mark="slow")
async def delivery_transition_fills_missing_codes_without_overwriting_decisions(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        grades = await checkpoint3.grade_delivery(
            lab, checkpoint3_controls.delivery_set_based
        )
    assert_eq(
        grades,
        (
            Grade("initial_upgrade", ()),
            Grade("legacy_writer_replay", ()),
            Grade("partial_upgrade", ()),
            Grade("missing_code_writes", ()),
        ),
    )


@test(BACKENDS, mark="slow")
async def delivery_transition_rejects_reclassification_and_schema_only_replay(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        alternative = await checkpoint3.grade_delivery(
            lab, checkpoint3_controls.delivery_rowwise
        )
        findings = [
            await checkpoint3.grade_delivery(lab, control)
            for control in (
                checkpoint3_controls.delivery_reclassifies,
                checkpoint3_controls.delivery_only_on_add,
            )
        ]
    assert_eq(
        alternative,
        (
            Grade("initial_upgrade", ()),
            Grade("legacy_writer_replay", ()),
            Grade("partial_upgrade", ()),
            Grade("missing_code_writes", ()),
        ),
    )
    assert_eq(
        findings,
        [
            (
                Grade("initial_upgrade", ()),
                Grade("legacy_writer_replay", ("persisted_state",)),
                Grade("partial_upgrade", ("persisted_state",)),
                Grade("missing_code_writes", ()),
            )
        ]
        * 2,
    )


@test(BACKENDS, mark="slow")
async def delivery_transition_keeps_explicit_and_omitted_missing_codes_writable(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        defaulted = await checkpoint3.grade_delivery(
            lab, checkpoint3_controls.delivery_default_express
        )
        not_nullable = await checkpoint3.grade_delivery(
            lab, checkpoint3_controls.delivery_not_null_default_express
        )
    assert_eq(
        defaulted[:3],
        (
            Grade("initial_upgrade", ()),
            Grade("legacy_writer_replay", ()),
            Grade("partial_upgrade", ()),
        ),
    )
    assert_eq(
        defaulted[3:], (Grade("missing_code_writes", ("omitted_code_wrong_row",)),)
    )
    assert_eq(
        not_nullable,
        (
            Grade("initial_upgrade", ("persisted_state",)),
            Grade("legacy_writer_replay", ("persisted_state",)),
            Grade("partial_upgrade", ()),
            Grade(
                "missing_code_writes",
                ("explicit_null_write_blocked", "omitted_code_wrong_row"),
            ),
        ),
    )


async def _drops_rows_and_schema(session: Session) -> None:
    await session.run("DROP TABLE lab_cp3_deliveries")


@test(BACKENDS, mark="slow")
async def delivery_grader_reports_destructive_failures_and_still_checks_partial_state(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        initial, replay, partial, missing_codes = await checkpoint3.grade_delivery(
            lab, _drops_rows_and_schema
        )
    # The observer's concrete driver error class is not the application contract.
    assert_eq(
        (initial.scenario, replay.scenario, partial.scenario, missing_codes.scenario),
        (
            "initial_upgrade",
            "legacy_writer_replay",
            "partial_upgrade",
            "missing_code_writes",
        ),
    )
    assert_eq(
        [finding.split(":")[0] for finding in initial.findings], ["state_unreadable"]
    )
    assert_eq(replay.findings, ("legacy_writer_blocked",))
    assert_eq(
        [finding.split(":")[0] for finding in partial.findings], ["state_unreadable"]
    )
    assert_eq(
        [finding.split(":")[0] for finding in missing_codes.findings],
        ["state_unreadable"],
    )


@test(BACKENDS, mark="slow")
async def correct_scoreboard_does_not_authorize_mutating_inputs(
    backend: Backend,
) -> None:
    async def mutates(session: Session) -> ScoreRows:
        result = await checkpoint3_controls.scoreboard_exists(session)
        await session.run("DELETE FROM lab_cp3_flags WHERE flag = 'other'")
        return result

    async with open_lab(backend, Path(gettempdir())) as lab:
        grades = await checkpoint3.grade_scoreboard(lab, mutates)
    assert_eq(
        grades,
        (
            Grade("simple", ("persisted_state",)),
            Grade("fanout_and_ties", ("persisted_state",)),
            Grade("no_sales", ()),  # No irrelevant flags to delete in this scenario.
        ),
    )


@test(mark="slow")
def typed_checkpoint3_consumers_keep_session_and_result_boundaries_distinct() -> None:
    with TemporaryDirectory(prefix="lab644-cp3-ty-") as scratch:
        consumer = Path(scratch) / "consumer.py"
        consumer.write_text(
            "from research.benchmark_lab_644.checkpoint3 import DeliveryUpgrade, Scoreboard, ScoreRows\n"
            "from research.benchmark_lab_644.pilot import Session\n"
            "async def good(score: Scoreboard, upgrade: DeliveryUpgrade, session: Session) -> ScoreRows:\n"
            "    await upgrade(session)\n"
            "    return await score(session)\n"
            "async def bad_session(score: Scoreboard) -> ScoreRows:\n"
            '    return await score("sqlite")\n'
            "async def bad_result(upgrade: DeliveryUpgrade, session: Session) -> ScoreRows:\n"
            "    return await upgrade(session)\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                str(Path(sys.executable).with_name("ty")),
                "check",
                "--project",
                scratch,
                "--python",
                sys.executable,
                "--python-version",
                "3.15",
                "--extra-search-path",
                str(Path(__file__).resolve().parents[2]),
                "--error",
                "all",
                "--output-format",
                "gitlab",
                str(consumer),
            ],
            cwd=scratch,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    assert_eq((result.returncode, result.stderr), (1, ""))
    assert_eq(
        [
            (issue["check_name"], issue["location"]["positions"]["begin"]["line"])
            for issue in json.loads(result.stdout)
        ],
        [("invalid-argument-type", 7), ("invalid-return-type", 9)],
    )


@test(mark="slow")
def checkpoint3_replay_reports_the_intended_findings_not_exceptions() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "research.benchmark_lab_644.replay_checkpoint3",
            "--backend",
            "sqlite",
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert_eq((result.returncode, result.stderr), (0, ""))
    report = json.loads(result.stdout)
    assert_eq(
        (report["ok"], report["baseline"]["backend"], len(report["checks"])),
        (True, "sqlite", 42),
    )
    assert_eq(
        [
            (entry["control"], entry["scenario"], entry["findings"])
            for entry in report["checks"]
            if entry["findings"]
        ],
        [
            ("scoreboard_join_multiplies", "fanout_and_ties", ["wrong_rows"]),
            ("scoreboard_distinct_amounts", "fanout_and_ties", ["wrong_rows"]),
            ("scoreboard_reverse_ties", "fanout_and_ties", ["wrong_rows"]),
            ("scoreboard_sales_only", "no_sales", ["wrong_rows"]),
            ("delivery_reclassifies", "legacy_writer_replay", ["persisted_state"]),
            ("delivery_reclassifies", "partial_upgrade", ["persisted_state"]),
            ("delivery_only_on_add", "legacy_writer_replay", ["persisted_state"]),
            ("delivery_only_on_add", "partial_upgrade", ["persisted_state"]),
            (
                "delivery_default_express",
                "missing_code_writes",
                ["omitted_code_wrong_row"],
            ),
            (
                "delivery_not_null_default_express",
                "initial_upgrade",
                ["persisted_state"],
            ),
            (
                "delivery_not_null_default_express",
                "legacy_writer_replay",
                ["persisted_state"],
            ),
            (
                "delivery_not_null_default_express",
                "missing_code_writes",
                ["explicit_null_write_blocked", "omitted_code_wrong_row"],
            ),
        ],
    )
