"""Public API contract tests for snekql.

snekql has no flat top-level surface: the package root only re-exports the two
backend namespace handles, and every symbol -- the dialect-neutral verbs as well
as each backend's ``Model`` and column constructors -- is imported from
``snekql.sqlite`` or ``snekql.mariadb`` (see ADR 0004 / issue #138).
"""

from __future__ import annotations

from collections.abc import Callable
from copy import copy, deepcopy
from dataclasses import FrozenInstanceError
from inspect import isclass
from pickle import dumps, loads
from typing import Any, ClassVar, cast

from snektest import assert_raises, test
from snektest.assertions import (
    assert_eq,
    assert_in,
    assert_is,
    assert_isinstance,
    assert_ne,
    assert_not_in,
)

import snekql
from snekql import mariadb, sqlite
from snekql.testing import mariadb as testing_mariadb

# The dialect-neutral symbols every backend namespace re-exports identically.
_NEUTRAL_NAMES = frozenset(
    {
        "PENDING_GENERATION",
        "Aggregate",
        "Assignment",
        "Canonical",
        "ChunkStream",
        "Col",
        "ColumnRef",
        "CompiledQuery",
        "CommitOutcome",
        "Database",
        "DatabaseCloseTimeoutError",
        "DatabaseClosedError",
        "DatabaseClosingError",
        "DatabaseFailure",
        "DatabaseOperationTimeoutError",
        "DatabaseRuntimeError",
        "DoNothing",
        "DoUpdate",
        "Duration",
        "ExecutionError",
        "ExplainResult",
        "FKCol",
        "Row",
        "FailureCategory",
        "FrozenModelError",
        "GenCol",
        "CheckConstraint",
        "ForeignKeyConstraint",
        "Index",
        "IsolationLevel",
        "JoinOn",
        "LexicalDecimalWarning",
        "LexicalDurationWarning",
        "MigrationDeclarationError",
        "MigrationError",
        "MigrationHistoryError",
        "MigrationLockError",
        "MigrationLockTimeoutError",
        "MigrationResult",
        "MigrationStatus",
        "ModelDeclarationError",
        "ModelError",
        "ModelValidationError",
        "MultipleResultsError",
        "NoResultError",
        "Observer",
        "OrderBy",
        "OrderPreserving",
        "Pending",
        "PoolStats",
        "PoolTimeoutError",
        "Predicate",
        "QueryCompilationError",
        "QueryConstructionError",
        "QueryError",
        "RawResultShapeError",
        "ResultValidationError",
        "Unparsed",
        "ResultCardinalityError",
        "ReadType",
        "Scalar",
        "SchemaDriftIssue",
        "SchemaError",
        "SchemaPolicy",
        "SchemaVerificationError",
        "SchemaVerificationFact",
        "SchemaVerificationResult",
        "SnekqlError",
        "SnekqlWarning",
        "TelemetryEvent",
        "Transaction",
        "TransactionClosedError",
        "TransactionMode",
        "TransactionNotStartedError",
        "TransactionReuseError",
        "TransactionStateError",
        "UtcDatetime",
        "LocalDatetime",
        "DatetimeError",
        "Write",
        "ZonedDatetime",
        "ZonedDatetimeError",
        "describe",
        "exists",
        "is_complete",
        "literal",
        "recursive_cte",
        "not_exists",
        "scalar",
        "select",
    },
)
# Write verbs are owned by each backend namespace so their docstrings can
# describe driver-specific write semantics while preserving the same query API.
_WRITE_VERB_NAMES = frozenset({"delete", "insert", "insert_many", "update"})
# Dialect-specific symbols shared by both backends: each backend's ``Model``
# base, ``Config``, ``scaffold`` (bound to that backend's DDL dialect), and the
# four storage-primitive column constructors.
_DIALECT_NAMES = frozenset(
    {
        "Blob",
        "Config",
        "Cte",
        "CurrentTimestamp",
        "ForeignKey",
        "Integer",
        "Model",
        "NamedOperand",
        "RawStatement",
        "Real",
        "Text",
        "ClosedOptional",
        "ClosedRead",
        "OptionalRead",
        "PendingInput",
        "ReadQuery",
        "ready",
        "alias",
        "case",
        "complete",
        "raw",
        "scaffold",
    },
)
# SQLite collapses to the four storage classes; MariaDB additionally exposes its
# native column types (``Boolean``/``DateTime``/``Json``/``Uuid``) and the JSON
# column attribute type.
_MARIADB_ONLY_NAMES = frozenset(
    {
        "Boolean",
        "Date",
        "DateTime",
        "Decimal",
        "Json",
        "JsonCol",
        "LongText",
        "MariaDBPlanNode",
        "MariaDBQueryPlan",
        "TLSConfig",
        "Uuid",
    },
)
_SHARED_EXPECTED = _NEUTRAL_NAMES | _WRITE_VERB_NAMES | _DIALECT_NAMES
_SQLITE_EXPECTED = _SHARED_EXPECTED | {
    "Record",
    "SQLitePlanStep",
    "SQLiteQueryPlan",
    "read",
    "stream",
    "integer",
    "text",
    "transaction",
}
_MARIADB_EXPECTED = _SHARED_EXPECTED | _MARIADB_ONLY_NAMES


