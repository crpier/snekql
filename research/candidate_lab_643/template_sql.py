"""Check a finite grammar of actual PEP 750 templates, not arbitrary SQL or Python branches."""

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
from research.candidate_lab_643.filters import Sort, priority_clause, split_priorities
from research.candidate_lab_643.schema import (
    REVIEWER_JOIN,
    Column,
    Span,
    require_output,
)
from research.candidate_lab_643.visits import (
    PriorityChange,
    QueueFilter,
    VisitSummary,
    decode_summary,
)

_HOLE: Final = "\0"
_COLUMNS = {column.sql: column for column in Column}
_SELECT = re.compile(
    r"[ \t\r\n]*SELECT (?P<visit_id>\w+\.\w+) AS visit_id, (?P<reviewer>\w+\.\w+) AS reviewer FROM visit v"  # noqa: S608 - grammar, not SQL
    rf"(?P<join>{re.escape(REVIEWER_JOIN)})? WHERE v\.site_id = (?P<site>\x00)"
    r"(?: AND v\.status = (?P<status>\x00))?"
    r"(?P<membership> AND \(v\.priority IN \((?P<priorities>\x00)\)(?P<nulls> OR v\.priority IS NULL)?\))?"
    r" ORDER BY v\.visit_id (?:ASC|DESC)[ \t\r\n]*"
)
_UPDATE = re.compile(
    r"[ \t\r\n]*UPDATE visit SET priority = (?P<priority>\x00) "
    r"(?P<scope>WHERE (?:site_id = (?P<site>\x00) AND )?visit_id = (?P<visit>\x00))[ \t\r\n]*"
)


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

    def binding(self, start: int, expected: type[int | str], location: str) -> Binding:
        value = self.holes[start]
        if expected is int and type(value) is int:
            return value
        if expected is str and type(value) is str:
            return value
        raise QueryContractError(
            IssueKind.INVALID,
            location,
            expected.__name__,
            "Pass an unformatted value of the expected type.",
            span=(start, start + 1),
        )


def _lower_membership(
    dialect: Dialect, skeleton: _Skeleton, match: re.Match[str]
) -> tuple[str, tuple[int, ...]]:
    if match["membership"] is None:
        return skeleton.source, ()
    span = match.span("priorities")
    values = skeleton.holes[span[0]]
    params: list[int] = []
    if type(values) is tuple:
        for value in values:
            if type(value) is not int:
                break
            params.append(value)
        else:
            clause, bound = priority_clause(
                dialect,
                tuple(params),
                include_null=match["nulls"] is not None,
                span=span,
            )
            start, end = match.span("membership")
            return skeleton.source[:start] + clause + skeleton.source[end:], bound
    raise QueryContractError(
        IssueKind.INVALID,
        "priorities",
        "a tuple of non-null integers",
        "Use the explicit IS NULL clause for NULL.",
        span=span,
    )


def _project(match: re.Match[str], label: str) -> Column:
    column = _COLUMNS.get(match[label])
    if column is None or (column.from_reviewer and match["join"] is None):
        raise QueryContractError(
            IssueKind.INVALID,
            label,
            "a declared visible column",
            "Correct the column or add the reviewer join.",
            span=match.span(label),
        )
    return column


@dataclass(frozen=True)
class CheckedSelect:
    structural: Read[Row]
    visit_id: Column
    reviewer: Column
    joined: bool
    visit_span: Span
    reviewer_span: Span

    def into_summary(self) -> Read[VisitSummary]:
        require_output(
            self.visit_id, "visit_id", joined=self.joined, span=self.visit_span
        )
        require_output(
            self.reviewer, "reviewer", joined=self.joined, span=self.reviewer_span
        )
        return Read(
            self.structural.dialect,
            self.structural.sql,
            self.structural.params,
            decode_summary,
        )


def check_select(dialect: Dialect, template: Template) -> CheckedSelect:
    skeleton = _Skeleton.from_template(template)
    match = _SELECT.fullmatch(skeleton.source)
    if match is None:
        raise QueryContractError(
            IssueKind.UNSUPPORTED,
            "SELECT skeleton",
            "a supported site-scoped visit SELECT",
            "Use the documented skeleton or the explicitly unchecked SQL runner.",
            span=(0, len(skeleton.source)),
        )
    visit, reviewer = _project(match, "visit_id"), _project(match, "reviewer")
    params = (skeleton.binding(match.start("site"), int, "site_id"),)
    if match["status"] is not None:
        params += (skeleton.binding(match.start("status"), str, "status"),)
    source, priorities = _lower_membership(dialect, skeleton, match)
    read: Read[Row] = Read(
        dialect,
        source.replace(_HOLE, dialect.marker),
        params + priorities,
        lambda row: row,
    )
    return CheckedSelect(
        read,
        visit,
        reviewer,
        match["join"] is not None,
        match.span("visit_id"),
        match.span("reviewer"),
    )


def check_update(dialect: Dialect, template: Template) -> Write:
    skeleton = _Skeleton.from_template(template)
    match = _UPDATE.fullmatch(skeleton.source)
    if match is None:
        raise QueryContractError(
            IssueKind.UNSUPPORTED,
            "UPDATE skeleton",
            "a supported priority UPDATE",
            "Use the documented two-key UPDATE.",
            span=(0, len(skeleton.source)),
        )
    if match["site"] is None:
        raise QueryContractError(
            IssueKind.INVALID,
            "write.scope",
            "both site_id and visit_id",
            "Add a bound site_id guard.",
            span=match.span("scope"),
        )
    params = tuple(
        skeleton.binding(match.start(group), int, f"write.{label}")
        for group, label in (
            ("priority", "priority"),
            ("site", "site_id"),
            ("visit", "visit_id"),
        )
    )
    return Write(dialect, skeleton.source.replace(_HOLE, dialect.marker), params)


def _filters(options: QueueFilter) -> Template:
    result = t""
    if options.status is not None:
        result += t" AND v.status = {options.status}"
    if options.priorities is not None:
        values, include_null = split_priorities(options.priorities)
        if include_null:
            result += t" AND (v.priority IN ({values}) OR v.priority IS NULL)"
        else:
            result += t" AND (v.priority IN ({values}))"
    return result


def checked_queue(dialect: Dialect, options: QueueFilter) -> CheckedSelect:
    base = (
        t"SELECT v.visit_id AS visit_id, r.display_name AS reviewer FROM visit v "
        t"LEFT JOIN reviewer r ON r.site_id = v.site_id AND r.reviewer_id = v.reviewer_id "
        t"WHERE v.site_id = {options.site_id}"
    )
    match options.sort:
        case Sort.ASC:
            order = t" ORDER BY v.visit_id ASC"
        case Sort.DESC:
            order = t" ORDER BY v.visit_id DESC"
        case _:
            raise QueryContractError(
                IssueKind.INVALID,
                "sort",
                "a Sort member",
                "Choose Sort.ASC or Sort.DESC.",
            )
    return check_select(dialect, base + _filters(options) + order)


def queue(dialect: Dialect, options: QueueFilter) -> Read[VisitSummary]:
    return checked_queue(dialect, options).into_summary()


def change_priority(dialect: Dialect, change: PriorityChange) -> Write:
    return check_update(
        dialect,
        t"UPDATE visit SET priority = {change.priority} WHERE site_id = {change.site_id} AND visit_id = {change.visit_id}",
    )
