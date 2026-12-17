"""One finite, schema-parameterized grammar for realized PEP 750 templates."""

import re
from dataclasses import dataclass
from string.templatelib import Template
from typing import Final

from research.candidate_lab_643.core import (
    Binding,
    Dialect,
    IssueKind,
    QueryContractError,
    Read,
    Row,
    Write,
)
from research.candidate_lab_643.filters import membership, range_bound
from research.candidate_lab_643.mapping import (
    NAME,
    ColumnRef,
    Output,
    QueryMapping,
    ResultContract,
    Table,
    require_unique_outputs,
)

_HOLE: Final = "\0"
_REF = rf"{NAME}\.{NAME}"
_PROJECT = rf"{_REF} AS {NAME}"
_PAIR = rf"{_REF} = {_REF}"
_EQ = rf"{_REF} = \x00"
_LT = rf"{_REF} < \x00"
_IN = rf"\({_REF} IN \(\x00\)(?: OR {_REF} IS NULL)?\)"
_PREDICATE = rf"(?:{_EQ}|{_LT}|{_IN})"
_SELECT = re.compile(
    rf"[ \t\r\n]*SELECT (?P<projection>{_PROJECT}(?:, {_PROJECT})*) FROM (?P<table>{NAME}) (?P<alias>{NAME})"  # noqa: S608 - grammar only
    rf"(?: LEFT JOIN (?P<right>{NAME}) (?P<right_alias>{NAME}) ON (?P<on>{_PAIR}(?: AND {_PAIR})*))?"
    rf"(?: WHERE (?P<where>{_PREDICATE}(?: AND {_PREDICATE})*))?"
    rf"(?: ORDER BY (?P<order>{_REF}) (?:ASC|DESC))?[ \t\r\n]*"
)
_PROJECTIONS = re.compile(rf"(?P<column>{_REF}) AS (?P<label>{NAME})")
_PREDICATES = re.compile(
    rf"(?P<binary_column>{_REF})(?: = (?P<eq>\x00)| < (?P<lt>\x00))"
    rf"|\((?P<in_column>{_REF}) IN \((?P<members>\x00)\)(?: OR (?P<null_column>{_REF}) IS NULL)?\)"
)
_GUARD = rf"{NAME} = \x00"
_UPDATE = re.compile(
    rf"[ \t\r\n]*UPDATE (?P<target>{NAME}) SET (?P<field>{NAME}) = (?P<assignment>\x00)"  # noqa: S608 - grammar only
    rf"(?: (?P<scope>WHERE (?P<guards>{_GUARD}(?: AND {_GUARD})*)))?[ \t\r\n]*"
)
_GUARDS = re.compile(rf"(?P<field>{NAME}) = (?P<hole>\x00)")


@dataclass(frozen=True)
class _Skeleton:
    source: str
    holes: dict[int, object]

    @classmethod
    def from_template(cls, template: Template) -> _Skeleton:
        parts: list[str] = []
        holes: dict[int, object] = {}
        end = 0
        for index, text in enumerate(template.strings):
            if _HOLE in text:
                raise QueryContractError(
                    IssueKind.INVALID,
                    "SQL literal",
                    "no NUL characters",
                    "Remove the NUL.",
                )
            parts.append(text)
            end += len(text)
            if index < len(template.interpolations):
                hole = template.interpolations[index]
                if hole.conversion is not None or hole.format_spec:
                    raise QueryContractError(
                        IssueKind.INVALID,
                        "SQL hole",
                        "an unformatted binding",
                        "Remove conversion or formatting.",
                        span=(end, end + 1),
                    )
                parts.append(_HOLE)
                holes[end] = hole.value
                end += 1
        return cls("".join(parts), holes)

    def match(self, grammar: re.Pattern[str], form: str) -> re.Match[str]:
        match = grammar.fullmatch(self.source)
        if match is None:
            raise QueryContractError(
                IssueKind.UNSUPPORTED,
                f"{form} skeleton",
                f"a supported {form} form",
                "Use the documented subset or author trusted native SQL explicitly.",
                span=(0, len(self.source)),
            )
        return match

    def members(self, start: int) -> tuple[int, ...]:
        source = self.holes[start]
        if type(source) is tuple:
            result: list[int] = []
            for item in source:
                if type(item) is not int:
                    break
                result.append(item)
            else:
                return tuple(result)
        raise QueryContractError(
            IssueKind.INVALID,
            "membership",
            "a tuple of non-null integers",
            "Use the explicit IS NULL clause for NULL.",
            span=(start, start + 1),
        )


def _reference(text: str) -> ColumnRef:
    alias, _, name = text.partition(".")
    return ColumnRef(alias, name)


def _check_sources(mapping: QueryMapping, match: re.Match[str]) -> bool:
    root = mapping.root
    if (match["table"], match["alias"]) != (root.name, root.alias):
        raise QueryContractError(
            IssueKind.INVALID,
            "FROM",
            "the declared table and alias",
            "Correct the table or use its query mapping.",
            span=(match.start("table"), match.end("alias")),
        )
    if match["right"] is None:
        return False
    span = match.start("right"), match.end("on")
    relationship = mapping.require_join(span=span)
    right = relationship.right
    expected = tuple(
        f"{root.alias}.{left} = {right.alias}.{key}" for left, key in relationship.pairs
    )
    if (match["right"], match["right_alias"]) != (right.name, right.alias) or tuple(
        match["on"].split(" AND ")
    ) != expected:
        raise QueryContractError(
            IssueKind.INVALID,
            "JOIN",
            "the complete declared relationship",
            "Use the declared aliases and all ON equalities in declaration order.",
            span=span,
        )
    return True


