import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from snektest import assert_eq, test

from benchmarks.agent_eval.environment import ASSETS
from benchmarks.agent_eval.grade import Call, Result
from benchmarks.agent_eval.library_port import CONTROLS, evaluate, prepare, reference


def _call(workspace: Path, db: Path, *calls: Call) -> list[Result]:
    run = subprocess.run(
        [
            sys.executable,
            "-c",
            "import runpy, sys; runpy.run_path(sys.argv.pop(1), run_name='__main__')",
            str(ASSETS / "driver.py.txt"),
        ],
        cwd=workspace,
        input=json.dumps([[name, str(db), *args] for name, *args in calls]),
        capture_output=True,
        text=True,
        check=True,
        timeout=16,
    )
    return json.loads(run.stdout)


@test(mark="slow")
def both_starters_read_the_same_deployed_receipt() -> None:
    with TemporaryDirectory() as root:
        base = Path(root)
        workspaces = [base / stack for stack in ("snekql", "sqlalchemy")]
        for workspace in workspaces:
            prompt = prepare(workspace, workspace.name)
            assert_eq(workspace.name in prompt, True)
        first, second = [workspace / "deployed.db" for workspace in workspaces]
        assert_eq(first.read_bytes(), second.read_bytes())
        for workspace in workspaces:
            assert_eq(
                _call(
                    workspace,
                    workspace / "deployed.db",
                    ("get_receipt", "North", "web-42"),
                ),
                [
                    {
                        "result": {
                            "id": 71,
                            "tenant": "North",
                            "key": "web-42",
                            "sku": "AL-3",
                            "quantity": 2,
                        }
                    }
                ],
            )


def _checks(
    stack: str, *, starter: bool = False, fault: str = "", retry_insert: bool = False
) -> dict[str, str]:
    with TemporaryDirectory() as root:
        base = Path(root)
        workspace, data = base / "work", base / "data"
        data.mkdir()
        prepare(workspace, stack)
        if not starter:
            reference(workspace, stack, fault)
        if retry_insert:
            # This target uses INSERT ... ON CONFLICT DO NOTHING. A successful
            # replay can consume an ID without changing a single business row.
            app = workspace / "app.py"
            source = app.read_text()
            retry = "                return old"
            assert_eq(retry in source, True)
            app.write_text(
                source.replace(
                    retry,
                    "                await store.claim(tenant, key, sku, quantity)\n"
                    + retry,
                    1,
                )
            )

        def client(name: str, *calls: Call) -> list[Result]:
            return _call(workspace, data / f"{name}.db", *calls)

        return {
            check.name: check.detail
            for check in evaluate(client, data)
            if not check.passed
        }


@test(mark="slow")
def source_and_target_implementations_pass_the_same_private_contract() -> None:
    for stack in ("snekql", "sqlalchemy"):
        assert_eq(_checks(stack, starter=True), {})
        assert_eq(_checks(stack), {})


@test(mark="slow")
def idempotent_reservation_can_consume_a_sqlite_sequence_number() -> None:
    assert_eq(_checks("sqlalchemy", retry_insert=True), {})


@test(mark="slow")
def behavioral_controls_are_rejected_on_both_stacks() -> None:
    for stack in ("snekql", "sqlalchemy"):
        for fault, expected in CONTROLS:
            assert_eq(set(_checks(stack, fault=fault)), expected)
