"""Intentional package-originated exception hierarchy for snekql."""

lazy from dataclasses import dataclass, field
lazy from typing import TYPE_CHECKING, Literal
lazy from warnings import catch_warnings

lazy from pydantic import ValidationError

lazy from snekql._telemetry import ParameterVisibility, format_bound_params

if TYPE_CHECKING:
    lazy from snekql._schema_verification import SchemaVerificationResult


class SnekqlError(Exception):
    """Base class for all intentional package-originated exceptions.

    >>> isinstance(ModelDeclarationError("bad model"), SnekqlError)
    True
    """


class SnekqlWarning(Warning):
    """Base class for package-originated warnings.

    >>> issubclass(LexicalDecimalWarning, SnekqlWarning)
    True
    """


class LexicalDecimalWarning(SnekqlWarning):
    """Warns that a Text decimal column compares lexically."""


class LexicalDurationWarning(SnekqlWarning):
    """Warns that a Text duration column compares lexically."""


class DatetimeError(SnekqlError, ValueError):
    """Raised when a datetime value violates its temporal meaning or wire form."""


class ZonedDatetimeError(DatetimeError):
    """Raised when a timezone cannot be preserved by `ZonedDatetime`.

    >>> issubclass(ZonedDatetimeError, SnekqlError)
    True
    """


class ModelError(SnekqlError):
    """Base class for table model declaration and validation failures."""


class ModelDeclarationError(ModelError):
    """Raised when a table model class violates snekql declaration rules."""


class ModelValidationError(ModelError):
    """Raised when application model values fail validation."""


class FrozenModelError(ModelError):
    """Raised when code mutates a model instance or finalized column metadata."""


class QueryError(SnekqlError):
    """Base class for query builder construction and compilation failures."""


class QueryConstructionError(QueryError):
    """Raised when query builder methods are used in an invalid sequence."""


class QueryCompilationError(QueryError):
    """Raised when a built query cannot be compiled into valid SQLite SQL."""


type FailureCategory = Literal[
    "unique_violation",
    "foreign_key_violation",
    "check_violation",
    "not_null_violation",
    "deadlock",
    "serialization_conflict",
    "lock_conflict",
    "connection_loss",
    "unknown",
]


@dataclass(frozen=True, kw_only=True)
class DatabaseFailure:
    """Driver evidence, independent of retry eligibility or connection safety.

    Missing native metadata stays `None`. Constraint names and SQLSTATE are
    available for deliberate inspection but omitted from representation.

    >>> failure = DatabaseFailure(backend="sqlite", category="unique_violation")
    >>> failure.category
    'unique_violation'
    """

    backend: Literal["sqlite", "mariadb"]
    category: FailureCategory
    code: int | None = None
    constraint: str | None = field(default=None, repr=False)
    sqlstate: str | None = field(default=None, repr=False)


class DatabaseRuntimeError(SnekqlError):
    """Base class for Database and Transaction execution failures.

    `failure` contains classified driver evidence, or `None` for errors without
    that evidence, such as lifecycle misuse and application deadlines.
    """

    def __init__(self, *args: object, failure: DatabaseFailure | None = None) -> None:
        super().__init__(*args)
        self.failure: DatabaseFailure | None = failure


class DatabaseClosedError(DatabaseRuntimeError):
    """Raised when a closed Database is used for new work."""


class TransactionStateError(DatabaseRuntimeError):
    """Base class for Transaction lifecycle misuse.

    A ``Transaction`` is single-use: enter it exactly once with ``async with``,
    run queries while it is open, and let the block exit close it. Using it out
    of that order -- before entering, after closing, or entering it more than
    once -- raises a subclass of this error. Catch this base to treat every
    lifecycle misuse uniformly.
    """


class TransactionClosedError(TransactionStateError):
    """Raised when a Transaction is used after it has closed."""


class TransactionNotStartedError(TransactionStateError):
    """Raised when a Transaction runs a query before it has been entered."""


class TransactionReuseError(TransactionStateError):
    """Raised when a Transaction is entered more than once.

    A ``Transaction`` is not re-entrant and cannot be restarted: re-entering one
    that is still open, or one that has already been used and closed, raises this
    error. Create a fresh ``db.transaction()`` for each unit of work.
    """


