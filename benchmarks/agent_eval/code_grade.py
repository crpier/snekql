"""Package saved submission code and validate source-cited Astra grades."""

import argparse
import json
import os
import shutil
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from stat import S_ISREG
from typing import Any, BinaryIO

from benchmarks.agent_eval.environment import ASSETS, review_pi
from benchmarks.agent_eval.pilot import _invoke_pi, _write_json
from benchmarks.agent_eval.usage import measure_usage

MODEL = "openai/gpt-6.2-astra"
THINKING = "low"
DEFAULT_LIMIT = 180
MAX_PROMPT_BYTES = 110_000
MAX_SOURCE_BYTES = 90_000
_CACHE_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"}
_VERDICTS = {"compliant", "noncompliant", "insufficient_evidence"}
_FINDINGS = {
    "stack_use",
    "stack_violation",
    "correctness_risk",
    "resource_risk",
    "clarity_risk",
}


@dataclass(frozen=True)
class Packet:
    files: dict[str, str]
    omitted: tuple[str, ...]

    @property
    def sha256(self) -> str:
        canonical = json.dumps(
            {"files": self.files, "omitted": self.omitted}, sort_keys=True
        )
        return sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    kind: str
    detail: str


@dataclass(frozen=True)
class CodeGrade:
    verdict: str
    evidence: tuple[Finding, ...]


def _source(path: Path, limit: int) -> tuple[str, int] | None:
    stat = path.stat(follow_symlinks=False)
    if not S_ISREG(stat.st_mode) or stat.st_size > limit:
        return None
    try:
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) <= limit and b"\x00" not in data:
            return data.decode("utf-8"), len(data)
    except UnicodeDecodeError:
        pass
    return None


def build_packet(workspace: Path) -> Packet:
    if workspace.is_symlink() or not workspace.is_dir():
        message = "Submission must be a real workspace directory"
        raise ValueError(message)
    files: dict[str, str] = {}
    omitted = []
    budget = MAX_SOURCE_BYTES
    for folder, dirs, names in workspace.walk(follow_symlinks=False):
        dirs[:] = sorted(set(dirs) - _CACHE_DIRS)
        for name in sorted(names):
            path = folder / name
            relative = path.relative_to(workspace).as_posix()
            source = _source(path, budget)
            if source is None:
                omitted.append(relative)
            else:
                files[relative], size = source
                budget -= size
    return Packet(files, tuple(sorted(omitted)))


def _invalid(message: str) -> ValueError:
    return ValueError(f"Invalid code grade: {message}")


def _validate_finding(finding: Any, packet: Packet) -> Finding:
    if not isinstance(finding, dict) or set(finding) != {
        "path",
        "line",
        "kind",
        "detail",
    }:
        message = "evidence must have path, line, kind and detail"
        raise _invalid(message)
    path, line, kind, detail = (
        finding[key] for key in ("path", "line", "kind", "detail")
    )
    if not isinstance(path, str) or path not in packet.files or type(line) is not int:
        message = "evidence must cite a source file and line"
        raise _invalid(message)
    if (
        not 1
        <= line
        <= len(packet.files[path].split("\n")) - packet.files[path].endswith("\n")
    ):
        message = "evidence line is out of source range"
        raise _invalid(message)
    if not isinstance(kind, str) or kind not in _FINDINGS:
        message = "unknown evidence kind"
        raise _invalid(message)
    if not isinstance(detail, str) or not detail.strip():
        message = "evidence needs an explanation"
        raise _invalid(message)
    return Finding(path, line, kind, detail)


def validate_grade(answer: str, packet: Packet) -> CodeGrade:
    raw = json.loads(answer)
    if not isinstance(raw, dict) or set(raw) != {"verdict", "evidence"}:
        message = "expected verdict and evidence"
        raise _invalid(message)
    verdict, evidence = raw["verdict"], raw["evidence"]
    if (
        not isinstance(verdict, str)
        or verdict not in _VERDICTS
        or not isinstance(evidence, list)
    ):
        message = "bad verdict or evidence list"
        raise _invalid(message)
    findings = tuple(_validate_finding(item, packet) for item in evidence)
    kinds = {finding.kind for finding in findings}
    if verdict == "compliant" and (
        "stack_use" not in kinds or "stack_violation" in kinds
    ):
        message = "compliant verdict needs stack use and no violations"
        raise _invalid(message)
    if verdict == "noncompliant" and "stack_violation" not in kinds:
        message = "noncompliant verdict needs a violation"
        raise _invalid(message)
    return CodeGrade(verdict, findings)


