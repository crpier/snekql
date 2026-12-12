"""MariaDB column contracts over Hypothesis-generated inputs.

Exercise Python-mode serialization and parsing independently of the driver.
SQL storage limits are not validators; compare plain annotations with explicit
Pydantic bounds on the same storage.
"""

from __future__ import annotations

import math
import uuid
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

from snekql.mariadb import (
    Blob,
    Boolean,
    DateTime,
    Integer,
    Model,
    ModelValidationError,
    Pending,
    ReadType,
    Real,
    Row,
    Text,
    UtcDatetime,
    Uuid,
)
from snekql.mariadb import (
    Json as JsonStorage,
)

BACKEND = "mariadb"

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
_TEXT_MAX = 255  # VARCHAR(255)
_BLOB_MAX = 65535  # BLOB, 64 KiB - 1


class Scalars[S = Pending](Model[S]):
    """One column per MariaDB value family under test."""

    __row_type__: ClassVar[ReadType[Scalars[Row]]]

    number: Scalars.Col[int] = Integer(nullable=False)
    bounded_number: Scalars.Col[Annotated[int, Field(ge=_INT64_MIN, le=_INT64_MAX)]] = (
        Integer()
    )
    rating: Scalars.Col[float] = Real(nullable=False)
    finite_rating: Scalars.Col[FiniteFloat] = Real()
    bounded_label: Scalars.Col[Annotated[str, Field(max_length=_TEXT_MAX)]] = Text()
    bounded_blob: Scalars.Col[Annotated[bytes, Field(max_length=_BLOB_MAX)]] = Blob()
    label: Scalars.Col[str] = Text(nullable=False)
    blob: Scalars.Col[bytes] = Blob(nullable=False)
    flag: Scalars.Col[bool] = Boolean(nullable=False)
    when: Scalars.Col[UtcDatetime] = DateTime(nullable=False)
    account_id: Scalars.Col[
        Annotated[uuid.UUID, PlainSerializer(str, return_type=str)]
    ] = Uuid(nullable=False)
    data: Scalars.Col[Json[dict[str, Any]]] = JsonStorage(nullable=False)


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

# Include historical sub-minute offsets: UtcDatetime normalizes before binding.
_offsets = st.integers(min_value=-(24 * 3600 - 1), max_value=24 * 3600 - 1).map(
    lambda seconds: timezone(timedelta(seconds=seconds))
)
_aware_datetimes = st.datetimes(
    min_value=datetime(1900, 1, 1),  # noqa: DTZ001
    max_value=datetime(2200, 1, 1),  # noqa: DTZ001
    timezones=st.just(UTC) | _offsets,
)


@settings(deadline=None)
@test_hypothesis(st.integers(min_value=_INT64_MIN, max_value=_INT64_MAX), mark="fast")
def integer_in_range_round_trips(value: int) -> None:
    """Every signed 64-bit (BIGINT) integer encodes unchanged and decodes back."""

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
    """Finite floats (DOUBLE) round-trip exactly."""

    assert_eq(Scalars.finite_rating.encode(value, backend=BACKEND), value)
    encoded = Scalars.rating.encode(value, backend=BACKEND)
    decoded = cast("float", Scalars.rating.decode(encoded, backend=BACKEND))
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
@test_hypothesis(st.text(st.characters(codec="utf-8"), max_size=_TEXT_MAX), mark="fast")
def text_within_limit_round_trips(value: str) -> None:
    """Strings up to VARCHAR(255) round-trip unchanged."""

    assert_eq(Scalars.bounded_label.encode(value, backend=BACKEND), value)
    encoded = Scalars.label.encode(value, backend=BACKEND)
    assert_eq(Scalars.label.decode(encoded, backend=BACKEND), value)


