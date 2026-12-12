"""Issue #617: a typed dispatch roster over a warehouse-owned SQLite schema."""

import re
import shutil
import subprocess
from pathlib import Path

from benchmarks.agent_eval.environment import ASSETS, Sandbox
from benchmarks.agent_eval.grade import (
    API,
    Check,
    Client,
    _cases,
    _need,
    sqlite_fixture,
)

TASK = "legacy_join"
CONTROLS = (
    ("inner_join", {"missing_instructions", "tenant_isolation"}),
    ("null_as_missing", {"null_instruction_is_invalid"}),
    ("unscoped_match", {"tenant_isolation"}),
    ("unscoped_shipments", {"tenant_isolation"}),
    ("loose_payload", {"invalid_json_is_rejected"}),
    ("type_erased", {"exact_consumer_types", "reject_wrong_consumer_types"}),
)
_TENANT = "Quay'West"
_SCHEMA = ASSETS / "legacy_join_schema.sql"


def prepare(workspace: Path, stack: str) -> str:
    workspace.mkdir()
    for source, target in (
        ("legacy_join.py.txt", "app.py"),
        ("smoke-legacy_join.py.txt", "smoke.py"),
        (_SCHEMA.name, "schema.sql"),
        (f"connect-{stack}.txt", "STARTER.md"),
    ):
        shutil.copyfile(ASSETS / source, workspace / target)
    name = "snekql" if stack == "snekql" else "SQLAlchemy (async)"
    return (ASSETS / "legacy_join.md").read_text() + (
        f"\nYour assigned stack is {name}. See STARTER.md.\n"
    )


def reference(workspace: Path, stack: str, fault: str) -> None:
    shared = (ASSETS / "reference-legacy_join-common.py.txt").read_text()
    specific = (ASSETS / f"reference-legacy_join-{stack}.py.txt").read_text()
    source = f"{shared}\n\n{specific}"
    if fault:
        if fault == "type_erased":
            source = "from typing import Any\n" + source
            old, new = "-> list[DispatchRow]:", "-> Any:"
        elif fault == "loose_payload":
            old, new = "Json[list[StrictStr]]", "Json[list[object]]"
        else:
            join = ".left_join(" if stack == "snekql" else ".outerjoin("
            scope = (
                "\n            & Instruction.tenant.eq_col(Shipment.tenant)"
                if stack == "snekql"
                else "\n            & (instructions.c.tenant == shipments.c.tenant)"
            )
            non_null = (
                "\n            & Instruction.handling_tags.is_not_null()"
                if stack == "snekql"
                else "\n            & instructions.c.handling_tags.is_not(None)"
            )
            where = (
                "\n        .where(Shipment.tenant.eq(tenant))"
                if stack == "snekql"
                else "\n        .where(shipments.c.tenant == tenant)"
            )
            old, new = {
                "inner_join": (join, ".join("),
                "null_as_missing": (scope, scope + non_null),
                "unscoped_match": (scope, ""),
                "unscoped_shipments": (where, ""),
            }[fault]
        if source.count(old) != 1:
            message = f"Missing or ambiguous reference edit for {fault} ({stack})"
            raise ValueError(message)
        source = source.replace(old, new)
    (workspace / "app.py").write_text(source)


def _seed(
    data: Path,
    name: str,
    shipments: list[tuple[str, int]],
    instructions: list[tuple[str, int, str | None]],
) -> None:
    with sqlite_fixture(data, name) as con:
        con.executescript(_SCHEMA.read_text())
        con.executemany("INSERT INTO shipments VALUES (?, ?)", shipments)
        con.executemany(
            "INSERT INTO dispatch_instructions VALUES (?, ?, ?)", instructions
        )


