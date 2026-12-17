"""Public seams of the independent Candidate Laboratory prototypes."""

from string.templatelib import Template

from snektest import assert_eq, assert_raises, test

from research.candidate_lab_643 import builder, explicit_sql, template_sql, visits
from research.candidate_lab_643.core import Dialect, QueryContractError, raw_read
from research.candidate_lab_643.filters import Sort
from research.candidate_lab_643.runner import fetch_sqlite
from research.candidate_lab_643.visits import QueueFilter, decode_summary
from snekql import sqlite


@test()
def raw_read_passes_native_sql_and_separate_bindings() -> None:
    value = "night's queue"
    query = raw_read(Dialect.SQLITE, "SELECT ? AS label", (value,), lambda row: row)
    assert_eq((query.sql, query.params), ("SELECT ? AS label", (value,)))


@test()
async def legacy_value_does_not_escape_as_a_typed_visit() -> None:
    secret = "not-an-integer-893"
    query = raw_read(
        Dialect.SQLITE,
        "SELECT ? AS visit_id, NULL AS reviewer",
        (secret,),
        decode_summary,
    )
    async with (
        await sqlite.Database.initialize(database=":memory:") as db,
        db.transaction() as tx,
    ):
        with assert_raises(QueryContractError) as caught:
            await fetch_sqlite(tx, query)
    error = caught.exception
    assert_eq((error.kind, error.location), ("runtime", "result.visit_id"))
    assert secret not in str(error)


@test()
def builder_preserves_scope_across_helper_and_branch() -> None:
    def narrow(query: builder.Select, status: str | None) -> builder.Select:
        return (
            query.where_eq(visits.VISIT.col("status"), status)
            if status is not None
            else query
        )

    v, r = visits.VISIT, visits.REVIEWER
    base = builder.select(
        visits.MAPPING, visit_id=v.col("visit_id"), reviewer=r.col("display_name")
    )
    base = (
        base.left_join()
        .where_eq(v.col("site_id"), 8)
        .order_by(v.col("visit_id"), Sort.ASC)
    )
    query = narrow(base, "pending").compile(Dialect.MARIADB, visits.SUMMARY)
    assert_eq(
        query.sql,
        "SELECT v.visit_id AS visit_id, r.display_name AS reviewer FROM visit v "
        "LEFT JOIN reviewer r ON v.site_id = r.site_id AND v.reviewer_id = r.reviewer_id "
        "WHERE v.site_id = %s AND v.status = %s ORDER BY v.visit_id ASC",
    )
    assert_eq(query.params, (8, "pending"))
    assert_eq(narrow(base, None).compile(Dialect.MARIADB, visits.SUMMARY).params, (8,))


@test()
def template_read_checks_shape_without_interpolating_the_value() -> None:
    site = 8
    status = "editor's queue"
    statement = (
        t"SELECT v.visit_id AS visit_id, r.display_name AS reviewer FROM visit v "
        t"LEFT JOIN reviewer r ON v.site_id = r.site_id AND v.reviewer_id = r.reviewer_id "
        t"WHERE v.site_id = {site} AND v.status = {status} ORDER BY v.visit_id ASC"
    )
    query = template_sql.check_select(Dialect.SQLITE, visits.MAPPING, statement).into(
        visits.SUMMARY
    )
    assert_eq(
        query.sql,
        "SELECT v.visit_id AS visit_id, r.display_name AS reviewer FROM visit v "
        "LEFT JOIN reviewer r ON v.site_id = r.site_id AND v.reviewer_id = r.reviewer_id "
        "WHERE v.site_id = ? AND v.status = ? ORDER BY v.visit_id ASC",
    )
    assert_eq(query.params, (8, status))


@test()
def builder_write_requires_both_keys_before_dispatch() -> None:
    update = builder.update(visits.VISIT, "priority", 12).where_eq("site_id", 8)
    with assert_raises(QueryContractError) as caught:
        update.compile(Dialect.SQLITE)
    assert_eq(
        (caught.exception.kind, caught.exception.location), ("invalid", "write.scope")
    )
    ready = update.where_eq("visit_id", 4).compile(Dialect.SQLITE)
    assert_eq(
        ready.sql, "UPDATE visit SET priority = ? WHERE site_id = ? AND visit_id = ?"
    )
    assert_eq(ready.params, (12, 8, 4))


@test()
def template_write_rejects_missing_site_at_sql_span() -> None:
    priority, site, visit = 12, 8, 4
    with assert_raises(QueryContractError) as caught:
        template_sql.check_update(
            Dialect.MARIADB,
            visits.VISIT,
            t"UPDATE visit SET priority = {priority} WHERE visit_id = {visit}",
        )
    issue = caught.exception
    assert_eq(
        (issue.kind, issue.location, issue.span), ("invalid", "write.scope", (30, 48))
    )
    write = template_sql.check_update(
        Dialect.MARIADB,
        visits.VISIT,
        t"UPDATE visit SET priority = {priority} WHERE site_id = {site} AND visit_id = {visit}",
    )
    assert_eq(write.params, (12, 8, 4))
    assert_eq(
        write.sql, "UPDATE visit SET priority = %s WHERE site_id = %s AND visit_id = %s"
    )


@test()
def builder_distinguishes_empty_filter_from_omission() -> None:
    v, r = visits.VISIT, visits.REVIEWER
    base = builder.select(
        visits.MAPPING, visit_id=v.col("visit_id"), reviewer=r.col("display_name")
    )
    base = (
        base.left_join()
        .where_eq(v.col("site_id"), 8)
        .order_by(v.col("visit_id"), Sort.ASC)
    )
    empty = base.where_in(v.col("priority"), ()).compile(Dialect.SQLITE, visits.SUMMARY)
    include_null = base.where_in(v.col("priority"), (9, None)).compile(
        Dialect.SQLITE, visits.SUMMARY
    )
    assert empty.sql.endswith(" AND (1 = 0) ORDER BY v.visit_id ASC")
    assert include_null.sql.endswith(
        " AND (v.priority IN (?) OR v.priority IS NULL) ORDER BY v.visit_id ASC"
    )
    assert_eq((empty.params, include_null.params), ((8,), (8, 9)))


