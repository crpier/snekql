"""Run the frozen public controls on one local engine and emit JSON evidence."""

import argparse
import asyncio
import json
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from platform import python_version
from tempfile import gettempdir

from . import controls
from .pilot import (
    Backend,
    Grade,
    Lab,
    grade_archive,
    grade_growth,
    grade_retention,
    open_lab,
)


async def _baseline(lab: Lab, backend: Backend) -> dict[str, object]:
    async with lab.connect() as session:
        if backend == "sqlite":
            info = {
                "engine_version": (await session.run("SELECT sqlite_version()"))[0][0]
            }
            for name, sql in (
                ("journal_mode", "PRAGMA journal_mode"),
                ("foreign_keys", "PRAGMA foreign_keys"),
                ("synchronous", "PRAGMA synchronous"),
                ("encoding", "PRAGMA encoding"),
            ):
                info[name] = (await session.run(sql))[0][0]
            info["driver_autocommit"] = True  # aiosqlite uses isolation_level=None here
            libraries = ("aiosqlite",)
        else:
            (row,) = await session.run(
                "SELECT VERSION(), @@sql_mode, @@default_storage_engine, @@autocommit, "
                "@@character_set_connection, @@collation_connection, @@tx_isolation, @@foreign_key_checks, @@note_verbosity"
            )
            info = dict(
                zip(
                    (
                        "engine_version",
                        "sql_mode",
                        "default_storage_engine",
                        "autocommit",
                        "charset",
                        "collation",
                        "transaction_isolation",
                        "foreign_key_checks",
                        "note_verbosity",
                    ),
                    row,
                    strict=True,
                )
            )
            libraries = ("aiomysql", "pymysql")
    return {
        "backend": backend,
        "python": python_version(),
        "drivers": {library: version(library) for library in libraries},
        **info,
    }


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

    async with open_lab(backend, Path(gettempdir())) as lab:
        baseline = await _baseline(lab, backend)
        # The replay expectations are not generated from the grader or its fixtures.
        retention_cases = (
            "controlled",
            "legacy",
            "controlled_empty",
            "legacy_later",
            "controlled_revised",
        )
        wrong_rows = ("wrong_rows",)
        wrong_type = ("wrong_output_type",)
        for read, failures in (
            (controls.retention_by_finish, {}),
            (controls.retention_client_filter, {}),
            (controls.retention_by_start, dict.fromkeys(retention_cases, wrong_rows)),
            (
                controls.retention_default_cutoff,
                {"controlled_empty": wrong_rows, "legacy_later": wrong_rows},
            ),
            (
                controls.retention_stale_cache,
                {
                    "controlled_empty": wrong_rows,
                    "legacy_later": wrong_rows,
                    "controlled_revised": wrong_rows,
                },
            ),
            (
                controls.retention_boolean_id,
                {
                    "controlled": wrong_type,
                    "legacy": wrong_type,
                    "legacy_later": wrong_type,
                },
            ),
        ):
            record(
                read.__name__,
                await grade_retention(lab, read),
                tuple(
                    Grade(scenario, failures.get(scenario, ()))
                    for scenario in retention_cases
                ),
            )
        for move in (
            controls.archive_by_batch,
            controls.archive_by_row,
            controls.archive_autocommit,
        ):
            findings = (
                ("persisted_state",) if move is controls.archive_autocommit else ()
            )
            record(
                move.__name__,
                await grade_archive(lab, move),
                (
                    Grade("submit", ()),
                    Grade("conflict", findings),
                ),
            )
        for manifest, findings, work in (
            (controls.manifest_join, (), ((4, 1), (16, 1), (64, 1))),
            (controls.manifest_batch, (), ((4, 2), (16, 2), (64, 2))),
            (
                controls.manifest_per_route,
                ("work_growth",),
                ((4, 5), (16, 17), (64, 65)),
            ),
            (
                controls.manifest_assume_dense_ids,
                ("wrong_rows:sparse",),
                ((4, 2), (16, 2), (64, 2)),
            ),
            (
                controls.manifest_sort_legs_as_text,
                ("wrong_rows:sparse",),
                ((4, 2), (16, 2), (64, 2)),
            ),
            (controls.manifest_boolean_id, wrong_type, ((4, 1), (16, 1), (64, 1))),
        ):
            record(
                manifest.__name__,
                (await grade_growth(lab, manifest),),
                (Grade("route_manifest", findings, work),),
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