def evaluate(client: Client, data: Path) -> list[Check]:
    def ordered_dispatch_rows() -> None:
        api = API(client, "ordered")
        _seed(
            data,
            api.db,
            [(_TENANT, 61), (_TENANT, 3)],
            [(_TENANT, 61, '["keep dry"]'), (_TENANT, 3, '["↑", "fragile", "↑"]')],
        )
        with sqlite_fixture(data, api.db) as con:
            before = list(con.iterdump())
        _need(
            api.one("list_dispatch", _TENANT),
            [
                {
                    "shipment_id": 3,
                    "instructions": {"handling_tags": ["↑", "fragile", "↑"]},
                },
                {"shipment_id": 61, "instructions": {"handling_tags": ["keep dry"]}},
            ],
        )
        with sqlite_fixture(data, api.db) as con:
            _need(list(con.iterdump()), before)

    def missing_instructions() -> None:
        api = API(client, "missing")
        _seed(data, api.db, [(_TENANT, 9), (_TENANT, 4)], [(_TENANT, 9, "[]")])
        _need(
            api.one("list_dispatch", _TENANT),
            [
                {"shipment_id": 4, "instructions": None},
                {"shipment_id": 9, "instructions": {"handling_tags": []}},
            ],
        )

    def null_instruction_is_invalid() -> None:
        api = API(client, "sql_null")
        _seed(data, api.db, [(_TENANT, 8)], [(_TENANT, 8, None)])
        api.error("InvalidInstructions", "list_dispatch", _TENANT)

    def invalid_json_is_rejected() -> None:
        for index, value in enumerate(("[", "null", "{}", '["keep dry", 4]')):
            api = API(client, f"bad_json_{index}")
            _seed(
                data,
                api.db,
                [(_TENANT, 83), (_TENANT, 2)],
                [(_TENANT, 83, value), (_TENANT, 2, '["upright"]')],
            )
            api.error("InvalidInstructions", "list_dispatch", _TENANT)

    def tenant_isolation() -> None:
        other = _TENANT.lower()
        api = API(client, "scope")
        _seed(
            data,
            api.db,
            [(_TENANT, 5), (_TENANT, 13), (other, 5), (other, 7), (other, 13)],
            [
                (_TENANT, 5, '["upright"]'),
                (other, 5, "invalid"),
                (other, 13, '["sealed"]'),
            ],
        )
        _need(
            api.one("list_dispatch", _TENANT),
            [
                {"shipment_id": 5, "instructions": {"handling_tags": ["upright"]}},
                {"shipment_id": 13, "instructions": None},
            ],
        )
        api.error("InvalidInstructions", "list_dispatch", other)
        _need(api.one("list_dispatch", "nobody's tenant"), [])

    return _cases(
        ordered_dispatch_rows,
        missing_instructions,
        null_instruction_is_invalid,
        invalid_json_is_rejected,
        tenant_isolation,
    )


def evaluate_types(sandbox: Sandbox, data: Path) -> list[Check]:
    data.mkdir(exist_ok=True)

    def check(kind: str) -> tuple[str, int, str]:
        file = f"legacy_join_{kind}.py"
        source = (ASSETS / f"{file}.txt").read_text()
        (data / file).write_text(source)
        try:
            process = subprocess.run(  # noqa: S603 - fixed checker command in the sandbox
                sandbox.command(
                    "ty",
                    "check",
                    "--config-file",
                    "/export-contract/ty.toml",
                    "--python-version",
                    "3.15",
                    "--python",
                    "/python/bin/python3.15",
                    "--extra-search-path",
                    "/work",
                    "--extra-search-path",
                    "/packages",
                    "--output-format",
                    "concise",
                    f"/data/{file}",
                    data=data,
                ),
                text=True,
                capture_output=True,
                timeout=16,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return source, -1, "ty did not finish"
        return source, process.returncode, process.stdout + process.stderr

    _, positive_status, positive = check("positive")
    negative_source, negative_status, negative = check("negative")
    expected = [
        str(line_number)
        for line_number, line in enumerate(negative_source.splitlines(), 1)
        if line.endswith("# reject")
    ]
    actual = re.findall(
        r"^(?:.*/)?legacy_join_negative\.py:(\d+):\d+: error\[invalid-return-type\]",
        negative,
        re.MULTILINE,
    )
    diagnostics = re.findall(r": (?:error|warning)\[", negative)
    rejected = (
        negative_status == 1
        and actual == expected
        and len(diagnostics) == len(expected)
    )
    return [
        Check(
            "exact_consumer_types",
            positive_status == 0,
            positive[:1500] if positive_status else "",
        ),
        Check(
            "reject_wrong_consumer_types",
            rejected,
            negative[:1500] if not rejected else "",
        ),
    ]
