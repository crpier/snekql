"""UUID Blob values use binary wire encoding through public database operations."""

from __future__ import annotations

from typing import Annotated, ClassVar
from uuid import UUID

from pydantic import UUID4, BeforeValidator, PlainSerializer
from snektest import Param, assert_eq, assert_raises, test

from snekql import sqlite
from snekql.errors import ResultValidationError
from tests.helpers import initialized_database


def encode_uuid(value: UUID) -> bytes:
    """Bind the network-order bytes that the unchecked reads below inspect."""
    return value.bytes


class Account[S = sqlite.Pending](sqlite.Model[S]):
    """A UUID stored in a binary column rather than text."""

    __row_type__: ClassVar[sqlite.ReadType[Account[sqlite.Row]]]

    id: Account.Col[int] = sqlite.Integer(primary_key=True)
    account_id: Account.Col[
        Annotated[UUID, PlainSerializer(encode_uuid, return_type=bytes)]
    ] = sqlite.Blob(nullable=False)


@test(mark="medium")
async def uuid_blob_stores_sixteen_bytes() -> None:
    """The driver must receive UUID bytes, not a UUID object or its ASCII text."""

    async with await initialized_database(
        database=":memory:", models=[Account]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(
                sqlite.insert(
                    Account(
                        id=1, account_id=UUID("00112233-4455-4677-8899-aabbccddeeff")
                    )
                )
            )

        async with database.transaction() as tx:
            raw = await tx.fetch_one(sqlite.select(Account.account_id), parse="no")

    assert_eq(raw, bytes.fromhex("00112233445546778899aabbccddeeff"))


@test([Param(value=form, name=form) for form in ("eq", "in")], mark="medium")
async def uuid_predicates_find_binary_rows(form: str) -> None:
    """Equality and membership share the binary encoding used by writes."""

    account_id = UUID("00112233-4455-4677-8899-aabbccddeeff")
    async with await initialized_database(
        database=":memory:", models=[Account]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(sqlite.insert(Account(id=1, account_id=account_id)))

        predicate = (
            Account.account_id.eq(account_id)
            if form == "eq"
            else Account.account_id.in_(account_id, UUID(int=0))
        )
        async with database.transaction() as tx:
            rows = await tx.fetch_all(
                sqlite.select(Account.account_id).where(predicate)
            )

    assert_eq(rows, [account_id])


@test(mark="medium")
async def uuid_update_writes_binary_values() -> None:
    """Assignments use the corrected Blob encoding as well as inserts."""

    async with await initialized_database(
        database=":memory:", models=[Account]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(sqlite.insert(Account(id=1, account_id=UUID(int=0))))

        async with database.transaction() as tx:
            await tx.execute(
                sqlite.update(Account)
                .set(
                    Account.account_id.to(UUID("00112233-4455-4677-8899-aabbccddeeff"))
                )
                .where(Account.id.eq(1))
            )

        async with database.transaction() as tx:
            raw = await tx.fetch_one(sqlite.select(Account.account_id), parse="no")

    assert_eq(raw, bytes.fromhex("00112233445546778899aabbccddeeff"))


@test(mark="medium")
async def constrained_uuid_versions_still_validate_on_fetch() -> None:
    """Binary wire shaping does not replace Pydantic's UUID version validation."""

    class Versioned[S = sqlite.Pending](sqlite.Model[S]):
        """A UUID field constrained to version four."""

        __row_type__: ClassVar[sqlite.ReadType[Versioned[sqlite.Row]]]

        id: Versioned.Col[int] = sqlite.Integer(primary_key=True)
        account_id: Versioned.Col[
            Annotated[UUID4, PlainSerializer(encode_uuid, return_type=bytes)]
        ] = sqlite.Blob(nullable=False)

    account_id = UUID("00112233-4455-4677-8899-aabbccddeeff")
    async with await initialized_database(
        database=":memory:", models=[Versioned]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(sqlite.insert(Versioned(id=1, account_id=account_id)))
            await setup.execute(
                sqlite.raw(
                    "INSERT INTO versioned (id, account_id) VALUES (2, ?)",
                    params=(UUID(int=0).bytes,),
                )
            )

        async with database.transaction() as tx:
            valid = await tx.fetch_one(
                sqlite.select(Versioned.account_id).where(Versioned.id.eq(1))
            )
            with assert_raises(ResultValidationError):
                await tx.fetch_one(
                    sqlite.select(Versioned.account_id).where(Versioned.id.eq(2))
                )

    assert_eq(valid, account_id)


@test(mark="medium")
async def custom_uuid_bytes_serializer_keeps_control_of_wire_form() -> None:
    """A user-selected little-endian byte representation is not replaced."""

    def decode_little_endian(value: object) -> object:
        """Restore the logical UUID for this custom binary representation."""

        return UUID(bytes_le=value) if isinstance(value, bytes) else value

    def encode_little_endian(value: UUID) -> bytes:
        """Select the custom UUID byte order at the serializer boundary."""

        return value.bytes_le

    class Custom[S = sqlite.Pending](sqlite.Model[S]):
        """An explicitly serialized UUID uses its chosen bytes."""

        __row_type__: ClassVar[sqlite.ReadType[Custom[sqlite.Row]]]

        account_id: Custom.Col[
            Annotated[
                UUID,
                BeforeValidator(decode_little_endian),
                PlainSerializer(encode_little_endian, return_type=bytes),
            ]
        ] = sqlite.Blob(nullable=False)

    account_id = UUID("00112233-4455-4677-8899-aabbccddeeff")
    async with await initialized_database(
        database=":memory:", models=[Custom]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(sqlite.insert(Custom(account_id=account_id)))

        async with database.transaction() as tx:
            raw = await tx.fetch_one(sqlite.select(Custom.account_id), parse="no")
            logical = await tx.fetch_one(
                sqlite.select(Custom.account_id).where(Custom.account_id.eq(account_id))
            )

    assert_eq(raw, bytes.fromhex("33221100554477468899aabbccddeeff"))
    assert_eq(logical, account_id)


@test(mark="medium")
async def text_uuid_encoding_is_unchanged() -> None:
    """Text UUID columns retain their hyphenated string encoding."""

    class TextAccount[S = sqlite.Pending](sqlite.Model[S]):
        """Text storage remains an independent wire choice."""

        __row_type__: ClassVar[sqlite.ReadType[TextAccount[sqlite.Row]]]

        account_id: TextAccount.Col[
            Annotated[UUID, PlainSerializer(str, return_type=str)]
        ] = sqlite.Text(nullable=False)

    async with await initialized_database(
        database=":memory:", models=[TextAccount]
    ) as database:
        async with database.transaction() as setup:
            await setup.execute(
                sqlite.insert(
                    TextAccount(account_id=UUID("00112233-4455-4677-8899-aabbccddeeff"))
                )
            )

        async with database.transaction() as tx:
            raw = await tx.fetch_one(sqlite.select(TextAccount.account_id), parse="no")

    assert_eq(raw, "00112233-4455-4677-8899-aabbccddeeff")
