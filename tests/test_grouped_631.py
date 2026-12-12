"""A grouped SQLite SELECT is a typed query source, not a table mapping."""

from datetime import UTC, datetime
from pathlib import Path
from re import findall
from subprocess import run
from sys import executable
from tempfile import TemporaryDirectory
from typing import ClassVar, assert_type

from snektest import Param, assert_eq, assert_in, assert_raises, test

from snekql import sqlite
from snekql.sqlite.grouped import GroupedRow, grouped
from tests.helpers import initialized_database


class Book[S = sqlite.Pending](sqlite.Model[S]):
    __row_type__: ClassVar[sqlite.ReadType[Book[sqlite.Row]]]
    id: sqlite.Col[int] = sqlite.Integer(primary_key=True)
    category: sqlite.Col[str] = sqlite.Text(nullable=False)
    price: sqlite.Col[int | None] = sqlite.Integer()


class Release[S = sqlite.Pending](sqlite.Model[S]):
    __row_type__: ClassVar[sqlite.ReadType[Release[sqlite.Row]]]
    id: sqlite.Col[int] = sqlite.Integer(primary_key=True)
    series: sqlite.Col[str] = sqlite.Text(nullable=False)
    published: sqlite.Col[sqlite.UtcDatetime | None] = sqlite.Text()


class Peak:
    """Role of the grouped reference, distinct from its input table."""


@test(mark="medium")
async def join_to_group_maximum_after_filtering() -> None:
    peaks = grouped(
        Book,
        by=Book.category,
        value=Book.price.max(),
        role=Peak,
        name="peaks",
        where=Book.id.lt(5),
    )
    winners = (
        sqlite.select(Book)
        .join(
            peaks,
            on=Book.category.eq_col(peaks.key) & Book.price.eq_col(peaks.value),
        )
        .order_by(Book.id.asc())
    )
    compiled = winners.compile()
    assert_in('WITH "peaks" AS (SELECT ', compiled.sql)
    assert_in('MAX("price") AS "value"', compiled.sql)
    assert_in('GROUP BY "book"."category"', compiled.sql)
    assert_eq(compiled.params, (5,))

    async with (
        await initialized_database(database=":memory:", models=[Book]) as database,
        database.transaction() as transaction,
    ):
        await transaction.execute(
            sqlite.insert_many(
                Book,
                [
                    Book(id=1, category="a", price=4),
                    Book(id=2, category="b", price=None),
                    Book(id=3, category="a", price=9),
                    Book(id=4, category="a", price=9),
                    Book(id=5, category="a", price=100),
                    Book(id=6, category="c", price=200),
                ],
            ),
        )
        joined = await transaction.fetch_all(winners)
        assert_type(joined, list[tuple[Book[sqlite.Row], GroupedRow[str, int | None]]])
        assert_eq(
            [(book.id, peak.key, peak.value) for book, peak in joined],
            [
                (3, "a", 9),
                (4, "a", 9),
            ],
        )
        values = await transaction.fetch_all(
            sqlite.select(peaks.value).order_by(peaks.key.asc())
        )
        assert_type(values, list[int | None])
        assert_eq(values, [9, None])

        left_rows = await transaction.fetch_all(
            sqlite.select(Book)
            .left_join(peaks, on=Book.category.eq_col(peaks.key))
            .where(Book.id.in_(2, 6))
            .order_by(Book.id.asc())
        )
        assert_eq(
            [
                (book.id, peak.key if peak is not None else None)
                for book, peak in left_rows
            ],
            [(2, "b"), (6, None)],
        )


@test(mark="medium")
async def grouped_aggregates_keep_their_source_codecs_and_nullability() -> None:
    class Summary:
        """Role reused in independent queries only."""

    totals = grouped(
        Book, by=Book.category, value=Book.price.sum(), role=Summary, name="totals"
    )
    counts = grouped(
        Book, by=Book.category, value=Book.price.count(), role=Summary, name="counts"
    )
    first = grouped(
        Release,
        by=Release.series,
        value=Release.published.min(),
        role=Summary,
        name="first_release",
    )
    earlier = sqlite.UtcDatetime(datetime(2025, 1, 1, tzinfo=UTC))
    later = sqlite.UtcDatetime(datetime(2025, 2, 1, tzinfo=UTC))
    first_query = sqlite.select(first).where(first.value.eq(earlier))
    assert_in("MIN(", first_query.compile().sql)

    async with (
        await initialized_database(
            database=":memory:", models=[Book, Release]
        ) as database,
        database.transaction() as transaction,
    ):
        await transaction.execute(
            sqlite.insert_many(
                Book,
                [
                    Book(id=1, category="a", price=4),
                    Book(id=2, category="a", price=9),
                    Book(id=3, category="a", price=None),
                    Book(id=4, category="b", price=None),
                ],
            )
        )
        await transaction.execute(
            sqlite.insert_many(
                Release,
                [
                    Release(id=1, series="notes", published=later),
                    Release(id=2, series="notes", published=earlier),
                    Release(id=3, series="other", published=None),
                ],
            )
        )
        sums = await transaction.fetch_all(
            sqlite.select(totals.value).order_by(totals.key.asc())
        )
        assert_type(sums, list[int | None])
        assert_eq(sums, [13, None])
        sizes = await transaction.fetch_all(
            sqlite.select(counts.value).order_by(counts.key.asc())
        )
        assert_type(sizes, list[int])
        assert_eq(sizes, [2, 0])
        earliest = await transaction.fetch_all(first_query)
        assert_type(earliest, list[GroupedRow[str, sqlite.UtcDatetime | None]])
        assert_eq([(row.key, row.value) for row in earliest], [("notes", earlier)])


@test(mark="fast")
def two_definitions_with_the_same_role_are_not_interchangeable() -> None:
    peaks = grouped(
        Book, by=Book.category, value=Book.price.max(), role=Peak, name="peaks"
    )
    other = grouped(
        Book, by=Book.category, value=Book.price.max(), role=Peak, name="other"
    )
    with assert_raises(sqlite.QueryConstructionError):
        sqlite.select(peaks).where(other.value.gt(1)).compile()


@test([Param("valid", name="valid"), Param("invalid", name="invalid")], mark="fast")
def grouped_typing_fixture(kind: str) -> None:
    expected_exit = 0 if kind == "valid" else 1
    tests = Path(__file__).resolve().parent
    source = (tests / "fixtures" / f"grouped_631_{kind}.py.txt").read_text()
    expected_lines = {
        index
        for index, line in enumerate(source.splitlines(), start=1)
        if line.endswith("# reject")
    }
    with TemporaryDirectory() as temporary:
        fixture = Path(temporary) / "consumer.py"
        fixture.write_text(source)
        result = run(
            [
                str(Path(executable).with_name("ty")),
                "check",
                "--output-format",
                "concise",
                str(fixture),
            ],
            cwd=tests.parent,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    diagnostics = result.stdout + result.stderr
    assert result.returncode == expected_exit, diagnostics
    actual_errors = findall(r"consumer\.py:(\d+):\d+: error\[([^]]+)\]", diagnostics)
    assert {int(line) for line, _ in actual_errors} == expected_lines, diagnostics
    assert {code for _, code in actual_errors} <= {
        "invalid-argument-type",
        "no-matching-overload",
        "invalid-return-type",
    }, diagnostics
