"""Bounded review of a native SELECT against an independent dataclass declaration."""

import re
from collections import Counter
from dataclasses import dataclass, field, fields, is_dataclass
from decimal import Decimal
from types import UnionType
from typing import Literal, Union, get_args, get_origin

from research.candidate_lab_643.core import Dialect, Read
from research.candidate_lab_643.preflight import (
    Catalog,
    ColumnObservation,
    Finding,
    FixtureProbe,
    Prepared,
)

_NAME = r"[a-z][a-z0-9_]*"
_REF = rf"{_NAME}\.{_NAME}"
_OPAQUE = rf"[A-Z][A-Z0-9_]*\({_REF}\)"
_ITEM = rf"(?:{_REF}|{_OPAQUE})\s+AS\s+{_NAME}"
_PAIR = rf"{_REF}\s*=\s*{_REF}"
_BOUND = r"(?:\?|%s)"
_FILTER = rf"(?:{_REF}\s+IS\s+NOT\s+NULL|{_REF}\s*=\s*{_BOUND})"
_SELECT = re.compile(
    rf"\s*SELECT\s+(?P<projection>{_ITEM}(?:\s*,\s*{_ITEM})*)\s+FROM\s+"
    rf"(?P<base>{_NAME})\s+(?:AS\s+)?(?P<left>{_NAME})"
    rf"(?:\s+(?P<join>LEFT JOIN|INNER JOIN|JOIN)\s+(?P<right>{_NAME})\s+(?:AS\s+)?(?P<alias>{_NAME})"
    rf"\s+ON\s+(?P<on>{_PAIR}(?:\s+AND\s+{_PAIR})*))?"
    rf"(?:\s+WHERE\s+(?P<where>{_FILTER}(?:\s+AND\s+{_FILTER})*))?\s*"
)
_RESTRICTION = re.compile(
    rf"(?P<ref>{_REF})(?:\s+IS\s+NOT\s+NULL|\s*=\s*(?P<marker>{_BOUND}))"
)
_PROJECT = re.compile(
    rf"(?:(?P<ref>{_REF})|(?P<opaque>{_OPAQUE}))\s+AS\s+(?P<label>{_NAME})"
)
_JOIN_PAIR = re.compile(rf"(?P<a>{_REF})\s*=\s*(?P<b>{_REF})")
_MAX_SQL = 8_192


type Span = tuple[int, int]
type Kind = Literal["supported", "invalid", "unknown"]
type Category = Literal["int", "str", "Decimal"]
type NullEvidence = Literal[
    "unknown",
    "possible.left_join",
    "possible.catalog",
    "excluded.catalog",
    "excluded.where",
    "excluded.catalog+presence",
]
_CATEGORIES: tuple[tuple[type, Category], ...] = (
    (int, "int"),
    (str, "str"),
    (Decimal, "Decimal"),
)


@dataclass(frozen=True)
class ResultFinding:
    kind: Literal["invalid", "unknown"]
    code: str
    location: str
    repair: str
    span: Span | None = None


@dataclass(frozen=True)
class ProjectionFact:
    label: str
    span: Span
    column: ColumnObservation | None
    category: Category | None
    category_basis: Literal["driver", "sqlite.declaration", "unknown"]
    null_evidence: NullEvidence


@dataclass(frozen=True)
class ResultCheck:
    native: Prepared = field(repr=False)
    facts: tuple[ProjectionFact, ...]
    findings: tuple[ResultFinding, ...]

    @property
    def kind(self) -> Kind:
        if any(finding.kind == "invalid" for finding in self.findings):
            return "invalid"
        return "unknown" if self.findings else "supported"


def _category(dialect: Dialect, native_type: str) -> Category | None:
    if re.fullmatch(
        r"(?:int|integer|bigint)(?:\([0-9]+\))?(?: unsigned)?", native_type
    ):
        return "int"
    if re.fullmatch(r"varchar\([0-9]+\)|text", native_type):
        return "str"
    if dialect is Dialect.MARIADB and re.fullmatch(
        r"decimal\([0-9]+,[0-9]+\)", native_type
    ):
        return "Decimal"
    return None


def _nulls(
    column: ColumnObservation | None, *, outer: bool, filtered: bool, present: bool
) -> NullEvidence:
    if filtered:
        return "excluded.where"
    if column is None:
        return "unknown"
    if outer and not present:
        return "possible.left_join"
    if column.catalog_nullable:
        return "possible.catalog"
    return "excluded.catalog+presence" if outer else "excluded.catalog"


def _sources(match: re.Match[str]) -> dict[str, str] | None:
    parts = match.groupdict("")
    tables = {parts["left"]: parts["base"]}
    if parts["right"]:
        if parts["left"] == parts["alias"]:
            return None
        tables[parts["alias"]] = parts["right"]
        for pair in _JOIN_PAIR.finditer(parts["on"]):
            aliases = {pair[name].split(".")[0] for name in ("a", "b")}
            if aliases != tables.keys():
                return None
    return tables


