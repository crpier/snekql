"""Replay the #606 controls on the real declarations and runtime guards (#603)."""

import json
import subprocess
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, ClassVar, TypedDict, cast

from pydantic import BaseModel, PlainSerializer
from snektest import Param, assert_eq, assert_raises, test

from snekql import mariadb, sqlite

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "research" / "decimal_capabilities_606"


class _Position(TypedDict):
    line: int


class _Positions(TypedDict):
    begin: _Position


class _Location(TypedDict):
    positions: _Positions


class _Diagnostic(TypedDict):
    check_name: str
    description: str
    location: _Location


def _check(source: str) -> list[_Diagnostic]:
    with TemporaryDirectory(prefix="snekql606-") as directory:
        work = Path(directory)
        (work / "consumer.py").write_text(source)
        result = subprocess.run(
            [
                str(ROOT / ".venv/bin/ty"),
                "check",
                "--project",
                str(work),
                "--python",
                str(ROOT / ".venv"),
                "--python-version",
                "3.15",
                "--extra-search-path",
                str(ROOT),
                "--error",
                "all",
                "--ignore",
                "missing-override-decorator",
                "--output-format",
                "gitlab",
                str(work / "consumer.py"),
            ],
            cwd=work,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert_eq(result.returncode in (0, 1), True)
        return cast("list[_Diagnostic]", json.loads(result.stdout))


def _consumer(case: str) -> str:
    """Keep the original overlay fixtures intact; only adapt their declarations."""
    source = (EVIDENCE / f"{case}.py.txt").read_text()
    return (
        source.replace(', Literal["numeric"]', "")
        .replace(', Literal["text"]', "")
        .replace("mariadb.CanonicalDecimal", "DecimalText")
        .replace("sqlite.CanonicalDecimal", "DecimalText")
        .replace(
            "if TYPE_CHECKING:",
            """from typing import Annotated
from pydantic import PlainSerializer
DecimalText = Annotated[Decimal, PlainSerializer(str, return_type=str)]
if TYPE_CHECKING:""",
        )
    )


@test(
    [
        Param(name, name=name)
        for name in (
            "positive",
            "known_holes",
            "negative",
            "baseline",
            "direct",
            "derived",
        )
    ],
    mark="slow",
)
def decimal_consumers_use_the_installed_contract(case: str) -> None:
    """ty catches wrong values, not the physical representation of a Col[Decimal]."""
    source = _consumer(case)
    expected: list[tuple[int, str]] = []
    for number, line in enumerate(source.splitlines(), 1):
        if 'eq("not a decimal")' in line:
            expected.append((number, "invalid-argument-type"))
        if '.add(Decimal("1"))' in line:
            expected.append((number, "no-matching-overload"))
    observed = [
        (item["location"]["positions"]["begin"]["line"], item["check_name"])
        for item in _check(source)
    ]
    assert_eq(observed, expected)


DecimalText = Annotated[Decimal, PlainSerializer(str, return_type=str)]


class Mixed[S = mariadb.Pending](mariadb.Model[S]):
    __row_type__: ClassVar[mariadb.ReadType[Mixed[mariadb.Row]]]
    native: mariadb.Col[Decimal] = mariadb.Decimal(12, 2)
    text: mariadb.Col[DecimalText] = mariadb.Text()


class Price[S = sqlite.Pending](sqlite.Model[S]):
    __row_type__: ClassVar[sqlite.ReadType[Price[sqlite.Row]]]
    amount: sqlite.Col[DecimalText] = sqlite.Text()


class Pair(BaseModel):
    native: Decimal
    text: Decimal


class Single(BaseModel):
    amount: Decimal


class Role:
    """CTE identity."""


@test(
    [
        Param(op, name=op)
        for op in (
            "lt",
            "lte",
            "gt",
            "gte",
            "between",
            "asc",
            "desc",
            "min",
            "max",
            "sum",
            "avg",
            "gt_col",
        )
    ],
    mark="fast",
)
def storage_guards_survive_projection_and_cte(operation: str) -> None:
    """Run all 44 former forbidden calls and the column-comparison bypass."""
    native = Mixed.native.label("native")
    text = Mixed.text.label("text")
    mixed = (
        mariadb.select(Mixed)
        .project(Pair, native=native, text=text)
        .cte(Role, name="pairs")
    )
    token = Price.amount.label("amount")
    prices = sqlite.select(Price).project(Single, amount=token).cte(Role, name="prices")
    for column in (Mixed.text, Price.amount, mixed.column(text), prices.column(token)):
        args: tuple[object, ...] = ()
        if operation in ("lt", "lte", "gt", "gte"):
            args = (Decimal(1),)
        elif operation == "between":
            args = (Decimal(1), Decimal(2))
        elif operation == "gt_col":
            args = (column,)
        with assert_raises(sqlite.QueryConstructionError):
            getattr(column, operation)(*args)
