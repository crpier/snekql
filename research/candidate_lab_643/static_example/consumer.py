"""The report's ordinary runtime caller, outside the offline source contract."""

from dataclasses import dataclass

from research.candidate_lab_643.core import (
    Dialect,
    IssueKind,
    QueryContractError,
    Read,
    Row,
    require_integer,
)
from research.candidate_lab_643.static_example.report import latest_sample


@dataclass(frozen=True)
class LatestSample:
    sample_id: int
    quality: int | None


def _integer(row: Row, name: str) -> int:
    value = row.get(name)
    if type(value) is not int:
        raise QueryContractError(
            IssueKind.RUNTIME,
            f"result.{name}",
            "an exact integer",
            "Check the stored value and the report projection.",
        )
    return value


def latest_read(
    dialect: Dialect, station: int, *, detailed: bool
) -> Read[LatestSample]:
    """Render this application-owned t-string and keep validation at fetch time."""
    template = latest_sample(station, detailed=detailed)
    params = tuple(
        require_integer(hole.value, "station") for hole in template.interpolations
    )

    def decode(row: Row) -> LatestSample:
        if set(row) != ({"sample_id", "quality"} if detailed else {"sample_id"}):
            raise QueryContractError(
                IssueKind.RUNTIME,
                "result.labels",
                "the branch's expected labels",
                "Align the report projection and decoder.",
            )
        return LatestSample(
            _integer(row, "sample_id"), _integer(row, "quality") if detailed else None
        )

    return Read(dialect, dialect.marker.join(template.strings), params, decode)