@settings(deadline=None)
@test_hypothesis(
    st.text(st.characters(codec="utf-8"), min_size=_TEXT_MAX + 1, max_size=320),
    mark="fast",
)
def text_over_limit_depends_on_annotation(value: str) -> None:
    """VARCHAR length checks require explicit Pydantic constraints."""

    encoded = Scalars.label.encode(value, backend=BACKEND)
    assert_eq(encoded, value)
    with assert_raises(ModelValidationError):
        Scalars.bounded_label.encode(value, backend=BACKEND)
    with assert_raises(ValidationError):
        Scalars.bounded_label.decode(value, backend=BACKEND)


@settings(deadline=None, max_examples=25)
@test_hypothesis(st.binary(max_size=_BLOB_MAX), mark="fast")
def blob_within_limit_round_trips(value: bytes) -> None:
    """Byte strings up to the BLOB ceiling round-trip unchanged."""

    assert_eq(Scalars.bounded_blob.encode(value, backend=BACKEND), value)
    encoded = Scalars.blob.encode(value, backend=BACKEND)
    assert_eq(Scalars.blob.decode(encoded, backend=BACKEND), value)


# The oversized value is built from a single fill byte rather than generated
# wholesale, so Hypothesis never has to materialize 64 KiB of random bytes.
@settings(deadline=None)
@test_hypothesis(
    st.binary(min_size=1, max_size=1),
    st.integers(min_value=1, max_value=64),
    mark="fast",
)
def blob_over_limit_depends_on_annotation(fill: bytes, overflow: int) -> None:
    """BLOB length checks require explicit Pydantic constraints."""

    value = fill * (_BLOB_MAX + overflow)
    encoded = Scalars.blob.encode(value, backend=BACKEND)
    assert_eq(encoded, value)
    with assert_raises(ModelValidationError):
        Scalars.bounded_blob.encode(value, backend=BACKEND)
    with assert_raises(ValidationError):
        Scalars.bounded_blob.decode(value, backend=BACKEND)


@settings(deadline=None)
@test_hypothesis(st.booleans(), mark="fast")
def boolean_round_trips_through_tinyint(value: bool) -> None:  # noqa: FBT001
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
    """A boolean column decodes only 0/1; any other driver integer is rejected."""

    for parse in ("default", "strict"):
        with assert_raises(ValidationError):
            _ = Scalars.flag.decode(value, backend=BACKEND, parse=parse)
    assert_eq(Scalars.flag.decode(value, backend=BACKEND, parse="no"), value)


@settings(deadline=None)
@test_hypothesis(_aware_datetimes, mark="fast")
def datetime_preserves_utc_microseconds(value: datetime) -> None:
    """An aware datetime encodes to its UTC instant at microsecond precision and
    decodes back to that normalized value."""

    encoded = Scalars.when.encode(UtcDatetime(value), backend=BACKEND)
    native = value.astimezone(UTC).replace(tzinfo=None)
    assert_eq(encoded, native.isoformat(sep=" ", timespec="microseconds"))
    # MariaDB returns a native datetime, not the text we bound.
    assert_eq(Scalars.when.decode(native, backend=BACKEND), UtcDatetime(value))
    with assert_raises(ValidationError):
        Scalars.when.decode(encoded, backend=BACKEND)


@settings(deadline=None)
@test_hypothesis(st.uuids(), mark="fast")
def uuid_round_trips_as_text(value: uuid.UUID) -> None:
    """The explicit UUID serializer supplies the native column with text."""

    encoded = Scalars.account_id.encode(value, backend=BACKEND)
    assert_eq(encoded, str(value))
    assert_eq(Scalars.account_id.decode(encoded, backend=BACKEND), value)


@settings(deadline=None)
@test_hypothesis(_json_objects, mark="fast")
def json_round_trips_arbitrary_payloads(value: dict[str, Any]) -> None:
    """Json accepts nested payloads from either text or UTF-8 bytes."""

    encoded = Scalars.data.encode(value, backend=BACKEND)
    assert_isinstance(encoded, str)
    assert_eq(Scalars.data.decode(encoded, backend=BACKEND), value)
    encoded_bytes = cast("str", encoded).encode()
    assert_eq(Scalars.data.decode(encoded_bytes, backend=BACKEND), value)
