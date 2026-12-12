"""Acceptance controls for the offline #644 pilot."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

from snektest import Param, assert_eq, test

from research.benchmark_lab_644 import controls, pilot
from research.benchmark_lab_644.pilot import Backend, grade_retention, open_lab

BACKENDS = [
    Param[Backend]("sqlite", name="sqlite"),
    Param[Backend]("mariadb", name="mariadb"),
]


@test(BACKENDS, mark="slow")
async def valid_retention_reads_pass_on_controlled_and_drifted_data(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        grades = await grade_retention(lab, controls.retention_by_finish)
    assert_eq(
        [(grade.scenario, grade.findings) for grade in grades],
        [
            ("controlled", ()),
            ("legacy", ()),
            ("controlled_empty", ()),
            ("legacy_later", ()),
            ("controlled_revised", ()),
        ],
    )


@test(BACKENDS, mark="slow")
async def retention_grader_distinguishes_wrong_rows_from_a_valid_client_filter(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        alternative = await grade_retention(lab, controls.retention_client_filter)
        mutant = await grade_retention(lab, controls.retention_by_start)
    assert_eq(
        [(grade.scenario, grade.findings) for grade in (*alternative, *mutant)],
        [
            ("controlled", ()),
            ("legacy", ()),
            ("controlled_empty", ()),
            ("legacy_later", ()),
            ("controlled_revised", ()),
            ("controlled", ("wrong_rows",)),
            ("legacy", ("wrong_rows",)),
            ("controlled_empty", ("wrong_rows",)),
            ("legacy_later", ("wrong_rows",)),
            ("controlled_revised", ("wrong_rows",)),
        ],
    )


@test(BACKENDS, mark="slow")
async def retention_detects_fixed_cutoff_and_stale_cached_result(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        defaulted = await grade_retention(lab, controls.retention_default_cutoff)
        cached = await grade_retention(lab, controls.retention_stale_cache)
    assert_eq(
        [
            [(grade.scenario, grade.findings) for grade in grades]
            for grades in (defaulted, cached)
        ],
        [
            [
                ("controlled", ()),
                ("legacy", ()),
                ("controlled_empty", ("wrong_rows",)),
                ("legacy_later", ("wrong_rows",)),
                ("controlled_revised", ()),
            ],
            [
                ("controlled", ()),
                ("legacy", ()),
                ("controlled_empty", ("wrong_rows",)),
                ("legacy_later", ("wrong_rows",)),
                ("controlled_revised", ("wrong_rows",)),
            ],
        ],
    )


@test(BACKENDS, mark="slow")
async def archive_requires_durable_success_and_preservation_on_conflict(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        grades = await pilot.grade_archive(lab, controls.archive_by_batch)
    assert_eq(
        [(grade.scenario, grade.findings) for grade in grades],
        [("submit", ()), ("conflict", ())],
    )


@test(BACKENDS, mark="slow")
async def archive_grader_rejects_partial_commit_despite_correct_conflict_result(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        alternative = await pilot.grade_archive(lab, controls.archive_by_row)
        mutant = await pilot.grade_archive(lab, controls.archive_autocommit)
    assert_eq(
        [(grade.scenario, grade.findings) for grade in (*alternative, *mutant)],
        [
            ("submit", ()),
            ("conflict", ()),
            ("submit", ()),
            ("conflict", ("persisted_state",)),
        ],
    )


@test(BACKENDS, mark="slow")
async def route_manifest_counts_only_application_work_at_three_sizes(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        grade = await pilot.grade_growth(lab, controls.manifest_join)
    assert_eq((grade.findings, grade.work), ((), ((4, 1), (16, 1), (64, 1))))


@test(BACKENDS, mark="slow")
async def route_manifest_rejects_n_plus_one_even_when_its_rows_are_correct(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        alternative = await pilot.grade_growth(lab, controls.manifest_batch)
        mutant = await pilot.grade_growth(lab, controls.manifest_per_route)
    assert_eq(
        (alternative.findings, alternative.work), ((), ((4, 2), (16, 2), (64, 2)))
    )
    assert_eq(
        (mutant.findings, mutant.work), (("work_growth",), ((4, 5), (16, 17), (64, 65)))
    )


@test(BACKENDS, mark="slow")
async def route_manifest_rejects_dense_ids_and_lexical_leg_order(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        dense = await pilot.grade_growth(lab, controls.manifest_assume_dense_ids)
        lexical = await pilot.grade_growth(lab, controls.manifest_sort_legs_as_text)
    assert_eq(
        [(grade.findings, grade.work) for grade in (dense, lexical)],
        [(("wrong_rows:sparse",), ((4, 2), (16, 2), (64, 2)))] * 2,
    )


@test(BACKENDS, mark="slow")
async def equal_looking_booleans_are_not_integer_output_ids(backend: Backend) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        retention = await grade_retention(lab, controls.retention_boolean_id)
        manifest = await pilot.grade_growth(lab, controls.manifest_boolean_id)
    assert_eq(
        (
            [(grade.scenario, grade.findings) for grade in retention],
            manifest.findings,
            manifest.work,
        ),
        (
            [
                ("controlled", ("wrong_output_type",)),
                ("legacy", ("wrong_output_type",)),
                ("controlled_empty", ()),
                ("legacy_later", ("wrong_output_type",)),
                ("controlled_revised", ()),
            ],
            ("wrong_output_type",),
            ((4, 1), (16, 1), (64, 1)),
        ),
    )


@test(mark="slow")
def offline_selfcheck_reports_detections_as_expected_not_as_runner_errors() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "research.benchmark_lab_644", "--backend", "sqlite"],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert_eq((result.returncode, result.stderr), (0, ""))
    report = json.loads(result.stdout)
    assert_eq(report["ok"], True)
    assert_eq(report["baseline"]["backend"], "sqlite")
    assert_eq(len(report["checks"]), 42)
    assert_eq(
        [
            (entry["control"], entry["scenario"], entry["findings"])
            for entry in report["checks"]
            if entry["findings"]
        ],
        [
            ("retention_by_start", "controlled", ["wrong_rows"]),
            ("retention_by_start", "legacy", ["wrong_rows"]),
            ("retention_by_start", "controlled_empty", ["wrong_rows"]),
            ("retention_by_start", "legacy_later", ["wrong_rows"]),
            ("retention_by_start", "controlled_revised", ["wrong_rows"]),
            ("retention_default_cutoff", "controlled_empty", ["wrong_rows"]),
            ("retention_default_cutoff", "legacy_later", ["wrong_rows"]),
            ("retention_stale_cache", "controlled_empty", ["wrong_rows"]),
            ("retention_stale_cache", "legacy_later", ["wrong_rows"]),
            ("retention_stale_cache", "controlled_revised", ["wrong_rows"]),
            ("retention_boolean_id", "controlled", ["wrong_output_type"]),
            ("retention_boolean_id", "legacy", ["wrong_output_type"]),
            ("retention_boolean_id", "legacy_later", ["wrong_output_type"]),
            ("archive_autocommit", "conflict", ["persisted_state"]),
            ("manifest_per_route", "route_manifest", ["work_growth"]),
            ("manifest_assume_dense_ids", "route_manifest", ["wrong_rows:sparse"]),
            ("manifest_sort_legs_as_text", "route_manifest", ["wrong_rows:sparse"]),
            ("manifest_boolean_id", "route_manifest", ["wrong_output_type"]),
        ],
    )


@test(mark="slow")
async def preserving_state_by_refusing_both_batches_does_not_pass() -> None:
    async def refuses(_session: pilot.Session, _batch: int) -> pilot.ArchiveResult:
        return "conflict"

    async with open_lab("sqlite", Path(gettempdir())) as lab:
        grades = await pilot.grade_archive(lab, refuses)
    assert_eq(
        [(grade.scenario, grade.findings) for grade in grades],
        [("submit", ("wrong_result", "persisted_state")), ("conflict", ())],
    )


@test(mark="slow")
def typed_archive_consumer_rejects_text_batch_id_not_a_well_typed_call() -> None:
    with TemporaryDirectory(prefix="lab644-ty-") as scratch:
        consumer = Path(scratch) / "consumer.py"
        consumer.write_text(
            "from research.benchmark_lab_644.pilot import Archive, ArchiveResult, Session\n"
            "async def good(run: Archive, session: Session) -> ArchiveResult:\n"
            "    return await run(session, 2)\n"
            "async def wrong(run: Archive, session: Session) -> ArchiveResult:\n"
            '    return await run(session, "2")\n',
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
    issues = json.loads(result.stdout)
    assert_eq(
        [
            (issue["check_name"], issue["location"]["positions"]["begin"]["line"])
            for issue in issues
        ],
        [("invalid-argument-type", 5)],
    )