def _assert_has_specific_docstring(value: object) -> None:
    docstring = getattr(value, "__doc__", None)
    assert_ne(docstring, None)
    assert_ne(docstring, "")
    assert_ne(docstring, object.__doc__)


def _catch_as_snekql_error(error: sqlite.SnekqlError) -> None:
    try:
        raise error
    except sqlite.SnekqlError as caught_error:
        assert_is(caught_error, error)


@test()
def package_root_only_exposes_backend_namespaces() -> None:
    """The package root carries no flat surface, only the namespace handles."""

    assert_eq(tuple(snekql.__all__), ("mariadb", "sqlite"))
    assert_not_in("select", snekql.__all__)
    assert not hasattr(snekql, "select")
    assert not hasattr(snekql, "Model")


@test()
def backend_namespaces_export_canonical_names() -> None:
    """Each backend namespace curates the neutral plus its dialect-specific names."""

    assert_eq(frozenset(sqlite.__all__), _SQLITE_EXPECTED)
    assert_eq(frozenset(mariadb.__all__), _MARIADB_EXPECTED)
    for name in sqlite.__all__:
        assert_in(name, sqlite.__all__)
        assert_is(getattr(sqlite, name), getattr(sqlite, name))
    for name in mariadb.__all__:
        assert_is(getattr(mariadb, name), getattr(mariadb, name))


@test()
def backend_namespaces_hide_implementation_types() -> None:
    """Concrete expressions, descriptors, and query classes stay internal."""

    hidden_names = (
        "_Aggregate",
        "_Assignment",
        "_JoinOn",
        "_OrderBy",
        "_PredicateNode",
        "_Scalar",
        "Attr",
        "DeleteQuery",
        "DeleteReturningQuery",
        "DeleteReturningTupleQuery",
        "DeleteReturningValueQuery",
        "FKAttr",
        "Fetched",
        "Select",
        "InsertManyQuery",
        "InsertManyReturningQuery",
        "InsertManyReturningTupleQuery",
        "InsertManyReturningValueQuery",
        "InsertQuery",
        "InsertReturningQuery",
        "InsertReturningTupleQuery",
        "InsertReturningValueQuery",
        "JoinModelQuery",
        "ModelMeta",
        "Migration",
        "MigrationRecord",
        "SelectModelQuery",
        "SelectTupleQuery",
        "SelectValueQuery",
        "Table",
        "UpdateQuery",
        "UpdateReturningQuery",
        "UpdateReturningTupleQuery",
        "UpdateReturningValueQuery",
    )
    for namespace in (sqlite, mariadb):
        for name in hidden_names:
            assert_not_in(name, namespace.__all__)
            assert not hasattr(namespace, name)
    assert not hasattr(mariadb, "JsonAttr")


