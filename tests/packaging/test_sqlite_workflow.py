"""Exercise the SQLite workflow exactly as a user copies it (#633)."""

import asyncio
import sys
from tempfile import TemporaryDirectory

from snektest import assert_eq, load_fixture, test

from tests.packaging.test_bundled_docs import _run, release_artifacts


@test(mark="slow")
async def installed_workflow_rolls_back_and_reports_ties() -> None:
    artifacts = await load_fixture(release_artifacts())
    wheel = next(artifacts.glob("*.whl"))
    command = [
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
        *(["-X", "lazy_imports=all"] if sys.get_lazy_imports() == "all" else []),
        "-I",
    ]
    with TemporaryDirectory() as directory:
        example = await asyncio.to_thread(
            _run,
            [*command, "-m", "snekql", "--example", "sqlite_workflow"],
            cwd=directory,
        )
        assert_eq(example.returncode, 0, msg=example.stderr)
        result = await asyncio.to_thread(
            _run, [*command, "-c", example.stdout], cwd=directory
        )
    assert_eq(result.returncode, 0, msg=result.stderr)
    assert_eq(
        result.stdout.splitlines(),
        [
            "Created: 1",
            "Write failed; transaction rolled back",
            "After rollback: 12",
            "Page: [(2, 8), (3, 8)]",
            "Popular genres: [('art', 3)]",
            "Books in popular genres: [1, 2, 3]",
            "Cheapest per genre: [2, 3, 4]",
        ],
    )
