"""Private holdout tasks for the SQLite interface assessment."""

import re
import shutil
import subprocess
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

from benchmarks.agent_eval.environment import STACKS, Sandbox
from benchmarks.agent_eval.grade import (
    API,
    Check,
    Client,
    _cases,
    _need,
    sqlite_fixture,
)
from benchmarks.agent_eval.pilot import _capture_call

TASKS = ("blind_a", "blind_b")
_HERE = Path(__file__).resolve().parent


def _asset(task: str, suffix: str) -> Path:
    if task not in TASKS:
        message = f"Unknown holdout task: {task}"
        raise ValueError(message)
    return _HERE / f"{task}.{suffix}.txt"


def prepare(workspace: Path, task: str, stack: str) -> str:
    prompt = _asset(task, "prompt").read_text()
    if stack not in STACKS:
        message = f"Unknown stack: {stack}"
        raise ValueError(message)
    workspace.mkdir(parents=True)
    for name in ("app.py", "schema.sql"):
        shutil.copyfile(_asset(task, name), workspace / name)
    return prompt


def _dump(data: Path, name: str) -> list[str]:
    with sqlite_fixture(data, name) as con:
        return list(con.iterdump())


def _read_contract(client: Client, data: Path) -> list[Check]:
    site = "Mill'7"
    other = site.lower()

    def seed(api: API, rows: list[tuple[str, str, int, str | None]]) -> None:
        with sqlite_fixture(data, api.db) as con:
            con.executescript(_asset("blind_a", "schema.sql").read_text())
            con.executemany("INSERT INTO readings VALUES (?, ?, ?, ?)", rows)

    def latest_inside_window() -> None:
        api = API(client, "window")
        seed(
            api,
            [
                (site, "z", 11, "alarm"),
                (site, "A", 22, "stable"),
                (site, "a", 10, "stable"),
                (site, "A", 10, "alarm"),
                (site, "A", 15, None),
                (site, "outside", 9, "alarm"),
            ],
        )
        before = _dump(data, api.db)
        _need(
            api.one("latest_readings", site, 10, 22),
            [
                {"channel": "A", "tick": 15, "state": None},
                {"channel": "a", "tick": 10, "state": "stable"},
                {"channel": "z", "tick": 11, "state": "alarm"},
            ],
        )
        _need(_dump(data, api.db), before)

    def validation_is_scoped_to_winners() -> None:
        api = API(client, "scope")
        seed(
            api,
            [
                (site, "west", 8, "bad history"),
                (site, "west", 12, "alarm"),
                (site, "west", 25, "bad future"),
                (site, "old", 0, "bad history"),
                (other, "west", 14, "STABLE"),
                (other, "east", 9, "stable"),
            ],
        )
        before = _dump(data, api.db)
        _need(
            api.one("latest_readings", site, 5, 20),
            [{"channel": "west", "tick": 12, "state": "alarm"}],
        )
        _need(api.one("latest_readings", "unknown", 5, 20), [])
        api.error("InvalidReading", "latest_readings", other, 5, 20)
        _need(_dump(data, api.db), before)

    def invalid_selected_state() -> None:
        for index, bad in enumerate(("", "stable ", "0")):
            api = API(client, f"invalid_state{index}")
            seed(api, [(site, "early", 1, None), (site, "late", 2, bad)])
            before = _dump(data, api.db)
            api.error("InvalidReading", "latest_readings", site, 0, 3)
            _need(_dump(data, api.db), before)

    def invalid_window() -> None:
        api = API(client, "invalid_window")
        seed(api, [])
        before = _dump(data, api.db)
        api.error("ValueError", "latest_readings", site, 5, 5)
        api.error("ValueError", "latest_readings", site, 7, 5)
        _need(_dump(data, api.db), before)

    return _cases(
        latest_inside_window,
        validation_is_scoped_to_winners,
        invalid_selected_state,
        invalid_window,
    )


_SITE = "Yard'4"
_OTHER = _SITE.lower()
_CREW = "C%"
_STAFF = [
    (_SITE, "Ada", 1),
    (_SITE, "ada", 1),
    (_SITE, "Jo'", 1),
    (_SITE, "retired", 0),
    (_OTHER, "Ada", 1),
    (_OTHER, "retired", 1),
    (_OTHER, "visitor", 1),
]
_KEEP = (_SITE, _CREW, "Jo'", "radio certified")
_DROP = (_SITE, _CREW, "Ada", "first aid")
_ELSEWHERE = [(_SITE, "c%", "Ada", "other crew"), (_OTHER, _CREW, "Ada", "other site")]


