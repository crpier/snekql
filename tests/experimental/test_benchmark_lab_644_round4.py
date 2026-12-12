"""Public round-4 acceptance tests at the existing benchmark seams."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from typing import cast

from snektest import Param, assert_eq, test

from research.benchmark_lab_644 import round4, round4_controls
from research.benchmark_lab_644.pilot import Backend, Grade, Session, open_lab
from research.benchmark_lab_644.round4 import ReportRows, Revision

BACKENDS = [
    Param[Backend]("sqlite", name="sqlite"),
    Param[Backend]("mariadb", name="mariadb"),
]


SCENARIOS = (
    "v1_base",
    "v2_base",
    "v2_before_withdrawal",
    "v1_empty",
    "v1_history_8",
    "v1_history_32",
    "v2_history_8",
    "v2_history_32",
)


@test(BACKENDS, mark="slow")
async def station_report_matches_both_revisions_and_the_earlier_cutoff(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        grades = await round4.grade_station_report(lab, round4_controls.station_report)
    assert_eq(grades.behavior, tuple(Grade(scenario, ()) for scenario in SCENARIOS))


@test(BACKENDS, mark="slow")
async def station_report_accepts_correlated_winners_and_distinguishes_three_faults(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        alternative = await round4.grade_station_report(
            lab, round4_controls.station_report_correlated
        )
        failures = [
            await round4.grade_station_report(lab, control)
            for control in (
                round4_controls.station_report_high_id,
                round4_controls.station_report_late_withdrawal,
                round4_controls.station_report_distinct_units,
            )
        ]
    assert_eq(
        alternative.behavior, tuple(Grade(scenario, ()) for scenario in SCENARIOS)
    )
    old_choice_cases = [
        "v1_base",
        "v2_before_withdrawal",
        "v1_history_8",
        "v1_history_32",
    ]
    assert_eq(
        [
            [grade.scenario for grade in result.behavior if grade.findings]
            for result in failures
        ],
        [
            old_choice_cases,
            ["v2_base", "v2_history_8", "v2_history_32"],
            old_choice_cases,
        ],
    )
    assert_eq(
        {
            grade.findings
            for result in failures
            for grade in result.behavior
            if grade.findings
        },
        {("wrong_rows",)},
    )


@test(BACKENDS, mark="slow")
async def station_report_detects_transfer_growth_without_changing_correctness(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        efficient = await round4.grade_station_report(
            lab, round4_controls.station_report
        )
        heavy = await round4.grade_station_report(
            lab, round4_controls.station_report_fold_history
        )
    assert_eq(heavy.behavior, efficient.behavior)
    assert_eq([grade.findings for grade in heavy.behavior], [()] * 8)
    assert_eq(
        efficient.growth,
        (Grade("v1_history_growth", ()), Grade("v2_history_growth", ())),
    )
    assert_eq(
        heavy.growth,
        (
            Grade("v1_history_growth", ("returned_rows_growth",)),
            Grade("v2_history_growth", ("returned_rows_growth",)),
        ),
    )
    measured = {
        point.scenario: (point.calls, point.returned_rows) for point in heavy.work
    }
    assert_eq(
        [
            measured[key]
            for key in (
                "v1_base",
                "v1_history_8",
                "v1_history_32",
                "v2_base",
                "v2_history_8",
                "v2_history_32",
            )
        ],
        [(3, 24), (3, 56), (3, 152), (4, 27), (4, 59), (4, 155)],
    )


@test(mark="slow")
async def zero_row_calls_still_count_toward_history_growth() -> None:
    async def redundant_probes(
        session: Session, revision: Revision, cutoff: int
    ) -> ReportRows:
        report = await round4_controls.station_report(session, revision, cutoff)
        ((count,),) = await session.run("SELECT COUNT(*) FROM r4_inspections")
        # Calibration only: charge workload-dependent calls even if none returns a row.
        for _ in range(cast("int", count)):
            await session.run("SELECT inspection_id FROM r4_inspections WHERE 1 = 0")
        return report

    async with open_lab("sqlite", Path(gettempdir())) as lab:
        replay = await round4.grade_station_report(lab, redundant_probes)
    assert_eq(replay.behavior, tuple(Grade(scenario, ()) for scenario in SCENARIOS))
    assert_eq(
        replay.growth,
        (
            Grade("v1_history_growth", ("call_growth",)),
            Grade("v2_history_growth", ("call_growth",)),
        ),
    )
    assert_eq(
        [(p.calls, p.returned_rows) for p in replay.work],
        [(11, 6), (11, 6), (11, 6), (2, 1), (27, 6), (75, 6), (27, 6), (75, 6)],
    )


@test(BACKENDS, mark="slow")
async def correct_station_rows_do_not_excuse_durable_mutation(backend: Backend) -> None:
    async def mutates(session: Session, revision: Revision, cutoff: int) -> ReportRows:
        output = await round4_controls.station_report(session, revision, cutoff)
        await session.run(
            "UPDATE r4_measurements SET units = units + 1 WHERE inspection_id = 101"
        )
        return output

    async with open_lab(backend, Path(gettempdir())) as lab:
        grades = await round4.grade_station_report(lab, mutates)
    assert_eq(
        grades.behavior,
        tuple(
            Grade(scenario, () if scenario == "v1_empty" else ("persisted_state",))
            for scenario in SCENARIOS
        ),
    )
    # The attempted update is a call but returns no rows; setup/observers are excluded.
    assert_eq(
        [(point.calls, point.returned_rows) for point in grades.work],
        [(2, 5)] * 3 + [(2, 0)] + [(2, 5)] * 4,
    )


@test(mark="slow")
async def equal_looking_boolean_units_are_not_plain_integer_totals() -> None:
    async def boolean_zeros(
        session: Session, revision: Revision, cutoff: int
    ) -> ReportRows:
        report = await round4_controls.station_report(session, revision, cutoff)
        return tuple(
            (station, inspection, units or False)
            for station, inspection, units in report
        )

    async with open_lab("sqlite", Path(gettempdir())) as lab:
        replay = await round4.grade_station_report(lab, boolean_zeros)
    assert_eq(
        replay.behavior,
        tuple(
            Grade(scenario, () if scenario == "v1_empty" else ("wrong_output_type",))
            for scenario in SCENARIOS
        ),
    )


@test(mark="slow")
def typed_station_consumer_rejects_bad_revision_and_cutoff() -> None:
    with TemporaryDirectory(prefix="lab644-round4-ty-") as scratch:
        consumer = Path(scratch) / "consumer.py"
        consumer.write_text(
            "from research.benchmark_lab_644.round4 import ReportRows, StationReport\n"
            "from research.benchmark_lab_644.pilot import Session\n"
            "async def good(run: StationReport, session: Session) -> ReportRows:\n"
            "    return await run(session, 2, 20)\n"
            "async def bad_revision(run: StationReport, session: Session) -> ReportRows:\n"
            "    return await run(session, 3, 20)\n"
            "async def bad_cutoff(run: StationReport, session: Session) -> ReportRows:\n"
            '    return await run(session, 1, "20")\n',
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
        [("invalid-argument-type", 6), ("invalid-argument-type", 8)],
    )


@test(mark="slow")
def round4_replay_reports_graded_behavior_and_work_separately() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "research.benchmark_lab_644.replay_round4",
            "--backend",
            "sqlite",
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
        timeout=45,
    )
    assert_eq((result.returncode, result.stderr), (0, ""))
    report = json.loads(result.stdout)
    assert_eq(
        (report["ok"], report["baseline"]["backend"], len(report["checks"])),
        (True, "sqlite", 6),
    )
    assert_eq(
        [
            (
                entry["control"],
                [p["scenario"] for p in entry["behavior"] if p["findings"]],
            )
            for entry in report["checks"]
        ],
        [
            ("station_report", []),
            ("station_report_correlated", []),
            (
                "station_report_high_id",
                ["v1_base", "v2_before_withdrawal", "v1_history_8", "v1_history_32"],
            ),
            (
                "station_report_late_withdrawal",
                ["v2_base", "v2_history_8", "v2_history_32"],
            ),
            (
                "station_report_distinct_units",
                ["v1_base", "v2_before_withdrawal", "v1_history_8", "v1_history_32"],
            ),
            ("station_report_fold_history", []),
        ],
    )
    assert_eq(
        [
            (entry["control"], p["scenario"], p["findings"])
            for entry in report["checks"]
            for p in entry["growth"]
            if p["findings"]
        ],
        [
            (
                "station_report_fold_history",
                "v1_history_growth",
                ["returned_rows_growth"],
            ),
            (
                "station_report_fold_history",
                "v2_history_growth",
                ["returned_rows_growth"],
            ),
        ],
    )
