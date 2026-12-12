"""Issue #629: exercise typed operation-first reads through public seams."""

import re
import subprocess
import sys
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from snektest import assert_eq, assert_raises, test

from snekql import sqlite
from snekql.sqlite.operation import query


class Line(BaseModel):
    amount: int
    label: str


@test(mark="medium")
async def all_binds_native_values_and_hides_sql_and_bindings() -> None:
    params = {"amount": 42, "label": "bound ' text"}
    report = query(
        "SELECT :amount AS amount, :label AS label /* sql marker */",
        result=Line,
        params=params,
    )
    params["amount"] = 99
    assert_eq("sql marker" in repr(report), False)
    assert_eq("bound ' text" in repr(report), False)

    async with (
        await sqlite.Database.initialize(database=":memory:") as db,
        db.transaction() as tx,
    ):
        lines = await report.all(tx)

    assert_eq(lines, [Line(amount=42, label="bound ' text")])


@test(mark="medium")
async def one_checks_exact_cardinality_before_validation() -> None:
    single = query("SELECT ? AS amount, ? AS label", result=Line, params=(5, "one"))
    empty = query("SELECT 5 AS amount, 'none' AS label WHERE 0", result=Line)
    multiple = query(
        "SELECT 'invalid' AS amount, 'first' AS label UNION ALL SELECT 5, 'second'",
        result=Line,
    )
    async with (
        await sqlite.Database.initialize(database=":memory:") as db,
        db.transaction() as tx,
    ):
        assert_eq(await single.one(tx), Line(amount=5, label="one"))
        with assert_raises(sqlite.NoResultError):
            await empty.one(tx)
        with assert_raises(sqlite.MultipleResultsError):
            await multiple.one(tx)

    with assert_raises(sqlite.TransactionClosedError):
        await single.one(tx)


@test(mark="medium")
async def batches_validate_incrementally_and_release_the_transaction() -> None:
    seen: list[int] = []

    def observe(line: Line) -> Line:
        seen.append(line.amount)
        return line

    report = query(
        """
        WITH amounts(position, amount) AS (VALUES (1, 10), (2, 20), (3, 30), (4, :bad))
        SELECT amount, 'batch' AS label FROM amounts ORDER BY position
        """,
        result=Annotated[Line, AfterValidator(observe)],
        params={"bad": "private amount"},
    )
    probe = query("SELECT 9 AS amount, 'probe' AS label", result=Line)
    async with (
        await sqlite.Database.initialize(database=":memory:") as db,
        db.transaction() as tx,
    ):
        async with report.batches(tx, size=2) as batches:
            assert_eq(seen, [])
            async for batch in batches:
                assert_eq([line.amount for line in batch], [10, 20])
                break
        assert_eq(seen, [10, 20])
        assert_eq((await probe.one(tx)).amount, 9)

        seen.clear()
        with assert_raises(sqlite.ResultValidationError) as raised:
            async with report.batches(tx, size=2) as batches:
                assert_eq([line.amount for line in await anext(batches)], [10, 20])
                await anext(batches)
        assert_eq(seen, [10, 20, 30])
        assert_eq(
            (raised.exception.operation, raised.exception.row_index),
            ("fetch_chunks", 3),
        )
        assert_eq("private amount" in str(raised.exception), False)
        assert_eq((await probe.one(tx)).amount, 9)

    with assert_raises(sqlite.TransactionClosedError):
        async with report.batches(tx, size=2):
            pass


