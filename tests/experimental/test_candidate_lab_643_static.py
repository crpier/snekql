"""Offline source diagnostics and separately acquired native evidence."""

import json
import sys
from asyncio import create_subprocess_exec, to_thread
from asyncio.subprocess import PIPE
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

from snektest import assert_eq, assert_raises, test

from research.candidate_lab_643.core import Dialect, QueryContractError, Read
from research.candidate_lab_643.preflight import (
    FixtureProbe,
    mariadb_fixture_probe,
    sqlite_fixture_probe,
)
from research.candidate_lab_643.runner import fetch_mariadb, fetch_sqlite
from research.candidate_lab_643.source_snapshot import (
    capture_snapshot,
    migration_revision,
)
from research.candidate_lab_643.static_example.consumer import LatestSample, latest_read
from snekql import mariadb, sqlite
from snekql.testing.mariadb import temporary_mariadb_server

_EXAMPLE = (
    Path(__file__).resolve().parents[2] / "research/candidate_lab_643/static_example"
)
_MIGRATIONS = {
    "001_station": """
    CREATE TABLE station_sample (
        station_id BIGINT NOT NULL, sample_id BIGINT NOT NULL,
        sampled_at BIGINT NOT NULL, quality BIGINT NOT NULL,
        PRIMARY KEY (station_id, sample_id)
    );
    INSERT INTO station_sample VALUES (7, 1, 100, 8), (7, 2, 200, 9), (8, 3, 300, 10);
"""
}
_TABLES = ("station_sample",)
_FUNCTION = "latest_sample"
_PRIVATE = "private_missing_quality"


def _copy_source(folder: Path) -> Path:
    for name in ("report.py", "fragments.py"):
        (folder / name).write_bytes((_EXAMPLE / name).read_bytes())
    return folder / "report.py"


async def _capture(
    probe: FixtureProbe, source: Path, artifact: Path, revision: str
) -> None:
    snapshot = await capture_snapshot(source, _FUNCTION, probe, revision)
    await to_thread(artifact.write_text, json.dumps(snapshot), encoding="utf-8")


async def _offline(
    source: Path, artifact: Path, dialect: Dialect, revision: str
) -> tuple[int, list[dict[str, object]], str]:
    process = await create_subprocess_exec(
        sys.executable,
        "-m",
        "research.candidate_lab_643.source_check",
        "--source",
        str(source),
        "--function",
        _FUNCTION,
        "--snapshot",
        str(artifact),
        "--backend",
        dialect.name.lower(),
        "--revision",
        revision,
        stdout=PIPE,
        stderr=PIPE,
    )
    stdout, stderr = await process.communicate()
    assert_eq(stderr, b"")
    assert process.returncode is not None
    rendered = stdout.decode()
    result = cast("list[dict[str, object]]", json.loads(rendered))
    return process.returncode, result, rendered


@test()
async def sqlite_offline_reports_native_error_in_untaken_source_branch() -> None:
    with TemporaryDirectory(prefix="source-643-") as temporary:
        folder = Path(temporary)
        source = _copy_source(folder)
        changed = source.read_text(encoding="utf-8").replace(
            "sample_id, quality FROM ranked", f"sample_id, {_PRIVATE} FROM ranked"
        )
        source.write_text(changed, encoding="utf-8")
        error_line = next(
            i for i, line in enumerate(changed.splitlines(), 1) if _PRIVATE in line
        )
        revision = migration_revision(_MIGRATIONS)
        path = folder / "station.sqlite3"
        artifact = folder / "snapshot.json"
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_MIGRATIONS)
            async with sqlite_fixture_probe(path, _TABLES) as probe:
                await _capture(probe, source, artifact, revision)
        path.unlink()  # No database remains for the offline command to consult.
        status, diagnostics, rendered = await _offline(
            source, artifact, Dialect.SQLITE, revision
        )
        assert_eq(status, 1)
        assert_eq(
            [(d["kind"], d["code"]) for d in diagnostics],
            [("invalid", "native.name"), ("observed", "native.prepared")],
        )
        assert_eq(
            (diagnostics[0]["filename"], diagnostics[0]["line"]),
            ("report.py", error_line),
        )
        assert "alias" in str(diagnostics[0]["repair"])
        assert _PRIVATE not in rendered and _PRIVATE not in artifact.read_text(
            encoding="utf-8"
        )


@test()
async def sqlite_offline_requires_recorded_fixture_versions() -> None:
    with TemporaryDirectory(prefix="source-643-") as temporary:
        folder = Path(temporary)
        source = _copy_source(folder)
        revision = migration_revision(_MIGRATIONS)
        path = folder / "station.sqlite3"
        artifact = folder / "snapshot.json"
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_MIGRATIONS)
            async with sqlite_fixture_probe(path, _TABLES) as probe:
                snapshot = await capture_snapshot(source, _FUNCTION, probe, revision)
        assert snapshot["versions"]
        del snapshot["versions"]
        artifact.write_text(json.dumps(snapshot), encoding="utf-8")
        status, diagnostics, _ = await _offline(
            source, artifact, Dialect.SQLITE, revision
        )
        assert_eq(status, 1)
        assert_eq(
            [(d["kind"], d["code"]) for d in diagnostics],
            [("unverified", "snapshot.environment")],
        )


