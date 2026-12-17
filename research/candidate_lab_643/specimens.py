"""An independent specimen catalogue using application-owned declarations."""

from dataclasses import dataclass

from research.candidate_lab_643 import builder, template_sql
from research.candidate_lab_643.core import (
    Dialect,
    IssueKind,
    QueryContractError,
    Read,
    Row,
    Write,
)
from research.candidate_lab_643.filters import Sort
from research.candidate_lab_643.mapping import (
    Field,
    LeftJoin,
    QueryMapping,
    ResultContract,
    Table,
)

SPECIMEN = Table(
    "specimen",
    "s",
    (
        Field("barcode", "text"),
        Field("title", "text"),
        Field("section", "text"),
        Field("mass_g", "integer"),
        Field("cabinet_no", "integer", nullable=True),
    ),
    read_scope=("section",),
    write_scope=("barcode",),
    writable=("mass_g",),
)
CABINET = Table("cabinet", "c", (Field("cabinet_no", "integer"), Field("room", "text")))
MAPPING = QueryMapping(SPECIMEN, LeftJoin(CABINET, (("cabinet_no", "cabinet_no"),)))


@dataclass(frozen=True)
class SpecimenCard:
    title: str
    mass: int
    room: str | None


def decode_card(row: Row) -> SpecimenCard:
    if row.keys() == {"title", "mass", "room"}:
        title, mass, room = row["title"], row["mass"], row["room"]
        if (
            type(title) is str
            and type(mass) is int
            and (room is None or type(room) is str)
        ):
            return SpecimenCard(title, mass, room)
    raise QueryContractError(
        IssueKind.RUNTIME,
        "specimen card",
        "title, mass and optional room",
        "Check the projection and stored representations.",
    )


CARD = ResultContract(
    (
        Field("title", "text"),
        Field("mass", "integer"),
        Field("room", "text", nullable=True),
    ),
    decode_card,
)


def build_catalog(dialect: Dialect, section: str) -> Read[SpecimenCard]:
    s, c = SPECIMEN, CABINET
    return (
        builder.select(
            MAPPING, title=s.col("title"), mass=s.col("mass_g"), room=c.col("room")
        )
        .left_join()
        .where_eq(s.col("section"), section)
        .order_by(s.col("barcode"), Sort.ASC)
        .compile(dialect, CARD)
    )


def check_catalog(dialect: Dialect, section: str) -> Read[SpecimenCard]:
    template = (
        t"SELECT s.title AS title, s.mass_g AS mass, c.room AS room FROM specimen s "
        t"LEFT JOIN cabinet c ON s.cabinet_no = c.cabinet_no "
        t"WHERE s.section = {section} ORDER BY s.barcode ASC"
    )
    return template_sql.check_select(dialect, MAPPING, template).into(CARD)


def build_mass_change(dialect: Dialect, barcode: str, grams: int) -> Write:
    return (
        builder.update(SPECIMEN, "mass_g", grams)
        .where_eq("barcode", barcode)
        .compile(dialect)
    )


def check_mass_change(dialect: Dialect, barcode: str, grams: int) -> Write:
    return template_sql.check_update(
        dialect,
        SPECIMEN,
        t"UPDATE specimen SET mass_g = {grams} WHERE barcode = {barcode}",
    )
