"""Source-visible report factory; ordinary Python at runtime."""

from string.templatelib import Template

from .fragments import RANKED


def latest_sample(station: int, detailed: bool) -> Template:  # noqa: FBT001 - restricted source-check signature
    if detailed:
        return (
            RANKED
            + t"SELECT sample_id, quality FROM ranked WHERE station_id = {station} AND position = 1"
        )
    return (
        RANKED
        + t"SELECT sample_id FROM ranked WHERE station_id = {station} AND position = 1"
    )