def _facts(
    dialect: Dialect, sql: str, catalog: Catalog
) -> tuple[ProjectionFact, ...] | None:
    match = _SELECT.fullmatch(sql) if len(sql) <= _MAX_SQL else None
    if match is None or (tables := _sources(match)) is None:
        return None
    constrained: set[str] = set()
    for restriction in _RESTRICTION.finditer(match["where"] or ""):
        if (
            restriction["marker"] not in (None, dialect.marker)
            or restriction["ref"].split(".")[0] not in tables
        ):
            return None
        constrained.add(restriction["ref"])
    present = {ref.split(".")[0] for ref in constrained}
    facts: list[ProjectionFact] = []
    offset = match.start("projection")
    terms = tuple(_PROJECT.finditer(match["projection"]))
    # An opaque call may be an aggregate and synthesize a row without an
    # input row. Even adjacent direct projections then lack a NULL guarantee.
    any_opaque = any(term["opaque"] is not None for term in terms)
    for term in terms:
        span = offset + term.start(), offset + term.end()
        if term["opaque"] is not None:
            facts.append(
                ProjectionFact(term["label"], span, None, None, "unknown", "unknown")
            )
            continue
        alias, name = term["ref"].split(".")
        if alias not in tables:
            return None
        column = catalog.column(tables[alias], name)
        category = (
            _category(dialect, column.native_type)
            if column is not None and not any_opaque
            else None
        )
        basis = (
            "unknown"
            if category is None
            else "sqlite.declaration"
            if dialect is Dialect.SQLITE
            else "driver"
        )
        null_evidence = (
            "unknown"
            if any_opaque
            else _nulls(
                column,
                outer=match["join"] == "LEFT JOIN" and alias == match["alias"],
                filtered=term["ref"] in constrained,
                present=alias in present,
            )
        )
        facts.append(
            ProjectionFact(term["label"], span, column, category, basis, null_evidence)
        )
    return tuple(facts)


@dataclass(frozen=True)
class _Required:
    categories: frozenset[Category]
    nullable: bool


def _required(annotation: object) -> _Required | None:
    variants = (
        get_args(annotation)
        if get_origin(annotation) in (Union, UnionType)
        else (annotation,)
    )
    nullable = False
    categories: set[Category] = set()
    for member in variants:
        if member is type(None):
            nullable = True
            continue
        for scalar, label in _CATEGORIES:
            if member is scalar:
                categories.add(label)
                break
        else:
            return None
    return _Required(frozenset(categories), nullable) if categories else None


def _compare_field(
    fact: ProjectionFact, expected: _Required, location: str
) -> list[ResultFinding]:
    findings: list[ResultFinding] = []
    if fact.category is None:
        findings.append(
            ResultFinding(
                "unknown",
                "result.category",
                location,
                "Review the expression or unsampled native column; keep exact runtime decoding.",
                fact.span,
            )
        )
    elif fact.category not in expected.categories:
        kind = "invalid" if fact.category_basis == "driver" else "unknown"
        findings.append(
            ResultFinding(
                kind,
                "result.category",
                location,
                "Align the annotation or projection with the column's non-NULL representation; decode explicitly if conversion is intended.",
                fact.span,
            )
        )
    null_repair = None
    if fact.null_evidence == "unknown":
        null_repair = "Keep runtime validation; no NULL rule covers this expression or unsampled source."
    elif not expected.nullable and not fact.null_evidence.startswith("excluded."):
        null_repair = "Use an optional field or an explicit IS NOT NULL restriction if dropping such rows is intended."
    if null_repair is not None:
        findings.append(
            ResultFinding(
                "unknown", "result.nullability", location, null_repair, fact.span
            )
        )
    return findings


def _compare(
    facts: tuple[ProjectionFact, ...], declaration: type
) -> tuple[ResultFinding, ...]:
    if not is_dataclass(declaration):
        return (
            ResultFinding(
                "unknown",
                "result.declaration",
                "contract",
                "Use an ordinary dataclass type with explicit scalar annotations.",
            ),
        )
    expected = {item.name: _required(item.type) for item in fields(declaration)}
    counts = Counter(fact.label for fact in facts)
    findings: list[ResultFinding] = []
    if set(counts) != expected.keys():
        findings.append(
            ResultFinding(
                "invalid",
                "result.labels",
                "projection",
                "Match the AS labels and dataclass fields exactly.",
                (facts[0].span[0], facts[-1].span[1]),
            )
        )
    repeated: set[str] = set()
    for index, fact in enumerate(facts, 1):
        location = f"projection[{index}]"
        if counts[fact.label] > 1:
            if fact.label in repeated:
                findings.append(
                    ResultFinding(
                        "invalid",
                        "result.duplicate_label",
                        location,
                        "Give each projected column a distinct AS label.",
                        fact.span,
                    )
                )
            repeated.add(fact.label)
        elif fact.label in expected:
            required = expected[fact.label]
            if required is None:
                findings.append(
                    ResultFinding(
                        "unknown",
                        "result.annotation",
                        location,
                        "Use supported scalar types and optional/union annotations or keep this field runtime-only.",
                        fact.span,
                    )
                )
            else:
                findings.extend(_compare_field(fact, required, location))
    return tuple(findings)


async def check_result[T](
    probe: FixtureProbe,
    read: Read[T],
    declaration: type,
    *,
    prepared: Prepared | None = None,
) -> ResultCheck | Finding:
    """Prepare or check the supplied observation, then compare without calling read.decode."""
    if prepared is None:
        observed = await probe.check(read)
        if isinstance(observed, Finding):
            return observed
        prepared = observed
    else:
        stale = await probe.check_current(prepared, read)
        if stale is not None:
            return stale
    facts = _facts(read.dialect, read.sql, prepared.catalog)
    if facts is None:
        return ResultCheck(
            prepared,
            (),
            (
                ResultFinding(
                    "unknown",
                    "result.shape",
                    "statement",
                    "Use the documented direct projection subset or leave result checking to the decoder.",
                ),
            ),
        )
    return ResultCheck(prepared, facts, _compare(facts, declaration))