class PoolTimeoutError(DatabaseRuntimeError):
    """Raised when acquiring a database connection exceeds the timeout."""


class DatabaseCloseTimeoutError(DatabaseRuntimeError):
    """Raised when Database.close cannot finish before its timeout."""


class DatabaseOperationTimeoutError(DatabaseRuntimeError):
    """Raised when a transaction driver operation exceeds its deadline."""

    operation: str
    timeout: float

    def __init__(self, operation: str, timeout: float) -> None:
        self.operation = operation
        self.timeout = timeout
        super().__init__(f"database {operation} timed out after {timeout} seconds")


class DatabaseClosingError(DatabaseRuntimeError):
    """Raised when new work starts while Database.close is in progress."""


class ResultCardinalityError(DatabaseRuntimeError):
    """Raised when database rows violate an execution plan's cardinality."""


class NoResultError(ResultCardinalityError):
    """Raised when ``fetch_one`` finds no row for a select that must match one.

    ``fetch_one`` carries an exactly-one contract; absence is an error rather
    than a ``None`` return, which keeps a returned ``None`` for a single-value
    select unambiguously meaning SQL ``NULL``. Use ``fetch_at_most_one`` (model,
    tuple, and join selects) when a missing row is expected.
    """


class MultipleResultsError(ResultCardinalityError):
    """Raised when ``fetch_one``/``fetch_at_most_one`` match more than one row.

    Both methods cap cardinality at one. Select ``first of N`` explicitly with
    ``.limit(1)`` when more than one row is acceptable.
    """


class ExecutionError(DatabaseRuntimeError):
    """Database execution failure with query context.

    >>> error = ExecutionError("failed", sql="SELECT ?", params=(1,))
    >>> error.sql
    'SELECT ?'

    Runtime builder failures omit driver chaining by default, protecting full
    formatted tracebacks as well as `str()`. The unsafe `values` policy retains
    the driver cause. Classified metadata remains available through `failure`.
    Explicitly caller-chained causes contribute their type to `str()`; their
    message is included only under the `values` policy.
    """

    sql: str
    params: tuple[object, ...]
    parameter_visibility: ParameterVisibility

    def __init__(
        self,
        message: str,
        *,
        sql: str,
        params: tuple[object, ...],
        parameter_visibility: ParameterVisibility = "redacted",
        failure: DatabaseFailure | None = None,
    ) -> None:
        super().__init__(message, failure=failure)
        self.sql: str = sql
        self.params: tuple[object, ...] = params
        self.parameter_visibility: ParameterVisibility = parameter_visibility

    def __str__(self) -> str:
        message = super().__str__()
        rendered_params = format_bound_params(self.params, self.parameter_visibility)
        text = f"{message} sql={self.sql!r} params={rendered_params}"
        cause = self.__cause__
        if cause is not None:
            text += f" cause={type(cause).__name__}"
            if self.parameter_visibility == "values":
                text += f": {cause}"
        return text


class RawResultShapeError(DatabaseRuntimeError):
    """Raw result metadata or row structure violates its consumption contract."""


type ParseMode = Literal["default", "strict", "no"]
type ResultOperation = Literal[
    "execute", "fetch_all", "fetch_one", "fetch_one_or_none", "fetch_chunks"
]
type _ResultPath = tuple[str | int, ...]


@dataclass(frozen=True)
class _ValidationDetail:
    """A fixed error code and redacted path, never original validator data."""

    code: str
    location: tuple[Literal["<redacted>"], ...]
    path: _ResultPath = ()


_SAFE_VALIDATION_CODES = {
    code: code
    for code in (
        "missing",
        "json_invalid",
        "json_type",
        "int_parsing",
        "int_type",
        "int_from_float",
        "float_parsing",
        "float_type",
        "string_type",
        "string_too_short",
        "string_too_long",
        "bool_parsing",
        "bool_type",
        "tuple_type",
        "list_type",
        "dict_type",
        "model_type",
        "dataclass_type",
        "extra_forbidden",
        "none_required",
        "greater_than",
        "greater_than_equal",
        "less_than",
        "less_than_equal",
        "literal_error",
        "value_error",
        "assertion_error",
        "too_short",
        "too_long",
    )
}
"""Reviewed built-in codes; custom and unknown codes never cross the boundary."""


