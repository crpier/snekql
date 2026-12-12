"""Exercise the participant examples verbatim, not a reconstruction."""

import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from snektest import Param, assert_eq, test

ROOT = Path(__file__).resolve().parents[1]
GUIDES = ROOT / "research/interface_631"


@test(
    [Param(name, name=name) for name in ("guided", "candidate", "sqlalchemy")],
    mark="slow",
)
def documented_transactions_insert_and_filter_in_sql(arm: str) -> None:
    with TemporaryDirectory() as tmp:
        workspace = Path(tmp)
        (workspace / "guide.py").write_bytes((GUIDES / f"{arm}.py.txt").read_bytes())
        (workspace / "demo.py").write_bytes((GUIDES / "demo.py.txt").read_bytes())
        checked = subprocess.run(
            [
                sys.executable,
                "-m",
                "ty",
                "check",
                "--output-format",
                "concise",
                "--extra-search-path",
                str(ROOT),
                "guide.py",
            ],
            cwd=workspace,
            capture_output=True,
            text=True,
            check=False,
        )
        assert_eq(checked.returncode, 0, msg=checked.stdout + checked.stderr)
        run = subprocess.run(
            [sys.executable, "demo.py"],
            cwd=workspace,
            capture_output=True,
            text=True,
            check=False,
        )
        assert_eq(run.returncode, 0, msg=run.stdout + run.stderr)
        assert_eq(run.stdout.strip(), "3 [1, 2, 3] [2, 3]")
        assert not list(workspace.glob("*.db"))
