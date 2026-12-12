"""Delete query construction, compilation, and execution acceptance tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar, cast

from snektest import (
    assert_eq,
    assert_is,
    assert_ne,
    assert_raises,
    test,
)

from snekql.sqlite import (
    PENDING_GENERATION,
    Integer,
    Model,
    Pending,
    QueryCompilationError,
    QueryConstructionError,
    ReadType,
    Row,
    Text,
    delete,
    insert,
    select,
)
from tests.helpers import SQLITE_CODEC, initialized_database


@test(mark="fast")
def delete_compilation_quotes_identifiers_and_parameterizes_filters() -> None:
    """Delete compiles quoted table and column names with bound parameters."""

    class Order[S = Pending](Model[S]):
        """Table model with identifiers requiring SQLite quoting."""

        __row_type__: ClassVar[ReadType[Order[Row]]]

        __tablename__ = "select"
        status: Order.Col[str] = Text(nullable=False)
        where: Order.Col[str] = Text(nullable=False)

    query = delete(Order).where(
        Order.where.ne("old"),
        Order.status.eq("done"),
    )

    sql, params = SQLITE_CODEC.compile_write_sql(query)

    expected_sql = 'DELETE FROM "select" WHERE ("where" != ?) AND ("status" = ?)'
    assert_eq(sql, expected_sql)
    assert_eq(params, ("old", "done"))


@test(mark="fast")
def delete_returning_appends_projected_columns() -> None:
    """SQLite delete returning(col, col) appends the projected columns."""

    class User[S = Pending](Model[S]):
        """Table model deleted through RETURNING."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        id: User.GenCol[int] = Integer(primary_key=True, default=PENDING_GENERATION)
        email: User.Col[str] = Text(nullable=False)
        status: User.Col[str] = Text(nullable=False)

    query = (
        delete(User)
        .where(User.status.eq("disabled"))
        .returning(
            User.id,
            User.email,
        )
    )

    sql, params = SQLITE_CODEC.compile_write_sql(query)

    expected = 'DELETE FROM "user" WHERE ("status" = ?) RETURNING "id", "email"'
    assert_eq(sql, expected)
    assert_eq(params, ("disabled",))


@test(mark="fast")
def delete_predicates_must_belong_to_target_model() -> None:
    """Delete where() rejects predicates built from another table model."""

    class User[S = Pending](Model[S]):
        """Target table model for ownership checks."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        email: User.Col[str] = Text(nullable=False)

    class AuditLog[S = Pending](Model[S]):
        """Unrelated table model for ownership checks."""

        __row_type__: ClassVar[ReadType[AuditLog[Row]]]

        message: AuditLog.Col[str] = Text(nullable=False)

    where = cast("Callable[..., object]", delete(User).where)

    with assert_raises(QueryConstructionError):
        _ = where(AuditLog.message.eq("wrong table"))

    with assert_raises(QueryConstructionError):
        _ = where(AuditLog.message.in_values([]))


@test(mark="fast")
def delete_requires_exactly_one_filter_intent() -> None:
    """Delete requires exactly one of where() or all() before compilation."""

    class User[S = Pending](Model[S]):
        """Table model used by explicit delete intent checks."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        email: User.Col[str] = Text(nullable=False)
        status: User.Col[str] = Text(nullable=False)

    base_query = delete(User)
    filtered_query = base_query.where(User.status.eq("disabled"))
    all_query = base_query.all()

    assert_ne(filtered_query, base_query)
    assert_is(all_query.all(), all_query)

    with assert_raises(QueryConstructionError):
        _ = base_query.where()  # ty: ignore[no-matching-overload]

    with assert_raises(QueryConstructionError):
        _ = filtered_query.all()

    with assert_raises(QueryConstructionError):
        _ = all_query.where(User.status.eq("disabled"))

    with assert_raises(QueryCompilationError):
        _ = SQLITE_CODEC.compile_write_sql(base_query)

    assert_eq(SQLITE_CODEC.compile_write_sql(all_query), ('DELETE FROM "user"', ()))


@test(mark="medium")
async def delete_returning_yields_deleted_projection() -> None:
    """SQLite delete returning(col) yields one decoded value per deleted row."""

    class User[S = Pending](Model[S]):
        """Table model deleted through RETURNING execution."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        id: User.GenCol[int] = Integer(primary_key=True, default=PENDING_GENERATION)
        email: User.Col[str] = Text(nullable=False)
        status: User.Col[str] = Text(nullable=False, default="active")

    database = await initialized_database(database=":memory:", models=[User])
    try:
        async with database.transaction() as tx:
            await tx.execute(insert(User(email="a@example.com")))
            await tx.execute(insert(User(email="b@example.com", status="disabled")))

            deleted = await tx.execute(
                delete(User).where(User.status.eq("disabled")).returning(User.email),
            )
            remaining = await tx.fetch_all(select(User.email))
    finally:
        await database.close()

    assert_eq(deleted, ["b@example.com"])
    assert_eq(remaining, ["a@example.com"])


@test(mark="medium")
async def delete_execute_returns_affected_row_count() -> None:
    """tx.execute(delete(...)) returns the count of rows deleted."""

    class User[S = Pending](Model[S]):
        """Table model deleted through the async runtime."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        id: User.GenCol[int] = Integer(primary_key=True, default=PENDING_GENERATION)
        email: User.Col[str] = Text(nullable=False)
        status: User.Col[str] = Text(nullable=False, default="active")

    database = await initialized_database(database=":memory:", models=[User])
    try:
        async with database.transaction() as tx:
            await tx.execute(insert(User(email="a@example.com")))
            await tx.execute(
                insert(User(email="b@example.com", status="disabled")),
            )

            no_match_count = await tx.execute(
                delete(User).where(User.status.eq("archived")),
            )
            filtered_count = await tx.execute(
                delete(User).where(User.status.eq("disabled")),
            )
            remaining_after_filtered = await tx.fetch_all(
                select(User.email).order_by(User.email.asc()),
            )
            all_count = await tx.execute(delete(User).all())
            remaining_after_all = await tx.fetch_all(select(User.email))
    finally:
        await database.close()

    assert_eq(no_match_count, 0)
    assert_eq(filtered_count, 1)
    assert_eq(remaining_after_filtered, ["a@example.com"])
    assert_eq(all_count, 1)
    assert_eq(remaining_after_all, [])
