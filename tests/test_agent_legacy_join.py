import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from snektest import Param, assert_eq, test

from benchmarks.agent_eval.environment import ASSETS
from benchmarks.agent_eval.grade import Call, Result
from benchmarks.agent_eval.legacy_join import evaluate, prepare, reference


def _checks(stack: str, fault: str = "") -> dict[str, str]:
    with TemporaryDirectory() as temp:
        workspace, data = Path(temp) / "work", Path(temp) / "data"
        prepare(workspace, stack)
        reference(workspace, stack, fault)
        data.mkdir()

        def client(db: str, *calls: Call) -> list[Result]:
            process = subprocess.run(
                [sys.executable, str((ASSETS / "driver.py.txt").resolve())],
                env={**os.environ, "PYTHONPATH": str(workspace)},
                input=json.dumps(
                    [[name, str(data / f"{db}.db"), *args] for name, *args in calls]
                ),
                text=True,
                capture_output=True,
                check=True,
                timeout=16,
            )
            return json.loads(process.stdout)

        return {
            check.name: "" if check.passed else check.detail or "failed"
            for check in evaluate(client, data)
        }


_STACKS = [
    Param(value="snekql", name="snekql"),
    Param(value="sqlalchemy", name="sqlalchemy"),
]
_EXPECTED_RUNTIME = {
    "ordered_dispatch_rows",
    "missing_instructions",
    "null_instruction_is_invalid",
    "invalid_json_is_rejected",
    "tenant_isolation",
}


@test(_STACKS, mark="medium")
def references_satisfy_all_runtime_contracts(stack: str) -> None:
    checks = _checks(stack)
    assert_eq(set(checks), _EXPECTED_RUNTIME)
    assert_eq({name: detail for name, detail in checks.items() if detail}, {})


@test(_STACKS, mark="slow")
def missing_side_is_not_a_null_payload_or_a_match_in_another_tenant(stack: str) -> None:
    for fault, expected in (
        ("inner_join", {"missing_instructions", "tenant_isolation"}),
        ("null_as_missing", {"null_instruction_is_invalid"}),
        ("unscoped_match", {"tenant_isolation"}),
        ("unscoped_shipments", {"tenant_isolation"}),
        ("loose_payload", {"invalid_json_is_rejected"}),
    ):
        assert_eq(
            {name for name, detail in _checks(stack, fault).items() if detail}, expected
        )