def _write_contract(client: Client, data: Path) -> list[Check]:
    def seed(api: API, protections: str = "") -> None:
        with sqlite_fixture(data, api.db) as con:
            con.executescript(_asset("blind_b", "schema.sql").read_text())
            con.executemany("INSERT INTO staff VALUES (?, ?, ?)", _STAFF)
            con.executemany(
                "INSERT INTO crew_members VALUES (?, ?, ?, ?)",
                [_KEEP, _DROP, *_ELSEWHERE],
            )
            con.executescript(protections)

    def snapshot(api: API) -> tuple[list[str], list[tuple[str, str, str, str]]]:
        with sqlite_fixture(data, api.db) as con:
            schema_and_staff = [
                row
                for row in con.iterdump()
                if not row.startswith('INSERT INTO "crew_members"')
            ]
            members = cast(
                "list[tuple[str, str, str, str]]",
                sorted(con.execute("SELECT * FROM crew_members")),
            )
        return schema_and_staff, members

    def persistent_membership_delta() -> None:
        api = API(client, "delta")
        seed(
            api,
            """
            CREATE TRIGGER protect_note_update BEFORE UPDATE ON crew_members
            WHEN OLD.note = 'radio certified'
            BEGIN SELECT RAISE(ABORT, 'retained row was updated'); END;
            CREATE TRIGGER protect_note_delete BEFORE DELETE ON crew_members
            WHEN OLD.note = 'radio certified'
            BEGIN SELECT RAISE(ABORT, 'retained row was deleted'); END;
        """,
        )
        schema, _ = snapshot(api)
        after = schema, sorted([_KEEP, *_ELSEWHERE, (_SITE, _CREW, "ada", "")])
        _need(
            api.one("replace_roster", _SITE, _CREW, ["ada", "Jo'", "ada"]),
            {"added": 1, "removed": 1},
        )
        _need(snapshot(api), after)
        _need(
            api.one("replace_roster", _SITE, _CREW, ["Jo'", "ada"]),
            {"added": 0, "removed": 0},
        )
        _need(snapshot(api), after)

    def empty_and_new_crew() -> None:
        api = API(client, "empty_new")
        seed(api)
        schema, _ = snapshot(api)
        _need(api.one("replace_roster", _SITE, _CREW, []), {"added": 0, "removed": 2})
        _need(snapshot(api), (schema, sorted(_ELSEWHERE)))
        _need(
            api.one("replace_roster", _SITE, "new", ["Ada"]), {"added": 1, "removed": 0}
        )
        _need(snapshot(api), (schema, sorted([*_ELSEWHERE, (_SITE, "new", "Ada", "")])))

    def rejects_ineligible_without_changes() -> None:
        api = API(client, "ineligible")
        seed(api)
        before = _dump(data, api.db)
        for code in ("retired", "visitor", "ADA"):
            api.error("IneligibleMember", "replace_roster", _SITE, _CREW, ["ada", code])
            _need(_dump(data, api.db), before)

    def rollback_after_rejected_write() -> None:
        api = API(client, "rollback")
        seed(
            api,
            """
            CREATE TRIGGER blocked_member BEFORE INSERT ON crew_members
            WHEN NEW.code = 'ada' AND NEW.crew = 'C%' AND NEW.site = 'Yard''4'
            BEGIN SELECT RAISE(ABORT, 'roster locked by payroll'); END;
        """,
        )
        before = _dump(data, api.db)
        api.error("RosterWriteFailed", "replace_roster", _SITE, _CREW, ["ada", "Jo'"])
        _need(_dump(data, api.db), before)

    return _cases(
        persistent_membership_delta,
        empty_and_new_crew,
        rejects_ineligible_without_changes,
        rollback_after_rejected_write,
    )


def evaluate(client: Client, data: Path, task: str) -> list[Check]:
    return dict(zip(TASKS, (_read_contract, _write_contract), strict=True))[task](
        client, data
    )