@test()
def template_lists_keep_null_out_of_the_in_binding() -> None:
    def suffix(values: tuple[int, ...], *, include_null: bool) -> Template:
        if include_null:
            return t" AND (v.priority IN ({values}) OR v.priority IS NULL) ORDER BY v.visit_id DESC"
        return t" AND (v.priority IN ({values})) ORDER BY v.visit_id ASC"

    site = 8
    base = (
        t"SELECT v.visit_id AS visit_id, r.display_name AS reviewer FROM visit v "
        t"LEFT JOIN reviewer r ON v.site_id = r.site_id AND v.reviewer_id = r.reviewer_id "
        t"WHERE v.site_id = {site}"
    )
    empty = template_sql.check_select(
        Dialect.SQLITE, visits.MAPPING, base + suffix((), include_null=False)
    ).into(visits.SUMMARY)
    nullable = template_sql.check_select(
        Dialect.SQLITE, visits.MAPPING, base + suffix((9,), include_null=True)
    ).into(visits.SUMMARY)
    assert empty.sql.endswith(" AND (1 = 0) ORDER BY v.visit_id ASC")
    assert nullable.sql.endswith(
        " AND (v.priority IN (?) OR v.priority IS NULL) ORDER BY v.visit_id DESC"
    )
    assert_eq((empty.params, nullable.params), ((8,), (8, 9)))


@test()
def explicit_runner_preserves_literal_structure_and_binds_helper_filters() -> None:
    status = "editor's queue"
    query = explicit_sql.queue(
        Dialect.MARIADB, QueueFilter(8, status, (None, 3, 5), Sort.DESC)
    )
    assert_eq(query.params, (8, status, 3, 5))
    assert query.sql.endswith(
        "WHERE v.site_id = %s AND v.status = %s AND (v.priority IN (%s, %s) OR v.priority IS NULL) "
        "ORDER BY v.visit_id DESC"
    )


@test()
def joining_a_declared_nonnull_id_does_not_prove_a_nonnull_result() -> None:
    v, r = visits.VISIT, visits.REVIEWER
    bad = builder.select(
        visits.MAPPING, visit_id=r.col("reviewer_id"), reviewer=r.col("display_name")
    )
    with assert_raises(QueryContractError) as built:
        bad.left_join().where_eq(v.col("site_id"), 8).compile(
            Dialect.SQLITE, visits.SUMMARY
        )
    assert_eq(
        (built.exception.location, built.exception.expectation),
        ("visit_id", "a non-null integer"),
    )

    site = 8
    statement = (
        t"SELECT r.reviewer_id AS visit_id, r.display_name AS reviewer FROM visit v "
        t"LEFT JOIN reviewer r ON v.site_id = r.site_id AND v.reviewer_id = r.reviewer_id "
        t"WHERE v.site_id = {site} ORDER BY v.visit_id ASC"
    )
    no_contract = template_sql.check_select(Dialect.SQLITE, visits.MAPPING, statement)
    assert_eq(no_contract.structural.params, (8,))
    with assert_raises(QueryContractError) as checked:
        no_contract.into(visits.SUMMARY)
    issue = checked.exception
    assert_eq(
        (issue.kind, issue.location, issue.span), ("invalid", "visit_id", (7, 20))
    )
    assert "LEFT JOIN" in issue.repair


@test()
def template_cannot_drop_the_site_equality_from_the_declared_join() -> None:
    site = 8
    statement = (
        t"SELECT v.visit_id AS visit_id, r.display_name AS reviewer FROM visit v "
        t"LEFT JOIN reviewer r ON v.reviewer_id = r.reviewer_id "
        t"WHERE v.site_id = {site} ORDER BY v.visit_id ASC"
    )
    with assert_raises(QueryContractError) as caught:
        template_sql.check_select(Dialect.SQLITE, visits.MAPPING, statement)
    issue = caught.exception
    assert_eq((issue.kind, issue.location), ("invalid", "JOIN"))
    assert issue.span is not None
    assert "all ON equalities" in issue.repair


@test()
def unsupported_template_shape_is_not_an_invalid_sql_verdict() -> None:
    site = 8
    statement = (
        t"WITH scoped AS (SELECT visit_id FROM visit WHERE site_id = {site}) "
        t"SELECT visit_id AS visit_id, NULL AS reviewer FROM scoped ORDER BY visit_id"
    )
    with assert_raises(QueryContractError) as caught:
        template_sql.check_select(Dialect.SQLITE, visits.MAPPING, statement)
    assert_eq(caught.exception.kind, "unsupported")


@test()
def string_holes_cannot_become_template_syntax() -> None:
    site, order = 8, "DESC /* private sort choice */"
    statement = (
        t"SELECT v.visit_id AS visit_id, r.display_name AS reviewer FROM visit v "
        t"LEFT JOIN reviewer r ON v.site_id = r.site_id AND v.reviewer_id = r.reviewer_id "
        t"WHERE v.site_id = {site} ORDER BY v.visit_id {order}"
    )
    with assert_raises(QueryContractError) as caught:
        template_sql.check_select(Dialect.MARIADB, visits.MAPPING, statement)
    assert_eq(caught.exception.kind, "unsupported")
    assert order not in str(caught.exception)
