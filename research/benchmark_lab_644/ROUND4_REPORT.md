# Round 4 — station inspection report evidence

The official round-4 comparison used the exact published brief at `50bc2bf5f866dbbbbdf42f45a0f15320c3ed6e4f:research/benchmark_lab_644/ROUND4_TASK.md`, SHA-256 `49cd996145c7aad4196a30b14b2c033f91ab02bfa1426c356e1ecc43efc7eb83`. Use `git show` with that commit and path to recover the original bytes. The working [ROUND4_TASK.md](ROUND4_TASK.md) differs only in the whitespace of the example signature. The previous pilot is frozen at `c141c8e4b39e6a45285b7146e17db5f6244c4ba6`; no previous files or entry points changed.

## Correctness and persisted state

The oracle uses literal result rows, not a second version of any specimen query. It installs the same base data at both revisions; only revision 2 adds the withdrawal relation. The legacy fixture has no such table. Inspection 101 beats inspection 104 by ID at equal quality and tick, beats inspection 91 by recency at equal quality, and beats inspection 80 by quality despite 80 being newer. Its separate measurements of `3`, `3`, and `7` total `13`. Inspection 207 illustrates an inclusive inspection cutoff and a selected inspection with zero measurements. Station 71 has no inspections; station 95 has only a future inspection. In revision 2, the withdrawals of 101 and 301 take effect at 20, while 207's withdrawal takes effect at 21 and does not exclude it at 20.

| Station | Rev 1, cutoff 20 | Rev 2, cutoff 19 | Rev 2, cutoff 20 |
| --- | --- | --- | --- |
| 3 | `(101, 13)` | `(101, 13)` | `(104, 40)` |
| 10 | `(207, 0)` | `(204, 8)` | `(207, 0)` |
| 28 | `(301, 5)` | `(301, 5)` | `(None, 0)` |
| 71 | `(None, 0)` | `(None, 0)` | `(None, 0)` |
| 95 | `(None, 0)` | `(None, 0)` | `(None, 0)` |

The empty revision-1 database returns `()`. The runner checks exact Python tuple shapes, plain integers and `None`. It also reads all declared data in order before and after each trusted specimen, using a fresh observer after the submission exits. The mutation test changes stored measurements **after** computing the right report and still receives `persisted_state`. The type test accepts valid calls but rejects revision `3` and a string cutoff; another test rejects boolean totals that otherwise compare equal to integer zero.

The ranked-window reference and correlated alternative pass all eight cases. The three wrong controls return well-typed rows without errors: largest ID wins ties (four wrong-row records); withdrawals use a strict cutoff instead of an inclusive cutoff (three); and summing distinct measurement values loses a repeated `3` (four). The wrong controls' work can be flat; that does not make their results correct.

## Boundary work, independently of correctness

For each revision, add 0, 8, then 32 older, lower-quality inspections **per** station 3 and 10; each carries one measurement. No stations, withdrawals, selected inspections, or result rows change within the series. The wrapper implements the borrowed `pilot.Session`, forwards both `.bind` and positional params, charges a call before dispatch, and counts `len(rows)` on each successful return. Setup and fresh observers are outside that wrapper. The runner reports `call_growth` or `returned_rows_growth` separately when that count increases between adjacent sizes. A SQLite calibration makes extra zero-row calls and triggers only `call_growth`.

| Correct implementation | Revision | Calls at 0 / 8 / 32 | Rows returned at 0 / 8 / 32 |
| --- | --- | --- | --- |
| Ranked-window reference and correlated alternative | 1 and 2, separately | 1 / 1 / 1 | 5 / 5 / 5 |
| Batched full-history fold in Python | 1 | 3 / 3 / 3 | 24 / 56 / 152 |
| Batched full-history fold in Python | 2 | 4 / 4 / 4 | 27 / 59 / 155 |

The fold passes all correctness/state cases but receives only `returned_rows_growth` on both series. This isolates growth that a call counter alone would miss. The metric counts positional result rows crossing `Session.run`, not bytes, database rows scanned, plan cost, latency, throughput, or memory. The runner does not prove a general bound, enforce a SQL authoring style, or sandbox submissions; snapshots do not account for transient effects or establish full schema equivalence.

## Reproduction

Use the [private scratch and offline setup](README.md#reproduce-offline), then run:

```sh
PYTHON_CONTEXT_AWARE_WARNINGS=1 uv run --offline --frozen \
  python -m research.benchmark_lab_644.replay_round4 --backend sqlite
flock /tmp/sq603-maria.lock env PYTHON_CONTEXT_AWARE_WARNINGS=1 \
  uv run --offline --frozen python -m research.benchmark_lab_644.replay_round4 --backend mariadb
flock /tmp/sq603-maria.lock env PYTHON_CONTEXT_AWARE_WARNINGS=1 \
  uv run --offline --frozen snektest tests/experimental/test_benchmark_lab_644.py \
    tests/experimental/test_benchmark_lab_644_checkpoint3.py tests/experimental/test_benchmark_lab_644_round4.py
```

On CPython 3.15.0, async SQLite 3.53.1 and disposable socket-only MariaDB 13.0.2 matched all **48 behavior/state records** (11 deliberately flagged), **48 work samples**, and **12 growth verdicts** (2 deliberately flagged) against the replay's separately declared expectations. The engine reports were identical apart from baseline metadata. Both prior replays matched their unchanged 42 records per engine. The combined focused suite passed 51 tests. Repository-wide `ty`, Ruff lint and diff checks passed. After wrapping the example signature in the working brief, the unrestricted `ruff format --check .` passed. The original task bytes remain available at the commit above. This is public development evidence only, not a blind result, participant result, or qualification of other engines or versions.
