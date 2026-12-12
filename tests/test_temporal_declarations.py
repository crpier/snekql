"""Temporal declarations must state a meaning compatible with their storage."""

from datetime import UTC, datetime
from typing import Annotated, Any, ClassVar

from pydantic import Json, PlainSerializer
from snektest import assert_eq, assert_raises, test

from snekql import mariadb, sqlite


@test(mark="fast")
def bare_datetime_text_requires_an_explicit_meaning() -> None:
    """A warning is insufficient when SQL comparisons can disagree with values."""
    with assert_raises(sqlite.ModelDeclarationError):

        class Ambiguous[S = sqlite.Pending](sqlite.Model[S]):
            __row_type__: ClassVar[sqlite.ReadType[Ambiguous[sqlite.Row]]]
            at: sqlite.Col[datetime] = sqlite.Text()

        sqlite.scaffold([Ambiguous])


@test(mark="fast")
def native_datetime_requires_an_explicit_meaning() -> None:
    """DATETIME storage does not implicitly choose UTC for ordinary datetimes."""
    with assert_raises(mariadb.ModelDeclarationError):

        class Ambiguous[S = mariadb.Pending](mariadb.Model[S]):
            __row_type__: ClassVar[mariadb.ReadType[Ambiguous[mariadb.Row]]]
            at: mariadb.Col[datetime] = mariadb.DateTime()

        mariadb.scaffold([Ambiguous])


@test(mark="fast")
def named_instant_aliases_preserve_native_datetime_encoding() -> None:
    """An optionally nullable alias does not erase the native storage meaning."""
    type Instant = mariadb.UtcDatetime
    type MaybeInstant = Instant | None

    class Entry[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Entry[mariadb.Row]]]
        at: mariadb.Col[MaybeInstant] = mariadb.DateTime()

    instant = mariadb.UtcDatetime(datetime(2026, 1, 2, 3, 4, 5, 654321, tzinfo=UTC))
    assert_eq(
        mariadb.insert(Entry(at=instant)).compile().params,
        ("2026-01-02 03:04:05.654321",),
    )


@test(mark="fast")
def a_named_bare_datetime_alias_does_not_opt_in_to_text_ordering() -> None:
    """A different annotation spelling does not supply a temporal meaning."""
    type Bare = datetime

    with assert_raises(sqlite.ModelDeclarationError):

        class Entry[S = sqlite.Pending](sqlite.Model[S]):
            __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
            at: sqlite.Col[Bare] = sqlite.Text()

        sqlite.scaffold([Entry])


@test(mark="fast")
def an_explicit_datetime_codec_marker_survives_the_alias() -> None:
    """An alias may still carry an explicit promise about text ordering."""
    type Explicit = Annotated[
        datetime,
        sqlite.OrderPreserving,
        PlainSerializer(datetime.isoformat, return_type=str),
    ]

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        at: sqlite.Col[Explicit] = sqlite.Text()

    assert_eq(
        sqlite.insert(Entry(at=datetime(2026, 1, 2, tzinfo=UTC))).compile().params,
        ("2026-01-02T00:00:00+00:00",),
    )


@test(mark="fast")
def named_zoned_alias_does_not_acquire_an_ordering() -> None:
    """Zoned values remain unordered even when their logical name changes."""
    type AppointmentTime = sqlite.ZonedDatetime

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        at: sqlite.Col[AppointmentTime] = sqlite.Text()

    with assert_raises(sqlite.QueryConstructionError):
        sqlite.select(Entry).order_by(Entry.at.asc()).compile()


@test(mark="fast")
def generic_scalar_aliases_preserve_temporal_meaning() -> None:
    """Follow specialized alias bodies rather than treating arguments as field types."""
    type Identity[T] = T
    type Maybe[T] = Identity[T] | None

    class Entry[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Entry[mariadb.Row]]]
        at: mariadb.Col[Maybe[Identity[mariadb.UtcDatetime]]] = mariadb.DateTime()

    instant = mariadb.UtcDatetime(datetime(2026, 1, 2, tzinfo=UTC))
    assert_eq(
        mariadb.insert(Entry(at=instant)).compile().params,
        ("2026-01-02 00:00:00.000000",),
    )
    assert_eq(mariadb.insert(Entry(at=None)).compile().params, (None,))


@test(mark="fast")
def generic_scalar_alias_does_not_make_bare_datetime_orderable() -> None:
    type Identity[T] = T
    with assert_raises(sqlite.ModelDeclarationError):

        class Entry[S = sqlite.Pending](sqlite.Model[S]):
            __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
            at: sqlite.Col[Identity[datetime]] = sqlite.Text()

        sqlite.scaffold([Entry])


