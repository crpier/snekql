"""Exercise the SQLite workflow exactly as a user copies it (#633)."""

import asyncio
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from snektest import assert_eq, load_fixture, test

from tests.packaging.test_bundled_docs import _run, release_artifacts


def _installed_python(wheel: Path) -> list[str]:
    return [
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


@test(mark="slow")
async def installed_reader_counts_without_creating_or_changing_the_file() -> None:
    """Run the guide's unmodified Python block against only the packaged API."""
    artifacts = await load_fixture(release_artifacts())
    wheel = next(artifacts.glob("*.whl"))

    def read_example() -> str:
        with ZipFile(wheel) as package:
            guide = package.read("snekql/docs/engine-settings.md").decode()
        section = guide.split("### Read an existing SQLite file\n", 1)[1]
        return section.split("```python\n", 1)[1].split("```", 1)[0]

    example = await asyncio.to_thread(read_example)
    consumer = """
import asyncio
import sqlite3
from contextlib import closing

path = Path("books.db")
try:
    asyncio.run(book_count(path))
except sqlite.DatabaseRuntimeError:
    pass
else:
    raise AssertionError("missing database opened")
assert not path.exists()
with closing(sqlite3.connect(path, isolation_level=None)) as writer:
    writer.execute("CREATE TABLE book (id INTEGER PRIMARY KEY) STRICT")
    writer.execute("INSERT INTO book VALUES (1), (2)")
before = path.read_bytes()
assert asyncio.run(book_count(path)) == 2
assert path.read_bytes() == before
"""
    with TemporaryDirectory() as directory:
        result = await asyncio.to_thread(
            _run, [*_installed_python(wheel), "-c", example + consumer], cwd=directory
        )
    assert_eq(result.returncode, 0, msg=result.stderr)


@test(mark="slow")
async def installed_workflow_rolls_back_and_reports_ties() -> None:
    artifacts = await load_fixture(release_artifacts())
    command = _installed_python(next(artifacts.glob("*.whl")))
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
