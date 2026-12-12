"""Trusted public specimens for the station inspection report."""

from decimal import Decimal
from typing import Literal, cast

from .pilot import Rows, Session
from .round4 import ReportRows, Revision


def _typed(rows: Rows) -> ReportRows:
    # MariaDB returns Decimal for SUM(INT); the application interface wants int.
    return tuple(
        (
            cast("int", station),
            cast("int | None", inspection),
            int(cast("int | Decimal", units)),
        )
        for station, inspection, units in rows
    )


def _eligible(
    revision: Revision, mark: str, cutoff: int, *, late_withdrawal: bool = False
) -> tuple[str, tuple[int, ...]]:
    tick = min(cutoff, 2**31 - 1)  # all stored ticks fit signed 32 bits
    base = f"i.inspected_tick <= {mark}"
    if revision == 1:
        return base, (tick,)
    operator = "<" if late_withdrawal else "<="
    predicate = (
        f"{base} AND NOT EXISTS (SELECT 1 FROM r4_withdrawals w "  # noqa: S608 - fixed operators and driver markers
        f"WHERE w.inspection_id = i.inspection_id AND w.withdrawn_tick {operator} {mark})"
    )
    return predicate, (tick, tick)


async def _windowed(
    session: Session,
    revision: Revision,
    cutoff: int,
    *,
    fault: Literal["high_id", "late_withdrawal", "distinct_units"] | None = None,
) -> ReportRows:
    predicate, params = _eligible(
        revision, session.bind, cutoff, late_withdrawal=fault == "late_withdrawal"
    )
    direction = "DESC" if fault == "high_id" else "ASC"
    units = "DISTINCT m.units" if fault == "distinct_units" else "m.units"
    return _typed(
        await session.run(
            "WITH ranked AS (SELECT i.station_id, i.inspection_id, "  # noqa: S608 - fixed specimen SQL with bound ticks
            "ROW_NUMBER() OVER (PARTITION BY i.station_id "
            f"ORDER BY i.quality DESC, i.inspected_tick DESC, i.inspection_id {direction}) AS place "
            f"FROM r4_inspections i WHERE {predicate}) "
            f"SELECT s.station_id, r.inspection_id, COALESCE(SUM({units}), 0) "
            "FROM r4_stations s LEFT JOIN ranked r ON r.station_id = s.station_id AND r.place = 1 "
            "LEFT JOIN r4_measurements m ON m.inspection_id = r.inspection_id "
            "GROUP BY s.station_id, r.inspection_id ORDER BY s.station_id",
            params,
        )
    )


async def station_report(
    session: Session, revision: Revision, cutoff: int
) -> ReportRows:
    return await _windowed(session, revision, cutoff)


async def station_report_high_id(
    session: Session, revision: Revision, cutoff: int
) -> ReportRows:
    return await _windowed(session, revision, cutoff, fault="high_id")


async def station_report_late_withdrawal(
    session: Session, revision: Revision, cutoff: int
) -> ReportRows:
    return await _windowed(session, revision, cutoff, fault="late_withdrawal")


async def station_report_distinct_units(
    session: Session, revision: Revision, cutoff: int
) -> ReportRows:
    return await _windowed(session, revision, cutoff, fault="distinct_units")


async def station_report_correlated(
    session: Session, revision: Revision, cutoff: int
) -> ReportRows:
    predicate, params = _eligible(revision, session.bind, cutoff)
    return _typed(
        await session.run(
            "SELECT s.station_id, winner.inspection_id, COALESCE(("  # noqa: S608 - fixed specimen SQL with bound ticks
            "SELECT SUM(m.units) FROM r4_measurements m WHERE m.inspection_id = winner.inspection_id), 0) "
            "FROM r4_stations s LEFT JOIN r4_inspections winner ON winner.inspection_id = ("
            f"SELECT i.inspection_id FROM r4_inspections i WHERE i.station_id = s.station_id AND {predicate} "
            "ORDER BY i.quality DESC, i.inspected_tick DESC, i.inspection_id ASC LIMIT 1) ORDER BY s.station_id",
            params,
        )
    )


async def station_report_fold_history(
    session: Session, revision: Revision, cutoff: int
) -> ReportRows:
    """Correct in-call fold that unnecessarily transfers the full history."""
    stations = cast(
        "tuple[tuple[int], ...]",
        await session.run("SELECT station_id FROM r4_stations ORDER BY station_id"),
    )
    inspections = cast(
        "tuple[tuple[int, int, int, int], ...]",
        await session.run(
            "SELECT inspection_id, station_id, inspected_tick, quality FROM r4_inspections"
        ),
    )
    measurements = cast(
        "tuple[tuple[int, int], ...]",
        await session.run("SELECT inspection_id, units FROM r4_measurements"),
    )
    withdrawn: set[int] = set()
    if revision != 1:
        withdrawals = cast(
            "tuple[tuple[int, int], ...]",
            await session.run(
                "SELECT inspection_id, withdrawn_tick FROM r4_withdrawals"
            ),
        )
        withdrawn = {key for key, tick in withdrawals if tick <= cutoff}
    winners: dict[int, tuple[int, int, int]] = {}
    for key, station, tick, quality in inspections:
        if tick <= cutoff and key not in withdrawn:
            priority = (quality, tick, -key)
            if station not in winners or priority > winners[station]:
                winners[station] = priority
    totals: dict[int, int] = {}
    for key, units in measurements:
        totals[key] = totals.get(key, 0) + units
    report: list[tuple[int, int | None, int]] = []
    for (station,) in stations:
        priority = winners.get(station)
        key = -priority[2] if priority is not None else None
        report.append((station, key, totals.get(key, 0) if key is not None else 0))
    return tuple(report)