@test()
async def source_rejects_runtime_code_and_does_not_run_a_side_effect() -> None:
    with TemporaryDirectory(prefix="source-643-") as temporary:
        folder = Path(temporary)
        source = _copy_source(folder)
        text = source.read_text(encoding="utf-8")
        fragment = folder / "fragments.py"
        artifact = folder / "absent.json"
        revision = migration_revision(_MIGRATIONS)
        marker = folder / "must-not-be-created"
        side_effect = f"open({str(marker)!r}, 'w').close()\n"
        # Put the effect before any relative import or template assignment.
        for path, code in ((source, "source.module"), (fragment, "source.fragment")):
            original = path.read_text(encoding="utf-8")
            path.write_text(side_effect + original, encoding="utf-8")
            status, diagnostics, rendered = await _offline(
                source, artifact, Dialect.SQLITE, revision
            )
            assert_eq(status, 1)
            assert_eq(
                [(d["kind"], d["code"], d["filename"], d["line"]) for d in diagnostics],
                [("unsupported", code, path.name, 1)],
            )
            assert not marker.exists() and str(marker) not in rendered
            path.write_text(original, encoding="utf-8")

        source.write_text(
            text.replace("{station}", "{station + 987654}", 1), encoding="utf-8"
        )
        status, diagnostics, rendered = await _offline(
            source, artifact, Dialect.SQLITE, revision
        )
        assert_eq(status, 1)
        assert_eq(
            [(d["kind"], d["code"], d["filename"]) for d in diagnostics],
            [("unsupported", "source.hole", "report.py")],
        )
        assert "987654" not in rendered and "parameter" in str(diagnostics[0]["repair"])


@test()
async def sqlite_offline_valid_control_does_not_certify_legacy_values_or_edited_fragments() -> (
    None
):
    with TemporaryDirectory(prefix="source-643-") as temporary:
        folder = Path(temporary)
        source = _copy_source(folder)
        revision = migration_revision(_MIGRATIONS)
        path = folder / "station.sqlite3"
        artifact = folder / "snapshot.json"
        dialect = Dialect.SQLITE
        async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
            await db.migrate(_MIGRATIONS)
            async with sqlite_fixture_probe(path, _TABLES) as probe:
                await _capture(probe, source, artifact, revision)
                report: Read[LatestSample] = latest_read(dialect, 7, detailed=True)
                async with db.transaction() as tx:
                    assert_eq(await fetch_sqlite(tx, report), [LatestSample(2, 9)])
                    await tx.execute(
                        sqlite.raw(
                            "UPDATE station_sample SET quality = 1.5 WHERE station_id = 7 AND sample_id = 2"
                        )
                    )
                # Catalog and preparation still agree with the snapshot after data-only drift.
                refreshed = await capture_snapshot(source, _FUNCTION, probe, revision)
                assert_eq(
                    json.loads(artifact.read_bytes()), json.loads(json.dumps(refreshed))
                )
                async with db.transaction() as tx:
                    with assert_raises(QueryContractError) as caught:
                        await fetch_sqlite(tx, report)
                    assert_eq(
                        (caught.exception.kind, caught.exception.location),
                        ("runtime", "result.quality"),
                    )
                    assert "1.5" not in str(caught.exception)
        status, valid, _ = await _offline(source, artifact, dialect, revision)
        assert_eq(status, 0)
        assert_eq([d["kind"] for d in valid], ["observed", "observed"])
        fragment = folder / "fragments.py"
        fragment.write_text(
            fragment.read_text(encoding="utf-8") + "# changed source\n",
            encoding="utf-8",
        )
        status, stale, _ = await _offline(source, artifact, dialect, revision)
        assert_eq(status, 1)
        assert_eq(
            [(d["kind"], d["code"]) for d in stale], [("stale", "snapshot.provenance")]
        )


@test(mark="slow")
async def mariadb_offline_requires_reacquisition_after_a_real_column_rename() -> None:
    with TemporaryDirectory(prefix="source-643-") as temporary:
        folder = Path(temporary)
        source = _copy_source(folder)
        artifact = folder / "snapshot.json"
        migrated_artifact = folder / "migrated.json"
        revision = migration_revision(_MIGRATIONS)
        migration = _MIGRATIONS | {
            "002_rename": "ALTER TABLE station_sample RENAME COLUMN quality TO score;"
        }
        migrated_revision = migration_revision(migration)
        dialect = Dialect.MARIADB
        async with (
            temporary_mariadb_server(
                runtime_base_directory=folder, transports={"unix_socket"}
            ) as server,
            await mariadb.Database.initialize(server.config(pool_size=1)) as db,
        ):
            await db.migrate(_MIGRATIONS)
            async with mariadb_fixture_probe(server, _TABLES) as probe:
                await _capture(probe, source, artifact, revision)
                async with db.transaction() as tx:
                    assert_eq(
                        await fetch_mariadb(
                            tx, latest_read(dialect, 7, detailed=False)
                        ),
                        [LatestSample(2, None)],
                    )
                    assert_eq(
                        await fetch_mariadb(tx, latest_read(dialect, 7, detailed=True)),
                        [LatestSample(2, 9)],
                    )
                await db.migrate(migration)
                await _capture(probe, source, migrated_artifact, migrated_revision)

        status, valid, _ = await _offline(source, artifact, dialect, revision)
        assert_eq(status, 0)
        assert_eq([d["kind"] for d in valid], ["observed", "observed"])
        status, stale, _ = await _offline(source, artifact, dialect, migrated_revision)
        assert_eq(status, 1)
        assert_eq(
            [(d["kind"], d["code"]) for d in stale], [("stale", "snapshot.provenance")]
        )
        status, broken, _ = await _offline(
            source, migrated_artifact, dialect, migrated_revision
        )
        assert_eq(status, 1)
        assert_eq(
            [(d["kind"], d["code"]) for d in broken],
            [("invalid", "native.name"), ("invalid", "native.name")],
        )
        assert all(
            d["filename"] == "report.py" and "fragment" in str(d["repair"])
            for d in broken
        )