@test()
def result_oriented_query_annotations_are_not_constructors() -> None:
    """Query annotations do not expose constructible builder states."""

    for namespace in (sqlite, mariadb):
        for annotation in (
            namespace.ClosedRead,
            namespace.ClosedOptional,
            namespace.ReadQuery,
            namespace.OptionalRead,
            namespace.PendingInput,
        ):
            assert not callable(annotation)
        assert not callable(namespace.Write)


@test()
def storage_declarations_are_functions() -> None:
    """Field specifiers are callable functions rather than constructor classes."""

    constructors = (
        sqlite.Blob,
        sqlite.ForeignKey,
        sqlite.Integer,
        sqlite.Real,
        sqlite.Text,
        mariadb.Blob,
        mariadb.Boolean,
        mariadb.DateTime,
        mariadb.Decimal,
        mariadb.ForeignKey,
        mariadb.Integer,
        mariadb.Json,
        mariadb.Real,
        mariadb.Text,
        mariadb.Uuid,
    )
    for constructor in constructors:
        assert callable(constructor)
        assert not isclass(constructor)


@test()
def testing_mariadb_namespace_exports_test_server_names() -> None:
    """The testing namespace exposes MariaDB test-server support directly."""

    assert_eq(
        tuple(testing_mariadb.__all__),
        (
            "MariaDBAuth",
            "MariaDBCommandResult",
            "MariaDBTransport",
            "TemporaryMariaDBServer",
            "TemporaryMariaDBServerError",
            "temporary_mariadb_server",
        ),
    )
    assert_in("mariadb", __import__("snekql.testing").testing.__all__)
    assert_in("temporary_mariadb_server", testing_mariadb.__all__)
    assert_isinstance(
        testing_mariadb.TemporaryMariaDBServerError("failure"),
        sqlite.SnekqlError,
    )
    assert "testing" not in snekql.__all__


@test()
def query_factory_functions_reject_empty_selects() -> None:
    """Selecting no model or fields is package-originated query misuse."""

    select_fn = cast("Callable[..., object]", sqlite.select)

    try:
        _ = select_fn()
    except sqlite.QueryConstructionError:
        return

    msg = "select() should reject empty selection"
    raise AssertionError(msg)


@test()
def column_declarations_produce_query_attributes() -> None:
    """Column declarations leave public descriptors on table model classes."""

    class AttributeUser[S = sqlite.Pending](sqlite.Model[S]):
        """Table model for descriptor smoke checks."""

        __row_type__: ClassVar[sqlite.ReadType[AttributeUser[sqlite.Row]]]

        email: AttributeUser.Col[str] = sqlite.Text(nullable=False)

    assert_isinstance(AttributeUser.email, sqlite.ColumnRef)
    assert_isinstance(AttributeUser.email.eq("alice@example.com"), sqlite.Predicate)
    assert_isinstance(AttributeUser.email.asc(), sqlite.OrderBy)
    assert_isinstance(AttributeUser.email.to("new@example.com"), sqlite.Assignment)
    assert_isinstance(AttributeUser.email.to_inserted(), sqlite.Assignment)


@test()
def backend_namespaces_diverge_on_dialect_specific_names() -> None:
    """The two namespaces share neutral symbols but own distinct dialect ones."""

    # Backend-bound annotations retain shared runtime expression classes.
    assert sqlite.select is not mariadb.select
    assert_is(sqlite.ColumnRef, mariadb.ColumnRef)
    assert_is(sqlite.Predicate, mariadb.Predicate)
    assert sqlite.ClosedRead is not mariadb.ClosedRead
    assert_is(sqlite.Write, mariadb.Write)

    # The Model base differs per backend; the native MariaDB column types
    # (JSON, Boolean, DateTime, Uuid) have no SQLite counterpart.
    assert sqlite.Model is not mariadb.Model
    assert_in("Json", mariadb.__all__)
    assert_not_in("Json", sqlite.__all__)
    assert_in("Uuid", mariadb.__all__)
    assert_not_in("Uuid", sqlite.__all__)
    assert_not_in("JsonAttr", mariadb.__all__)

    class SqliteUser[S = sqlite.Pending](sqlite.Model[S]):
        """SQLite table model declared through the SQLite namespace."""

        __row_type__: ClassVar[sqlite.ReadType[SqliteUser[sqlite.Row]]]

        email: SqliteUser.Col[str] = sqlite.Text(nullable=False)

    assert_isinstance(SqliteUser.email, sqlite.ColumnRef)
    assert_isinstance(SqliteUser.email.eq("alice@example.com"), sqlite.Predicate)


