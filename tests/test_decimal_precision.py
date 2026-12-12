"""Decimal comparisons follow storage; bound values follow their annotation."""

from __future__ import annotations

from decimal import ROUND_UP, Decimal, Inexact, Rounded, localcontext
from typing import TYPE_CHECKING, Annotated, ClassVar, assert_type

from pydantic import BaseModel, PlainSerializer, ValidateAs
from snektest import Param, assert_eq, assert_in, assert_raises, test

from snekql import mariadb, sqlite

if TYPE_CHECKING:
    from tests.mariadb.test_decimal_runtime import OrderedPrice
    from tests.sqlite.test_canonical_decimal_runtime import Price as StoredPrice

    async def imported_decimal_results(
        local: sqlite.Transaction, native: mariadb.Transaction
    ) -> None:
        text = sqlite.select(StoredPrice.amount).where(
            StoredPrice.amount.in_values([Decimal("1.00")])
        )
        assert_type(await local.fetch_one(text), Decimal | None)
        assert_type(
            await local.fetch_one(sqlite.select(StoredPrice.id.sum())), int | None
        )
        total = mariadb.select(OrderedPrice.amount.sum())
        assert_type(await native.fetch_one(total), Decimal | None)


DecimalText = Annotated[Decimal, PlainSerializer(str, return_type=str)]


class Price[S = sqlite.Pending](sqlite.Model[S]):
    """Decimal text preserves the serializer's spelling, not numeric order."""

    __row_type__: ClassVar[sqlite.ReadType[Price[sqlite.Row]]]

    amount: sqlite.Col[DecimalText] = sqlite.Text()


@test(mark="fast")
def text_decimal_rejects_ordering() -> None:
    """Text sorting is not a Decimal ordering."""
    with assert_raises(sqlite.QueryConstructionError):
        sqlite.select(Price.amount).order_by(Price.amount.asc()).compile()
    with assert_raises(sqlite.QueryConstructionError):
        Price.amount.desc()
    with assert_raises(sqlite.QueryConstructionError):
        Price.amount.lt(Decimal(10))
    with assert_raises(sqlite.QueryConstructionError):
        Price.amount.between(Decimal(1), Decimal(10))
    with assert_raises(sqlite.QueryConstructionError):
        Price.amount.min()
    with assert_raises(sqlite.QueryConstructionError):
        Price.amount.max()


@test(mark="fast")
def text_decimal_rejects_numeric_coercion() -> None:
    """Neither an aggregate nor arithmetic can silently switch to floating point."""
    with assert_raises(sqlite.QueryConstructionError):
        Price.amount.sum()
    with assert_raises(sqlite.QueryConstructionError):
        Price.amount.avg()
    with assert_raises(sqlite.QueryConstructionError):
        Price.amount.add(Decimal(1))  # ty: ignore[no-matching-overload]


@test(mark="fast")
def mixed_decimal_comparisons_reject_storage_mismatches() -> None:
    """A native left operand cannot grant numeric meaning to a text operand."""

    class Mixed[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Mixed[mariadb.Row]]]
        number: mariadb.Col[Decimal] = mariadb.Decimal(10, 2)
        text: mariadb.Col[DecimalText] = mariadb.LongText()

    class Peer:
        pass

    peer = mariadb.alias(Mixed, Peer, name="peer")
    text = peer.column(Mixed.text)
    # Compatible columns still support textual equality and native ranges.
    mariadb.select(Mixed).join(peer, on=Mixed.text.eq_col(text)).compile()
    mariadb.select(Mixed).join(
        peer, on=Mixed.number.gt_col(peer.column(Mixed.number))
    ).compile()
    with assert_raises(mariadb.QueryCompilationError):
        mariadb.select(Mixed).join(peer, on=Mixed.number.gt_col(text)).compile()
    with assert_raises(mariadb.QueryCompilationError):
        mariadb.select(Mixed).where(Mixed.text.eq_col(Mixed.number)).compile()
    with assert_raises(mariadb.QueryCompilationError):
        mariadb.select(Mixed).where(
            Mixed.number.in_subquery(mariadb.select(text))
        ).compile()
    with assert_raises(mariadb.QueryCompilationError):
        mariadb.select(Mixed).where(
            Mixed.number.lt_col(mariadb.scalar(mariadb.select(text)))
        ).compile()


class Money(Decimal):
    """A user-defined decimal domain with the same representation hazards."""


MoneyValue = Annotated[Money, ValidateAs(Decimal, Money)]


