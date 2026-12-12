"""ty-oriented examples for snekql's public typing surface."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, assert_type

from snekql import sqlite
from snekql.sqlite import (
    PENDING_GENERATION,
    ClosedRead,
    Pending,
    Predicate,
    Row,
    Transaction,
    Write,
    insert,
    ready,
    select,
    update,
)


class Account[S = Pending](sqlite.Model[S]):
    """Example model focused on static result-shape inference."""

    __row_type__: ClassVar[sqlite.ReadType[Account[Row]]]

    id: sqlite.GenCol[int] = sqlite.Integer(
        primary_key=True,
        auto_increment=True,
        default=sqlite.PENDING_GENERATION,
    )
    email: sqlite.Col[str] = sqlite.Text(nullable=False)
    status: sqlite.Col[str] = sqlite.Text(nullable=False, default="active")
    created_at: sqlite.GenCol[sqlite.UtcDatetime] = sqlite.Text(
        nullable=False,
        default=sqlite.PENDING_GENERATION,
        server_default=sqlite.CurrentTimestamp,
    )

    def insert_payload(self: Account[Pending]) -> dict[str, str]:
        """Pending-state helper for writes."""

        return {"email": self.email, "status": self.status}

    def cache_key(self: Account[Row]) -> str:
        """Row-state helper that can rely on generated ids."""

        return f"account:{self.id}"


if TYPE_CHECKING:
    pending_account = Account(email="alice@example.com")
    _ = assert_type(pending_account, Account[Pending])
    _ = assert_type(pending_account.id, int | PENDING_GENERATION)
    _ = assert_type(pending_account.created_at, sqlite.UtcDatetime | PENDING_GENERATION)
    _ = assert_type(pending_account.insert_payload(), dict[str, str])

    def check_fetched_account(fetched_account: Account[Row]) -> None:
        """Row generated columns are narrowed to concrete values."""

        _ = assert_type(fetched_account.id, int)
        _ = assert_type(fetched_account.created_at, sqlite.UtcDatetime)
        _ = assert_type(fetched_account.cache_key(), str)

    model_query: ClosedRead[Account[Row]] = ready(select(Account))
    value_query: ClosedRead[str] = ready(select(Account.email))
    tuple_query: ClosedRead[tuple[str, str]] = ready(
        select(Account.email, Account.status)
    )
    _ = assert_type(Account.email.eq("alice@example.com"), Predicate[Account[Pending]])
    insert_query: Write[None] = insert(pending_account)
    update_query: Write[int] = update(Account).set(Account.status.to("disabled")).all()

    async def check_runtime_shapes(transaction: Transaction) -> None:
        """Runtime overloads preserve selected result shapes."""

        _ = assert_type(
            await transaction.fetch_all(select(Account)),
            list[Account[Row]],
        )
        _ = assert_type(
            await transaction.fetch_all(select(Account), parse="no"),
            list[sqlite.Unparsed[Account[Row]]],
        )
        _ = assert_type(
            await transaction.fetch_all(select(Account.email), parse="strict"),
            list[str],
        )
        _ = assert_type(
            await transaction.fetch_all(select(Account.email, Account.status)),
            list[tuple[str, str]],
        )
        # fetch_one is exactly-one (raises on zero or many rows), so the value
        # is never absent: a single-value result keeps the column read type.
        _ = assert_type(
            await transaction.fetch_one(select(Account.email)),
            str,
        )
        # fetch_one_or_none is zero-or-one for model/tuple/join selects, where a
        # None result can only mean a missing row.
        _ = assert_type(
            await transaction.fetch_one_or_none(select(Account)),
            Account[Row] | None,
        )