def _answer(events: BinaryIO) -> str:
    last: str = ""
    for line in events:
        try:
            record = json.loads(line)
        except ValueError, UnicodeError:
            continue
        match record:
            case {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "stopReason": "stop",
                    "content": list() as content,
                },
            }:
                parts: list[str] = []
                for block in content:
                    match block:
                        case {"type": "text", "text": str() as text}:
                            parts.append(text)
                last = "".join(parts)
    return last


def _review_trial(
    source: Path, folder: Path, stack: str, rubric: str, credentials: Path
) -> dict[str, Any]:
    folder.mkdir()
    packet = build_packet(source / "submission")
    prompt = (
        rubric
        + "\n## Review data (JSON)\n"
        + json.dumps(
            {
                "assigned_stack": stack,
                "contract": (source / "prompt.md").read_text(),
                "submission": asdict(packet),
            },
            ensure_ascii=False,
        )
    )
    report: dict[str, Any] = {
        "trial": source.name,
        "stack": stack,
        "submission_sha256": packet.sha256,
        "omitted_files": packet.omitted,
        "grade": None,
    }
    if len(prompt.encode()) > MAX_PROMPT_BYTES:
        report["status"] = "packet_too_large"
        return report
    (folder / "review-prompt.txt").write_text(prompt)
    pi_files = folder / "pi-host"
    command = review_pi(pi_files, credentials)
    try:
        code, elapsed, timed_out = _invoke_pi(
            [*command, "--model", MODEL, "--thinking", THINKING, prompt],
            folder,
            folder,
            DEFAULT_LIMIT,
        )
    finally:
        shutil.rmtree(pi_files)
    with (folder / "events.jsonl").open("rb") as events:
        usage = measure_usage(events, completed=not timed_out and code == 0)
        events.seek(0)
        answer = _answer(events)
    report.update(seconds=elapsed, usage=asdict(usage))
    if timed_out:
        report["status"] = "timeout"
    elif (
        code
        or not usage.settled
        or usage.assistant_error
        or usage.assistant_models != (MODEL,)
    ):
        report["status"] = "infrastructure_error"
    else:
        try:
            report["grade"] = asdict(validate_grade(answer, packet))
        except ValueError as exc:
            report.update(status="invalid_grade", detail=str(exc))
        else:
            report["status"] = "graded"
    return report


def _trials(campaign: Path) -> dict[str, str]:
    saved = json.loads((campaign / "manifest.json").read_text())
    recorded = json.loads((campaign / "results.json").read_text())
    finished = {
        (row["task"], row["replicate"], row["stack"], row.get("condition", "standard"))
        for row in recorded["trials"]
        if row["status"] in {"submitted", "timeout"}
    }
    trials = {}
    for row in saved["schedule"]:
        task, count, stack, condition = (
            row["task"],
            row["replicate"],
            row["stack"],
            row.get("condition", "standard"),
        )
        if (task, count, stack, condition) not in finished:
            continue
        id_ = row.get("id", f"{task}-{count}-{stack}")
        if (
            not isinstance(id_, str)
            or not isinstance(stack, str)
            or Path(id_).name != id_
            or id_ in ("", ".", "..")
        ):
            message = "Unsafe trial identifier or invalid stack"
            raise ValueError(message)
        trials[id_] = stack
    return trials


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--trial", action="append", help="review only the named trial (repeatable)"
    )
    parser.add_argument(
        "--credentials",
        type=Path,
        default=Path(os.environ.get("PI_CODING_AGENT_DIR", Path.home() / ".pi/agent")),
    )
    args = parser.parse_args()
    campaign, output = args.campaign.resolve(), args.output.resolve()
    trials = _trials(campaign)
    selected = args.trial or list(trials)
    if (
        not selected
        or len(set(selected)) != len(selected)
        or set(selected) - trials.keys()
    ):
        parser.error(
            "select unique submitted or timed-out trial identifiers from the campaign"
        )
    output.mkdir(mode=0o700)
    rubric = (ASSETS / "code-grade.md").read_text()
    (output / "rubric.md").write_text(rubric)
    reports = []
    for id_ in selected:
        report = _review_trial(
            campaign / id_,
            output / id_,
            trials[id_],
            rubric,
            args.credentials.resolve(),
        )
        reports.append(report)
        _write_json(
            output / "grades.json",
            {
                "reviewer": MODEL,
                "thinking": THINKING,
                "planned_trials": selected,
                "trials": reports,
            },
        )
        print(
            id_,
            report["status"],
            (report["grade"] or {}).get("verdict", ""),
            flush=True,
        )


if __name__ == "__main__":
    main()
