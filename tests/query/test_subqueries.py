"""Subquery support: column comparison, IN/EXISTS, and scalar subqueries (#118).

A select can now be nested inside another query. The building blocks are:

- Column-to-column comparison (``Order.user_id.eq_col(User.id)``), the predicate
  shape a correlated subquery needs to relate its inner row to the outer row.
- ``IN (subquery)`` / ``NOT IN (subquery)`` against a single-column select.
- ``exists(subquery)`` / ``not_exists(subquery)``, including correlated cases.
- ``scalar(subquery)`` usable in a projection or as a comparison operand.

Parameter ordering follows textual SQL order so inner and outer placeholders stay
aligned on both SQLite and MariaDB.
"""

from __future__ import annotations

from snektest import assert_eq, assert_raises, load_fixture, test

from snekql import mariadb
from snekql.sqlite import (
    QueryCompilationError,
    QueryConstructionError,
    exists,
    insert,
    not_exists,
    scalar,
    select,
)
from tests.helpers import initialized_database, provide_mariadb_server
from tests.query.subquery_models import MariaOrder, MariaUser, Order, User

# --- Slice 1: column-to-column comparison -----------------------------------


@test(mark="fast")
def column_comparison_renders_both_columns() -> None:
    """``eq_col`` compares two columns instead of a column against a value."""

    compiled = (
        select(Order.id)
        .join(User, on=Order.user_id.references(User.id))
        .where(Order.amount.gt_col(User.id))
        .compile()
    )

    expected = " ".join(
        [
            'SELECT "order"."id" FROM "order"',
            'INNER JOIN "user" ON "order"."user_id" = "user"."id"',
            'WHERE ("order"."amount" > "user"."id")',
        ],
    )
    assert_eq(compiled.sql, expected)
    assert_eq(compiled.params, ())


@test(mark="fast")
def column_comparison_against_unscoped_table_is_a_compilation_error() -> None:
    """Comparing against a column whose table is not in scope fails at compile."""

    query = select(Order.id).where(Order.amount.eq_col(User.id))
    with assert_raises(QueryCompilationError):
        _ = query.compile()


# --- Slice 2: IN / NOT IN subquery ------------------------------------------


@test(mark="fast")
def in_subquery_renders_nested_select() -> None:
    """``in_subquery`` nests a single-column select as the membership set."""

    compiled = (
        select(User.id)
        .where(
            User.id.in_subquery(select(Order.user_id).where(Order.amount.gt(100))),
        )
        .compile()
    )

    expected = " ".join(
        [
            'SELECT "id" FROM "user" WHERE',
            '("id" IN (SELECT "order"."user_id" FROM "order"',
            'WHERE ("order"."amount" > ?)))',
        ],
    )
    assert_eq(compiled.sql, expected)
    assert_eq(compiled.params, (100,))


@test(mark="fast")
def not_in_subquery_renders_negated_membership() -> None:
    """``not_in_subquery`` emits ``NOT IN`` against the nested select."""

    compiled = (
        select(User.id)
        .where(
            User.id.not_in_subquery(select(Order.user_id)),
        )
        .compile()
    )

    assert_eq(
        compiled.sql,
        'SELECT "id" FROM "user" WHERE ("id" NOT IN (SELECT "order"."user_id" FROM "order"))',
    )


@test(mark="fast")
def in_subquery_requires_single_column_select() -> None:
    """A model select projects every column, so it is rejected as an IN set."""

    with assert_raises(QueryConstructionError):
        _ = select(User.id).where(
            User.id.in_subquery(
                select(Order)  # ty: ignore[invalid-argument-type]
            )
        )


# --- Slice 3: EXISTS / NOT EXISTS (correlated) ------------------------------


@test(mark="fast")
def correlated_exists_threads_outer_column() -> None:
    """A correlated EXISTS references the outer row via a column comparison."""

    compiled = (
        select(User.id)
        .where(
            exists(
                select(Order.id)
                .where(Order.user_id.eq_col(User.id))
                .where(Order.amount.gt(10)),
            ),
        )
        .compile()
    )

    expected = " ".join(
        [
            'SELECT "id" FROM "user" WHERE (EXISTS (SELECT "order"."id"',
            'FROM "order" WHERE ("order"."user_id" = "user"."id")',
            'AND ("order"."amount" > ?)))',
        ],
    )
    assert_eq(compiled.sql, expected)
    assert_eq(compiled.params, (10,))


@test(mark="fast")
def not_exists_negates_the_subquery() -> None:
    """``not_exists`` emits ``NOT EXISTS`` around the nested select."""

    compiled = (
        select(User.id)
        .where(
            not_exists(select(Order.id).where(Order.user_id.eq_col(User.id))),
        )
        .compile()
    )

    expected = " ".join(
        [
            'SELECT "id" FROM "user" WHERE (NOT EXISTS (SELECT "order"."id"',
            'FROM "order" WHERE ("order"."user_id" = "user"."id")))',
        ],
    )
    assert_eq(compiled.sql, expected)


