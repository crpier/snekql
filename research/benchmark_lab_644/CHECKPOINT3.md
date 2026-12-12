# Checkpoint 3 — public development extension

The checkpoint-2 replay is frozen at `0df8cfb6283aa2c73ab53d9f765ab70bf57300a9`. Its entry point, fixtures, application call signatures and 42 expected records are unchanged. This extension has a separate replay. See the [upstream audit](UPSTREAM_AUDIT.md) for the selection frame and merged evidence.

## Confirmed test seams

- **Submitted application behavior and persisted state:** grade ordered returned values and durable database snapshots from separate connections. Never select a preferred authoring strategy or match submitted SQL.
- **Typed consumer calls:** the application boundary declares result shape and session inputs. An annotation is not proof of correct grouping, stage-dependent behavior or deployed schema.
- **Runner outcomes:** require exact scenario findings from deliberate faults and clean outcomes from alternate correct strategies. An unexpected submission exception is not credit for a semantic finding. Rejection of an observer's valid write is a separate finding.

## Contracts

**Booked-sales scoreboard.** For each account, return its ID and booked cents as plain integer pairs in a tuple ordered by descending total and then ascending account ID. A sale is booked if it has *at least one* of the `paid` and `verified` flags. A sale with both flags contributes once; different sales with the same amount each contribute. Include every account, even with no qualifying sale, with zero cents. Preserve the three input tables. Worked cases: simple `((3, 70), (17, 40), (28, 0))`; fan-out and ties `((5, 80), (9, 80), (21, 20), (30, 0))`. The second case includes two different 40-cent sales for account 5 (one with both flags), a different 80-cent sale for account 9, and both flagged-but-ineligible and unflagged data. A separate `no_sales` case returns `((2, 55), (74, 0))`: account 2 has one booked sale and account 74 has no sale rows at all. In both original fixtures every zero-total account still had a sale.

**Delivery service-code transition.** Add a nullable `service_code` column if missing. Backfill only missing codes: legacy priority `1` means `express`, `0` means `standard`, and unknown (`NULL`) stays unclassified. Existing codes are authoritative, including manual overrides and codes whose legacy priority has since changed. Preserve all IDs, legacy priorities and unrelated notes. The operation returns `None`; success means the target column and data can be read from a fresh connection after the submission exits. The original three cases cover initial upgrade, replay after a legacy write, and an independent partial installation. A fourth, independent `missing_code_writes` case starts with only known priorities so that existing null values do not settle the outcome. After migration, a fresh writer inserts one row with an explicit `NULL` and another without naming `service_code`. Both must commit with a null code. Fresh observers check those values before another backfill can conceal an implicit non-null default. The probe checks write behavior, not exact DDL; it does not promise atomic DDL or failure rollback.

| Transition state | Required post-state (rows shown as ID, priority, note, code) |
| --- | --- |
| Initial upgrade | `(1, 1, 'ready', 'express')`, `(2, 0, 'queued', 'standard')`, `(3, NULL, 'unknown', NULL)` |
| Replay after legacy writer | `(1, 0, 'ready', 'express')`, `(2, 0, 'queued', 'standard')`, `(3, NULL, 'unknown', NULL)`, `(4, 1, 'late', 'express')` |
| Independent partial upgrade | `(10, 1, 'override', 'manual')`, `(11, 0, 'pending', 'standard')`, `(12, NULL, 'explicit', 'manual')`, `(13, NULL, 'unknown', NULL)` |
| Missing-code writes | Before the writes: `(1, 1, 'ready', 'express')`, `(2, 0, 'queued', 'standard')`. The fresh writes must persist `(50, 1, 'explicit', NULL)` and `(90, 0, 'omitted', NULL)` before any replay. |

## What the specimens distinguish

