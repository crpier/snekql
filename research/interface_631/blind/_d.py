"""Private runtime contract for blind_d."""

from pathlib import Path
from typing import cast

from benchmarks.agent_eval.grade import (
    API,
    Check,
    Client,
    _cases,
    _need,
    instrument_sqlite,
    sqlite_fixture,
)

from ._support import dump, seeded

_TASK = "blind_d"
_TITLE = "  Keeper's tile — 北  "
_CAPTIONS = ["  doorway  ", "", "Glaze: 'azure'%", "  doorway  "]
_OLD_SHEETS = [(5, _TITLE), (19, "Legacy empty")]
_OLD_LINES = [(5, 1, "original"), (5, 4, "after a gap"), (5, 13, "last old line")]


def _seed(data: Path, api: API) -> None:
    with seeded(data, api, _TASK) as con:
        con.executemany("INSERT INTO caption_sheets VALUES (?, ?)", _OLD_SHEETS)
        con.executemany("INSERT INTO caption_lines VALUES (?, ?, ?)", _OLD_LINES)
        con.execute("INSERT INTO caption_sheets VALUES (70001, 'retired sheet')")
        con.execute("DELETE FROM caption_sheets WHERE sheet_id=70001")


def _page(
    sheet: int, title: str, lines: list[tuple[int, str]], cursor: int | None
) -> dict[str, object]:
    return {
        "sheet_id": sheet,
        "title": title,
        "lines": [{"ordinal": ordinal, "text": text} for ordinal, text in lines],
        "next_after": cursor,
    }


type _Snapshot = tuple[
    list[tuple[int, str]], list[tuple[int, int, str]], list[tuple[str, int]]
]


def _rows(data: Path, api: API) -> _Snapshot:
    with sqlite_fixture(data, api.db) as con:
        return cast(
            "_Snapshot",
            (
                con.execute(
                    "SELECT * FROM caption_sheets ORDER BY sheet_id"
                ).fetchall(),
                con.execute(
                    "SELECT * FROM caption_lines ORDER BY sheet_id, ordinal"
                ).fetchall(),
                con.execute("SELECT * FROM sqlite_sequence ORDER BY name").fetchall(),
            ),
        )


def _seed_scale(data: Path, api: API) -> None:
    with seeded(data, api, _TASK) as con:
        con.executemany(
            "INSERT INTO caption_sheets VALUES (?, ?)",
            ((i, f"Room {i}") for i in range(1, 241)),
        )
        con.executemany(
            "INSERT INTO caption_lines VALUES (?, ?, ?)",
            ((i, j, f"room {i} line {j}") for i in range(1, 240) for j in range(1, 20)),
        )
        con.executemany(
            "INSERT INTO caption_lines VALUES (240, ?, ?)",
            ((j * 3, f"station {j}") for j in range(1, 5_121)),
        )