@test(mark="fast")
def decimal_subclass_cannot_hide_a_text_operand() -> None:
    """Subclassing Decimal cannot allow a numeric comparison with text."""

    class Account[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[Account[mariadb.Row]]]
        balance: mariadb.Col[MoneyValue] = mariadb.Decimal(10, 2)
        limit: mariadb.Col[
            Annotated[MoneyValue, PlainSerializer(str, return_type=str)]
        ] = mariadb.Text()

    with assert_raises(mariadb.QueryCompilationError):
        mariadb.select(Account).where(Account.balance.gt_col(Account.limit)).compile()


@test(mark="fast")
def derived_decimal_keeps_its_text_restrictions() -> None:
    """Labels, UNION, a CTE and an alias must not restore numeric operations."""

    class Amount(BaseModel):
        amount: Decimal

    class Prices:
        pass

    class Peer:
        pass

    token = Price.amount.label("amount")
    query = sqlite.select(Price).project(Amount, amount=token)
    prices = query.union_all(query).cte(Prices, name="prices")
    peer = sqlite.alias(prices, Peer, name="peer")
    amount = peer.column(token)
    compared = sqlite.select(peer).where(amount.eq(Decimal("1.00"))).compile()
    sqlite.select(Price).join(peer, on=Price.amount.eq_col(amount)).compile()
    with assert_raises(sqlite.QueryCompilationError) as error:
        sqlite.select(Price.amount.count()).having(
            Price.amount.count().gt_col(sqlite.scalar(sqlite.select(amount)))  # ty: ignore[no-matching-overload]
        ).compile()
    assert_in("incompatible Decimal representations", str(error.exception))
    assert_eq(compared.params, ("1.00",))
    with assert_raises(sqlite.QueryConstructionError):
        amount.gt(Decimal(1))
    with assert_raises(sqlite.QueryConstructionError):
        amount.min()
    with assert_raises(sqlite.QueryConstructionError):
        amount.sum()
    with assert_raises(sqlite.QueryConstructionError):
        amount.add(Decimal(1))  # ty: ignore[no-matching-overload]


@test(mark="fast")
def text_decimal_preserves_all_digits() -> None:
    """Model validation preserves decimals longer than the default context precision."""
    exact = Decimal("12345678901234567890.1234567890123456789")
    with localcontext(prec=6):
        price = Price(amount=exact)

    assert_eq(price.amount, exact)


@test(
    [
        Param(value="1.230000", name="fractional_zeros"),
        Param(value="1000.000", name="integer_zeros"),
        Param(value="-0E-100", name="negative_zero"),
        Param(value="1E+40", name="large_integer"),
        Param(value="1E-40", name="small_fraction"),
        Param(value="-123456789.123456789000", name="negative_precision"),
    ],
    mark="fast",
)
def text_decimal_wire_form_ignores_context(text: str) -> None:
    """INSERT and comparison retain even trailing zeros and exponent notation."""
    with localcontext(prec=6, Emax=9, Emin=-9, rounding=ROUND_UP) as context:
        context.traps[Inexact] = True
        context.traps[Rounded] = True
        price = Price(amount=Decimal(text))
        written = sqlite.insert(price).compile()
        compared = sqlite.select(Price).where(Price.amount.eq(price.amount)).compile()

    assert_eq(written.params, (text,))
    assert_eq(compared.params, (text,))


@test(
    [
        Param(value="999.990000000000000000000000000000", name="trailing_zeros"),
        Param(value="-999.99", name="negative_limit"),
        Param(value="1E+2", name="positive_exponent"),
        Param(value="-0E-1000", name="zero"),
        Param(value="1.00000000000000000000000000001", name="tiny_extra_digit"),
        Param(value="-0.001", name="negative_fraction"),
        Param(value="1000.00", name="integer_overflow"),
        Param(value="1E+10000", name="large_exponent"),
        Param(value="1E-10000", name="small_exponent"),
    ],
    mark="fast",
)
def native_decimal_bindings_ignore_scale_and_context(text: str) -> None:
    """A declared storage precision is not a validator or a rounding policy."""

    class NativePrice[S = mariadb.Pending](mariadb.Model[S]):
        __row_type__: ClassVar[mariadb.ReadType[NativePrice[mariadb.Row]]]

        amount: mariadb.Col[Decimal] = mariadb.Decimal(5, 2)

    exact = Decimal(text)
    with localcontext(prec=2, Emax=1, Emin=-1) as context:
        context.traps[Inexact] = True
        context.traps[Rounded] = True
        written = mariadb.insert(NativePrice(amount=exact)).compile()
        compared = (
            mariadb.select(NativePrice).where(NativePrice.amount.gt(exact)).compile()
        )

    assert_eq(written.params, (exact,))
    assert_eq(compared.params, (exact,))
