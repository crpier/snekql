"""Offline round-4 selfcheck with independent behavior and work expectations."""

import argparse
import asyncio
import json
from dataclasses import asdict
from pathlib import Path
from tempfile import gettempdir

from . import round4_controls as controls
from .__main__ import _baseline
from .pilot import Backend, Grade, open_lab
from .round4 import ReportReplay, WorkObservation, grade_station_report

_SCENARIOS = (
    "v1_base",
    "v2_base",
    "v2_before_withdrawal",
    "v1_empty",
    "v1_history_8",
    "v1_history_32",
    "v2_history_8",
    "v2_history_32",
)
_OLD_WINNER = ("v1_base", "v2_before_withdrawal", "v1_history_8", "v1_history_32")
_AT_WITHDRAWAL = ("v2_base", "v2_history_8", "v2_history_32")
_BOUNDED_WORK = ((1, 5), (1, 5), (1, 5), (1, 0), (1, 5), (1, 5), (1, 5), (1, 5))
_FOLD_WORK = ((3, 24), (4, 27), (4, 27), (3, 0), (3, 56), (3, 152), (4, 59), (4, 155))


def _expected(wrong: tuple[str, ...], *, transfer_heavy: bool) -> ReportReplay:
    work = _FOLD_WORK if transfer_heavy else _BOUNDED_WORK
    findings = ("returned_rows_growth",) if transfer_heavy else ()
    return ReportReplay(
        tuple(
            Grade(scenario, ("wrong_rows",) if scenario in wrong else ())
            for scenario in _SCENARIOS
        ),
        tuple(
            WorkObservation(scenario, calls, rows)
            for scenario, (calls, rows) in zip(_SCENARIOS, work, strict=True)
        ),
        (Grade("v1_history_growth", findings), Grade("v2_history_growth", findings)),
    )


async def _selfcheck(backend: Backend) -> bool:
    checks: list[dict[str, object]] = []
    async with open_lab(backend, Path(gettempdir())) as lab:
        baseline = await _baseline(lab, backend)
        for control, wrong, heavy in (
            (controls.station_report, (), False),
            (controls.station_report_correlated, (), False),
            (controls.station_report_high_id, _OLD_WINNER, False),
            (controls.station_report_late_withdrawal, _AT_WITHDRAWAL, False),
            (controls.station_report_distinct_units, _OLD_WINNER, False),
            (controls.station_report_fold_history, (), True),
        ):
            actual = await grade_station_report(lab, control)
            expected = _expected(wrong, transfer_heavy=heavy)
            check = {
                "control": control.__name__,
                **asdict(actual),
                "ok": actual == expected,
            }
            if actual != expected:
                check["expected"] = asdict(expected)
            checks.append(check)
    ok = all(check["ok"] for check in checks)
    print(json.dumps({"baseline": baseline, "checks": checks, "ok": ok}, indent=2))
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", required=True, choices=("sqlite", "mariadb"))
    args = parser.parse_args()
    return 0 if asyncio.run(_selfcheck(args.backend)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
