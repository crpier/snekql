"""Experimental operation-first reads over trusted native SQLite SQL."""

from dataclasses import dataclass, field
lazy from collections.abc import Mapping, Sequence
lazy from typing import Literal, TypeForm

lazy from snekql.sqlite import (
    ChunkStream,
    QueryConstructionError,
    RawStatement,
    Transaction,
    raw,
)
lazy from snekql.validation import PositiveInt

type _ValidatedParse = Literal["default", "strict"]


def _validated_parse(parse: _ValidatedParse) -> _ValidatedParse:
    if parse not in ("default", "strict"):
        msg = "typed reads require default or strict parsing"
        raise QueryConstructionError(msg)
    return parse


@dataclass(frozen=True, eq=False)
class ReadQuery[RowT]:
    """A typed raw read, reusable across active SQLite transactions.

    Each consumption executes anew on the supplied transaction. Parsing uses
    the result contract's defaults unless the caller requests strict parsing.
    """

    _statement: RawStatement[RowT] = field(repr=False)

    async def all(
        self, tx: Transaction, *, parse: _ValidatedParse = "default"
    ) -> list[RowT]:
        """Execute this read and return all validated rows."""
        return await tx.fetch_all(self._statement, parse=_validated_parse(parse))

    async def one(self, tx: Transaction, *, parse: _ValidatedParse = "default") -> RowT:
        """Return exactly one validated row or raise a cardinality error."""
        return await tx.fetch_one(self._statement, parse=_validated_parse(parse))

    def batches(
        self, tx: Transaction, *, size: PositiveInt, parse: _ValidatedParse = "default"
    ) -> ChunkStream[RowT]:
        """Stream validated batches inside the transaction and stream contexts."""
        return tx.fetch_chunks(
            self._statement, size=size, parse=_validated_parse(parse)
        )


def query[RowT](
    sql: str,
    *,
    result: TypeForm[RowT],
    params: Mapping[str, object] | Sequence[object] | None = None,
    row_mode: Literal["mapping", "tuple"] = "mapping",
) -> ReadQuery[RowT]:
    """Declare trusted SQL without executing it or checking that it is read-only.

    Bind native values rather than interpolating SQL. As with SQLite ``raw``,
    result contracts require Python's ``context_aware_warnings=1`` at startup.
    """
    if result is None:
        msg = "a typed read requires a result contract"
        raise QueryConstructionError(msg)
    return ReadQuery(raw(sql, result=result, params=params, row_mode=row_mode))