def _safe_path(
    location: tuple[int | str, ...], labels: tuple[str, ...], width: int
) -> _ResultPath:
    """Only the first component can be matched against the declared shape."""
    if location:
        first = location[0]
        if type(first) is int and 0 <= first < width:
            return (first,)
        if type(first) is str and first in labels:
            return (first,)
    return ()


def _validation_details(
    error: Exception, *, labels: tuple[str, ...] = (), width: int = 0
) -> tuple[_ValidationDetail, ...]:
    """Discard input, context and arbitrary messages, including custom codes."""

    if isinstance(error, ValidationError):
        try:
            # Pydantic also formats user-supplied context when include_context
            # is false. Keep those warnings inside the diagnostic boundary.
            with catch_warnings(action="ignore"):
                details = error.errors(
                    include_url=False, include_input=False, include_context=False
                )
            return tuple(
                _ValidationDetail(
                    code=_SAFE_VALIDATION_CODES.get(
                        detail["type"], "custom_validation_error"
                    ),
                    location=tuple("<redacted>" for _ in detail["loc"][:16]),
                    path=_safe_path(detail["loc"], labels, width),
                )
                for detail in details[:16]
            )
        except Exception:
            # Even rendering a user-defined validation context can fail.
            return (_ValidationDetail(code="custom_validation_error", location=()),)
    return (_ValidationDetail(code="custom_validation_error", location=()),)


class ResultValidationError(SnekqlError):
    """A value contract failed. Row indices count from zero across batches.

    Paths contain only declared fields or output slots, never driver keys.
    """

    def __init__(
        self,
        *,
        operation: ResultOperation,
        parse: ParseMode,
        row_index: int,
        details: tuple[_ValidationDetail, ...],
        path: _ResultPath = (),
    ) -> None:
        super().__init__("result validation failed")
        self.operation = operation
        self.parse = parse
        self.row_index = row_index
        self.path = path or (details[0].path if details else ())
        self.details = details
        self.code = details[0].code if details else "custom_validation_error"


class _InvalidValueError(Exception):
    """Carry only trusted path components across nested materializers."""

    def __init__(
        self, error: Exception, *path: str | int, labels: tuple[str, ...] = ()
    ) -> None:
        super().__init__()
        self.details = _validation_details(error, labels=labels)
        self.path = path or (self.details[0].path if self.details else ())

    def public(
        self, operation: ResultOperation, parse: ParseMode, row_index: int
    ) -> ResultValidationError:
        return ResultValidationError(
            operation=operation,
            parse=parse,
            row_index=row_index,
            path=self.path,
            details=self.details,
        )


class SchemaError(SnekqlError):
    """Base class for schema creation and verification failures."""


class SchemaVerificationError(SchemaError):
    """Raised after strict verification collects all live-schema drift."""

    def __init__(
        self,
        message: str,
        *,
        result: SchemaVerificationResult,
    ) -> None:
        super().__init__(message)
        self.result: SchemaVerificationResult = result


class MigrationError(SnekqlError):
    """Raised when a hand-authored migration body fails to apply.

    The message names the failing migration; previously-applied migrations stay
    recorded in the Migration History so a fixed retry resumes from the failure.
    """


class MigrationDeclarationError(SnekqlError):
    """Raised before I/O when a Migration declaration is invalid."""


class MigrationHistoryError(SnekqlError):
    """Raised when Migration History is missing, divergent, or malformed."""


class MigrationLockError(SnekqlError):
    """Raised when migration lock ownership cannot be acquired or released."""


class MigrationLockTimeoutError(MigrationLockError):
    """Raised when backend migration coordination cannot acquire its lock in time.

    Another writer held SQLite's writer lock or MariaDB's advisory lock through
    the acquisition budget. The losing instance applied nothing; retrying after
    the holder finishes checks Migration History before applying pending work.
    """
