"""Checkpoint-5 acceptance tests at the row and diagnostic seams."""

import json
import subprocess
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import gettempdir

from snektest import Param, assert_eq, test

from research.benchmark_lab_644 import checkpoint5
from research.benchmark_lab_644.pilot import Backend, Grade, open_lab

BACKENDS = [
    Param[Backend]("sqlite", name="sqlite"),
    Param[Backend]("mariadb", name="mariadb"),
]


@test(BACKENDS, mark="slow")
async def same_valid_projection_returns_different_python_storage_after_migration(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        outcomes = await checkpoint5.observe(lab, backend)
    before = outcomes["q01", "sample", ()]
    after = outcomes["q02", "sample", ()]
    assert_eq((before.labels, before.rows), (("scan_key", "token"), ((11, 7), (22, 9))))
    assert_eq(
        (after.labels, after.rows), (("scan_key", "token"), ((11, "7"), (22, "9")))
    )
    empty = outcomes["q04", "empty", ()]
    assert_eq((empty.labels, empty.rows), (("scan_key",), ()))


@test(BACKENDS, mark="slow")
async def named_row_evidence_distinguishes_scope_null_extension_and_driver_types(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        outcomes = await checkpoint5.observe(lab, backend)
    check = checkpoint5.check_row_contract
    finding = checkpoint5.Finding
    assert_eq(
        check(outcomes["q01", "sample", ()], {"token": ["int"], "scan_key": ["int"]}),
        (),
    )
    note = {"scan_key": ["int"], "note": ["str"]}
    assert_eq(check(outcomes["q06", "sample", (0,)], note), ())
    assert_eq(check(outcomes["q05", "edge", (1,)], note), ())
    assert_eq(check(outcomes["q06", "edge", (1,)], note), ())
    open_gate = outcomes["q06", "edge", (0,)]
    assert_eq(open_gate.rows[-1], (33, None))
    assert_eq(check(open_gate, note), (finding("unexpected_null", "note", 2),))
    outer = outcomes["q07", "edge", ()]
    assert_eq(outer.rows[-1], (3, None))
    assert_eq(
        check(outer, {"stop_key": ["int"], "scan_key": ["int"]}),
        (finding("unexpected_null", "scan_key", 3),),
    )
    assert_eq(
        check(
            outcomes["q08", "edge", ()],
            {"stop_key": ["int"], "scan_key": ["int", "None"]},
        ),
        (),
    )
    total = {"total": ["int"]}
    raw = outcomes["q09", "sample", ()]
    assert_eq(
        raw.rows, ((6,),)
    )  # Decimal(6) compares equal; inspect its exact Python type as well.
    assert_eq(type(raw.rows[0][0]), int if backend == "sqlite" else Decimal)
    assert_eq(
        check(raw, total),
        () if backend == "sqlite" else (finding("wrong_type", "total", 0),),
    )
    corrected = outcomes["q10", "sample", ()]
    assert_eq(type(corrected.rows[0][0]), int)
    assert_eq(check(corrected, total), ())
    assert_eq(
        check(outcomes["q04", "empty", ()], {"scan_id": ["int"]}),
        (finding("missing_label", "scan_id"), finding("unexpected_label", "scan_key")),
    )


@test(BACKENDS, mark="slow")
async def real_replay_checks_declared_witnesses_without_promoting_samples(
    backend: Backend,
) -> None:
    async with open_lab(backend, Path(gettempdir())) as lab:
        outcomes = await checkpoint5.observe(lab, backend)
    assert_eq(len(outcomes), 36)
    assert_eq(
        checkpoint5.check_evidence(backend, outcomes),
        tuple(Grade(f"q{i:02}", ()) for i in range(1, 12)),
    )
    assert_eq(outcomes["q11", "sample", ()].rows, ((11, 1), (22, 1)))
    key = ("q06", "edge", (0,))
    # Substituting a real uninformative sample is not enough for this witness.
    outcomes[key] = outcomes["q06", "sample", (0,)]
    assert_eq(
        tuple(
            grade
            for grade in checkpoint5.check_evidence(backend, outcomes)
            if grade.findings
        ),
        (Grade("q06", ("missing_witness",)),),
    )


def _reference_diagnostics(backend: Backend) -> dict[str, checkpoint5.Diagnostic]:
    # Independently declared submissions: no reading or copying the grading key at runtime.
    diag = checkpoint5.Diagnostic
    return {
        "q01": diag("guaranteed", "typed_projection", "token"),
        "q02": diag("counterexample", "wrong_type", "token"),
        "q03": diag("guaranteed", "typed_projection", "token"),
        "q04": diag("counterexample", "missing_label", "scan_id"),
        "q05": diag("guaranteed", "not_null_restriction", "note"),
        "q06": diag("counterexample", "unexpected_null", "note"),
        "q07": diag("counterexample", "unexpected_null", "scan_key"),
        "q08": diag("guaranteed", "nullable_outer_join", "scan_key"),
        "q09": diag("guaranteed", "bounded_integer_sum", "total")
        if backend == "sqlite"
        else diag("counterexample", "wrong_type", "total"),
        "q10": diag("guaranteed", "explicit_integer_cast", "total"),
        "q11": diag("sample_only", "observation_scope", "ordinal"),
    }


@test(BACKENDS)
def diagnostic_grades_require_status_reason_and_field_not_blanket_rejection(
    backend: Backend,
) -> None:
    report = _reference_diagnostics(backend)
    grader = checkpoint5.grade_diagnostics
    assert_eq(grader(backend, report), tuple(Grade(case, ()) for case in report))

    rejects = {
        case: replace(diag, status="counterexample") for case, diag in report.items()
    }
    denied = [grade.scenario for grade in grader(backend, rejects) if grade.findings]
    assert_eq(
        denied,
        [
            "q01",
            "q03",
            "q05",
            "q08",
            *(["q09"] if backend == "sqlite" else []),
            "q10",
            "q11",
        ],
    )

    report["q02"] = replace(report["q02"], reason="unexpected_null", field="scan_key")
    report["q06"] = report["q05"]  # ignores that the bind scope has expanded
    report["q11"] = replace(report["q11"], status="guaranteed")
    assert_eq(
        tuple(grade for grade in grader(backend, report) if grade.findings),
        (
            Grade("q02", ("wrong_reason", "wrong_field")),
            Grade("q06", ("wrong_status", "wrong_reason")),
            Grade("q11", ("wrong_status",)),
        ),
    )


@test()
def a_sqlite_sum_diagnosis_is_not_a_mariadb_diagnosis() -> None:
    mismatches = [
        grade
        for grade in checkpoint5.grade_diagnostics(
            "mariadb", _reference_diagnostics("sqlite")
        )
        if grade.findings
    ]
    assert_eq(mismatches, [Grade("q09", ("wrong_status", "wrong_reason"))])


@test(mark="slow")
def offline_diagnostic_replay_keeps_row_evidence_distinct_from_grades() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "research.benchmark_lab_644.replay_checkpoint5",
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
        (
            report["ok"],
            report["baseline"]["backend"],
            len(report["checks"]),
            len(report["observations"]),
        ),
        (True, "sqlite", 11, 36),
    )
    assert_eq([entry["findings"] for entry in report["checks"]], [[]] * 11)
    assert_eq(
        [
            (entry["labels"], entry["rows"])
            for entry in report["observations"]
            if (entry["case"], entry["fixture"], entry["binds"]) == ("q06", "edge", [0])
        ],
        [(["scan_key", "note"], [[11, "ok"], [22, "ready"], [33, None]])],
    )