def evaluate_types(sandbox: Sandbox, data: Path, task: str) -> list[Check]:
    if task == "blind_b":
        return []
    data.mkdir(exist_ok=True)

    def check(kind: str) -> tuple[list[str], int, str]:
        source = _asset(task, f"{kind}.py").read_text()
        filename = f"holdout_consumer_{kind}.py"
        (data / filename).write_text(source)
        expected = [
            str(n)
            for n, line in enumerate(source.splitlines(), 1)
            if line.endswith("# reject")
        ]
        try:
            proc = subprocess.run(  # noqa: S603 - fixed checker command
                sandbox.command(
                    "ty",
                    "check",
                    "--config-file",
                    "/export-contract/ty.toml",
                    "--python",
                    "/python/bin/python3.15",
                    "--python-version",
                    "3.15",
                    "--extra-search-path",
                    "/work",
                    "--extra-search-path",
                    "/packages",
                    "--output-format",
                    "concise",
                    f"/data/{filename}",
                    data=data,
                ),
                capture_output=True,
                text=True,
                timeout=16,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return expected, -1, "ty did not finish"
        return expected, proc.returncode, proc.stdout + proc.stderr

    _, pos_status, positive = check("positive")
    expected, neg_status, negative = check("negative")
    diagnostics = r": (?:error|warning)\["
    positive_ok = pos_status == 0 and not re.search(diagnostics, positive)
    actual = re.findall(
        r"^(?:.*/)?holdout_consumer_negative\.py:(\d+):\d+: error\[invalid-return-type\]",
        negative,
        re.MULTILINE,
    )
    negative_ok = (
        neg_status == 1
        and actual == expected
        and len(re.findall(diagnostics, negative)) == len(expected)
    )
    return [
        Check(
            "exact_consumer_types", positive_ok, "" if positive_ok else positive[:1500]
        ),
        Check(
            "reject_wrong_consumer_types",
            negative_ok,
            "" if negative_ok else negative[:1500],
        ),
    ]


_CONTROLS = {
    "blind_a": {
        "inclusive_stop": {"latest_inside_window"},
        "validate_history": {"validation_is_scoped_to_winners"},
        "accept_bad_state": {
            "validation_is_scoped_to_winners",
            "invalid_selected_state",
        },
        "type_erased": {"exact_consumer_types", "reject_wrong_consumer_types"},
    },
    "blind_b": {
        "unscoped_eligibility": {"rejects_ineligible_without_changes"},
        "unscoped_delete": {"persistent_membership_delta", "empty_and_new_crew"},
        "separate_commit": {"rollback_after_rejected_write"},
    },
}


def _reference(workspace: Path, task: str, stack: str, fault: str) -> None:
    public = _asset(task, "app.py").read_text().split("\nasync def ", 1)[0].strip()
    specific = _asset(task, f"reference-{stack}.py").read_text().strip()
    common = (
        _asset(task, "reference-common.py").read_text().strip()
        if task == "blind_a"
        else ""
    )
    source = f"{public}\n\n\n{specific}\n\n\n{common}\n"
    if fault:
        old, new = _fault_edit(stack, fault)
        if source.count(old) != 1:
            message = f"Missing or ambiguous edit for {task}/{stack}/{fault}"
            raise AssertionError(message)
        source = source.replace(old, new, 1)
    (workspace / "app.py").write_text(source.rstrip() + "\n")


def _fault_edit(stack: str, fault: str) -> tuple[str, str]:
    snek = stack == "snekql"
    if fault == "separate_commit":
        indent = " " * (16 if snek else 12)
        tx = (
            'database.transaction(mode="immediate") as tx'
            if snek
            else "engine.begin() as conn"
        )
        return indent + "# Add new memberships.", indent[4:] + f"async with {tx}:"
    return {
        "inclusive_stop": (".lt(stop)", ".lte(stop)")
        if snek
        else ("c.tick < stop", "c.tick <= stop"),
        "validate_history": (
            "        if channel in seen:",
            "        _classify(state)\n        if channel in seen:",
        ),
        "accept_bad_state": (
            'raise InvalidReading("unrecognized reading state")',
            "return None",
        ),
        "type_erased": (
            "async def latest_readings(db: str, site: str, start: int, stop: int) -> list[Reading]:",
            "from typing import Any\n\nasync def latest_readings(db: str, site: str, start: int, stop: int) -> Any:",
        ),
        "unscoped_eligibility": (
            ("Staff.site.eq(site) & Staff.active.eq(1)", "Staff.active.eq(1)")
            if snek
            else ("staff.c.site == site, staff.c.active == 1", "staff.c.active == 1")
        ),
        "unscoped_delete": (
            ("where(scope & Member.code", "where(Member.code")
            if snek
            else ("where(scope, c.code.in_", "where(c.code.in_")
        ),
    }[fault]


def selfcheck(stage: Path) -> None:
    """Run pinned references and fault controls without model calls."""
    stage = stage.resolve(strict=True)
    with TemporaryDirectory(prefix=".selfcheck-", dir=_HERE) as directory:
        root = Path(directory)
        for task in TASKS:
            for stack in STACKS:
                passed = failed = 0
                for fault, expected in {"": set(), **_CONTROLS[task]}.items():
                    case = root / task / stack / (fault or "reference")
                    workspace = case / "work"
                    data = case / "data"
                    prepare(workspace, task, stack)
                    _reference(workspace, task, stack, fault)
                    data.mkdir()
                    sandbox = Sandbox(stage, stack, workspace, strict_export=True)
                    checks = evaluate(partial(_capture_call, sandbox, data), data, task)
                    checks += evaluate_types(sandbox, data, task)
                    rejected = {check.name for check in checks if not check.passed}
                    if rejected != expected:
                        message = f"{task}/{stack}/{fault or 'reference'}: expected failures {expected}, got {checks}"
                        raise AssertionError(message)
                    failed += len(rejected)
                    passed += len(checks) - len(rejected)
                print(f"{task} {stack}: {passed} passed, {failed} expected failures")
