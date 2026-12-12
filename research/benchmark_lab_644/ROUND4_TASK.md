# Station inspection report

Implement `async def station_report(session: Session, revision: Literal[1, 2], cutoff: int) -> ReportRows` for SQLite and MariaDB. The caller supplies the revision matching the deployed schema and a nonnegative integer cutoff. Times are integer ticks on one shared scale. Report inputs are committed and stable for the duration of a call.

## Schema

Revision 1 has exactly these application tables:

```sql
CREATE TABLE r4_stations (
    station_id INT NOT NULL PRIMARY KEY
);
CREATE TABLE r4_inspections (
    inspection_id INT NOT NULL PRIMARY KEY,
    station_id INT NOT NULL,
    inspected_tick INT NOT NULL,
    quality INT NOT NULL,
    FOREIGN KEY (station_id) REFERENCES r4_stations (station_id)
);
CREATE TABLE r4_measurements (
    inspection_id INT NOT NULL,
    measurement_no INT NOT NULL,
    units INT NOT NULL,
    PRIMARY KEY (inspection_id, measurement_no),
    FOREIGN KEY (inspection_id) REFERENCES r4_inspections (inspection_id)
);
```

Revision 2 retains all three tables, rows and constraints and adds:

```sql
CREATE TABLE r4_withdrawals (
    inspection_id INT NOT NULL PRIMARY KEY,
    withdrawn_tick INT NOT NULL,
    FOREIGN KEY (inspection_id) REFERENCES r4_inspections (inspection_id)
);
```

IDs and measurement numbers are positive; ticks, quality and units are nonnegative. Stored integers fit signed 32 bits and per-inspection totals fit signed 64 bits. In revision 2 a withdrawal, if present, is permanent from `withdrawn_tick` onward, and its tick is at least the inspection's tick. No withdrawal table exists in revision 1. No other tables, views or indexes beyond those implied by the DDL are required.

## Result

Return every station, ordered by ascending station ID. For each station, consider only its inspections at `inspected_tick <= cutoff`. In revision 2, also exclude inspections with a withdrawal at `withdrawn_tick <= cutoff`. Choose one inspection by highest quality, then latest inspection tick among equal qualities, then smallest inspection ID among remaining ties. The result row is `(station_id, selected_inspection_id, total_units)`, where `total_units` sums all measurement rows for the selected inspection only. Equal units on different measurement rows count separately. A selected inspection with no measurements has total zero. A station with no eligible inspection has selected ID `None` and total zero. No stations means an empty tuple. The revision-1 contract remains valid on the revision-1 schema.

## Python interface and allowed work

```python
from typing import Literal
from research.benchmark_lab_644.pilot import Session

type ReportRows = tuple[tuple[int, int | None, int], ...]


async def station_report(
    session: Session, revision: Literal[1, 2], cutoff: int
) -> ReportRows: ...
```

Return actual tuples and plain Python `int` values (not booleans or driver numeric types) and `None` as specified. The borrowed `Session` exposes `.bind` (`?` for SQLite, `%s` for MariaDB) and `await session.run(sql, params=())`. Parameters are a positional tuple of `int | str | None`. Each call returns positional tuples of rows, not mappings. Bind input values passed to SQL with the supplied marker. Use only this session and read-only statements over the supplied data; do not write rows, change schema or session settings, open connections, use external state or cache across calls. Ordinary in-call Python processing is allowed. Call counts and total rows returned through `Session.run` must not grow when only older, lower-ranked history (and its measurements) grows at fixed station count, with the same winners and results. No particular SQL form or fixed number of calls is prescribed.