@test(mark="fast")
def generic_scalar_alias_does_not_make_zoned_datetime_orderable() -> None:
    type Identity[T] = T

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        at: sqlite.Col[Identity[sqlite.ZonedDatetime]] = sqlite.Text()

    with assert_raises(sqlite.QueryConstructionError):
        sqlite.select(Entry).order_by(Entry.at.asc()).compile()


@test(mark="fast")
def defaulted_generic_alias_does_not_make_zoned_datetime_orderable() -> None:
    type Zone[T = sqlite.ZonedDatetime] = T

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        at: sqlite.Col[Zone] = sqlite.Text()

    with assert_raises(sqlite.QueryConstructionError):
        sqlite.select(Entry).order_by(Entry.at.asc()).compile()


@test(mark="fast")
def defaulted_generic_alias_requires_a_codec_for_bare_datetime() -> None:
    type Stamp[T = datetime] = T
    with assert_raises(sqlite.ModelDeclarationError):

        class Entry[S = sqlite.Pending](sqlite.Model[S]):
            __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
            at: sqlite.Col[Stamp] = sqlite.Text()

        sqlite.scaffold([Entry])


@test(mark="fast")
def defaulted_generic_alias_preserves_the_native_nullable_utc_type() -> None:
    type WithDefault[T, U = mariadb.UtcDatetime] = U | None

    class Entry[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Entry[mariadb.Row]]]
        at: mariadb.Col[WithDefault[int]] = mariadb.DateTime()

    assert_eq(mariadb.insert(Entry(at=None)).compile().params, (None,))
    instant = mariadb.UtcDatetime(datetime(2026, 1, 2, tzinfo=UTC))
    assert_eq(
        mariadb.insert(Entry(at=instant)).compile().params,
        ("2026-01-02 00:00:00.000000",),
    )


@test(mark="fast")
def a_nullable_annotation_preserves_defaulted_temporal_alias_arguments() -> None:
    type Stamp[T, U = mariadb.UtcDatetime] = U

    class Entry[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Entry[mariadb.Row]]]
        at: mariadb.Col[Stamp[int] | None] = mariadb.DateTime()

    instant = mariadb.UtcDatetime(datetime(2026, 1, 2, tzinfo=UTC))
    assert_eq(
        mariadb.insert(Entry(at=instant)).compile().params,
        ("2026-01-02 00:00:00.000000",),
    )
    assert_eq(mariadb.insert(Entry(at=None)).compile().params, (None,))


@test(mark="fast")
def named_nullable_alias_retains_defaulted_temporal_arguments() -> None:
    type Stamp[T, U = mariadb.UtcDatetime] = U
    type OptionalStamp[T] = Stamp[T] | None
    type DeliveryStamp = OptionalStamp[str]

    class Entry[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Entry[mariadb.Row]]]
        at: mariadb.Col[DeliveryStamp] = mariadb.DateTime()

    instant = mariadb.UtcDatetime(datetime(2026, 1, 2, tzinfo=UTC))
    assert_eq(
        mariadb.insert(Entry(at=instant)).compile().params,
        ("2026-01-02 00:00:00.000000",),
    )
    assert_eq(mariadb.insert(Entry(at=None)).compile().params, (None,))


@test(mark="fast")
def reusing_a_generic_alias_with_distinct_arguments_retains_the_inner_default() -> None:
    type Recorded[Role, Clock = sqlite.UtcDatetime] = Clock
    type Planned = Recorded[int]
    type Received = Recorded[str, Planned]

    class Entry[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
        at: sqlite.Col[Received] = sqlite.Text()

    instant = sqlite.UtcDatetime(datetime(2026, 1, 2, tzinfo=UTC))
    expected = ("2026-01-02T00:00:00.000000Z",)
    assert_eq(sqlite.insert(Entry(at=instant)).compile().params, expected)
    assert_eq(
        sqlite.select(Entry).where(Entry.at.gte(instant)).compile().params, expected
    )


@test(mark="fast")
def native_date_rejects_an_incompatible_logical_type() -> None:
    """DATE cannot silently strip time fields or reinterpret arbitrary strings."""
    with assert_raises(mariadb.ModelDeclarationError):

        class Wrong[S = mariadb.Pending](mariadb.Model[S]):
            __row_type__: ClassVar[mariadb.ReadType[Wrong[mariadb.Row]]]
            day: mariadb.Col[str] = mariadb.Date()

        mariadb.scaffold([Wrong])


@test(mark="fast")
def a_server_clock_cannot_supply_a_local_civil_value() -> None:
    """A UTC server instant is not a declaration of local timezone policy."""
    with assert_raises(sqlite.ModelDeclarationError):

        class Wrong[S = sqlite.Pending](sqlite.Model[S]):
            __row_type__: ClassVar[sqlite.ReadType[Wrong[sqlite.Row]]]
            at: sqlite.GenCol[sqlite.LocalDatetime] = sqlite.Text(
                default=sqlite.PENDING_GENERATION,
                server_default=sqlite.CurrentTimestamp,
            )

        sqlite.scaffold([Wrong])


@test(mark="fast")
def json_text_cannot_use_an_unquoted_server_clock_default() -> None:
    with assert_raises(sqlite.ModelDeclarationError):

        class Entry[S = sqlite.Pending](sqlite.Model[S]):
            __row_type__: ClassVar[sqlite.ReadType[Entry[sqlite.Row]]]
            at: sqlite.GenCol[Json[sqlite.UtcDatetime]] = sqlite.Text(
                default=sqlite.PENDING_GENERATION,
                server_default=sqlite.CurrentTimestamp,
            )

        sqlite.scaffold([Entry])


@test(mark="fast")
def json_text_cannot_use_an_unquoted_server_clock_assignment() -> None:
    class Entry[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Entry[mariadb.Row]]]
        at: mariadb.Col[Json[mariadb.UtcDatetime]] = mariadb.Text()

    with assert_raises(mariadb.QueryConstructionError):
        mariadb.update(Entry).set(Entry.at.to(mariadb.CurrentTimestamp)).all().compile()


