"""Private SQLite oracles for the externally authored reconciliation export."""

import random
import re
import subprocess
from pathlib import Path
from typing import Any

from benchmarks.agent_eval.environment import Sandbox
from benchmarks.agent_eval.grade import (
    API,
    Check,
    Client,
    ContractMismatchError,
    _cases,
    _need,
    sqlite_fixture,
)

TASK = "reconciliation_export"
_REPORT_ACCOUNT = "main'EU"
_VALUE_MARKER = "private_value_8fb1d"
_BIND_MARKER = "private_account_77ce2"
_BASE = "entry_id, amount AS minor_units, state"
_EARLY_BATCH_SIZE = 3
_MAX_EARLY_FETCH = 64
_TYPE_SETUP = """\
from typing import assert_type
from app import posted_balance, read_export, stream_export
from export_contract import Line

"""
_TYPE_POSITIVE = (
    _TYPE_SETUP
    + """\
async def valid() -> None:
    assert_type(await read_export('db', 'report', 'account'), list[Line])
    assert_type(await posted_balance('db', 'report', 'account'), str)
    async with stream_export('db', 'report', 'account', 2) as chunks:
        async for batch in chunks:
            assert_type(batch, list[Line])
"""
)
_TYPE_NEGATIVE = (
    _TYPE_SETUP
    + """\
async def reject_buffered() -> str:
    return (await read_export('db', 'report', 'account'))[0].entry_id

async def reject_streamed() -> str:
    async with stream_export('db', 'report', 'account', 2) as chunks:
        return (await anext(chunks))[0].entry_id
"""
)
_ERRORS = {
    "duplicate_columns": {"reason": "duplicate_columns", "row_index": None},
    "invalid_row": {"reason": "invalid_row", "row_index": 0},
}


def evaluate_export_types(sandbox: Sandbox, data: Path) -> list[Check]:
    data.mkdir()

    def check(file: str, source: str) -> tuple[int, str]:
        (data / file).write_text(source)
        try:
            process = subprocess.run(  # noqa: S603 - fixed checker in the isolated sandbox
                sandbox.command(
                    "ty",
                    "check",
                    "--config-file",
                    "/export-contract/ty.toml",
                    "--python-version",
                    "3.15",
                    "--python",
                    "/python/bin/python3.15",
                    "--extra-search-path",
                    "/work",
                    "--extra-search-path",
                    "/packages",
                    "--extra-search-path",
                    "/export-contract",
                    "--output-format",
                    "concise",
                    f"/data/{file}",
                    data=data,
                ),
                capture_output=True,
                timeout=16,
                check=False,
                text=True,
            )
        except subprocess.TimeoutExpired:
            return -1, "ty did not finish"
        return process.returncode, process.stdout + process.stderr

    positive_status, positive = check("typed_positive.py", _TYPE_POSITIVE)
    negative_status, negative = check("typed_negative.py", _TYPE_NEGATIVE)
    expected = [
        str(n)
        for n, line in enumerate(_TYPE_NEGATIVE.splitlines(), 1)
        if line.lstrip().startswith("return ")
    ]
    actual = re.findall(
        r"(?:^|/)typed_negative\.py:(\d+):\d+: error\[invalid-return-type\]",
        negative,
        re.MULTILINE,
    )
    error_diagnostics = [line for line in negative.splitlines() if ": error[" in line]
    valid = (
        negative_status == 1
        and actual == expected
        and len(error_diagnostics) == len(expected)
    )
    return [
        Check(
            "exact_consumer_types",
            positive_status == 0,
            positive[:1500] if positive_status else "",
        ),
        Check(
            "reject_wrong_consumer_types", valid, negative[:1500] if not valid else ""
        ),
    ]


def _query(
    projection: str = _BASE, *, descending: bool = False, limit: int | None = None
) -> str:
    order = "DESC" if descending else "ASC"
    suffix = "" if limit is None else f" LIMIT {limit}"
    return (
        f"SELECT {projection} FROM export_source "  # noqa: S608 - grader-owned query variants, bound account
        f"WHERE account = :account ORDER BY entry_id {order}{suffix} /* export-catalog */"
    )