def _projections(
    mapping: QueryMapping, match: re.Match[str], *, joined: bool
) -> tuple[Output, ...]:
    outputs: list[Output] = []
    offset = match.start("projection")
    for term in _PROJECTIONS.finditer(match["projection"]):
        ref = _reference(term["column"])
        span = offset + term.start("column"), offset + term.end("column")
        field = mapping.resolve(ref, "projection", joined=joined, span=span)
        outputs.append(
            Output(term["label"], field, ref.alias != mapping.root.alias, span)
        )
    result = tuple(outputs)
    require_unique_outputs(result)
    return result


def _membership(
    dialect: Dialect, skeleton: _Skeleton, term: re.Match[str], offset: int, scalar: str
) -> tuple[str, tuple[int, ...]]:
    span = offset + term.start("in_column"), offset + term.end("in_column")
    if scalar != "integer" or term["null_column"] not in (None, term["in_column"]):
        raise QueryContractError(
            IssueKind.INVALID,
            "membership",
            "one declared integer field",
            "Use the same integer column for IN and IS NULL.",
            span=span,
        )
    position = offset + term.start("members")
    values = skeleton.members(position)
    sql = membership(
        dialect,
        term["in_column"],
        values,
        include_null=term["null_column"] is not None,
        span=(position, position + 1),
    )
    return sql, values


def _lower_where(
    dialect: Dialect,
    mapping: QueryMapping,
    skeleton: _Skeleton,
    match: re.Match[str],
    *,
    joined: bool,
) -> tuple[str, tuple[Binding, ...]]:
    guards: list[str] = []
    params: list[Binding] = []
    parts: list[str] = []
    offset = match.start("where")
    cursor = 0
    for term in _PREDICATES.finditer(match["where"] or ""):
        name = "binary_column" if term["binary_column"] is not None else "in_column"
        ref = _reference(term[name])
        span = offset + term.start(name), offset + term.end(name)
        field = mapping.resolve(ref, "WHERE column", joined=joined, span=span)
        if term["eq"] is not None:
            position = offset + term.start("eq")
            params.append(
                field.bind(
                    skeleton.holes[position], field.name, span=(position, position + 1)
                )
            )
            if ref.alias == mapping.root.alias:
                guards.append(ref.name)
        elif term["lt"] is not None:
            position = offset + term.start("lt")
            params.append(
                range_bound(
                    field, skeleton.holes[position], span=(span[0], position + 1)
                )
            )
        else:
            lowered, values = _membership(dialect, skeleton, term, offset, field.scalar)
            parts.extend((skeleton.source[cursor : offset + term.start()], lowered))
            cursor = offset + term.end()
            params.extend(values)
    after_root = match.end("alias")
    scope_span = match.span("where") if offset >= 0 else (after_root, after_root)
    mapping.root.require_scope(guards, write=False, span=scope_span)
    parts.append(skeleton.source[cursor:])
    return "".join(parts).replace(_HOLE, dialect.marker), tuple(params)


@dataclass(frozen=True)
class CheckedSelect:
    structural: Read[Row]
    outputs: tuple[Output, ...]

    def into[T](self, result: ResultContract[T]) -> Read[T]:
        result.verify(self.outputs)
        query = self.structural
        return Read(query.dialect, query.sql, query.params, result.decode)


def check_select(
    dialect: Dialect, mapping: QueryMapping, template: Template
) -> CheckedSelect:
    skeleton = _Skeleton.from_template(template)
    match = skeleton.match(_SELECT, "SELECT")
    joined = _check_sources(mapping, match)
    outputs = _projections(mapping, match, joined=joined)
    if match["order"] is not None:
        mapping.resolve(
            _reference(match["order"]),
            "ORDER BY",
            joined=joined,
            span=match.span("order"),
        )
    sql, params = _lower_where(dialect, mapping, skeleton, match, joined=joined)
    read: Read[Row] = Read(dialect, sql, params, lambda row: row)
    return CheckedSelect(read, outputs)


def check_update(dialect: Dialect, table: Table, template: Template) -> Write:
    skeleton = _Skeleton.from_template(template)
    match = skeleton.match(_UPDATE, "UPDATE")
    if match["target"] != table.name:
        raise QueryContractError(
            IssueKind.INVALID,
            "UPDATE",
            "the declared target table",
            "Correct the target or use its declaration.",
            span=match.span("target"),
        )
    field = table.writable_field(match["field"], span=match.span("field"))
    guards = tuple(_GUARDS.finditer(match["guards"] or ""))
    position = match.start("assignment")
    scope = (
        match.span("scope")
        if match["scope"] is not None
        else (position + 1, position + 1)
    )
    table.require_scope(
        tuple(guard["field"] for guard in guards), write=True, span=scope
    )
    params = [
        field.bind(
            skeleton.holes[position],
            "write.target",
            allow_null=True,
            span=(position, position + 1),
        )
    ]
    offset = match.start("guards")
    for guard in guards:
        position = offset + guard.start("hole")
        field = table.field(guard["field"], "write.scope")
        params.append(
            field.bind(
                skeleton.holes[position], field.name, span=(position, position + 1)
            )
        )
    return Write(dialect, skeleton.source.replace(_HOLE, dialect.marker), tuple(params))
