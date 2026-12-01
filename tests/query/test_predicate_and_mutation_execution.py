"""Predicate intent, immutable builders, and mutation execution tests."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from sqlite3 import connect
from tempfile import TemporaryDirectory
from typing import ClassVar, cast

from snektest import assert_eq, assert_is, assert_ne, assert_raises, load_fixture, test

from snekql import mariadb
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
    update,
)
from tests.helpers import SQLITE_CODEC, initialized_database, provide_mariadb_server


def _fetch_rows(database_path: Path, sql: str) -> list[tuple[object, ...]]:
    connection = connect(database_path)
    try:
        cursor = connection.execute(sql)
        return [tuple(row) for row in cursor.fetchall()]
    finally:
        connection.close()


@test(mark="fast")
def predicates_reject_ambiguous_or_invalid_intent() -> None:
    """Predicate helpers reject null ambiguity and invalid membership inputs."""

    class User[S = Pending](Model[S]):
        """Table model used by predicate construction checks."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        id: User.Col[int] = Integer(nullable=False)
        email: User.Col[str] = Text(nullable=False)

    email_eq = cast("Callable[[object], object]", User.email.eq)
    email_ne = cast("Callable[[object], object]", User.email.ne)
    email_not_in = cast("Callable[..., object]", User.email.not_in)

    with assert_raises(QueryConstructionError):
        _ = email_eq(None)

    with assert_raises(QueryConstructionError):
        _ = email_ne(None)

    with assert_raises(QueryConstructionError):
        _ = User.email.in_()  # ty: ignore[no-matching-overload]

    with assert_raises(QueryConstructionError):
        _ = email_not_in("a@example.com", None)

    with assert_raises(QueryConstructionError):
        _ = email_not_in()

    with assert_raises(QueryConstructionError):
        _ = User.email.in_values("")  # ty: ignore[invalid-argument-type]

    with assert_raises(QueryConstructionError):
        _ = User.id.in_values(1)  # ty: ignore[invalid-argument-type]

    with assert_raises(QueryConstructionError):
        _ = User.email.in_values([None])  # ty: ignore[invalid-argument-type]

    with assert_raises(QueryConstructionError):
        _ = User.id.like("1%")  # ty: ignore[no-matching-overload]


@test(mark="fast")
def select_builders_preserve_immutable_composition() -> None:
    """SELECT composition preserves the source query."""

    class User[S = Pending](Model[S]):
        """Table model used by immutable select checks."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        email: User.Col[str] = Text(nullable=False)
        status: User.Col[str] = Text(nullable=False)

    base_query = select(User.email)
    filtered_query = base_query.where(User.status.eq("active"))
    ordered_query = filtered_query.order_by(User.email.asc())
    paged_query = ordered_query.limit(10).limit(2).offset(1)

    assert_ne(filtered_query, base_query)
    assert_ne(ordered_query, filtered_query)

    with assert_raises(QueryConstructionError):
        _ = base_query.where()  # ty: ignore[no-matching-overload]

    with assert_raises(QueryConstructionError):
        _ = base_query.order_by()  # ty: ignore[no-matching-overload]

    assert_eq(base_query.compile().params, ())

    with assert_raises(QueryCompilationError):
        _ = SQLITE_CODEC.compile_write_sql(base_query)

    sql, params = SQLITE_CODEC.compile_select_sql(paged_query)

    expected_sql = (
        'SELECT "email" FROM "user" WHERE ("status" = ?) '
        'ORDER BY "email" ASC LIMIT ? OFFSET ?'
    )
    assert_eq(sql, expected_sql)
    assert_eq(params, ("active", 2, 1))


@test(mark="fast")
def update_compilation_requires_set_and_filter_intent() -> None:
    """Update SQL is parameterized and refuses implicit full-table updates."""

    class User[S = Pending](Model[S]):
        """Table model used by update compilation checks."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        id: User.GenCol[int] = Integer(primary_key=True, default=PENDING_GENERATION)
        email: User.Col[str] = Text(nullable=False)
        status: User.Col[str] = Text(nullable=False)

    base_query = update(User)
    set_query = base_query.set(User.status.to("disabled"))
    filtered_query = set_query.where(User.email.eq("old@example.com"))

    assert_ne(set_query, base_query)
    assert_ne(filtered_query, set_query)

    with assert_raises(QueryConstructionError):
        _ = base_query.set()  # ty: ignore[no-matching-overload]

    with assert_raises(QueryConstructionError):
        _ = set_query.all().where(User.email.eq("old@example.com"))

    with assert_raises(QueryConstructionError):
        _ = filtered_query.all()

    all_query = set_query.all()
    assert_is(all_query.all(), all_query)
    assert_eq(
        SQLITE_CODEC.compile_write_sql(all_query),
        ('UPDATE "user" SET "status" = ?', ("disabled",)),
    )

    with assert_raises(QueryCompilationError):
        _ = SQLITE_CODEC.compile_write_sql(base_query.all())

    with assert_raises(QueryCompilationError):
        _ = SQLITE_CODEC.compile_write_sql(set_query)

    sql, params = SQLITE_CODEC.compile_write_sql(filtered_query)

    assert_eq(sql, 'UPDATE "user" SET "status" = ? WHERE ("email" = ?)')
    assert_eq(params, ("disabled", "old@example.com"))


