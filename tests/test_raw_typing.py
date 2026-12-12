"""Exact backend-owned raw types and consumption-only Transaction overloads."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal, TypedDict, assert_type

from pydantic import BaseModel, Field

from snekql import mariadb, sqlite

if TYPE_CHECKING:

    async def sqlite_results(
        transaction: sqlite.Transaction,
        mode: Literal["mapping", "tuple"],
        typed: sqlite.RawStatement[int],
    ) -> None:
        mapping = sqlite.raw("UPDATE values SET value=1")
        positional = sqlite.raw("SELECT 1", row_mode="tuple")
        dynamic = sqlite.raw("SELECT 1", row_mode=mode)
        assert_type(mapping, sqlite.RawStatement[dict[str, object], Literal[False]])
        assert_type(
            sqlite.raw("", result=None),
            sqlite.RawStatement[dict[str, object], Literal[False]],
        )
        assert_type(positional, sqlite.RawStatement[tuple[object, ...], Literal[False]])
        assert_type(
            dynamic,
            sqlite.RawStatement[dict[str, object] | tuple[object, ...], Literal[False]],
        )
        assert_type(await transaction.fetch_all(mapping), list[dict[str, object]])
        assert_type(await transaction.fetch_one(mapping), dict[str, object])
        assert_type(
            await transaction.fetch_one_or_none(mapping), dict[str, object] | None
        )
        assert_type(
            transaction.fetch_chunks(mapping, size=2),
            sqlite.ChunkStream[dict[str, object]],
        )
        assert_type(await transaction.execute(mapping), int)
        assert_type(await transaction.fetch_all(positional), list[tuple[object, ...]])
        assert_type(await transaction.fetch_one(positional), tuple[object, ...])
        assert_type(
            await transaction.fetch_one_or_none(positional), tuple[object, ...] | None
        )
        assert_type(
            transaction.fetch_chunks(positional, size=2),
            sqlite.ChunkStream[tuple[object, ...]],
        )
        assert_type(await transaction.execute(typed), int)
        assert_type(
            await transaction.fetch_all(dynamic),
            list[dict[str, object] | tuple[object, ...]],
        )
        assert_type(
            await transaction.fetch_one(dynamic), dict[str, object] | tuple[object, ...]
        )
        assert_type(
            await transaction.fetch_one_or_none(dynamic),
            dict[str, object] | tuple[object, ...] | None,
        )
        assert_type(
            transaction.fetch_chunks(dynamic, size=2),
            sqlite.ChunkStream[dict[str, object] | tuple[object, ...]],
        )
        assert_type(await transaction.execute(dynamic), int)
        assert_type(await transaction.fetch_one(mapping, parse="no"), dict[str, object])
        assert_type(
            await transaction.fetch_one(positional, parse="no"), tuple[object, ...]
        )
        await transaction.fetch_one(mapping, parse="strict")  # ty: ignore[no-matching-overload]

    async def mariadb_results(
        transaction: mariadb.Transaction,
        mode: Literal["mapping", "tuple"],
        typed: mariadb.RawStatement[int],
    ) -> None:
        mapping = mariadb.raw("UPDATE values SET value=1")
        positional = mariadb.raw("SELECT 1", row_mode="tuple")
        dynamic = mariadb.raw("SELECT 1", row_mode=mode)
        assert_type(mapping, mariadb.RawStatement[dict[str, object], Literal[False]])
        assert_type(
            mariadb.raw("", result=None),
            mariadb.RawStatement[dict[str, object], Literal[False]],
        )
        assert_type(
            positional, mariadb.RawStatement[tuple[object, ...], Literal[False]]
        )
        assert_type(
            dynamic,
            mariadb.RawStatement[
                dict[str, object] | tuple[object, ...], Literal[False]
            ],
        )
        assert_type(await transaction.fetch_all(mapping), list[dict[str, object]])
        assert_type(await transaction.fetch_one(mapping), dict[str, object])
        assert_type(
            await transaction.fetch_one_or_none(mapping), dict[str, object] | None
        )
        assert_type(
            transaction.fetch_chunks(mapping, size=2),
            mariadb.ChunkStream[dict[str, object]],
        )
        assert_type(await transaction.execute(mapping), int)
        assert_type(await transaction.fetch_all(positional), list[tuple[object, ...]])
        assert_type(await transaction.fetch_one(positional), tuple[object, ...])
        assert_type(
            await transaction.fetch_one_or_none(positional), tuple[object, ...] | None
        )
        assert_type(
            transaction.fetch_chunks(positional, size=2),
            mariadb.ChunkStream[tuple[object, ...]],
        )
        assert_type(await transaction.execute(typed), int)
        assert_type(
            await transaction.fetch_all(dynamic),
            list[dict[str, object] | tuple[object, ...]],
        )
        assert_type(
            await transaction.fetch_one(dynamic), dict[str, object] | tuple[object, ...]
        )
        assert_type(
            await transaction.fetch_one_or_none(dynamic),
            dict[str, object] | tuple[object, ...] | None,
        )
        assert_type(
            transaction.fetch_chunks(dynamic, size=2),
            mariadb.ChunkStream[dict[str, object] | tuple[object, ...]],
        )
        assert_type(await transaction.execute(dynamic), int)
        assert_type(await transaction.fetch_one(mapping, parse="no"), dict[str, object])
        assert_type(
            await transaction.fetch_one(positional, parse="no"), tuple[object, ...]
        )
        await transaction.fetch_one(mapping, parse="strict")  # ty: ignore[no-matching-overload]

    async def reject_sqlite_misuse(
        transaction: sqlite.Transaction, *, flag: bool, mode: str
    ) -> None:
        statement = sqlite.raw("SELECT 1")
        foreign = mariadb.raw("SELECT 1")
        sqlite.raw("SELECT 1", row_mode=mode)  # ty: ignore[no-matching-overload]
        await transaction.execute(foreign)  # ty: ignore[no-matching-overload]
        await transaction.execute(statement, parse="no")  # ty: ignore[no-matching-overload]
        await transaction.execute(statement, parse=flag)  # ty: ignore[no-matching-overload]
        await transaction.fetch_all(foreign)  # ty: ignore[no-matching-overload]
        await transaction.fetch_all(statement, parse=False)  # ty: ignore[no-matching-overload]
        await transaction.fetch_all(statement, parse=flag)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one(foreign)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one(statement, parse=False)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one(statement, parse=flag)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one_or_none(foreign)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one_or_none(statement, parse=False)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one_or_none(statement, parse=flag)  # ty: ignore[no-matching-overload]
        transaction.fetch_chunks(foreign, size=2)  # ty: ignore[no-matching-overload]
        transaction.fetch_chunks(statement, parse=False, size=2)  # ty: ignore[no-matching-overload]
        transaction.fetch_chunks(statement, parse=flag, size=2)  # ty: ignore[no-matching-overload]

    async def reject_mariadb_misuse(
        transaction: mariadb.Transaction, *, flag: bool, mode: str
    ) -> None:
        statement = mariadb.raw("SELECT 1")
        foreign = sqlite.raw("SELECT 1")
        mariadb.raw("SELECT 1", row_mode=mode)  # ty: ignore[no-matching-overload]
        await transaction.execute(foreign)  # ty: ignore[no-matching-overload]
        await transaction.execute(statement, parse="no")  # ty: ignore[no-matching-overload]
        await transaction.execute(statement, parse=flag)  # ty: ignore[no-matching-overload]
        await transaction.fetch_all(foreign)  # ty: ignore[no-matching-overload]
        await transaction.fetch_all(statement, parse=False)  # ty: ignore[no-matching-overload]
        await transaction.fetch_all(statement, parse=flag)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one(foreign)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one(statement, parse=False)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one(statement, parse=flag)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one_or_none(foreign)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one_or_none(statement, parse=False)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one_or_none(statement, parse=flag)  # ty: ignore[no-matching-overload]
        transaction.fetch_chunks(foreign, size=2)  # ty: ignore[no-matching-overload]
        transaction.fetch_chunks(statement, parse=False, size=2)  # ty: ignore[no-matching-overload]
        transaction.fetch_chunks(statement, parse=flag, size=2)  # ty: ignore[no-matching-overload]


if TYPE_CHECKING:

    @dataclass
    class Total:
        amount: int

    class ModelTotal(BaseModel):
        amount: int

    class DictTotal(TypedDict):
        amount: int

    async def sqlite_validated(
        transaction: sqlite.Transaction, mode: Literal["mapping", "tuple"]
    ) -> None:
        dataclass_statement = sqlite.raw(
            "UPDATE values SET value=1", result=Total, row_mode=mode
        )
        assert_type(dataclass_statement, sqlite.RawStatement[Total])
        assert_type(
            await transaction.fetch_one(dataclass_statement, parse="strict"), Total
        )
        assert_type(
            await transaction.fetch_one(dataclass_statement, parse="no"),
            sqlite.Unparsed[Total],
        )
        assert_type(
            await transaction.fetch_one_or_none(dataclass_statement, parse="no"),
            sqlite.Unparsed[Total] | None,
        )
        assert_type(
            await transaction.fetch_all(dataclass_statement, parse="no"),
            list[sqlite.Unparsed[Total]],
        )
        assert_type(
            transaction.fetch_chunks(dataclass_statement, size=2, parse="no"),
            sqlite.ChunkStream[sqlite.Unparsed[Total]],
        )
        assert_type(await transaction.fetch_all(dataclass_statement), list[Total])
        assert_type(await transaction.fetch_one(dataclass_statement), Total)
        assert_type(
            await transaction.fetch_one_or_none(dataclass_statement), Total | None
        )
        assert_type(await transaction.execute(dataclass_statement), int)
        assert_type(
            transaction.fetch_chunks(dataclass_statement, size=2),
            sqlite.ChunkStream[Total],
        )
        model = sqlite.raw(
            "UPDATE values SET value=1", result=ModelTotal, row_mode=mode
        )
        assert_type(model, sqlite.RawStatement[ModelTotal])
        assert_type(await transaction.fetch_all(model), list[ModelTotal])
        assert_type(await transaction.fetch_one(model), ModelTotal)
        assert_type(await transaction.fetch_one_or_none(model), ModelTotal | None)
        assert_type(await transaction.execute(model), int)
        assert_type(
            transaction.fetch_chunks(model, size=2), sqlite.ChunkStream[ModelTotal]
        )
        typed_dict = sqlite.raw(
            "UPDATE values SET value=1", result=DictTotal, row_mode=mode
        )
        assert_type(typed_dict, sqlite.RawStatement[DictTotal])
        assert_type(await transaction.fetch_all(typed_dict), list[DictTotal])
        assert_type(await transaction.fetch_one(typed_dict), DictTotal)
        assert_type(await transaction.fetch_one_or_none(typed_dict), DictTotal | None)
        assert_type(await transaction.execute(typed_dict), int)
        assert_type(
            transaction.fetch_chunks(typed_dict, size=2), sqlite.ChunkStream[DictTotal]
        )
        tuple_row = sqlite.raw(
            "UPDATE values SET value=1",
            result=tuple[int, str | None],
            row_mode=mode,
        )
        assert_type(tuple_row, sqlite.RawStatement[tuple[int, str | None]])
        assert_type(
            await transaction.fetch_all(tuple_row), list[tuple[int, str | None]]
        )
        assert_type(await transaction.fetch_one(tuple_row), tuple[int, str | None])
        assert_type(
            await transaction.fetch_one_or_none(tuple_row),
            tuple[int, str | None] | None,
        )
        assert_type(await transaction.execute(tuple_row), int)
        assert_type(
            transaction.fetch_chunks(tuple_row, size=2),
            sqlite.ChunkStream[tuple[int, str | None]],
        )
        annotation = sqlite.raw(
            "UPDATE values SET value=1",
            result=Annotated[tuple[int], Field(min_length=1)],
            row_mode="tuple",
        )
        assert_type(annotation, sqlite.RawStatement[tuple[int]])
        assert_type(await transaction.fetch_all(annotation), list[tuple[int]])
        assert_type(await transaction.fetch_one(annotation), tuple[int])
        assert_type(await transaction.fetch_one_or_none(annotation), tuple[int] | None)
        assert_type(await transaction.execute(annotation), int)
        assert_type(
            transaction.fetch_chunks(annotation, size=2), sqlite.ChunkStream[tuple[int]]
        )

    async def mariadb_validated(
        transaction: mariadb.Transaction, mode: Literal["mapping", "tuple"]
    ) -> None:
        dataclass_statement = mariadb.raw(
            "UPDATE values SET value=1", result=Total, row_mode=mode
        )
        assert_type(dataclass_statement, mariadb.RawStatement[Total])
        assert_type(
            await transaction.fetch_one(dataclass_statement, parse="strict"), Total
        )
        assert_type(
            await transaction.fetch_one(dataclass_statement, parse="no"),
            mariadb.Unparsed[Total],
        )
        assert_type(
            await transaction.fetch_one_or_none(dataclass_statement, parse="no"),
            mariadb.Unparsed[Total] | None,
        )
        assert_type(
            await transaction.fetch_all(dataclass_statement, parse="no"),
            list[mariadb.Unparsed[Total]],
        )
        assert_type(
            transaction.fetch_chunks(dataclass_statement, size=2, parse="no"),
            mariadb.ChunkStream[mariadb.Unparsed[Total]],
        )
        assert_type(await transaction.fetch_all(dataclass_statement), list[Total])
        assert_type(await transaction.fetch_one(dataclass_statement), Total)
        assert_type(
            await transaction.fetch_one_or_none(dataclass_statement), Total | None
        )
        assert_type(await transaction.execute(dataclass_statement), int)
        assert_type(
            transaction.fetch_chunks(dataclass_statement, size=2),
            mariadb.ChunkStream[Total],
        )
        model = mariadb.raw(
            "UPDATE values SET value=1", result=ModelTotal, row_mode=mode
        )
        assert_type(model, mariadb.RawStatement[ModelTotal])
        assert_type(await transaction.fetch_all(model), list[ModelTotal])
        assert_type(await transaction.fetch_one(model), ModelTotal)
        assert_type(await transaction.fetch_one_or_none(model), ModelTotal | None)
        assert_type(await transaction.execute(model), int)
        assert_type(
            transaction.fetch_chunks(model, size=2), mariadb.ChunkStream[ModelTotal]
        )
        typed_dict = mariadb.raw(
            "UPDATE values SET value=1", result=DictTotal, row_mode=mode
        )
        assert_type(typed_dict, mariadb.RawStatement[DictTotal])
        assert_type(await transaction.fetch_all(typed_dict), list[DictTotal])
        assert_type(await transaction.fetch_one(typed_dict), DictTotal)
        assert_type(await transaction.fetch_one_or_none(typed_dict), DictTotal | None)
        assert_type(await transaction.execute(typed_dict), int)
        assert_type(
            transaction.fetch_chunks(typed_dict, size=2), mariadb.ChunkStream[DictTotal]
        )
        tuple_row = mariadb.raw(
            "UPDATE values SET value=1",
            result=tuple[int, str | None],
            row_mode=mode,
        )
        assert_type(tuple_row, mariadb.RawStatement[tuple[int, str | None]])
        assert_type(
            await transaction.fetch_all(tuple_row), list[tuple[int, str | None]]
        )
        assert_type(await transaction.fetch_one(tuple_row), tuple[int, str | None])
        assert_type(
            await transaction.fetch_one_or_none(tuple_row),
            tuple[int, str | None] | None,
        )
        assert_type(await transaction.execute(tuple_row), int)
        assert_type(
            transaction.fetch_chunks(tuple_row, size=2),
            mariadb.ChunkStream[tuple[int, str | None]],
        )
        annotation = mariadb.raw(
            "UPDATE values SET value=1",
            result=Annotated[tuple[int], Field(min_length=1)],
            row_mode="tuple",
        )
        assert_type(annotation, mariadb.RawStatement[tuple[int]])
        assert_type(await transaction.fetch_all(annotation), list[tuple[int]])
        assert_type(await transaction.fetch_one(annotation), tuple[int])
        assert_type(await transaction.fetch_one_or_none(annotation), tuple[int] | None)
        assert_type(await transaction.execute(annotation), int)
        assert_type(
            transaction.fetch_chunks(annotation, size=2),
            mariadb.ChunkStream[tuple[int]],
        )

    async def reject_sqlite_validated_misuse(
        transaction: sqlite.Transaction, *, flag: bool, mode: str
    ) -> None:
        statement = sqlite.raw("SELECT 1", result=Total)
        foreign = mariadb.raw("SELECT 1", result=Total)
        sqlite.raw("SELECT 1", result=Total, row_mode=mode)  # ty: ignore[no-matching-overload]
        await transaction.execute(foreign)  # ty: ignore[no-matching-overload]
        await transaction.execute(statement, parse="no")  # ty: ignore[no-matching-overload]
        await transaction.execute(statement, parse=flag)  # ty: ignore[no-matching-overload]
        await transaction.fetch_all(foreign)  # ty: ignore[no-matching-overload]
        await transaction.fetch_all(statement, parse=False)  # ty: ignore[no-matching-overload]
        await transaction.fetch_all(statement, parse=flag)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one(foreign)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one(statement, parse=False)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one(statement, parse=flag)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one_or_none(foreign)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one_or_none(statement, parse=False)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one_or_none(statement, parse=flag)  # ty: ignore[no-matching-overload]
        transaction.fetch_chunks(foreign, size=2)  # ty: ignore[no-matching-overload]
        transaction.fetch_chunks(statement, parse=False, size=2)  # ty: ignore[no-matching-overload]
        transaction.fetch_chunks(statement, parse=flag, size=2)  # ty: ignore[no-matching-overload]
        assert_type(sqlite.raw("", result=Total), sqlite.RawStatement[Total])
        assert_type(sqlite.raw("", result=ModelTotal), sqlite.RawStatement[ModelTotal])
        assert_type(sqlite.raw("", result=DictTotal), sqlite.RawStatement[DictTotal])
        assert_type(
            sqlite.raw("", result=tuple[int, str | None]),
            sqlite.RawStatement[tuple[int, str | None]],
        )

    async def reject_mariadb_validated_misuse(
        transaction: mariadb.Transaction, *, flag: bool, mode: str
    ) -> None:
        statement = mariadb.raw("SELECT 1", result=Total)
        foreign = sqlite.raw("SELECT 1", result=Total)
        mariadb.raw("SELECT 1", result=Total, row_mode=mode)  # ty: ignore[no-matching-overload]
        await transaction.execute(foreign)  # ty: ignore[no-matching-overload]
        await transaction.execute(statement, parse="no")  # ty: ignore[no-matching-overload]
        await transaction.execute(statement, parse=flag)  # ty: ignore[no-matching-overload]
        await transaction.fetch_all(foreign)  # ty: ignore[no-matching-overload]
        await transaction.fetch_all(statement, parse=False)  # ty: ignore[no-matching-overload]
        await transaction.fetch_all(statement, parse=flag)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one(foreign)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one(statement, parse=False)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one(statement, parse=flag)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one_or_none(foreign)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one_or_none(statement, parse=False)  # ty: ignore[no-matching-overload]
        await transaction.fetch_one_or_none(statement, parse=flag)  # ty: ignore[no-matching-overload]
        transaction.fetch_chunks(foreign, size=2)  # ty: ignore[no-matching-overload]
        transaction.fetch_chunks(statement, parse=False, size=2)  # ty: ignore[no-matching-overload]
        transaction.fetch_chunks(statement, parse=flag, size=2)  # ty: ignore[no-matching-overload]
        assert_type(mariadb.raw("", result=Total), mariadb.RawStatement[Total])
        assert_type(
            mariadb.raw("", result=ModelTotal), mariadb.RawStatement[ModelTotal]
        )
        assert_type(mariadb.raw("", result=DictTotal), mariadb.RawStatement[DictTotal])
        assert_type(
            mariadb.raw("", result=tuple[int, str | None]),
            mariadb.RawStatement[tuple[int, str | None]],
        )


if TYPE_CHECKING:

    def expression_contracts() -> None:
        """Union and literal contracts preserve their actual validated result types."""
        assert_type(
            sqlite.raw("", result=tuple[int] | tuple[str]),
            sqlite.RawStatement[tuple[int] | tuple[str]],
        )
        assert_type(
            mariadb.raw("", result=tuple[Literal[1, 2]], row_mode="tuple"),
            mariadb.RawStatement[tuple[Literal[1, 2]]],
        )
