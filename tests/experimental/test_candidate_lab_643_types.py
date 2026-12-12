"""Imported typed consumer for ty; this file is not a database test."""

from typing import assert_type

from research.candidate_lab_643 import explicit_sql, specimens, visits
from research.candidate_lab_643.core import Dialect, Read, Row
from research.candidate_lab_643.preflight import FixtureProbe, Observation
from research.candidate_lab_643.runner import fetch_mariadb, fetch_sqlite
from research.candidate_lab_643.static_example.consumer import LatestSample, latest_read
from research.candidate_lab_643.visits import QueueFilter, VisitSummary
from snekql import mariadb, sqlite


async def consume_ordinary_results(
    tx: sqlite.Transaction, options: QueueFilter
) -> list[VisitSummary]:
    dialect = Dialect.SQLITE
    built = assert_type(visits.build_queue(dialect, options), Read[VisitSummary])
    checked = visits.checked_queue(dialect, options)
    assert_type(await fetch_sqlite(tx, checked.structural), list[Row])
    parsed = assert_type(
        await fetch_sqlite(tx, checked.into(visits.SUMMARY)), list[VisitSummary]
    )
    explicit = assert_type(explicit_sql.queue(dialect, options), Read[VisitSummary])
    for result in parsed:
        assert_type(result.visit_id, int)
        assert_type(result.reviewer, str | None)
    return [*await fetch_sqlite(tx, built), *parsed, *await fetch_sqlite(tx, explicit)]


async def consume_mariadb_results(
    tx: mariadb.Transaction, options: QueueFilter
) -> list[VisitSummary]:
    return await fetch_mariadb(tx, explicit_sql.queue(Dialect.MARIADB, options))


async def consume_specimen_cards(
    tx: sqlite.Transaction, section: str
) -> list[specimens.SpecimenCard]:
    dialect = Dialect.SQLITE
    built = assert_type(
        specimens.build_catalog(dialect, section), Read[specimens.SpecimenCard]
    )
    checked = assert_type(
        specimens.check_catalog(dialect, section), Read[specimens.SpecimenCard]
    )
    cards = await fetch_sqlite(tx, checked)
    for card in cards:
        assert_type(card.title, str)
        assert_type(card.mass, int)
        assert_type(card.room, str | None)
    return [*await fetch_sqlite(tx, built), *cards]


async def observe_structural_sql(probe: FixtureProbe, query: Read[Row]) -> Observation:
    return assert_type(await probe.check(query), Observation)


async def consume_window_report(
    tx: mariadb.Transaction, station: int
) -> list[LatestSample]:
    report = assert_type(
        latest_read(Dialect.MARIADB, station, detailed=True), Read[LatestSample]
    )
    samples = assert_type(await fetch_mariadb(tx, report), list[LatestSample])
    for sample in samples:
        assert_type(sample.quality, int | None)
    return samples


async def consume_report(
    tx: sqlite.Transaction, site_id: int
) -> list[explicit_sql.VisitLoad]:
    report = assert_type(
        explicit_sql.queue_load(Dialect.SQLITE, site_id, "queued"),
        Read[explicit_sql.VisitLoad],
    )
    rows = await fetch_sqlite(tx, report)
    for row in rows:
        assert_type(row.priority_sum, int | None)
    return rows