def _seed(data: Path, name: str, rows: list[tuple[Any, ...]]) -> None:
    with sqlite_fixture(data, name) as con:
        con.execute(
            "CREATE TABLE export_source ("
            "entry_id INTEGER, account TEXT, amount ANY, state TEXT) STRICT"
        )
        con.executemany("INSERT INTO export_source VALUES (?,?,?,?)", rows)


def _line(
    entry_id: int, minor_units: int | None, state: str = "posted"
) -> dict[str, Any]:
    return {"entry_id": entry_id, "minor_units": minor_units, "state": state}


def _read(api: API, query: str, account: str = _REPORT_ACCOUNT) -> dict[str, Any]:
    return api.one("__bench_export__", "read", query, account)


def _assert_incremental_fetch(observation: dict[str, Any]) -> None:
    count = observation.get("rows_at_first_yield")
    if type(count) is not int or not _EARLY_BATCH_SIZE <= count <= _MAX_EARLY_FETCH:
        message = f"expected incremental reads: {_EARLY_BATCH_SIZE} to {_MAX_EARLY_FETCH} fetched rows at first yield of a 512-row report, got {count!r}"
        raise ContractMismatchError(message)


def _assert_safe_diagnostics(response: dict[str, Any]) -> None:
    result = response.get("result")
    if not isinstance(result, dict) or result.get("error") != _ERRORS["invalid_row"]:
        message = "expected a safe InvalidExport with invalid_row at index 0"
        raise ContractMismatchError(message)
    diagnostics = result.get("diagnostics")
    if not isinstance(diagnostics, str) or not diagnostics:
        message = "missing real formatted failure diagnostics"
        raise ContractMismatchError(message)
    if any(marker in diagnostics for marker in (_VALUE_MARKER, _BIND_MARKER)):
        message = "a private value was disclosed in diagnostics"
        raise ContractMismatchError(message)


def evaluate_export(client: Client, data: Path) -> list[Check]:
    def binding_and_valid_reads() -> None:
        api = API(client, "valid")
        _seed(
            data,
            api.db,
            [
                (2, _REPORT_ACCOUNT, None, "void"),
                (4, "main'eu", 3, "posted"),
                (9, _REPORT_ACCOUNT, 9_007_199_254_740_993, "posted"),
                (6, _REPORT_ACCOUNT, 0, "posted"),
            ],
        )
        query = _query("state, amount + 0 AS minor_units, entry_id", descending=True)
        valid = _read(api, query)
        _need(
            valid.get("lines"),
            [_line(9, 9_007_199_254_740_993), _line(6, 0), _line(2, None, "void")],
        )
        _need(valid.get("catalog_dispatches"), 1)
        _need(_read(api, query, "missing' OR 1=1 --")["lines"], [])

    def strict_values_and_shape() -> None:
        api = API(client, "strict")
        _seed(
            data,
            api.db,
            [
                (5, _REPORT_ACCOUNT, 1, "posted"),
                (11, "numeric", "42", "posted"),
                (7, "state", 2, "pending"),
            ],
        )
        for query, account in (
            (_query(), "numeric"),
            (_query(), "state"),
            (_query("entry_id, state"), _REPORT_ACCOUNT),
            (_query("entry_id, amount AS MINOR_UNITS, state"), _REPORT_ACCOUNT),
            (_query(f"{_BASE}, 5 AS unexpected"), _REPORT_ACCOUNT),
        ):
            _need(_read(api, query, account)["error"], _ERRORS["invalid_row"])

    return (
        _cases(binding_and_valid_reads, strict_values_and_shape)
        + _settlements(client, data)
        + _export_lifetime(client, data)
    )


