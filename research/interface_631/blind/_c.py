"""Private runtime contract for blind_c."""

from pathlib import Path

from benchmarks.agent_eval.grade import (
    API,
    Check,
    Client,
    _cases,
    _need,
    instrument_sqlite,
)

from ._support import dump, seeded

_TASK = "blind_c"
_NURSERY = "St. Ann's_%"
_OTHER = _NURSERY.lower()


def evaluate(client: Client, data: Path) -> list[Check]:
    def ranks_qualified_lots() -> None:
        api = API(client, "rank")
        lots = [
            (2, _NURSERY, "z"),
            (3, _NURSERY, "a"),
            (4, _NURSERY, "A"),
            (5, _NURSERY, "B"),
            (6, _NURSERY, "one-trial"),
            (7, _NURSERY, "equal-totals"),
            (8, _NURSERY, "no-trials"),
            (9, _OTHER, "A"),
            (10, _NURSERY, "losing"),
        ]
        trials = [
            (2, 10, 1, 13, 2),
            (2, 19, 1, 9, 6),
            (3, 10, 1, 10, 0),
            (3, 17, 1, 11, 3),
            (4, 10, 1, 7, 3),
            (4, 19, 1, 14, 0),
            (5, 12, 1, 21, 2),
            (5, 13, 1, 0, 2),
            (6, 12, 1, 112, 0),
            (6, 13, 0, 500, 0),
            (7, 15, 1, 1, 22),
            (7, 17, 1, 42, 21),
            (10, 15, 1, 0, 22),
            (10, 17, 1, 42, 21),
            (4, 20, 1, 500, 0),
            (4, 9, 1, 500, 0),
            (5, 13, 0, 200, 0),
            (9, 12, 1, 90, 8),
            (9, 14, 1, 81, 0),
        ]
        with seeded(data, api, _TASK) as con:
            con.executemany("INSERT INTO seed_lots VALUES (?, ?, ?)", lots)
            con.executemany(
                "INSERT INTO germination_trials VALUES (NULL, ?, ?, ?, ?, ?)", trials
            )
        before = dump(data, api)
        leaders = [
            {"code": "z", "trials": 2, "sprouted": 22, "failed": 8},
            {"code": "A", "trials": 2, "sprouted": 21, "failed": 3},
            {"code": "a", "trials": 2, "sprouted": 21, "failed": 3},
            {"code": "B", "trials": 2, "sprouted": 21, "failed": 4},
        ]
        _need(api.one("rank_lots", _NURSERY, 10, 20, 2, 50), leaders)
        _need(api.one("rank_lots", _NURSERY, 10, 20, 2, 3), leaders[:3])
        _need(
            api.one("rank_lots", _OTHER, 10, 20, 2, 3),
            [{"code": "A", "trials": 2, "sprouted": 171, "failed": 8}],
        )
        _need(api.one("rank_lots", "unknown", 10, 20, 2, 3), [])
        _need(api.one("rank_lots", _NURSERY, 10, 20, 3, 3), [])
        _need(dump(data, api), before)

    def rejects_invalid_report_requests() -> None:
        api = API(client, "invalid")
        with seeded(data, api, _TASK):
            pass
        before = dump(data, api)
        for args in [
            (10, 10, 1, 1),
            (12, 10, 1, 1),
            (10, 12, 0, 1),
            (10, 12, 1, 0),
            (10, 12, 1, 51),
        ]:
            api.error("ValueError", "rank_lots", _NURSERY, *args)
        _need(dump(data, api), before)

    def transfers_only_the_short_list() -> None:
        api = API(client, "rank_scale")
        with seeded(data, api, _TASK) as con:
            con.executemany(
                "INSERT INTO seed_lots VALUES (?, ?, ?)",
                [(i, _NURSERY, f"lot-{i:04d}") for i in range(1, 361)]
                + [(361, _NURSERY, "skew"), (362, _OTHER, "alien")],
            )
            con.executemany(
                "INSERT INTO germination_trials VALUES (NULL, ?, ?, 1, ?, ?)",
                (
                    (lot, 20 + day, 2 + (lot in (77, 212, 356)), 1)
                    for lot in range(1, 361)
                    for day in range(36)
                ),
            )
            con.executemany(
                "INSERT INTO germination_trials VALUES (NULL, ?, ?, 1, ?, ?)",
                ((361, 30, 0, 1) for _ in range(6_200)),
            )
            con.executemany(
                "INSERT INTO germination_trials VALUES (NULL, ?, ?, 1, ?, ?)",
                ((362, 30, 100000, 0) for _ in range(36)),
            )
        before = dump(data, api)
        actual = instrument_sqlite(
            api,
            "rank_lots",
            _NURSERY,
            20,
            56,
            20,
            3,
            limits={"rows": 64, "dispatches": 48},
        )
        _need(
            actual,
            [
                {"code": "lot-0077", "trials": 36, "sprouted": 108, "failed": 36},
                {"code": "lot-0212", "trials": 36, "sprouted": 108, "failed": 36},
                {"code": "lot-0356", "trials": 36, "sprouted": 108, "failed": 36},
            ],
        )
        _need(dump(data, api), before)

    return _cases(
        ranks_qualified_lots,
        rejects_invalid_report_requests,
        transfers_only_the_short_list,
    )