@test(mark="fast")
def exists_correlation_to_unscoped_table_is_a_compilation_error() -> None:
    """A correlated reference to a table in neither scope fails at compile."""

    query = select(Order.id).where(
        exists(select(Order.id).where(Order.user_id.eq_col(User.id))),
    )
    with assert_raises(QueryCompilationError):
        _ = query.compile()


# --- Slice 4: scalar subqueries ---------------------------------------------


@test(mark="fast")
def scalar_subquery_in_projection_renders_parenthesized_select() -> None:
    """A scalar subquery projects a single value alongside ordinary columns."""

    compiled = select(
        User.id,
        scalar(
            select(Order.amount.sum()).where(Order.user_id.eq_col(User.id)),
        ),
    ).compile()

    expected = " ".join(
        [
            'SELECT "id", (SELECT SUM("order"."amount") FROM "order"',
            'WHERE ("order"."user_id" = "user"."id")) FROM "user"',
        ],
    )
    assert_eq(compiled.sql, expected)
    assert_eq(compiled.params, ())


@test(mark="fast")
def scalar_subquery_cannot_anchor_projection() -> None:
    """A projection must establish its table scope before a scalar slot."""

    with assert_raises(QueryConstructionError):
        _ = select(  # ty: ignore[no-matching-overload]
            scalar(select(Order.amount))
        )

    with assert_raises(QueryConstructionError):
        _ = select(
            scalar(  # ty: ignore[invalid-argument-type]
                select(Order.amount)
            ),
            User.id,
        )


@test(mark="fast")
def scalar_subquery_as_comparison_operand() -> None:
    """A scalar subquery can stand in as a comparison operand."""

    compiled = (
        select(Order.id)
        .where(
            Order.amount.gt_col(scalar(select(Order.amount.avg()))),
        )
        .compile()
    )

    expected = " ".join(
        [
            'SELECT "id" FROM "order" WHERE',
            '("amount" > (SELECT AVG("order"."amount") FROM "order"))',
        ],
    )
    assert_eq(compiled.sql, expected)
    assert_eq(compiled.params, ())


@test(mark="fast")
def scalar_requires_single_column_select() -> None:
    """A scalar subquery must project exactly one column."""

    with assert_raises(QueryConstructionError):
        _ = scalar(select(User))  # ty: ignore[invalid-argument-type]


@test(mark="fast")
def in_subquery_preserves_outer_and_inner_parameter_order() -> None:
    """Bindings before, inside, and after an IN subquery follow textual SQL."""
    compiled = (
        select(User.id)
        .where(
            User.id.gt(1),
            User.id.in_subquery(select(Order.user_id).where(Order.amount.gt(100))),
            User.country.eq("ca"),
        )
        .compile()
    )

    assert_eq(
        compiled.sql,
        'SELECT "id" FROM "user" WHERE ("id" > ?) '
        'AND ("id" IN (SELECT "order"."user_id" FROM "order" '
        'WHERE ("order"."amount" > ?))) AND ("country" = ?)',
    )
    assert_eq(compiled.params, (1, 100, "ca"))
    assert_eq(compiled.backend, "sqlite")


# --- Backend portability ----------------------------------------------------


@test(mark="fast")
def subqueries_are_backend_portable() -> None:
    """MariaDB-owned outer and inner queries use their owning dialect."""

    compiled = (
        mariadb.select(MariaUser.id)
        .where(
            MariaUser.id.in_subquery(
                mariadb.select(MariaOrder.user_id).where(MariaOrder.amount.gt(100)),
            ),
        )
        .compile()
    )

    expected = " ".join(
        [
            "SELECT `id` FROM `user` WHERE",
            "(`id` IN (SELECT `order`.`user_id` FROM `order`",
            "WHERE (`order`.`amount` > %s)))",
        ],
    )
    assert_eq(compiled.sql, expected)
    assert_eq(compiled.params, (100,))
    assert_eq(compiled.backend, "mariadb")


@test(mark="fast")
def mariadb_in_subquery_preserves_outer_and_inner_parameter_order() -> None:
    """MariaDB binds outer and inner values in their textual placeholder order."""
    compiled = (
        mariadb.select(MariaUser.id)
        .where(
            MariaUser.id.gt(1),
            MariaUser.id.in_subquery(
                mariadb.select(MariaOrder.user_id).where(MariaOrder.amount.gt(100)),
            ),
            MariaUser.country.eq("ca"),
        )
        .compile()
    )

    assert_eq(
        compiled.sql,
        "SELECT `id` FROM `user` WHERE (`id` > %s) "
        "AND (`id` IN (SELECT `order`.`user_id` FROM `order` "
        "WHERE (`order`.`amount` > %s))) AND (`country` = %s)",
    )
    assert_eq(compiled.params, (1, 100, "ca"))
    assert_eq(compiled.backend, "mariadb")


