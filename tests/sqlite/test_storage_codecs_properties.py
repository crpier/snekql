"""SQLite column contracts over Hypothesis-generated inputs.

Exercise Python-mode serialization and parsing independently of the driver.
SQL storage limits are not validators; compare plain annotations with explicit
Pydantic bounds on the same storage.
"""

from __future__ import annotations

import math
import uuid
import warnings
from datetime import UTC, datetime, timedelta, timezone
from typing import Annotated, Any, ClassVar, cast

from hypothesis import settings
from hypothesis import strategies as st
from pydantic import Field, FiniteFloat, Json, PlainSerializer, ValidationError
from snektest import (
    assert_eq,
    assert_isinstance,
    assert_raises,
    test_hypothesis,
)

from snekql.sqlite import (
    Blob,
    Integer,
    Model,
    ModelValidationError,
    Pending,
    ReadType,
    Real,
    Row,
    Text,
    UtcDatetime,
)

BACKEND = "sqlite"

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1


with warnings.catch_warnings():
    warnings.simplefilter("always")

    class Scalars[S = Pending](Model[S]):
        """One column per SQLite storage class / logical type under test."""

        __row_type__: ClassVar[ReadType[Scalars[Row]]]

        number: Scalars.Col[int] = Integer(nullable=False)
        bounded_number: Scalars.Col[
            Annotated[int, Field(ge=_INT64_MIN, le=_INT64_MAX)]
        ] = Integer()
        rating: Scalars.Col[float] = Real(nullable=False)
        finite_rating: Scalars.Col[FiniteFloat] = Real()
        label: Scalars.Col[str] = Text(nullable=False)
        blob: Scalars.Col[bytes] = Blob(nullable=False)
        flag: Scalars.Col[bool] = Integer(nullable=False)
        account_id: Scalars.Col[
            Annotated[uuid.UUID, PlainSerializer(str, return_type=str)]
        ] = Text(nullable=False)
        when: Scalars.Col[UtcDatetime] = Text(nullable=False)
        # The pydantic ``Json`` marker -- not the dict value -- selects the JSON wire
        # codec over a plain TEXT column.
        data: Scalars.Col[Json[dict[str, Any]]] = Text(nullable=False)


# JSON payloads: arbitrarily nested, with only JSON-representable leaves. Text is
# restricted to UTF-8-encodable characters (no lone surrogates) so the wire codec
# never fails on un-encodable strings -- that is a separate, known limitation.
_json_text = st.text(st.characters(codec="utf-8"))
_json_leaves = (
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | _json_text
)
_json_values = st.recursive(
    _json_leaves,
    lambda children: (
        st.lists(children, max_size=5)
        | st.dictionaries(_json_text, children, max_size=5)
    ),
    max_leaves=15,
)
_json_objects = st.dictionaries(_json_text, _json_values, max_size=5)

# Exercise whole-minute and historical sub-minute offsets separately.
_whole_minute_offsets = st.integers(
    min_value=-(23 * 60 + 59), max_value=23 * 60 + 59
).map(lambda minutes: timezone(timedelta(minutes=minutes)))
_datetimes = st.datetimes(
    min_value=datetime(1900, 1, 1),  # noqa: DTZ001
    max_value=datetime(2200, 1, 1),  # noqa: DTZ001
    timezones=st.just(UTC) | _whole_minute_offsets,
)

_sub_minute_offsets = (
    st.integers(min_value=-(24 * 3600 - 1), max_value=24 * 3600 - 1)
    .filter(lambda seconds: seconds % 60 != 0)
    .map(lambda seconds: timezone(timedelta(seconds=seconds)))
)
_sub_minute_datetimes = st.datetimes(
    min_value=datetime(1900, 1, 1),  # noqa: DTZ001
    max_value=datetime(2200, 1, 1),  # noqa: DTZ001
    timezones=_sub_minute_offsets,
)


@settings(deadline=None)
@test_hypothesis(st.integers(min_value=_INT64_MIN, max_value=_INT64_MAX), mark="fast")
def integer_in_range_round_trips(value: int) -> None:
    """Every signed 64-bit integer encodes unchanged and decodes back."""

    assert_eq(Scalars.bounded_number.encode(value, backend=BACKEND), value)
    encoded = Scalars.number.encode(value, backend=BACKEND)
    assert_eq(encoded, value)
    assert_eq(Scalars.number.decode(encoded, backend=BACKEND), value)


@settings(deadline=None)
@test_hypothesis(
    st.integers(min_value=_INT64_MAX + 1) | st.integers(max_value=_INT64_MIN - 1),
    mark="fast",
)
def integer_out_of_range_depends_on_annotation(value: int) -> None:
    """Signed 64-bit bounds require explicit Pydantic constraints."""

    encoded = Scalars.number.encode(value, backend=BACKEND)
    assert_eq(encoded, value)
    with assert_raises(ModelValidationError):
        Scalars.bounded_number.encode(value, backend=BACKEND)
    with assert_raises(ValidationError):
        Scalars.bounded_number.decode(value, backend=BACKEND)