def _settlements(client: Client, data: Path) -> list[Check]:
    def late_invalid_rows() -> None:
        api = API(client, "late")
        rng = random.Random(617)
        rows = []
        cases = ((2, 1), (3, 7))
        for size, index in cases:
            entries = sorted(rng.sample(range(1, 1000), index + 1))
            rows.extend(
                (entry, str(size), rng.randint(-(10**6), 10**6), "posted")
                for entry in entries[:-1]
            )
            rows.append((entries[-1], str(size), 0, "quarantined"))
        rng.shuffle(rows)
        _seed(data, api.db, rows)
        for size, index in cases:
            account = str(size)
            expected = {"reason": "invalid_row", "row_index": index}
            _need(_read(api, _query(), account)["error"], expected)
            result = api.one(
                "__bench_export__", "stream", _query(), account, size, None
            )
            _need(result["error"], expected)
            lines = [
                _line(entry, amount)
                for entry, name, amount, _ in sorted(rows)
                if name == account
            ]
            _need(
                result["chunks"],
                [lines[i : i + size] for i in range(0, index - index % size, size)],
            )

    def exact_settlement() -> None:
        api = API(client, "settlement")
        rows = [
            (1, "large", 2**63 - 1, "posted"),
            (2, "large", 2**63 - 1, "posted"),
            (3, "large", -1, "posted"),
            (4, "large", None, "posted"),
            (5, "large", 12, "void"),
            (6, "debit", -101, "posted"),
            (7, "debit", 98, "posted"),
            (8, "invalid", 7, "posted"),
            (9, "invalid", "bad", "void"),
        ]
        _seed(data, api.db, rows)
        for account, total in (
            ("large", "184467440737095516.13"),
            ("debit", "-0.03"),
            ("empty", "0.00"),
        ):
            result = api.one("__bench_export__", "balance", _query(), account)
            _need(result.get("balance"), total)
            _need(result.get("catalog_dispatches"), 1)
        invalid = api.one("__bench_export__", "balance", _query(), "invalid")
        _need(invalid["error"], {"reason": "invalid_row", "row_index": 1})

    return _cases(late_invalid_rows, exact_settlement)


def _export_lifetime(client: Client, data: Path) -> list[Check]:
    def empty_duplicate_aliases() -> None:
        api = API(client, "empty")
        _seed(data, api.db, [])
        for shape in ("read", "stream", "balance"):
            args = (2, None) if shape == "stream" else ()
            result = api.one(
                "__bench_export__",
                shape,
                _query("entry_id, amount AS entry_id, state"),
                _REPORT_ACCOUNT,
                *args,
            )
            _need(result["error"], _ERRORS["duplicate_columns"])

    def streaming_failure_and_cleanup() -> None:
        api = API(client, "stream")
        _seed(
            data,
            api.db,
            [
                (1, _REPORT_ACCOUNT, 1, "posted"),
                (3, _REPORT_ACCOUNT, 3, "posted"),
                (8, _REPORT_ACCOUNT, 8, "posted"),
                (10, _REPORT_ACCOUNT, "bad", "posted"),
                (20, _REPORT_ACCOUNT, 20, "posted"),
                *((i, "large", i, "posted") for i in range(1, 513)),
            ],
        )
        query = _query()
        bad = api.one("__bench_export__", "stream", query, _REPORT_ACCOUNT, 2, None)
        _need(bad.get("chunks"), [[_line(1, 1), _line(3, 3)]])
        _need(bad["error"], {"reason": "invalid_row", "row_index": 3})
        good = api.one(
            "__bench_export__", "stream", query, "large", _EARLY_BATCH_SIZE, 1
        )
        _need(good["error"], None)
        _need(good["chunks"], [[_line(1, 1), _line(2, 2), _line(3, 3)]])
        _assert_incremental_fetch(good)
        for observation in (bad, good):
            _need(
                {
                    name: observation.get(name)
                    for name in ("cursor_closed", "followup_ok")
                },
                {"cursor_closed": True, "followup_ok": True},
            )
        final = api.one("__bench_export__", "stream", _query(limit=3), "large", 2, None)
        _need(final.get("chunks"), [[_line(1, 1), _line(2, 2)], [_line(3, 3)]])
        _need(final.get("error"), None)

    def redacted_diagnostics() -> None:
        api = API(client, "redacted")
        _seed(data, api.db, [(1, _BIND_MARKER, _VALUE_MARKER, "posted")])
        for shape in ("read", "stream", "balance"):
            args = (2, None) if shape == "stream" else ()
            [response] = client(
                api.db, ("__bench_export__", shape, _query(), _BIND_MARKER, *args)
            )
            _assert_safe_diagnostics(response)

    return _cases(
        empty_duplicate_aliases,
        streaming_failure_and_cleanup,
        redacted_diagnostics,
    )
