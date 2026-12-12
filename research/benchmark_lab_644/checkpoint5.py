"""Replay trusted public SELECTs and collect raw named Python row evidence."""

import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NotRequired, TypedDict, cast

from .pilot import Backend, Grade, Lab, Rows, Session, _MariaDB, _SQLite

_DATA = Path(__file__).parent


class Case(TypedDict):
    id: str
    focus: str
    deployment: int
    scope: str
    binds: list[list[int]]
    sql: str | dict[Backend, str]
    labels: dict[str, list[str]]


class _Challenge(TypedDict):
    deployment_1: list[str]
    migration_to_2: list[str]
    cases: list[Case]


class _Fixture(TypedDict):
    seed_1: list[str]
    seed_2: list[str]


def _data(name: str) -> object:
    return json.loads((_DATA / name).read_text(encoding="utf-8"))


def _challenge() -> _Challenge:
    return cast("_Challenge", _data("checkpoint5_inputs.json"))


def _fixtures() -> dict[str, _Fixture]:
    return cast("dict[str, _Fixture]", _data("checkpoint5_fixtures.json"))


@dataclass(frozen=True)
class Observation:
    labels: tuple[str, ...]
    rows: Rows


@dataclass(frozen=True)
class Finding:
    reason: str
    field: str
    row: int | None = None  # zero-based; metadata mismatches have no row


def check_row_contract(
    observation: Observation, labels: dict[str, list[str]]
) -> tuple[Finding, ...]:
    """Report a concrete failing row per named field, not a proof from matching rows."""
    findings: list[Finding] = []
    counts = Counter(observation.labels)
    positions = {label: index for index, label in enumerate(observation.labels)}
    types = {"int": int, "str": str, "None": type(None)}
    for field, permitted in labels.items():
        if counts[field] == 0:
            findings.append(Finding("missing_label", field))
        elif counts[field] > 1:
            findings.append(Finding("duplicate_label", field))
        else:
            for index, row in enumerate(observation.rows):
                value = row[positions[field]]
                if not any(type(value) is types[name] for name in permitted):
                    reason = "unexpected_null" if value is None else "wrong_type"
                    findings.append(Finding(reason, field, index))
                    break
    findings.extend(
        Finding("unexpected_label", field) for field in counts if field not in labels
    )
    return tuple(findings)


type Probe = tuple[str, str, tuple[int, ...]]  # case, fixture, native bind values


async def _select(session: Session, sql: str, params: tuple[int, ...]) -> Observation:
    # The frozen Session interface exposes values but not names. Only this fixture
    # adapter uses native cursors so even an empty projection has observed labels.
    await session.run(f"EXPLAIN {sql}", params)
    if isinstance(session, _SQLite):
        async with session.connection.execute(sql, params) as cursor:
            labels = tuple(column[0] for column in cursor.description or ())
            rows = cast("Rows", tuple(await cursor.fetchall()))
    elif isinstance(session, _MariaDB):
        async with session.connection.cursor() as cursor:
            await cursor.execute(sql, params or None)
            labels = tuple(
                cast("str", column[0]) for column in cursor.description or ()
            )
            rows = cast("Rows", tuple(await cursor.fetchall()))
    else:
        msg = "Expected a disposable lab connection with native result metadata"
        raise TypeError(msg)
    return Observation(labels, rows)


async def observe(lab: Lab, backend: Backend) -> dict[Probe, Observation]:
    """Plan and execute the published cases on each fixture and allowed bind tuple."""
    challenge = _challenge()
    observed: dict[Probe, Observation] = {}
    for fixture_name, fixture in _fixtures().items():
        async with lab.connect() as session:
            await session.run("DROP TABLE IF EXISTS d5_scans")
            await session.run("DROP TABLE IF EXISTS d5_stops")
            for sql in (*challenge["deployment_1"], *fixture["seed_1"]):
                await session.run(sql)
        for deployment in (1, 2):
            if deployment != 1:
                async with lab.connect() as session:
                    for sql in (*challenge["migration_to_2"], *fixture["seed_2"]):
                        await session.run(sql)
            async with lab.connect() as session:
                for case in challenge["cases"]:
                    if case["deployment"] == deployment:
                        query = case["sql"]
                        sql = query if isinstance(query, str) else query[backend]
                        for bind in case["binds"]:
                            params = tuple(bind)
                            observed[case["id"], fixture_name, params] = await _select(
                                session, sql, params
                            )
    return observed


type Status = Literal["guaranteed", "counterexample", "sample_only"]


@dataclass(frozen=True)
class Diagnostic:
    status: Status
    reason: str
    field: str


class _Witness(TypedDict):
    fixture: str
    binds: list[int]
    row: int | None


class _Answer(TypedDict):
    status: Status
    reason: str
    field: str
    witness: NotRequired[_Witness]


def _answer_key(backend: Backend) -> dict[str, _Answer]:
    entries = cast("dict[str, dict[str, _Answer]]", _data("checkpoint5_key.json"))
    return {
        case: choices[backend] if backend in choices else choices["all"]
        for case, choices in entries.items()
    }


def check_evidence(
    backend: Backend, observations: Mapping[Probe, Observation]
) -> tuple[Grade, ...]:
    """Verify expected finite evidence. A clean run does not infer a proof."""
    key = _answer_key(backend)
    fixtures = _fixtures()
    grades: list[Grade] = []
    for case in _challenge()["cases"]:
        name = case["id"]
        answer = key[name]
        probes = [
            (name, fixture, tuple(binds))
            for fixture in fixtures
            for binds in case["binds"]
        ]
        if any(probe not in observations for probe in probes):
            grades.append(Grade(name, ("missing_probe",)))
            continue
        actual = {
            probe: check_row_contract(observations[probe], case["labels"])
            for probe in probes
        }
        verdict: tuple[str, ...] = ()
        if answer["field"] != case["focus"] or case["focus"] not in case["labels"]:
            verdict = ("focus_mismatch",)
        elif (case["scope"] == "sample") != (answer["status"] == "sample_only"):
            verdict = ("scope_mismatch",)
        elif answer["status"] == "counterexample":
            witness = answer["witness"]
            selected = (name, witness["fixture"], tuple(witness["binds"]))
            expected = Finding(answer["reason"], answer["field"], witness["row"])
            if expected not in actual.get(selected, ()):
                verdict = ("missing_witness",)
        elif any(actual.values()):
            verdict = ("unexpected_counterexample",)
        elif answer["status"] == "sample_only" and not any(
            observations[probe].rows for probe in probes
        ):
            verdict = ("no_sample_rows",)
        grades.append(Grade(name, verdict))
    return tuple(grades)


def grade_diagnostics(
    backend: Backend, submitted: Mapping[str, Diagnostic]
) -> tuple[Grade, ...]:
    """Score explicit diagnostic claims, including false positives, without running a checker."""
    key = _answer_key(backend)
    grades: list[Grade] = []
    for case, expected in key.items():
        actual = submitted.get(case)
        findings: list[str] = []
        if actual is None:
            findings.append("missing_diagnostic")
        else:
            if actual.status != expected["status"]:
                findings.append("wrong_status")
            if actual.reason != expected["reason"]:
                findings.append("wrong_reason")
            if actual.field != expected["field"]:
                findings.append("wrong_field")
        grades.append(Grade(case, tuple(findings)))
    grades.extend(
        Grade(case, ("unexpected_diagnostic",))
        for case in sorted(submitted.keys() - key.keys())
    )
    return tuple(grades)