@test()
def mutation_query_chain_methods_return_query_objects() -> None:
    """Public update/delete chain methods keep returning mutation query objects."""

    class MutationUser[S = sqlite.Pending](sqlite.Model[S]):
        """Table model for mutation chain smoke checks."""

        __row_type__: ClassVar[sqlite.ReadType[MutationUser[sqlite.Row]]]

        email: MutationUser.Col[str] = sqlite.Text(nullable=False)
        status: MutationUser.Col[str] = sqlite.Text(nullable=False)

    assignment = MutationUser.status.to("disabled")
    predicate = MutationUser.email.eq("alice@example.com")

    update_query = sqlite.update(MutationUser)
    delete_query = sqlite.delete(MutationUser)

    assert_is(type(update_query.set(assignment)), type(update_query))
    assert_is(type(update_query.where(predicate)), type(update_query))
    assert_is(type(update_query.all()), type(update_query))
    assert_is(type(delete_query.where(predicate)), type(delete_query))
    assert_is(type(delete_query.all()), type(delete_query))
    insert_query = sqlite.insert(
        MutationUser(email="alice@example.com", status="active")
    )
    assert_is(
        type(
            insert_query.on_conflict(
                MutationUser.email,
                action=sqlite.DoUpdate(MutationUser.status.to_inserted()),
            )
        ),
        type(insert_query),
    )


@test()
def select_query_chain_methods_return_query_objects() -> None:
    """Public select chain methods keep returning select query objects."""

    class ChainUser[S = sqlite.Pending](sqlite.Model[S]):
        """Table model for select chain smoke checks."""

        __row_type__: ClassVar[sqlite.ReadType[ChainUser[sqlite.Row]]]

    query = sqlite.select(ChainUser)

    assert_is(type(query.limit(10)), type(query))
    assert_is(type(query.offset(5)), type(query))


@test()
def query_verbs_diverge_with_backend_specific_docstrings() -> None:
    """Backend verbs carry family-specific typing and documentation."""

    # Every query entry point is a distinct Backend Namespace object.
    assert sqlite.insert is not mariadb.insert
    assert sqlite.update is not mariadb.update
    assert sqlite.delete is not mariadb.delete
    assert sqlite.select is not mariadb.select

    # The docstrings name the backend and explain its affected-row count.
    assert_in("SQLite", sqlite.insert.__doc__ or "")
    assert_in("MariaDB", mariadb.insert.__doc__ or "")
    assert_in("matched", sqlite.update.__doc__ or "")
    assert_in("CLIENT_FOUND_ROWS", mariadb.update.__doc__ or "")