@test(mark="fast")
def delete_compilation_requires_filter_intent() -> None:
    """Delete SQL requires explicit where() or all() before compilation."""

    class User[S = Pending](Model[S]):
        """Table model used by delete compilation checks."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        email: User.Col[str] = Text(nullable=False)
        status: User.Col[str] = Text(nullable=False)

    base_query = delete(User)
    filtered_query = base_query.where(
        User.status.eq("disabled"),
        User.email.like("%@example.com"),
    )
    all_query = base_query.all()

    assert_ne(filtered_query, base_query)
    assert_is(all_query.all(), all_query)

    with assert_raises(QueryConstructionError):
        _ = base_query.where()  # ty: ignore[no-matching-overload]

    with assert_raises(QueryConstructionError):
        _ = all_query.where(User.status.eq("disabled"))

    with assert_raises(QueryConstructionError):
        _ = filtered_query.all()

    with assert_raises(QueryCompilationError):
        _ = SQLITE_CODEC.compile_write_sql(base_query)

    sql, params = SQLITE_CODEC.compile_write_sql(filtered_query)

    expected_sql = 'DELETE FROM "user" WHERE ("status" = ?) AND ("email" LIKE ?)'
    assert_eq(sql, expected_sql)
    assert_eq(params, ("disabled", "%@example.com"))
    assert_eq(SQLITE_CODEC.compile_write_sql(all_query), ('DELETE FROM "user"', ()))


@test(mark="medium")
async def empty_membership_is_false_in_select_filters() -> None:
    """An empty collection alone or under AND is false, and OR keeps its other arm."""

    class Entry[S = Pending](Model[S]):
        __row_type__: ClassVar[ReadType[Entry[Row]]]
        key: Entry.Col[int] = Integer(primary_key=True)
        status: Entry.Col[str | None] = Text(nullable=True)

    async with (
        await initialized_database(database=":memory:", models=[Entry]) as db,
        db.transaction() as tx,
    ):
        await tx.execute(insert(Entry(key=1, status="active")))
        await tx.execute(insert(Entry(key=2, status=None)))

        query = select(Entry.key).order_by(Entry.key.asc())
        empty = Entry.status.in_values([])
        first_entry = Entry.key.eq(1)
        assert_eq(await tx.fetch_all(query.where(empty)), [])
        assert_eq(await tx.fetch_all(query.where(empty | first_entry)), [1])
        assert_eq(await tx.fetch_all(query.where(empty & first_entry)), [])
        assert_eq(await tx.fetch_all(query.where(~empty)), [1, 2])


@test(mark="medium")
async def empty_membership_deletes_no_rows_in_mariadb() -> None:
    """The empty collection remains an explicit filter in a guarded delete."""

    class Entry[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Entry[mariadb.Row]]]
        key: Entry.Col[int] = mariadb.Integer(primary_key=True)

    server = await load_fixture(provide_mariadb_server())
    async with await initialized_database(server.config(), models=[Entry]) as database:
        async with database.transaction() as tx:
            await tx.execute(mariadb.insert(Entry(key=1)))
            await tx.execute(mariadb.insert(Entry(key=2)))
            deleted = await tx.execute(
                mariadb.delete(Entry).where(Entry.key.in_values(()))
            )

        async with database.transaction() as tx:
            remaining = await tx.fetch_all(
                mariadb.select(Entry.key).order_by(Entry.key.asc())
            )

    assert_eq(deleted, 0)
    assert_eq(remaining, [1, 2])


@test(mark="medium")
async def update_and_delete_execute_against_sqlite() -> None:
    """Mutation queries persist changes through the async transaction runtime."""

    class User[S = Pending](Model[S]):
        """Table model used by mutation execution checks."""

        __row_type__: ClassVar[ReadType[User[Row]]]

        id: User.GenCol[int] = Integer(primary_key=True, default=PENDING_GENERATION)
        email: User.Col[str] = Text(nullable=False)
        status: User.Col[str] = Text(nullable=False, default="active")

    with TemporaryDirectory() as directory:
        database_path = Path(directory) / "app.db"
        database = await initialized_database(database=database_path, models=[User])
        try:
            async with database.transaction() as tx:
                await tx.execute(insert(User(email="a@example.com")))
                await tx.execute(insert(User(email="b@example.com")))
                _ = await tx.execute(
                    update(User)
                    .set(User.status.to("disabled"))
                    .where(User.email.eq("a@example.com")),
                )
                _ = await tx.execute(
                    delete(User).where(User.status.eq("active")),
                )
        finally:
            await database.close()

        rows = _fetch_rows(
            database_path,
            'SELECT "email", "status" FROM "user" ORDER BY "email"',
        )

    assert_eq(rows, [("a@example.com", "disabled")])
