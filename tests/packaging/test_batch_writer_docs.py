"""Run the documented SQLite batch writer from an installed wheel."""

import asyncio
import sys
from tempfile import TemporaryDirectory

from snektest import assert_eq, load_fixture, test

from tests.packaging.test_bundled_docs import _run, release_artifacts


@test(mark="slow")
async def installed_batch_writer_reports_over_capacity_bins() -> None:
    """The bundled recipe works without the repository or a database server."""
    artifacts = await load_fixture(release_artifacts())
    wheel = next(artifacts.glob("*.whl"))
    lazy_flags = ["-X", "lazy_imports=all"] if sys.get_lazy_imports() == "all" else []
    with TemporaryDirectory() as directory:
        result = await asyncio.to_thread(
            _run,
            [
                "uv",
                "run",
                "--offline",
                "--isolated",
                "--no-project",
                "--python",
                sys.executable,
                "--with",
                f"{wheel}[aiosqlite]",
                "python",
                *lazy_flags,
                "-I",
                "-c",
                """
from importlib.resources import as_file, files
from runpy import run_path

script = files("snekql").joinpath("docs", "examples", "batch_writer.py")
with as_file(script) as path:
    run_path(str(path), run_name="__main__")
""",
            ],
            cwd=directory,
        )

    assert_eq(result.returncode, 0, msg=result.stderr)
    assert_eq(
        result.stdout.splitlines(),
        ["Over capacity: [('A1', 12), ('C1', 8)]", "No selected bins: []"],
    )
