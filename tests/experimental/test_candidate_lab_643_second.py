"""A different application uses the same public authoring interfaces."""

from snektest import assert_eq, assert_raises, test

from research.candidate_lab_643 import builder, specimens, template_sql
from research.candidate_lab_643.core import Dialect, IssueKind, QueryContractError
from research.candidate_lab_643.filters import Sort
from research.candidate_lab_643.runner import execute_sqlite, fetch_sqlite
from snekql import sqlite


@test()
def builder_lowers_a_second_mapping_for_mariadb() -> None:
    s, c = specimens.SPECIMEN, specimens.CABINET
    query = (
        builder.select(
            specimens.MAPPING,
            title=s.col("title"),
            mass=s.col("mass_g"),
            room=c.col("room"),
        )
        .left_join()
        .where_eq(s.col("section"), "fossils")
        .order_by(s.col("barcode"), Sort.ASC)
        .compile(Dialect.MARIADB, specimens.CARD)
    )
    assert_eq(
        query.sql,
        "SELECT s.title AS title, s.mass_g AS mass, c.room AS room FROM specimen s "
        "LEFT JOIN cabinet c ON s.cabinet_no = c.cabinet_no WHERE s.section = %s ORDER BY s.barcode ASC",
    )
    assert_eq(query.params, ("fossils",))


@test()
def builder_update_enforces_a_different_text_scope() -> None:
    update = builder.update(specimens.SPECIMEN, "mass_g", 271)
    with assert_raises(QueryContractError) as missing:
        update.compile(Dialect.MARIADB)
    assert_eq(
        (missing.exception.kind, missing.exception.location),
        (IssueKind.INVALID, "write.scope"),
    )
    with assert_raises(QueryContractError):
        update.where_eq("section", "fossils").compile(Dialect.MARIADB)
    write = update.where_eq("barcode", "Q'12").compile(Dialect.MARIADB)
    assert_eq(write.sql, "UPDATE specimen SET mass_g = %s WHERE barcode = %s")
    assert_eq(write.params, (271, "Q'12"))


@test()
def template_lowers_a_second_mapping_with_bindings_in_text_order() -> None:
    masses, section = (271, 300), "depositor's shelf"
    template = (
        t"SELECT s.title AS title, s.mass_g AS mass, c.room AS room FROM specimen s "
        t"LEFT JOIN cabinet c ON s.cabinet_no = c.cabinet_no "
        t"WHERE (s.mass_g IN ({masses})) AND s.section = {section} ORDER BY s.barcode DESC"
    )
    query = template_sql.check_select(
        Dialect.MARIADB, specimens.MAPPING, template
    ).into(specimens.CARD)
    assert query.sql.endswith(
        "WHERE (s.mass_g IN (%s, %s)) AND s.section = %s ORDER BY s.barcode DESC"
    )
    assert_eq(query.params, (271, 300, section))


@test()
def template_update_enforces_a_different_text_scope() -> None:
    mass, barcode, section = 271, "Q'12", "fossils"
    with assert_raises(QueryContractError) as wrong:
        template_sql.check_update(
            Dialect.MARIADB,
            specimens.SPECIMEN,
            t"UPDATE specimen SET mass_g = {mass} WHERE section = {section}",
        )
    assert_eq(
        (wrong.exception.kind, wrong.exception.location),
        (IssueKind.INVALID, "write.scope"),
    )
    write = template_sql.check_update(
        Dialect.MARIADB,
        specimens.SPECIMEN,
        t"UPDATE specimen SET mass_g = {mass} WHERE barcode = {barcode}",
    )
    assert_eq(write.sql, "UPDATE specimen SET mass_g = %s WHERE barcode = %s")
    assert_eq(write.params, (mass, barcode))


@test()
def builder_membership_uses_the_mapped_column_not_a_fixed_field() -> None:
    s, c = specimens.SPECIMEN, specimens.CABINET
    base = builder.select(
        specimens.MAPPING,
        title=s.col("title"),
        mass=s.col("mass_g"),
        room=c.col("room"),
    )
    base = base.left_join().where_eq(s.col("section"), "fossils")
    filtered = base.where_in(s.col("mass_g"), (271, None)).compile(
        Dialect.MARIADB, specimens.CARD
    )
    empty = base.where_in(s.col("mass_g"), ()).compile(Dialect.MARIADB, specimens.CARD)
    assert filtered.sql.endswith(
        "WHERE s.section = %s AND (s.mass_g IN (%s) OR s.mass_g IS NULL)"
    )
    assert empty.sql.endswith("WHERE s.section = %s AND (1 = 0)")
    assert_eq((filtered.params, empty.params), (("fossils", 271), ("fossils",)))


@test()
async def second_application_reads_and_updates_on_real_sqlite() -> None:
    migrations = {
        "001_specimens": """
            CREATE TABLE cabinet (cabinet_no INTEGER PRIMARY KEY, room TEXT NOT NULL);
            CREATE TABLE specimen (
                barcode TEXT PRIMARY KEY NOT NULL, title TEXT NOT NULL, section TEXT NOT NULL,
                mass_g INTEGER NOT NULL, cabinet_no INTEGER REFERENCES cabinet(cabinet_no)
            );
            INSERT INTO cabinet VALUES (1, 'West wing');
            INSERT INTO specimen VALUES ('Q''12', 'Ammonite', 'fossils', 200, 1),
                                        ('T-4', 'Trilobite', 'fossils', 12, NULL),
                                        ('U-5', 'Basalt', 'rocks', 51, 1);
        """
    }
    dialect = Dialect.SQLITE
    built = specimens.build_catalog(dialect, "fossils")
    checked = specimens.check_catalog(dialect, "fossils")
    before = [
        specimens.SpecimenCard("Ammonite", 200, "West wing"),
        specimens.SpecimenCard("Trilobite", 12, None),
    ]
    after = [
        specimens.SpecimenCard("Ammonite", 271, "West wing"),
        specimens.SpecimenCard("Trilobite", 15, None),
    ]
    async with await sqlite.Database.initialize(database=":memory:", pool_size=1) as db:
        await db.migrate(migrations)
        async with db.transaction() as tx:
            assert_eq(await fetch_sqlite(tx, built), before)
            assert_eq(await fetch_sqlite(tx, checked), before)
            assert_eq(
                await execute_sqlite(
                    tx, specimens.build_mass_change(dialect, "Q'12", 271)
                ),
                1,
            )
            assert_eq(
                await execute_sqlite(
                    tx, specimens.check_mass_change(dialect, "T-4", 15)
                ),
                1,
            )
        async with db.transaction() as tx:
            assert_eq(await fetch_sqlite(tx, built), after)
            assert_eq(await fetch_sqlite(tx, checked), after)
            assert_eq(
                await fetch_sqlite(tx, specimens.check_catalog(dialect, "rocks")),
                [specimens.SpecimenCard("Basalt", 51, "West wing")],
            )