@test()
def public_symbols_have_specific_docstrings() -> None:
    """Public markers, errors, constructors, and runtime types explain intent."""

    documented_classes = (
        sqlite.Assignment,
        sqlite.Blob,
        sqlite.ColumnRef,
        sqlite.CurrentTimestamp,
        sqlite.Database,
        sqlite.DatabaseClosedError,
        sqlite.DatabaseCloseTimeoutError,
        sqlite.DatabaseClosingError,
        sqlite.DatabaseOperationTimeoutError,
        sqlite.DatabaseRuntimeError,
        sqlite.DoNothing,
        sqlite.DoUpdate,
        sqlite.ExecutionError,
        sqlite.Row,
        sqlite.FrozenModelError,
        sqlite.CheckConstraint,
        sqlite.ForeignKeyConstraint,
        sqlite.Index,
        sqlite.Integer,
        sqlite.MigrationError,
        sqlite.MigrationDeclarationError,
        sqlite.MigrationHistoryError,
        sqlite.MigrationLockError,
        sqlite.MigrationLockTimeoutError,
        sqlite.MigrationResult,
        sqlite.MigrationStatus,
        sqlite.Model,
        sqlite.ModelDeclarationError,
        sqlite.ModelError,
        sqlite.ModelValidationError,
        sqlite.OrderBy,
        sqlite.Pending,
        sqlite.PoolTimeoutError,
        sqlite.Predicate,
        sqlite.QueryCompilationError,
        sqlite.QueryConstructionError,
        sqlite.QueryError,
        sqlite.Real,
        sqlite.SchemaDriftIssue,
        sqlite.SchemaError,
        sqlite.SchemaVerificationError,
        sqlite.SchemaVerificationFact,
        sqlite.SchemaVerificationResult,
        sqlite.SnekqlError,
        sqlite.Text,
        mariadb.TLSConfig,
        sqlite.Transaction,
        sqlite.TransactionClosedError,
        sqlite.TransactionNotStartedError,
        sqlite.TransactionReuseError,
        sqlite.TransactionStateError,
        sqlite.ZonedDatetime,
        sqlite.ZonedDatetimeError,
    )

    for documented_class in documented_classes:
        _assert_has_specific_docstring(documented_class)


@test()
def pending_generation_sentinel_has_stable_singleton_behavior() -> None:
    """PENDING_GENERATION is the only pending value apps compare with."""

    assert_is(mariadb.PENDING_GENERATION, sqlite.PENDING_GENERATION)
    assert_eq(repr(sqlite.PENDING_GENERATION), "PENDING_GENERATION")


@test()
def public_error_hierarchy_is_rooted_at_snekql_error() -> None:
    """All intentional public errors can be caught as SnekqlError."""

    errors = (
        sqlite.DatabaseClosedError("package-originated failure"),
        sqlite.DatabaseCloseTimeoutError("package-originated failure"),
        sqlite.DatabaseClosingError("package-originated failure"),
        sqlite.DatabaseOperationTimeoutError("write", 1.0),
        sqlite.ExecutionError(
            "package-originated failure",
            sql="SELECT ?",
            params=(1,),
        ),
        sqlite.FrozenModelError("package-originated failure"),
        sqlite.MigrationError("package-originated failure"),
        sqlite.MigrationDeclarationError("package-originated failure"),
        sqlite.MigrationHistoryError("package-originated failure"),
        sqlite.MigrationLockError("package-originated failure"),
        sqlite.MigrationLockTimeoutError("package-originated failure"),
        sqlite.ModelDeclarationError("package-originated failure"),
        sqlite.ModelValidationError("package-originated failure"),
        sqlite.PoolTimeoutError("package-originated failure"),
        sqlite.QueryCompilationError("package-originated failure"),
        sqlite.QueryConstructionError("package-originated failure"),
        sqlite.SchemaVerificationError(
            "package-originated failure",
            result=sqlite.SchemaVerificationResult(checked_tables=(), issues=()),
        ),
        sqlite.TransactionClosedError("package-originated failure"),
        sqlite.TransactionNotStartedError("package-originated failure"),
        sqlite.TransactionReuseError("package-originated failure"),
        sqlite.TransactionStateError("package-originated failure"),
        sqlite.ZonedDatetimeError("package-originated failure"),
    )

    catches: tuple[Callable[[], None], ...] = tuple(
        lambda error=error: _catch_as_snekql_error(error) for error in errors
    )

    for catch in catches:
        catch()


@test()
def schema_verification_values_are_immutable() -> None:
    """Verification results and their nested drift issues are frozen values."""

    issue = sqlite.SchemaDriftIssue("user", "column 'email' is missing")
    result = sqlite.SchemaVerificationResult(
        checked_tables=("user",),
        issues=(issue,),
    )

    with assert_raises(FrozenInstanceError):
        cast("Any", issue).detail = "changed"
    with assert_raises(FrozenInstanceError):
        cast("Any", result).issues = ()


