"""Trusted public specimens for testing checkpoint-3 oracle sensitivity."""

from decimal import Decimal
from typing import cast

from .checkpoint3 import ScoreRows
from .pilot import Rows, Session


def _score_pairs(rows: Rows) -> ScoreRows:
    # MariaDB SUM(INT) can return Decimal, while the interface exposes integer cents.
    return tuple(
        (cast("int", key), int(cast("int | Decimal", cents))) for key, cents in rows
    )


async def scoreboard_exists(session: Session) -> ScoreRows:
    rows = await session.run(
        "SELECT a.id, COALESCE(SUM(s.cents), 0) AS total "
        "FROM lab_cp3_accounts a LEFT JOIN lab_cp3_sales s ON a.id = s.account_id "
        "AND EXISTS (SELECT 1 FROM lab_cp3_flags f WHERE f.sale_id = s.id "
        "AND f.flag IN ('paid', 'verified')) "
        "GROUP BY a.id ORDER BY total DESC, a.id ASC"
    )
    return _score_pairs(rows)


async def scoreboard_fold(session: Session) -> ScoreRows:
    totals = {
        cast("int", key): 0
        for (key,) in await session.run("SELECT id FROM lab_cp3_accounts")
    }
    booked = {
        key
        for (key,) in await session.run(
            "SELECT sale_id FROM lab_cp3_flags WHERE flag IN ('paid', 'verified')"
        )
    }
    for key, account, cents in await session.run(
        "SELECT id, account_id, cents FROM lab_cp3_sales"
    ):
        if key in booked:
            totals[cast("int", account)] += cast("int", cents)
    return tuple(sorted(totals.items(), key=lambda row: (-row[1], row[0])))


async def _score_join_marks(session: Session, *, distinct_amounts: bool) -> ScoreRows:
    # These are fixed expressions defining the two public mutants, not input strings.
    amount = "SUM(DISTINCT sm.cents)" if distinct_amounts else "SUM(sm.cents)"
    rows = await session.run(
        f"SELECT a.id, COALESCE({amount}, 0) AS total "  # noqa: S608 - fixed specimen SQL
        "FROM lab_cp3_accounts a LEFT JOIN ("
        "SELECT s.account_id, s.cents FROM lab_cp3_sales s JOIN lab_cp3_flags f "
        "ON s.id = f.sale_id WHERE f.flag IN ('paid', 'verified')"
        ") sm ON a.id = sm.account_id GROUP BY a.id ORDER BY total DESC, a.id ASC"
    )
    return _score_pairs(rows)


async def scoreboard_join_multiplies(session: Session) -> ScoreRows:
    return await _score_join_marks(session, distinct_amounts=False)


async def scoreboard_distinct_amounts(session: Session) -> ScoreRows:
    return await _score_join_marks(session, distinct_amounts=True)


async def scoreboard_reverse_ties(session: Session) -> ScoreRows:
    rows = await scoreboard_exists(session)
    return tuple(sorted(rows, key=lambda row: (row[1], row[0]), reverse=True))


async def scoreboard_sales_only(session: Session) -> ScoreRows:
    rows = await session.run(
        "SELECT s.account_id, SUM(CASE WHEN EXISTS ("
        "SELECT 1 FROM lab_cp3_flags f WHERE f.sale_id = s.id "
        "AND f.flag IN ('paid', 'verified')) THEN s.cents ELSE 0 END) AS total "
        "FROM lab_cp3_sales s GROUP BY s.account_id ORDER BY total DESC, s.account_id ASC"
    )
    return _score_pairs(rows)


async def _has_service_code(session: Session) -> bool:
    if session.bind == "?":
        columns = await session.run("PRAGMA table_info(lab_cp3_deliveries)")
        return any(column[1] == "service_code" for column in columns)
    return bool(
        await session.run(
            "SELECT 1 FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = 'lab_cp3_deliveries' AND COLUMN_NAME = 'service_code'"
        )
    )


async def _ensure_service_code(session: Session) -> bool:
    if await _has_service_code(session):
        return False
    await session.run(
        "ALTER TABLE lab_cp3_deliveries ADD COLUMN service_code VARCHAR(12)"
    )
    return True


async def _fill_missing_service_codes(session: Session) -> None:
    await session.run(
        "UPDATE lab_cp3_deliveries SET service_code = "
        "CASE priority WHEN 1 THEN 'express' WHEN 0 THEN 'standard' END "
        "WHERE service_code IS NULL AND priority IN (0, 1)"
    )


async def delivery_set_based(session: Session) -> None:
    await _ensure_service_code(session)
    await _fill_missing_service_codes(session)


async def delivery_rowwise(session: Session) -> None:
    await _ensure_service_code(session)
    codes = {0: "standard", 1: "express"}
    for key, priority in await session.run(
        "SELECT id, priority FROM lab_cp3_deliveries WHERE service_code IS NULL"
    ):
        if isinstance(priority, int) and priority in codes:
            mark = session.bind
            await session.run(
                f"UPDATE lab_cp3_deliveries SET service_code = {mark} "  # noqa: S608 - driver markers
                f"WHERE id = {mark} AND service_code IS NULL",
                (codes[priority], cast("int", key)),
            )


async def delivery_reclassifies(session: Session) -> None:
    await _ensure_service_code(session)
    await session.run(
        "UPDATE lab_cp3_deliveries SET service_code = "
        "CASE priority WHEN 1 THEN 'express' WHEN 0 THEN 'standard' END "
        "WHERE priority IN (0, 1)"
    )


async def delivery_only_on_add(session: Session) -> None:
    if await _ensure_service_code(session):
        await _fill_missing_service_codes(session)


async def delivery_default_express(session: Session) -> None:
    if not await _has_service_code(session):
        await session.run(
            "ALTER TABLE lab_cp3_deliveries ADD COLUMN service_code VARCHAR(12) DEFAULT 'express'"
        )
        # Repair existing rows but leave the default in place for future writes.
        await session.run("UPDATE lab_cp3_deliveries SET service_code = NULL")
    await _fill_missing_service_codes(session)


async def delivery_not_null_default_express(session: Session) -> None:
    if not await _has_service_code(session):
        await session.run(
            "ALTER TABLE lab_cp3_deliveries ADD COLUMN service_code VARCHAR(12) NOT NULL DEFAULT 'express'"
        )
        await session.run(
            "UPDATE lab_cp3_deliveries SET service_code = 'standard' WHERE priority = 0"
        )
    await _fill_missing_service_codes(session)
