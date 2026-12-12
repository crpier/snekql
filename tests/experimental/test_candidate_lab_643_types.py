"""Imported typed consumer for ty; this file is not a database test."""

from typing import assert_type

from research.candidate_lab_643 import builder, explicit_sql, template_sql
from research.candidate_lab_643.core import Dialect, Read, Row
from research.candidate_lab_643.runner import fetch_mariadb, fetch_sqlite
from research.candidate_lab_643.visits import QueueFilter, VisitSummary
from snekql import mariadb, sqlite


async def consume_ordinary_results(
    tx: sqlite.Transaction, options: QueueFilter
) -> list[VisitSummary]:
    dialect = Dialect.SQLITE
    built = assert_type(builder.queue(dialect, options), Read[VisitSummary])
    checked = template_sql.checked_queue(dialect, options)
    assert_type(await fetch_sqlite(tx, checked.structural), list[Row])
    parsed = assert_type(
        await fetch_sqlite(tx, checked.into_summary()), list[VisitSummary]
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
