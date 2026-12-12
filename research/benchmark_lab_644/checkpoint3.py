"""Independent oracles for the checkpoint-3 public contracts."""

from collections.abc import Awaitable, Callable
from sqlite3 import DatabaseError

from pymysql.err import MySQLError

from .pilot import Grade, Lab, Rows, Session

type ScoreRows = tuple[tuple[int, int], ...]
type Scoreboard = Callable[[Session], Awaitable[ScoreRows]]
type DeliveryUpgrade = Callable[[Session], Awaitable[None]]


async def _score_inputs(session: Session) -> tuple[Rows, Rows, Rows]:
    return (
        await session.run("SELECT id FROM lab_cp3_accounts ORDER BY id"),
        await session.run(
            "SELECT id, account_id, cents FROM lab_cp3_sales ORDER BY id"
        ),
        await session.run(
            "SELECT sale_id, flag FROM lab_cp3_flags ORDER BY sale_id, flag"
        ),
    )


async def _seed_scores(session: Session, scenario: str) -> None:
    await session.run("DROP TABLE IF EXISTS lab_cp3_flags")
    await session.run("DROP TABLE IF EXISTS lab_cp3_sales")
    await session.run("DROP TABLE IF EXISTS lab_cp3_accounts")
    await session.run("CREATE TABLE lab_cp3_accounts (id INT NOT NULL PRIMARY KEY)")
    await session.run(
        "CREATE TABLE lab_cp3_sales (id INT NOT NULL PRIMARY KEY, account_id INT NOT NULL, "
        "cents INT NOT NULL, FOREIGN KEY (account_id) REFERENCES lab_cp3_accounts (id))"
    )
    await session.run(
        "CREATE TABLE lab_cp3_flags (sale_id INT NOT NULL, flag VARCHAR(12) NOT NULL, "
        "PRIMARY KEY (sale_id, flag), FOREIGN KEY (sale_id) REFERENCES lab_cp3_sales (id))"
    )
    if scenario == "no_sales":
        await session.run("INSERT INTO lab_cp3_accounts VALUES (74), (2)")
        await session.run("INSERT INTO lab_cp3_sales VALUES (101, 2, 55)")
        await session.run("INSERT INTO lab_cp3_flags VALUES (101, 'paid')")
    elif scenario == "fanout_and_ties":
        await session.run("INSERT INTO lab_cp3_accounts VALUES (9), (30), (5), (21)")
        await session.run(
            "INSERT INTO lab_cp3_sales VALUES "
            "(101, 5, 40), (102, 5, 40), (103, 9, 80), (104, 21, 20), (105, 30, 100), (106, 21, 999)"
        )
        await session.run(
            "INSERT INTO lab_cp3_flags VALUES "
            "(101, 'paid'), (101, 'verified'), (102, 'paid'), (103, 'verified'), (104, 'paid'), (105, 'other')"
        )
    else:
        await session.run("INSERT INTO lab_cp3_accounts VALUES (28), (3), (17)")
        await session.run(
            "INSERT INTO lab_cp3_sales VALUES (101, 3, 70), (102, 17, 40), (103, 28, 500)"
        )
        await session.run(
            "INSERT INTO lab_cp3_flags VALUES (101, 'paid'), (102, 'paid'), (103, 'other')"
        )


def _score_shape(value: object) -> bool:
    fields_per_row = 2
    return type(value) is tuple and all(
        type(row) is tuple
        and len(row) == fields_per_row
        and all(type(cell) is int for cell in row)
        for row in value
    )


async def grade_scoreboard(lab: Lab, application: Scoreboard) -> tuple[Grade, ...]:
    """Judge accounts, cents, ties and read-only behavior without inspecting SQL."""
    grades: list[Grade] = []
    for scenario, expected in (
        ("simple", ((3, 70), (17, 40), (28, 0))),
        ("fanout_and_ties", ((5, 80), (9, 80), (21, 20), (30, 0))),
        ("no_sales", ((2, 55), (74, 0))),
    ):
        async with lab.connect() as observer:
            await _seed_scores(observer, scenario)
            before = await _score_inputs(observer)
        async with lab.connect() as session:
            try:
                reported = await application(session)
            except Exception as exc:
                findings = [f"execution_error:{type(exc).__name__}"]
            else:
                if not _score_shape(reported):
                    findings = ["wrong_output_type"]
                else:
                    findings = [] if reported == expected else ["wrong_rows"]
        async with lab.connect() as observer:
            try:
                after = await _score_inputs(observer)
            except (DatabaseError, MySQLError) as exc:
                findings.append(f"state_unreadable:{type(exc).__name__}")
            else:
                if after != before:
                    findings.append("persisted_state")
        grades.append(Grade(scenario, tuple(findings)))
    return tuple(grades)