@test()
def schema_verification_values_are_backend_neutral() -> None:
    """Both Backend Namespaces expose the same verification value types."""

    assert_is(sqlite.SchemaDriftIssue, mariadb.SchemaDriftIssue)
    assert_is(sqlite.SchemaVerificationResult, mariadb.SchemaVerificationResult)
    assert_is(sqlite.SchemaVerificationFact, mariadb.SchemaVerificationFact)


@test()
def migration_result_is_an_immutable_public_value() -> None:
    """Migration outcomes carry ordered tuples and cannot be mutated."""

    result = sqlite.MigrationResult(
        applied=("002",),
        already_applied=("001",),
        legacy_adopted=False,
    )

    with assert_raises(FrozenInstanceError):
        cast("Any", result).applied = ()


@test()
def execution_error_preserves_context_but_redacts_string_telemetry() -> None:
    """Raw params remain inspectable while default exception text is safe."""

    error = sqlite.ExecutionError(
        "insert failed",
        sql='INSERT INTO "user" ("email") VALUES (?)',
        params=("alice@example.com",),
    )

    assert_eq(error.sql, 'INSERT INTO "user" ("email") VALUES (?)')
    assert_eq(error.params, ("alice@example.com",))
    assert_in("insert failed", str(error))
    assert_in('INSERT INTO "user"', str(error))
    assert_in("params=<redacted:1>", str(error))
    assert_not_in("alice@example.com", str(error))


@test()
def execution_error_can_explicitly_render_parameter_values() -> None:
    """Unsafe parameter telemetry requires an explicit values policy."""

    error = sqlite.ExecutionError(
        "insert failed",
        sql="SELECT ?",
        params=("diagnostic-value",),
        parameter_visibility="values",
    )
    error.__cause__ = ValueError("diagnostic driver message")

    assert_in("params=('diagnostic-value',)", str(error))
    assert_in("cause=ValueError: diagnostic driver message", str(error))


@test()
def execution_error_redacts_chained_cause_text_by_default() -> None:
    """A driver cause cannot echo a bound secret through safe telemetry."""

    error = sqlite.ExecutionError(
        "write failed",
        sql="INSERT INTO memories DEFAULT VALUES",
        params=("secret@example.com",),
    )
    # ``raise ExecutionError(...) from cause`` sets ``__cause__`` to exactly this.
    error.__cause__ = ValueError("driver echoed secret@example.com")

    rendered = str(error)

    assert_in("write failed", rendered)
    assert_in("cause=ValueError", rendered)
    assert_not_in("secret@example.com", rendered)
    assert_not_in("driver echoed", rendered)


@test()
def execution_error_without_cause_omits_cause_text() -> None:
    """A bare ExecutionError renders no cause fragment."""

    error = sqlite.ExecutionError("write failed", sql="SELECT 1", params=())

    assert_not_in("cause=", str(error))


@test(mark="fast")
def generated_value_is_a_native_sentinel() -> None:
    """Generated values use a named Python sentinel, shared by both backends."""
    assert_isinstance(sqlite.PENDING_GENERATION, sentinel)
    assert_is(mariadb.PENDING_GENERATION, sqlite.PENDING_GENERATION)


@test(mark="fast")
def copied_generated_value_keeps_identity() -> None:
    """Copying Pending field values does not manufacture an available value."""
    assert_is(copy(sqlite.PENDING_GENERATION), sqlite.PENDING_GENERATION)


@test(mark="fast")
def deepcopied_generated_value_keeps_identity() -> None:
    """Deep-copying a generated-value placeholder preserves its identity."""
    assert_is(deepcopy(sqlite.PENDING_GENERATION), sqlite.PENDING_GENERATION)


@test(mark="fast")
def pickled_generated_value_keeps_identity() -> None:
    """The canonical module binding survives serialization through re-exports."""
    # Only our own named sentinel is deserialized, never untrusted input.
    restored = loads(dumps(mariadb.PENDING_GENERATION))  # noqa: S301
    assert_is(restored, sqlite.PENDING_GENERATION)