@settings(deadline=None)
@test_hypothesis(st.floats(allow_nan=False, allow_infinity=False), mark="fast")
def finite_real_round_trips(value: float) -> None:
    """Finite floats round-trip exactly."""

    assert_eq(Scalars.finite_rating.encode(value, backend=BACKEND), value)
    encoded = Scalars.rating.encode(value, backend=BACKEND)
    decoded = cast("float", Scalars.rating.decode(encoded, backend=BACKEND))
    # Use the bit pattern so that 0.0 / -0.0 and other signed values are
    # distinguished (``==`` treats +0.0 and -0.0 as equal).
    assert_eq(math.copysign(1.0, decoded), math.copysign(1.0, value))
    assert_eq(decoded, value)


@settings(deadline=None)
@test_hypothesis(st.sampled_from([math.nan, math.inf, -math.inf]), mark="fast")
def non_finite_real_depends_on_annotation(value: float) -> None:
    """Finiteness checks require explicit Pydantic constraints."""

    encoded = Scalars.rating.encode(value, backend=BACKEND)
    assert isinstance(encoded, float)
    if math.isnan(value):
        assert math.isnan(encoded)
    else:
        assert_eq(encoded, value)
    with assert_raises(ModelValidationError):
        Scalars.finite_rating.encode(value, backend=BACKEND)
    with assert_raises(ValidationError):
        Scalars.finite_rating.decode(value, backend=BACKEND)


@settings(deadline=None)
@test_hypothesis(st.text(), mark="fast")
def text_round_trips(value: str) -> None:
    """SQLite TEXT imposes no length limit; any string round-trips unchanged."""

    encoded = Scalars.label.encode(value, backend=BACKEND)
    assert_eq(Scalars.label.decode(encoded, backend=BACKEND), value)


@settings(deadline=None)
@test_hypothesis(st.binary(), mark="fast")
def blob_round_trips(value: bytes) -> None:
    """Any byte string round-trips unchanged through a BLOB column."""

    encoded = Scalars.blob.encode(value, backend=BACKEND)
    assert_eq(Scalars.blob.decode(encoded, backend=BACKEND), value)


@settings(deadline=None)
@test_hypothesis(st.booleans(), mark="fast")
def boolean_round_trips_through_integer(value: bool) -> None:  # noqa: FBT001
    """Bind bool itself; only default parsing accepts the driver's integer."""

    assert Scalars.flag.encode(value, backend=BACKEND) is value
    raw = int(value)
    assert Scalars.flag.decode(raw, backend=BACKEND) is value
    with assert_raises(ValidationError):
        Scalars.flag.decode(raw, backend=BACKEND, parse="strict")
    unchecked = Scalars.flag.decode(raw, backend=BACKEND, parse="no")
    assert type(unchecked) is int
    assert_eq(unchecked, raw)


@settings(deadline=None)
@test_hypothesis(st.integers().filter(lambda n: n not in (0, 1)), mark="fast")
def boolean_decode_rejects_non_binary_integers(value: int) -> None:
    """A boolean column decodes only 0/1; any other stored integer is rejected."""

    for parse in ("default", "strict"):
        with assert_raises(ValidationError):
            _ = Scalars.flag.decode(value, backend=BACKEND, parse=parse)
    assert_eq(Scalars.flag.decode(value, backend=BACKEND, parse="no"), value)


@settings(deadline=None)
@test_hypothesis(_datetimes, mark="fast")
def datetime_round_trips_at_microsecond_precision(value: datetime) -> None:
    """A datetime stored as ISO text round-trips to the same instant, preserving
    microseconds while normalizing offsets to UTC."""

    encoded = Scalars.when.encode(UtcDatetime(value), backend=BACKEND)
    assert_eq(Scalars.when.decode(encoded, backend=BACKEND), UtcDatetime(value))


@settings(deadline=None)
@test_hypothesis(_sub_minute_datetimes, mark="fast")
def datetime_with_sub_minute_offset_preserves_the_instant(value: datetime) -> None:
    """UTC normalization retains historical offsets rather than truncating them."""
    encoded = Scalars.when.encode(UtcDatetime(value), backend=BACKEND)
    assert_eq(Scalars.when.decode(encoded, backend=BACKEND), UtcDatetime(value))


@settings(deadline=None)
@test_hypothesis(st.uuids(), mark="fast")
def uuid_round_trips_as_text(value: uuid.UUID) -> None:
    """A UUID logical type round-trips through its string form on the wire."""

    encoded = Scalars.account_id.encode(value, backend=BACKEND)
    assert_eq(encoded, str(value))
    assert_eq(Scalars.account_id.decode(encoded, backend=BACKEND), value)


@settings(deadline=None)
@test_hypothesis(_json_objects, mark="fast")
def json_round_trips_arbitrary_payloads(value: dict[str, Any]) -> None:
    """The JSON wire codec round-trips arbitrarily nested objects/arrays."""

    encoded = Scalars.data.encode(value, backend=BACKEND)
    assert_isinstance(encoded, str)
    assert_eq(Scalars.data.decode(encoded, backend=BACKEND), value)