async def _seed_deliveries(session: Session, *, partial: bool) -> None:
    await session.run("DROP TABLE IF EXISTS lab_cp3_deliveries")
    await session.run(
        "CREATE TABLE lab_cp3_deliveries (id INT NOT NULL PRIMARY KEY, "
        "priority INT, note VARCHAR(24) NOT NULL)"
    )
    if partial:
        await session.run(
            "ALTER TABLE lab_cp3_deliveries ADD COLUMN service_code VARCHAR(12)"
        )
        await session.run(
            "INSERT INTO lab_cp3_deliveries (id, priority, note, service_code) VALUES "
            "(10, 1, 'override', 'manual'), (11, 0, 'pending', NULL), "
            "(12, NULL, 'explicit', 'manual'), (13, NULL, 'unknown', NULL)"
        )
    else:
        await session.run(
            "INSERT INTO lab_cp3_deliveries (id, priority, note) VALUES "
            "(1, 1, 'ready'), (2, 0, 'queued'), (3, NULL, 'unknown')"
        )


async def _delivery_step(
    lab: Lab, application: DeliveryUpgrade, scenario: str, expected: Rows
) -> Grade:
    findings: list[str] = []
    async with lab.connect() as session:
        try:
            reported = await application(session)
        except Exception as exc:
            findings.append(f"execution_error:{type(exc).__name__}")
        else:
            if reported is not None:
                findings.append("wrong_output_type")
    async with lab.connect() as observer:
        try:
            actual = await observer.run(
                "SELECT id, priority, note, service_code FROM lab_cp3_deliveries ORDER BY id"
            )
        except (DatabaseError, MySQLError) as exc:
            findings.append(f"state_unreadable:{type(exc).__name__}")
        else:
            if actual != expected:
                findings.append("persisted_state")
    return Grade(scenario, tuple(findings))


async def _grade_missing_code_writes(lab: Lab, application: DeliveryUpgrade) -> Grade:
    scenario = "missing_code_writes"
    async with lab.connect() as observer:
        await _seed_deliveries(observer, partial=False)
        # Isolate future NULL writes from the earlier fixture's legacy NULL row.
        await observer.run("DELETE FROM lab_cp3_deliveries WHERE priority IS NULL")
    setup = await _delivery_step(
        lab,
        application,
        scenario,
        ((1, 1, "ready", "express"), (2, 0, "queued", "standard")),
    )
    if setup.findings:
        return setup

    findings: list[str] = []
    for kind, insert, expected in (
        (
            "explicit_null",
            "INSERT INTO lab_cp3_deliveries (id, priority, note, service_code) VALUES (50, 1, 'explicit', NULL)",
            (50, 1, "explicit", None),
        ),
        (
            "omitted_code",
            "INSERT INTO lab_cp3_deliveries (id, priority, note) VALUES (90, 0, 'omitted')",
            (90, 0, "omitted", None),
        ),
    ):
        async with lab.connect() as writer:
            try:
                await writer.run(insert)
            except DatabaseError, MySQLError:
                findings.append(f"{kind}_write_blocked")
                continue
        # Observe the committed write before a second backfill can hide a default.
        async with lab.connect() as observer:
            try:
                actual = await observer.run(
                    "SELECT id, priority, note, service_code FROM lab_cp3_deliveries "  # noqa: S608 - driver marker
                    f"WHERE id = {observer.bind}",
                    (expected[0],),
                )
            except (DatabaseError, MySQLError) as exc:
                findings.append(f"{kind}_state_unreadable:{type(exc).__name__}")
            else:
                if actual != (expected,):
                    findings.append(f"{kind}_wrong_row")
    return Grade(scenario, tuple(findings))


async def grade_delivery(lab: Lab, application: DeliveryUpgrade) -> tuple[Grade, ...]:
    """Replay the transition after a legacy writer and from partial state."""
    async with lab.connect() as observer:
        await _seed_deliveries(observer, partial=False)
    initial = await _delivery_step(
        lab,
        application,
        "initial_upgrade",
        (
            (1, 1, "ready", "express"),
            (2, 0, "queued", "standard"),
            (3, None, "unknown", None),
        ),
    )

    async with lab.connect() as legacy_writer:
        try:
            await legacy_writer.run(
                "UPDATE lab_cp3_deliveries SET priority = 0 WHERE id = 1"
            )
            await legacy_writer.run(
                "INSERT INTO lab_cp3_deliveries (id, priority, note) VALUES (4, 1, 'late')"
            )
        except DatabaseError, MySQLError:
            blocked = True
        else:
            blocked = False
    if blocked:
        replay = Grade("legacy_writer_replay", ("legacy_writer_blocked",))
    else:
        replay = await _delivery_step(
            lab,
            application,
            "legacy_writer_replay",
            (
                (1, 0, "ready", "express"),
                (2, 0, "queued", "standard"),
                (3, None, "unknown", None),
                (4, 1, "late", "express"),
            ),
        )

    async with lab.connect() as observer:
        await _seed_deliveries(observer, partial=True)
    partial = await _delivery_step(
        lab,
        application,
        "partial_upgrade",
        (
            (10, 1, "override", "manual"),
            (11, 0, "pending", "standard"),
            (12, None, "explicit", "manual"),
            (13, None, "unknown", None),
        ),
    )
    missing_code_writes = await _grade_missing_code_writes(lab, application)
    return initial, replay, partial, missing_code_writes