# --- Runtime ----------------------------------------------------------------


@test(mark="medium")
async def mariadb_membership_subquery_keeps_pagination() -> None:
    server = await load_fixture(provide_mariadb_server())
    async with (
        await initialized_database(
            server.config(), models=[MariaUser, MariaOrder]
        ) as db,
        db.transaction() as tx,
    ):
        await tx.execute(mariadb.insert(MariaUser(id=1, country="FO")))
        await tx.execute(mariadb.insert(MariaUser(id=2, country="FO")))
        await tx.execute(mariadb.insert(MariaOrder(user_id=1, amount=50)))
        await tx.execute(mariadb.insert(MariaOrder(user_id=2, amount=100)))
        inner = (
            mariadb.select(MariaOrder.user_id)
            .where(MariaOrder.amount.gt(10))
            .order_by(MariaOrder.amount.asc())
        )
        users = mariadb.select(MariaUser.id).where(MariaUser.country.eq("FO"))
        assert_eq(
            await tx.fetch_all(users.where(MariaUser.id.in_subquery(inner.limit(1)))),
            [1],
        )
        assert_eq(
            await tx.fetch_all(
                users.where(MariaUser.id.not_in_subquery(inner.limit(1)))
            ),
            [2],
        )
        assert_eq(
            await tx.fetch_all(users.where(MariaUser.id.in_subquery(inner.offset(1)))),
            [2],
        )


@test(mark="fast")
def mariadb_correlated_paginated_membership_reports_unsupported_scope() -> None:
    inner = (
        mariadb.select(MariaOrder.user_id)
        .where(MariaOrder.user_id.eq_col(MariaUser.id))
        .limit(1)
    )
    query = mariadb.select(MariaUser.id).where(MariaUser.id.in_subquery(inner))
    with assert_raises(QueryCompilationError):
        query.compile()


@test(mark="medium")
async def in_subquery_filters_rows_at_runtime() -> None:
    """IN against a subquery keeps only the correlated outer rows."""

    database = await initialized_database(database=":memory:", models=[User, Order])
    try:
        async with database.transaction() as tx:
            await tx.execute(insert(User(country="us")))
            await tx.execute(insert(User(country="ca")))
            await tx.execute(insert(Order(user_id=1, amount=200)))
            rows = await tx.fetch_all(
                select(User.id)
                .where(
                    User.id.in_subquery(
                        select(Order.user_id).where(Order.amount.gt(100)),
                    ),
                )
                .order_by(User.id.asc()),
            )
    finally:
        await database.close()

    assert_eq(rows, [1])


@test(mark="medium")
async def correlated_exists_filters_rows_at_runtime() -> None:
    """A correlated EXISTS keeps outer rows that have a matching inner row."""

    database = await initialized_database(database=":memory:", models=[User, Order])
    try:
        async with database.transaction() as tx:
            await tx.execute(insert(User(country="us")))
            await tx.execute(insert(User(country="ca")))
            await tx.execute(insert(Order(user_id=1, amount=50)))
            rows = await tx.fetch_all(
                select(User.id)
                .where(
                    exists(
                        select(Order.id).where(Order.user_id.eq_col(User.id)),
                    ),
                )
                .order_by(User.id.asc()),
            )
    finally:
        await database.close()

    assert_eq(rows, [1])


@test(mark="medium")
async def scalar_subquery_projects_per_row_value() -> None:
    """A correlated scalar subquery projects a per-outer-row aggregate."""

    database = await initialized_database(database=":memory:", models=[User, Order])
    try:
        async with database.transaction() as tx:
            await tx.execute(insert(User(country="us")))
            await tx.execute(insert(User(country="ca")))
            await tx.execute(insert(Order(user_id=1, amount=3)))
            await tx.execute(insert(Order(user_id=1, amount=4)))
            rows = await tx.fetch_all(
                select(
                    User.id,
                    scalar(
                        select(Order.amount.sum()).where(
                            Order.user_id.eq_col(User.id),
                        ),
                    ),
                ).order_by(User.id.asc()),
            )
    finally:
        await database.close()

    assert_eq(rows, [(1, 7), (2, None)])


@test(mark="medium")
async def scalar_over_non_nullable_column_decodes_empty_to_none() -> None:
    """A scalar over a NOT NULL column yields ``None`` on an empty match (#203 F10).

    A SQL scalar subquery evaluates to NULL whenever it matches zero rows, even
    over a ``NOT NULL`` inner column, so the projected slot decodes to ``None``
    rather than raising on the inner column's null rejection.
    """

    database = await initialized_database(database=":memory:", models=[User, Order])
    try:
        async with database.transaction() as tx:
            await tx.execute(insert(User(country="us")))
            rows = await tx.fetch_all(
                select(
                    User.id,
                    scalar(select(Order.amount).where(Order.id.eq(-999))),
                ).order_by(User.id.asc()),
            )
    finally:
        await database.close()

    assert_eq(rows, [(1, None)])