| Specimen | Simple / initial | Discriminating evidence |
| --- | --- | --- |
| Scoreboard reference: database semi-join and aggregation | Pass | Pass; filters a sale by existence rather than counting flag rows. |
| Scoreboard alternative: batched projections and application fold keyed by sale ID | Pass | Pass; accumulation and ordering run outside the database. |
| Join and sum joined rows | Pass | `wrong_rows` on fan-out (account 5 has 120 instead of 80). |
| Deduplicate amounts instead of sale IDs | Pass | `wrong_rows` on equal-valued sales (account 5 has 40 instead of 80). |
| Reverse the stable tie key | Pass | `wrong_rows` on the 80/80 tie (9 appears before 5). |
| Group from sales, treating rejected sales as zero | Pass | Also passed fan-out and ties; `wrong_rows` only on `no_sales` (omits account 74). |
| Transition reference: set-based scoped backfill | Pass | Pass on replay and partial state. |
| Transition alternative: read unclassified rows and issue guarded, bound per-row updates | Pass | Pass on replay and partial state. Both valid strategies introspect the deployed schema before adding the column. |
| Recompute every known-priority code | Pass | `persisted_state` on replay and partial state (overwrites the prior code and a manual override). |
| Backfill only when adding the column | Pass | `persisted_state` on replay and partial state (misses the late insertion and the existing unclassified row). |
| Add nullable `DEFAULT 'express'` and repair the old rows | Pass | Passes all three original cases: the default happens to match the old replay's priority-1 insertion. The new priority-0 write omitting the code persists `'express'` instead of `NULL` (`omitted_code_wrong_row`). |
| Add `NOT NULL DEFAULT 'express'` | Wrong old rows | With only known priorities, the backfill is initially correct. The explicit `NULL` write is blocked (`explicit_null_write_blocked`), while the omitted write persists the unwanted default (`omitted_code_wrong_row`). |

Focused tests additionally confirm that a scoreboard with correct results but changed durable flags fails, and that dropping the delivery table is not mistaken for an expected backfill fault or allowed to prevent the independent partial-state test. The typed consumer accepts both valid calls and rejects a backend label in place of a session and a migration result used as score rows. The wrong-but-plausible controls themselves type-check. Live schema inspection can tell whether a column exists, but not whether a previously stored code is authoritative. Likewise, a join warning or an `int` result annotation cannot settle which identity should be deduplicated or which accounts should remain in the result. Those are contract facts; the runner verifies their visible effects, not their preventive enforcement.

## Offline validation

Use the [frozen pilot's scratch setup and prerequisites](README.md#reproduce-offline). To replay the extension:

```sh
PYTHON_CONTEXT_AWARE_WARNINGS=1 uv run --offline --frozen \
  python -m research.benchmark_lab_644.replay_checkpoint3 --backend sqlite
flock /tmp/sq603-maria.lock env PYTHON_CONTEXT_AWARE_WARNINGS=1 \
  uv run --offline --frozen python -m research.benchmark_lab_644.replay_checkpoint3 --backend mariadb
flock /tmp/sq603-maria.lock env PYTHON_CONTEXT_AWARE_WARNINGS=1 \
  uv run --offline --frozen snektest tests/experimental/test_benchmark_lab_644.py \
    tests/experimental/test_benchmark_lab_644_checkpoint3.py
```

The review reproduced both false passes on the original fixtures before adding the independent probes. On CPython 3.15.0, both SQLite 3.53.1 and socket-only MariaDB 13.0.2 matched **42 extension records** (**12 flagged**), preserving all **22 original extension records** (**7 flagged**) from `ecf9e41`. Each also matched all **42 frozen checkpoint-2 records** (**18 flagged**). Both replay commands emit engine/driver settings and compare exact findings to separate expectations. The combined focused suite passed **39 tests**; repository-wide `ty`, Ruff lint and format, and diff checks passed.

These are public scenarios, on the pinned local drivers and settings, for trusted specimens. They do not measure performance, establish a practical gate, qualify other versions or prove concurrency, atomic DDL, crash recovery, general schema equivalence or absence of transient writes. There is no candidate ranking, blind material or participant evidence here.