@test(mark="medium")
async def reads_preserve_pydantic_defaults_aliases_and_explicit_strictness() -> None:
    class AliasedLine(BaseModel):
        model_config = ConfigDict(extra="forbid")

        amount: int = Field(validation_alias="wire_amount")
        label: str = "default label"

    class StrictLine(AliasedLine):
        model_config = ConfigDict(strict=True)

    report = query(
        "SELECT :amount AS wire_amount", result=AliasedLine, params={"amount": "42"}
    )
    strict_contract = query("SELECT '42' AS wire_amount", result=StrictLine)
    with_extra = query("SELECT 42 AS wire_amount, 'extra' AS extra", result=AliasedLine)
    async with (
        await sqlite.Database.initialize(database=":memory:") as db,
        db.transaction() as tx,
    ):
        lines = await report.all(tx)
        assert_eq(
            [(line.amount, line.label) for line in lines], [(42, "default label")]
        )
        with assert_raises(sqlite.ResultValidationError) as raised:
            await report.all(tx, parse="strict")
        assert_eq(
            (raised.exception.parse, raised.exception.code), ("strict", "int_type")
        )
        with assert_raises(sqlite.ResultValidationError) as raised:
            await report.one(tx, parse="strict")
        assert_eq(
            (raised.exception.operation, raised.exception.parse),
            ("fetch_one", "strict"),
        )
        with assert_raises(sqlite.ResultValidationError) as raised:
            async with report.batches(tx, size=1, parse="strict") as batches:
                await anext(batches)
        assert_eq(
            (raised.exception.operation, raised.exception.parse),
            ("fetch_chunks", "strict"),
        )
        with assert_raises(sqlite.ResultValidationError) as raised:
            await strict_contract.one(tx)
        assert_eq(
            (raised.exception.parse, raised.exception.code), ("default", "int_type")
        )
        with assert_raises(sqlite.ResultValidationError) as raised:
            await with_extra.one(tx)
        assert_eq(raised.exception.code, "extra_forbidden")


@test(mark="medium")
async def raw_shape_errors_are_not_reclassified_as_pydantic_errors() -> None:
    report = query("SELECT 1 AS private_alias, 2 AS private_alias WHERE 0", result=Line)
    async with (
        await sqlite.Database.initialize(database=":memory:") as db,
        db.transaction() as tx,
    ):
        with assert_raises(sqlite.RawResultShapeError) as raised:
            await report.one(tx)
        assert_eq("private_alias" in str(raised.exception), False)
        with assert_raises(sqlite.RawResultShapeError):
            await report.all(tx)
        with assert_raises(sqlite.RawResultShapeError):
            async with report.batches(tx, size=1):
                pass
        positional = query(
            "SELECT ? AS item, ? AS item",
            result=tuple[bytes, None],
            params=(b"\x00\xff", None),
            row_mode="tuple",
        )
        assert_eq(await positional.one(tx, parse="strict"), (b"\x00\xff", None))


@test(mark="medium")
async def validation_error_escaping_the_transaction_rolls_back() -> None:
    report = query("SELECT amount, label FROM report_lines", result=Line)
    async with await sqlite.Database.initialize(database=":memory:") as db:
        async with db.transaction() as tx:
            await tx.execute(sqlite.raw("CREATE TABLE report_lines (amount, label)"))
        with assert_raises(sqlite.ResultValidationError):
            async with db.transaction() as tx:
                await tx.execute(
                    sqlite.raw(
                        "INSERT INTO report_lines VALUES (?, ?)", params=(3, "pending")
                    )
                )
                assert_eq(await report.one(tx), Line(amount=3, label="pending"))
                await tx.execute(
                    sqlite.raw(
                        "INSERT INTO report_lines VALUES (?, ?)",
                        params=(None, "invalid"),
                    )
                )
                await report.all(tx)
        async with db.transaction() as tx:
            assert_eq(await report.all(tx), [])


@test(mark="slow")
def stock_ty_infers_consumer_results_and_rejects_targeted_misuse() -> None:
    root = Path(__file__).resolve().parents[1]
    fixtures = root / "tests" / "fixtures"
    ty = Path(sys.executable).with_name("ty")
    version = subprocess.run(
        [ty, "--version"], cwd=root, capture_output=True, text=True, check=True
    )
    assert_eq(version.stdout.strip(), "ty 0.0.84")

    def check(fixture: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [ty, "check", "--output-format", "concise", fixture],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )

    positive = check(fixtures / "operation_629_consumer.py.txt")
    assert_eq(positive.returncode, 0, msg=positive.stdout + positive.stderr)
    fixture = fixtures / "operation_629_negative.py.txt"
    negative = check(fixture)
    assert_eq(negative.returncode, 1, msg=negative.stdout + negative.stderr)
    expected = [
        (str(number), line.split("# rejects: ")[1])
        for number, line in enumerate(fixture.read_text().splitlines(), start=1)
        if "# rejects: " in line
    ]
    diagnostics = re.findall(r"(?m)^.*?:(\d+):\d+: error\[([^\]]+)\]", negative.stdout)
    assert_eq(diagnostics, expected, msg=negative.stdout + negative.stderr)
