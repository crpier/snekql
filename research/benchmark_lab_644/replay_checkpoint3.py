"""Run the separate checkpoint-3 public selfcheck on one disposable engine."""

import argparse
import asyncio
import json
from dataclasses import asdict
from pathlib import Path
from tempfile import gettempdir

from . import checkpoint3_controls as controls
from .__main__ import _baseline
from .checkpoint3 import grade_delivery, grade_scoreboard
from .pilot import Backend, Grade, open_lab


async def _selfcheck(backend: Backend) -> bool:
    checks: list[dict[str, object]] = []

    def record(
        name: str, actual: tuple[Grade, ...], expected: tuple[Grade, ...]
    ) -> None:
        for observed, target in zip(actual, expected, strict=True):
            checks.append(
                {
                    "control": name,
                    **asdict(observed),
                    "expected": asdict(target),
                    "ok": observed == target,
                }
            )

    # Declare the replay expectations independently from the graders and specimens.
    async with open_lab(backend, Path(gettempdir())) as lab:
        baseline = await _baseline(lab, backend)
        for score, findings in (
            (controls.scoreboard_exists, ()),
            (controls.scoreboard_fold, ()),
            (controls.scoreboard_join_multiplies, ("wrong_rows",)),
            (controls.scoreboard_distinct_amounts, ("wrong_rows",)),
            (controls.scoreboard_reverse_ties, ("wrong_rows",)),
        ):
            record(
                score.__name__,
                await grade_scoreboard(lab, score),
                (
                    Grade("simple", ()),
                    Grade("fanout_and_ties", findings),
                ),
            )
        for upgrade, findings in (
            (controls.delivery_set_based, ()),
            (controls.delivery_rowwise, ()),
            (controls.delivery_reclassifies, ("persisted_state",)),
            (controls.delivery_only_on_add, ("persisted_state",)),
        ):
            record(
                upgrade.__name__,
                await grade_delivery(lab, upgrade),
                (
                    Grade("initial_upgrade", ()),
                    Grade("legacy_writer_replay", findings),
                    Grade("partial_upgrade", findings),
                ),
            )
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
