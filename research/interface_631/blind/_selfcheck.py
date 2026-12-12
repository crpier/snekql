"""Known-good implementations and single-defect controls, run without model calls."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.agent_eval.environment import STACKS, Sandbox
from benchmarks.agent_eval.grade import Check
from benchmarks.agent_eval.pilot import _capture_call

from . import _c, _d
from ._support import HERE, TASKS, asset, evaluate_types, prepare

_TYPE_CHECKS = {"exact_consumer_types", "reject_wrong_consumer_types"}
_CONTROLS = {
    "blind_c": {
        "inclusive_stop": {"ranks_qualified_lots"},
        "allow_equal_totals": {"ranks_qualified_lots"},
        "overfetch_ranked_groups": {"transfers_only_the_short_list"},
        "widen_return": _TYPE_CHECKS,
    },
    "blind_d": {
        "inclusive_cursor": {
            "generated_identity_and_committed_followup",
            "reads_sparse_legacy_pages",
        },
        "commit_header_alone": {"rolls_back_after_sqlite_rejection"},
        "scan_for_new_id": {"bounded_write_transfer"},
        "overfetch_page": {"bounded_page_transfer"},
        "widen_return": _TYPE_CHECKS,
    },
}
_ROW_CONTROLS = {"overfetch_ranked_groups", "scan_for_new_id", "overfetch_page"}


def _fault_edit(task: str, stack: str, fault: str) -> tuple[str, str]:
    snek = stack == "snekql"
    if fault == "commit_header_alone":
        indent = 16 if snek else 12
        ctx = "database.transaction() as tx" if snek else "engine.begin() as conn"
        return " " * indent + "# Write captions.", " " * (
            indent - 4
        ) + f"async with {ctx}:"
    if fault == "scan_for_new_id":
        if snek:
            return (
                "                sheet_id = await tx.execute(sqlite.insert(Sheet(title=title)).returning(Sheet.sheet_id))",
                (
                    "                await tx.execute(sqlite.insert(Sheet(title=title)))\n"
                    "                sheet_id = max(await tx.fetch_all(sqlite.select(Sheet.sheet_id)))"
                ),
            )
        return (
            (
                "            created = await conn.execute(insert(sheets).values(title=title).returning(sheets.c.sheet_id))\n"
                "            sheet_id = int(created.scalar_one())"
            ),
            (
                "            await conn.execute(insert(sheets).values(title=title))\n"
                "            sheet_id = max((await conn.execute(select(sheets.c.sheet_id))).scalars().all())"
            ),
        )
    if fault == "widen_return":
        # Import Any in the replacement, preserving the public result at runtime.
        original = (
            "async def rank_lots("
            if task == "blind_c"
            else "async def read_caption_page("
        )
        annotated = (
            ") -> list[LotScore]:" if task == "blind_c" else ") -> CaptionPage | None:"
        )
        parameters = (
            asset(task, "app.py")
            .read_text()
            .split(original, 1)[1]
            .split(annotated, 1)[0]
        )
        signature = original + parameters
        return (
            signature + annotated,
            "from typing import Any\n\n\n" + signature + ") -> Any:",
        )
    return {
        "inclusive_stop": (".lt(stop_day)", ".lte(stop_day)")
        if snek
        else ("trial.day < stop_day", "trial.day <= stop_day"),
        "allow_equal_totals": (".gt_col(failed)", ".gte_col(failed)")
        if snek
        else ("sprouted > failed", "sprouted >= failed"),
        "overfetch_ranked_groups": (".limit(limit)", ""),
        "inclusive_cursor": (".gt(after)", ".gte(after)")
        if snek
        else ("line.ordinal > after", "line.ordinal >= after"),
        "overfetch_page": (".limit(limit + 1)", ""),
    }[fault]


def _reference(workspace: Path, task: str, stack: str, fault: str) -> None:
    public = asset(task, "app.py").read_text().split("\nasync def ", 1)[0].strip()
    specific = asset(task, f"reference-{stack}.py").read_text().strip()
    source = f"{public}\n\n\n{specific}\n"
    if fault:
        old, new = _fault_edit(task, stack, fault)
        if source.count(old) != 1:
            message = f"Missing or ambiguous edit for {task}/{stack}/{fault}"
            raise AssertionError(message)
        source = source.replace(old, new, 1)
    (workspace / "app.py").write_text(source)


def _assert_outcomes(
    task: str, stack: str, fault: str, checks: list[Check], expected: set[str]
) -> None:
    rejected = {check.name for check in checks if not check.passed}
    if rejected != expected or len({check.name for check in checks}) != len(checks):
        message = (
            f"{task}/{stack}/{fault or 'reference'}: expected {expected}, got {checks}"
        )
        raise AssertionError(message)
    if fault in _ROW_CONTROLS:
        # Verify the performance control reached the actual row counter, rather
        # than accepting an unrelated process/import error at the same check.
        [failure] = [check for check in checks if not check.passed]
        if "SQLite rows, got " not in failure.detail:
            message = f"{task}/{stack}/{fault}: expected a row transfer failure, got {failure}"
            raise AssertionError(message)


def selfcheck(stage: Path) -> None:
    """Verify references and controls against real pinned strict sandboxes."""
    stage = stage.resolve(strict=True)
    graders = {"blind_c": _c.evaluate, "blind_d": _d.evaluate}

    def run_case(
        root: Path, task: str, stack: str, fault: str, expected: set[str]
    ) -> tuple[int, int]:
        case = root / task / stack / (fault or "reference")
        workspace, data = case / "work", case / "data"
        prepare(workspace, task, stack)
        _reference(workspace, task, stack, fault)
        data.mkdir()
        sandbox = Sandbox(stage, stack, workspace, strict_export=True)
        checks = graders[task](partial(_capture_call, sandbox, data), data)
        checks += evaluate_types(sandbox, data, task)
        _assert_outcomes(task, stack, fault, checks, expected)
        return len(checks) - len(expected), len(expected)

    with (
        TemporaryDirectory(prefix=".selfcheck-", dir=HERE) as directory,
        ThreadPoolExecutor(max_workers=8) as executor,
    ):
        futures = {
            (task, stack): [
                executor.submit(run_case, Path(directory), task, stack, fault, expected)
                for fault, expected in {"": set(), **_CONTROLS[task]}.items()
            ]
            for task in TASKS
            for stack in STACKS
        }
        for (task, stack), pending in futures.items():
            passed, failed = map(
                sum, zip(*(work.result() for work in pending), strict=True)
            )
            print(f"{task} {stack}: {passed} passed, {failed} expected failures")
