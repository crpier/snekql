"""Independent fixture and result oracle for the station inspection report."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from itertools import pairwise
from sqlite3 import DatabaseError
from typing import Literal

from pymysql.err import MySQLError

from .pilot import Grade, Lab, Rows, Scalar, Session

type Revision = Literal[1, 2]
type ReportRows = tuple[tuple[int, int | None, int], ...]
type StationReport = Callable[[Session, Revision, int], Awaitable[ReportRows]]


@dataclass(frozen=True)
class WorkObservation:
    scenario: str
    calls: int
    returned_rows: int


@dataclass(frozen=True)
class ReportReplay:
    behavior: tuple[Grade, ...]
    work: tuple[WorkObservation, ...]
    growth: tuple[Grade, ...]


@dataclass(slots=True)
class _Meter:
    _session: Session
    calls: int = 0
    returned_rows: int = 0

    @property
    def bind(self) -> str:
        return self._session.bind

    async def run(self, sql: str, params: tuple[Scalar, ...] = ()) -> Rows:
        self.calls += 1
        rows = await self._session.run(sql, params)
        self.returned_rows += len(rows)
        return rows


@dataclass(frozen=True)
class _Case:
    name: str
    revision: Revision
    cutoff: int
    expected: ReportRows
    history: int | None = (
        None  # added inspections per staffed station; None is not a work probe
    )
    empty: bool = False


_V1_AT_20: ReportRows = (
    (3, 101, 13),
    (10, 207, 0),
    (28, 301, 5),
    (71, None, 0),
    (95, None, 0),
)
_V2_AT_20: ReportRows = (
    (3, 104, 40),
    (10, 207, 0),
    (28, None, 0),
    (71, None, 0),
    (95, None, 0),
)
_V2_AT_19: ReportRows = (
    (3, 101, 13),
    (10, 204, 8),
    (28, 301, 5),
    (71, None, 0),
    (95, None, 0),
)
_CASES = (
    _Case("v1_base", 1, 20, _V1_AT_20, history=0),
    _Case("v2_base", 2, 20, _V2_AT_20, history=0),
    _Case("v2_before_withdrawal", 2, 19, _V2_AT_19),
    _Case("v1_empty", 1, 20, (), empty=True),
    _Case("v1_history_8", 1, 20, _V1_AT_20, history=8),
    _Case("v1_history_32", 1, 20, _V1_AT_20, history=32),
    _Case("v2_history_8", 2, 20, _V2_AT_20, history=8),
    _Case("v2_history_32", 2, 20, _V2_AT_20, history=32),
)


async def _seed(session: Session, case: _Case) -> None:
    for statement in (
        "DROP TABLE IF EXISTS r4_withdrawals",
        "DROP TABLE IF EXISTS r4_measurements",
        "DROP TABLE IF EXISTS r4_inspections",
        "DROP TABLE IF EXISTS r4_stations",
        "CREATE TABLE r4_stations (station_id INT NOT NULL PRIMARY KEY)",
        (
            "CREATE TABLE r4_inspections (inspection_id INT NOT NULL PRIMARY KEY, "
            "station_id INT NOT NULL, inspected_tick INT NOT NULL, quality INT NOT NULL, "
            "FOREIGN KEY (station_id) REFERENCES r4_stations (station_id))"
        ),
        (
            "CREATE TABLE r4_measurements (inspection_id INT NOT NULL, measurement_no INT NOT NULL, "
            "units INT NOT NULL, PRIMARY KEY (inspection_id, measurement_no), "
            "FOREIGN KEY (inspection_id) REFERENCES r4_inspections (inspection_id))"
        ),
    ):
        await session.run(statement)
    if case.empty:
        return
    await session.run("INSERT INTO r4_stations VALUES (95), (3), (71), (28), (10)")
    await session.run(
        "INSERT INTO r4_inspections VALUES (104, 3, 12, 9), (102, 3, 21, 99), "
        "(91, 3, 10, 9), (80, 3, 19, 8), (101, 3, 12, 9), (204, 10, 11, 7), "
        "(207, 10, 20, 7), (301, 28, 5, 20), (901, 95, 21, 99)"
    )
    await session.run(
        "INSERT INTO r4_measurements VALUES (101, 10, 3), (101, 2, 3), (101, 100, 7), "
        "(104, 1, 40), (91, 1, 50), (80, 1, 60), (102, 1, 70), (204, 1, 8), (301, 1, 5), (901, 1, 4)"
    )
    if case.revision != 1:
        await session.run(
            "CREATE TABLE r4_withdrawals (inspection_id INT NOT NULL PRIMARY KEY, "
            "withdrawn_tick INT NOT NULL, FOREIGN KEY (inspection_id) REFERENCES r4_inspections (inspection_id))"
        )
        await session.run(
            "INSERT INTO r4_withdrawals VALUES (101, 20), (207, 21), (301, 20)"
        )
    if case.history:
        await _seed_history(session, case.history)


async def _seed_history(session: Session, per_station: int) -> None:
    history = tuple(
        (10_000 + 100 * station + offset, station)
        for station in (3, 10)
        for offset in range(per_station)
    )
    mark = session.bind
    checks = ", ".join([f"({mark}, {mark}, 1, 0)"] * len(history))
    measures = ", ".join([f"({mark}, 1, 2)"] * len(history))
    await session.run(
        f"INSERT INTO r4_inspections VALUES {checks}",  # noqa: S608 - fixture placeholders only
        tuple(value for pair in history for value in pair),
    )
    await session.run(
        f"INSERT INTO r4_measurements VALUES {measures}",  # noqa: S608 - fixture placeholders only
        tuple(key for key, _station in history),
    )


def _report_shape(value: object) -> bool:
    fields_per_row = 3
    return type(value) is tuple and all(
        type(row) is tuple
        and len(row) == fields_per_row
        and type(row[0]) is int
        and (row[1] is None or type(row[1]) is int)
        and type(row[2]) is int
        for row in value
    )


async def _snapshot(session: Session, revision: Revision) -> tuple[Rows, ...]:
    queries = (
        "SELECT * FROM r4_stations ORDER BY station_id",
        "SELECT * FROM r4_inspections ORDER BY inspection_id",
        "SELECT * FROM r4_measurements ORDER BY inspection_id, measurement_no",
    )
    if revision != 1:
        queries += ("SELECT * FROM r4_withdrawals ORDER BY inspection_id",)
    return tuple([await session.run(query) for query in queries])


async def grade_station_report(lab: Lab, application: StationReport) -> ReportReplay:
    grades: list[Grade] = []
    work: list[WorkObservation] = []
    for case in _CASES:
        async with lab.connect() as observer:
            await _seed(observer, case)
            before = await _snapshot(observer, case.revision)
        async with lab.connect() as session:
            meter = _Meter(session)
            try:
                reported = await application(meter, case.revision, case.cutoff)
            except Exception as exc:
                findings = (f"execution_error:{type(exc).__name__}",)
            else:
                if not _report_shape(reported):
                    findings = ("wrong_output_type",)
                else:
                    findings = () if reported == case.expected else ("wrong_rows",)
        async with lab.connect() as observer:
            try:
                after = await _snapshot(observer, case.revision)
            except (DatabaseError, MySQLError) as exc:
                findings += (f"state_unreadable:{type(exc).__name__}",)
            else:
                if after != before:
                    findings += ("persisted_state",)
        grades.append(Grade(case.name, findings))
        work.append(WorkObservation(case.name, meter.calls, meter.returned_rows))
    return ReportReplay(tuple(grades), tuple(work), _growth(work))


def _growth(work: list[WorkObservation]) -> tuple[Grade, ...]:
    growth: list[Grade] = []
    for revision in (1, 2):
        probes = sorted(
            (
                (case.history, point)
                for case, point in zip(_CASES, work, strict=True)
                if case.revision == revision and case.history is not None
            ),
            key=lambda probe: probe[0],
        )
        findings: list[str] = []
        if any(b.calls > a.calls for (_, a), (_, b) in pairwise(probes)):
            findings.append("call_growth")
        if any(
            b.returned_rows > a.returned_rows for (_, a), (_, b) in pairwise(probes)
        ):
            findings.append("returned_rows_growth")
        growth.append(Grade(f"v{revision}_history_growth", tuple(findings)))
    return tuple(growth)
