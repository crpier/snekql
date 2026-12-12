"""Update query construction, compilation, and execution acceptance tests."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import ClassVar, cast

from pydantic import NonNegativeInt
from snektest import assert_eq, assert_raises, test

from snekql.sqlite import (
    PENDING_GENERATION,
    CurrentTimestamp,
    Integer,
    Model,
    ModelValidationError,
    Pending,
    QueryConstructionError,
    ReadType,
    Row,
    Text,
    UtcDatetime,
    insert,
    select,
    update,
)
from tests.helpers import SQLITE_CODEC, initialized_database


@test(mark="fast")
def update_compilation_accepts_multiple_quoted_assignments() -> None:
    """Update compiles multiple assignments in caller-provided order."""

    class Order[S = Pending](Model[S]):
        """Table model with identifiers requiring SQLite quoting."""

        __row_type__: ClassVar[ReadType[Order[Row]]]

        __tablename__ = "select"
        status: Order.Col[str] = Text(nullable=False)
        where: Order.Col[str] = Text(nullable=False)

    query = (
        update(Order)
        .set(
            Order.where.to("new"),
            Order.status.to("done"),
        )
        .where(Order.where.ne("old"))
    )

    sql, params = SQLITE_CODEC.compile_write_sql(query)

    expected_sql = 'UPDATE "select" SET "where" = ?, "status" = ? WHERE ("where" != ?)'
    assert_eq(sql, expected_sql)
    assert_eq(params, ("new", "done", "old"))


@test(mark="fast")
def column_assignment_rejects_invalid_logical_value() -> None:
    """Column.to() validates literals against the column's Logical Type."""

    class Transcript[S = Pending](Model[S]):
        """Table model with a constrained update value."""

        __row_type__: ClassVar[ReadType[Transcript[Row]]]

        failed_attempts: Transcript.Col[NonNegativeInt] = Integer(nullable=False)

    with assert_raises(ModelValidationError):
        _ = Transcript.failed_attempts.to(-1)


@test(mark="fast")
def update_returning_appends_model_columns_in_declaration_order() -> None:
    """SQLite update returning() lists every column after RETURNING."""

    class User[S = Pending](Model[S]):
        """Table model updated through RETURNING."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        id: User.GenCol[int] = Integer(primary_key=True, default=PENDING_GENERATION)
        email: User.Col[str] = Text(nullable=False)
        status: User.Col[str] = Text(nullable=False)

    query = (
        update(User)
        .set(User.status.to("disabled"))
        .where(User.email.eq("a@example.com"))
        .returning()
    )

    sql, params = SQLITE_CODEC.compile_write_sql(query)

    expected = 'UPDATE "user" SET "status" = ? WHERE ("email" = ?)'
    expected += ' RETURNING "id", "email", "status"'
    assert_eq(sql, expected)
    assert_eq(params, ("disabled", "a@example.com"))


@test(mark="fast")
def update_set_current_timestamp_renders_server_expression() -> None:
    """A CurrentTimestamp assignment renders inline server SQL with no param."""

    class Doc[S = Pending](Model[S]):
        """Table model with a column refreshed to the server clock on update."""

        __row_type__: ClassVar[ReadType[Doc[Row]]]

        title: Doc.Col[str] = Text(nullable=False)
        edited_at: Doc.Col[UtcDatetime] = Text(nullable=False)

    query = (
        update(Doc)
        .set(Doc.edited_at.to(CurrentTimestamp), Doc.title.to("new"))
        .where(Doc.title.ne("old"))
    )

    sql, params = SQLITE_CODEC.compile_write_sql(query)

    expected_sql = (
        'UPDATE "doc" SET '
        "\"edited_at\" = strftime('%Y-%m-%dT%H:%M:%f', 'now') || '000Z', "
        '"title" = ? WHERE ("title" != ?)'
    )
    assert_eq(sql, expected_sql)
    assert_eq(params, ("new", "old"))


@test(mark="fast")
def update_assignments_must_belong_to_target_model() -> None:
    """Update set() rejects assignments built from another table model."""

    class User[S = Pending](Model[S]):
        """Target table model for ownership checks."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        email: User.Col[str] = Text(nullable=False)

    class AuditLog[S = Pending](Model[S]):
        """Unrelated table model for ownership checks."""

        __row_type__: ClassVar[ReadType[AuditLog[Row]]]

        message: AuditLog.Col[str] = Text(nullable=False)

    set_assignments = cast("Callable[..., object]", update(User).set)

    with assert_raises(QueryConstructionError):
        _ = set_assignments(AuditLog.message.to("wrong table"))


@test(mark="fast")
def update_accepts_generated_and_primary_key_assignments() -> None:
    """Generated and primary key columns are update-assignable (no immutability).

    snekql models no immutable columns (ADR 0006): the update builder guards only
    that an assignment targets the queried model, so both a generated column and a
    primary key compile into ``SET`` like any other column.
    """

    class User[S = Pending](Model[S]):
        """Table model with a primary key and a generated column."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        account_id: User.GenCol[int] = Integer(
            primary_key=True, default=PENDING_GENERATION
        )
        email: User.Col[str] = Text(nullable=False)
        revision: User.GenCol[int] = Integer(default=PENDING_GENERATION)

    query = update(User).set(User.account_id.to(2), User.revision.to(3)).all()

    sql, params = SQLITE_CODEC.compile_write_sql(query)

    assert_eq(sql, 'UPDATE "user" SET "account_id" = ?, "revision" = ?')
    assert_eq(params, (2, 3))


@test(mark="medium")
async def update_returning_yields_updated_models() -> None:
    """SQLite update returning() yields one Row model per updated row."""

    class User[S = Pending](Model[S]):
        """Table model updated through RETURNING execution."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        id: User.GenCol[int] = Integer(primary_key=True, default=PENDING_GENERATION)
        email: User.Col[str] = Text(nullable=False)
        status: User.Col[str] = Text(nullable=False, default="active")

    database = await initialized_database(database=":memory:", models=[User])
    try:
        async with database.transaction() as tx:
            await tx.execute(insert(User(email="a@example.com")))
            await tx.execute(insert(User(email="b@example.com")))

            updated = await tx.execute(
                update(User)
                .set(User.status.to("disabled"))
                .where(User.email.eq("b@example.com"))
                .returning(),
            )
    finally:
        await database.close()

    assert_eq([user.email for user in updated], ["b@example.com"])
    assert_eq([user.status for user in updated], ["disabled"])