@test(mark="fast")
def utc_and_civil_columns_cannot_be_compared_after_type_erasure() -> None:
    """Native field compatibility cannot substitute for compatible meanings."""

    class Event[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Event[sqlite.Row]]]
        instant: sqlite.Col[sqlite.UtcDatetime] = sqlite.Text()
        civil: sqlite.Col[sqlite.LocalDatetime] = sqlite.Text()

    erased: Any = Event.civil

    with assert_raises(sqlite.QueryCompilationError):
        sqlite.select(Event).where(Event.instant.eq_col(erased)).compile()


@test(mark="fast")
def temporal_membership_rejects_an_erased_civil_subquery() -> None:
    """IN cannot compare an instant against timezone-free civil output."""

    class Event[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Event[sqlite.Row]]]
        instant: sqlite.Col[sqlite.UtcDatetime] = sqlite.Text()
        civil: sqlite.Col[sqlite.LocalDatetime] = sqlite.Text()

    erased: Any = sqlite.select(Event.civil)

    with assert_raises(sqlite.QueryCompilationError):
        sqlite.select(Event).where(Event.instant.in_subquery(erased)).compile()


@test(mark="fast")
def temporal_predicate_rejects_an_erased_civil_value() -> None:
    """Serialization must not turn a civil bound into UTC-shaped text."""

    class Event[S = sqlite.Pending](sqlite.Model[S]):
        __row_type__: ClassVar[sqlite.ReadType[Event[sqlite.Row]]]
        instant: sqlite.Col[sqlite.UtcDatetime] = sqlite.Text()

    erased: Any = sqlite.LocalDatetime(datetime(2026, 1, 1))  # noqa: DTZ001

    with assert_raises(sqlite.ModelValidationError):
        sqlite.select(Event).where(Event.instant.gte(erased)).compile()


@test(mark="fast")
def sqlite_cannot_borrow_a_native_datetime_declaration() -> None:
    """SQLite text storage must not acquire MariaDB's native wire decoder."""
    with assert_raises(sqlite.ModelDeclarationError):

        class Wrong[S = sqlite.Pending](sqlite.Model[S]):
            __row_type__: ClassVar[sqlite.ReadType[Wrong[sqlite.Row]]]
            at: sqlite.Col[sqlite.UtcDatetime] = mariadb.DateTime()

        sqlite.scaffold([Wrong])


@test(mark="fast")
def a_json_marker_cannot_override_native_datetime_storage() -> None:
    """JSON payload support does not turn DATETIME into a JSON column."""
    with assert_raises(mariadb.ModelDeclarationError):

        class Wrong[S = mariadb.Pending](mariadb.Model[S]):
            __row_type__: ClassVar[mariadb.ReadType[Wrong[mariadb.Row]]]
            at: mariadb.Col[Json[mariadb.UtcDatetime]] = mariadb.DateTime()

        mariadb.scaffold([Wrong])


@test(mark="fast")
def a_column_cannot_mix_utc_and_civil_meanings() -> None:
    """One native decoder cannot infer which meaning a row's fields intended."""
    with assert_raises(mariadb.ModelDeclarationError):

        class Wrong[S = mariadb.Pending](mariadb.Model[S]):
            __row_type__: ClassVar[mariadb.ReadType[Wrong[mariadb.Row]]]
            at: mariadb.Col[mariadb.UtcDatetime | mariadb.LocalDatetime] = (
                mariadb.DateTime()
            )

        mariadb.scaffold([Wrong])