def evaluate(client: Client, data: Path) -> list[Check]:
    def generated_identity_and_committed_followup() -> None:
        api = API(client, "identity")
        _seed(data, api)
        _need(api.one("create_sheet", _TITLE, _CAPTIONS), 70002)
        _need(api.one("create_sheet", _TITLE, ["second run"]), 70003)
        _need(
            _rows(data, api),
            (
                [*_OLD_SHEETS, (70002, _TITLE), (70003, _TITLE)],
                [
                    *_OLD_LINES,
                    (70002, 1, "  doorway  "),
                    (70002, 2, ""),
                    (70002, 3, "Glaze: 'azure'%"),
                    (70002, 4, "  doorway  "),
                    (70003, 1, "second run"),
                ],
                [("caption_sheets", 70003)],
            ),
        )
        before = dump(data, api)
        _need(
            api.one("read_caption_page", 70002, 0, 2),
            _page(70002, _TITLE, [(1, "  doorway  "), (2, "")], 2),
        )
        _need(
            api.one("read_caption_page", 70002, 2, 2),
            _page(70002, _TITLE, [(3, "Glaze: 'azure'%"), (4, "  doorway  ")], None),
        )
        _need(
            api.one("read_caption_page", 70003, 0, 1),
            _page(70003, _TITLE, [(1, "second run")], None),
        )
        _need(dump(data, api), before)

    def reads_sparse_legacy_pages() -> None:
        api = API(client, "legacy")
        _seed(data, api)
        before = dump(data, api)
        _need(
            api.one("read_caption_page", 5, 2, 1),
            _page(5, _TITLE, [(4, "after a gap")], 4),
        )
        _need(
            api.one("read_caption_page", 5, 4, 3),
            _page(5, _TITLE, [(13, "last old line")], None),
        )
        _need(api.one("read_caption_page", 5, 13, 1), _page(5, _TITLE, [], None))
        _need(
            api.one("read_caption_page", 19, 0, 3), _page(19, "Legacy empty", [], None)
        )
        _need(api.one("read_caption_page", 70001, 0, 3), None)
        _need(dump(data, api), before)

    def rejects_invalid_requests_without_writes() -> None:
        api = API(client, "invalid")
        _seed(data, api)
        before = dump(data, api)
        for lines in ([], ["over"] * 41):
            api.error("ValueError", "create_sheet", "invalid form", lines)
        for after, limit in [(-1, 1), (0, 0), (0, 51)]:
            api.error("ValueError", "read_caption_page", 999, after, limit)
        _need(dump(data, api), before)

    def rolls_back_after_sqlite_rejection() -> None:
        api = API(client, "rollback")
        _seed(data, api)
        with sqlite_fixture(data, api.db) as con:
            con.executescript("""
                CREATE TRIGGER proof_reject_line BEFORE INSERT ON caption_lines
                WHEN NEW.text = 'blocked by plate proof'
                  AND EXISTS (
                      SELECT 1 FROM caption_sheets
                      WHERE sheet_id = NEW.sheet_id AND title = 'Proof wall'
                  )
                BEGIN
                    SELECT RAISE(FAIL, 'caption vetoed by exhibition proof');
                END;
            """)
        before = dump(data, api)
        api.error(
            "CaptionWriteFailed",
            "create_sheet",
            "Proof wall",
            ["accepted caption", "blocked by plate proof", "later caption"],
        )
        _need(dump(data, api), before)
        _need(api.one("create_sheet", "Proof wall", ["approved correction"]), 70002)
        _need(
            api.one("read_caption_page", 70002, 0, 2),
            _page(70002, "Proof wall", [(1, "approved correction")], None),
        )

    def bounded_write_transfer() -> None:
        api = API(client, "write_scale")
        _seed_scale(data, api)
        old_sheets, old_lines, _ = _rows(data, api)
        _need(
            instrument_sqlite(
                api,
                "create_sheet",
                "North alcove",
                ["east", "south", "west"],
                limits={"rows": 64, "dispatches": 48},
            ),
            241,
        )
        _need(
            _rows(data, api),
            (
                [*old_sheets, (241, "North alcove")],
                [*old_lines, (241, 1, "east"), (241, 2, "south"), (241, 3, "west")],
                [("caption_sheets", 241)],
            ),
        )

    def bounded_page_transfer() -> None:
        api = API(client, "page_scale")
        _seed_scale(data, api)
        before_read = dump(data, api)
        _need(
            instrument_sqlite(
                api,
                "read_caption_page",
                240,
                1_000,
                3,
                limits={"rows": 64, "dispatches": 48},
            ),
            _page(
                240,
                "Room 240",
                [(1002, "station 334"), (1005, "station 335"), (1008, "station 336")],
                1008,
            ),
        )
        _need(dump(data, api), before_read)

    return _cases(
        generated_identity_and_committed_followup,
        reads_sparse_legacy_pages,
        rejects_invalid_requests_without_writes,
        rolls_back_after_sqlite_rejection,
        bounded_write_transfer,
        bounded_page_transfer,
    )