@test(mark="medium")
async def update_execute_returns_affected_row_count() -> None:
    """tx.execute(update(...)) returns the count of rows the statement changed."""

    class User[S = Pending](Model[S]):
        """Table model updated through the async runtime."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        id: User.GenCol[int] = Integer(primary_key=True, default=PENDING_GENERATION)
        email: User.Col[str] = Text(nullable=False)
        status: User.Col[str] = Text(nullable=False, default="active")

    database = await initialized_database(database=":memory:", models=[User])
    try:
        async with database.transaction() as tx:
            await tx.execute(insert(User(email="a@example.com")))
            await tx.execute(insert(User(email="b@example.com")))

            all_count = await tx.execute(
                update(User).set(User.status.to("disabled")).all(),
            )
            filtered_count = await tx.execute(
                update(User)
                .set(User.status.to("active"))
                .where(User.email.eq("a@example.com")),
            )
            no_match_count = await tx.execute(
                update(User)
                .set(User.status.to("archived"))
                .where(User.email.eq("missing@example.com")),
            )
            statuses = await tx.fetch_all(
                select(User.status).order_by(User.id.asc()),
            )
    finally:
        await database.close()

    assert_eq(all_count, 2)
    assert_eq(filtered_count, 1)
    assert_eq(no_match_count, 0)
    assert_eq(statuses, ["active", "disabled"])


@test(mark="medium")
async def update_to_current_timestamp_refreshes_value_from_server_clock() -> None:
    """set(col.to(CurrentTimestamp)) refreshes the column from the database clock."""

    class Doc[S = Pending](Model[S]):
        """Table model whose edited_at refreshes to the server clock on update."""

        __row_type__: ClassVar[ReadType[Doc[Row]]]

        id: Doc.GenCol[int] = Integer(primary_key=True, default=PENDING_GENERATION)
        title: Doc.Col[str] = Text(nullable=False)
        edited_at: Doc.Col[UtcDatetime] = Text(nullable=False)

    database = await initialized_database(database=":memory:", models=[Doc])
    try:
        async with database.transaction() as tx:
            await tx.execute(
                insert(
                    Doc(
                        title="draft",
                        edited_at=UtcDatetime(datetime(2000, 1, 1, tzinfo=UTC)),
                    )
                ),
            )
            _ = await tx.execute(
                update(Doc).set(Doc.edited_at.to(CurrentTimestamp)).all(),
            )
            refreshed = await tx.fetch_one(select(Doc.edited_at))
    finally:
        await database.close()

    # Server-filled ISO-8601 UTC sorts lexicographically, so a refreshed value is
    # strictly greater than the explicit epoch-era value written on insert.
    assert_eq(refreshed > UtcDatetime(datetime(2000, 1, 1, tzinfo=UTC)), True)


@test(mark="medium")
async def update_writes_a_server_default_generated_timestamp() -> None:
    """One GenCol fills from the server clock on insert and is writable on update.

    The managed-timestamp use case (ADR 0006): ``updated_at`` is omitted on insert
    so the database fills it via ``default=PENDING_GENERATION, server_default=CurrentTimestamp``, then the same
    generated column accepts both an explicit value and a ``CurrentTimestamp``
    refresh on update -- assignments the old immutability guard rejected.
    """

    class Memory[S = Pending](Model[S]):
        """Table model whose updated_at is server-filled yet update-writable."""

        __row_type__: ClassVar[ReadType[Memory[Row]]]

        id: Memory.GenCol[int] = Integer(primary_key=True, default=PENDING_GENERATION)
        content: Memory.Col[str] = Text(nullable=False)
        updated_at: Memory.GenCol[UtcDatetime] = Text(
            default=PENDING_GENERATION, server_default=CurrentTimestamp
        )

    explicit = UtcDatetime(datetime(2000, 1, 1, tzinfo=UTC))
    database = await initialized_database(database=":memory:", models=[Memory])
    try:
        async with database.transaction() as tx:
            await tx.execute(insert(Memory(content="first")))
            filled = await tx.fetch_one(select(Memory.updated_at))

            _ = await tx.execute(
                update(Memory).set(Memory.updated_at.to(explicit)).all(),
            )
            overwritten = await tx.fetch_one(select(Memory.updated_at))

            _ = await tx.execute(
                update(Memory).set(Memory.updated_at.to(CurrentTimestamp)).all(),
            )
            refreshed = await tx.fetch_one(select(Memory.updated_at))
    finally:
        await database.close()

    # Insert omitted the column, so the database supplied the value.
    assert isinstance(filled, UtcDatetime)
    # A generated column now accepts an explicit update value...
    assert_eq(overwritten, explicit)
    # ...and a server-clock refresh, which lands past the epoch-era value.
    assert isinstance(refreshed, UtcDatetime)
    assert_eq(refreshed > explicit, True)
