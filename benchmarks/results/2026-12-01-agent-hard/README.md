# December 1, 2026: harder SQLite agent calibrations

**The hardest greenfield revision produced one strict pass in six attempts:**
snekql 0/3 and async SQLAlchemy ORM 1/3. Two other ORM-assigned submissions
passed behavior but used Core tables for ordinary bulk updates. Neither strict
cell was perfect. Treat this as a calibrated task, not a population ranking.

These runs extend the [initial pilot](../2026-12-01-agent-sqlite/README.md); they are separate calibration attempts, not pooled estimates. Each revision ran three matched pairs of fresh GPT-6.1 Terra sessions, one per assigned stack in each pair. The original 240-second cap, low thinking, sandbox and pinned dependencies stayed fixed. Three pairs were allowed to run in parallel. The deployment was SQLite only.

## Difficulty progression

1. [Status-history upgrade](../../agent_eval/assets/status_upgrade.md) (brownfield): preserve the v1 audit objects, upgrade atomically, write idempotent conditional status batches, and keep a filtered cursor stable across later writes.
2. [Expiring allocation ledger](../../agent_eval/assets/allocation_ledger.md) (greenfield): build relational persistence from scratch; support partial fulfillment, immutable receipts, correctly ordered expiry/replay, and replay at a checkpoint inside a committed batch.
3. [Bounded-I/O allocation ledger](../../agent_eval/assets/allocation_scale.md) (greenfield): repeat the same correctness requirements while limiting driver dispatches for a 96-operation mixed write and rows fetched for history and journal queries. These limits are observable software requirements, not a shorter agent budget or a query runtime benchmark.
4. [Skewed allocation ledger](../../agent_eval/assets/allocation_skew.md) (greenfield): apply the same mixed write to a tenant that already has unrelated lots, live and closed holds, and immutable history. The extra 60-fetched-row cap makes preloading the tenant fail.

## Earlier stages hit a behavioral ceiling

| Task | Assigned stack | Behavioral passes | Strict passes | Total Pi-estimated USD | Total tokens | Median elapsed |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Brownfield upgrade | snekql | 3/3 | 3/3 | $0.0739108 | 130,254 | 56.52 s |
| Brownfield upgrade | async SQLAlchemy ORM | 3/3 | 3/3 | $0.0443214 | 38,875 | 45.14 s |
| Greenfield ledger | snekql | 3/3 | 1/3 | $0.0988022 | 157,567 | 76.35 s |
| Greenfield ledger | async SQLAlchemy ORM | 3/3 | 3/3 | $0.0815782 | 55,127 | 68.52 s |

In greenfield, two snekql submissions seeded a singleton lock row with raw SQL `INSERT` at initialization. Their business persistence used snekql, but the frozen prompt limits raw SQL to initial DDL and transaction control. Under a broader allowance for initialization DML their strict score would be 3/3, without a change in behavior. In these two small samples the seed placed snekql first in every pair; same-provider caching or changing service load can affect timing and estimates. In the scaled and skewed revisions at least one pair starts with each stack.

## Bounded-I/O intermediate stage

| Assigned stack | Behavioral passes | Strict passes | Total Pi-estimated USD | Total tokens | Median elapsed |
| --- | ---: | ---: | ---: | ---: | ---: |
| snekql | 2/3 | 2/3 | $0.0943466 | 172,721 | 78.40 s |
| async SQLAlchemy ORM | 3/3 | 2/3 | $0.0697292 | 53,474 | 68.26 s |

Five completed implementations passed all ten groups, one using Core-table updates in place of ORM updates. The sixth ended after 28.33 seconds with `initialize()` still a stub. This does not show that a complete implementation missed an I/O cap. Both reference implementations passed, and both deliberately slow but correct controls failed only the two scaling checks.

## Hardest greenfield stage: bounded working set

| Assigned stack | Behavioral passes | Strict passes | Pi-estimated USD | USD per strict pass | Total tokens | Median elapsed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| snekql | 0/3 | 0/3 | $0.1189874 | Undefined | 234,657 | 47.11 s |
| async SQLAlchemy ORM | 3/3 | 1/3 | $0.0954990 | $0.0954990 | 89,039 | 93.81 s |

The shorter snekql median includes two early stops without working ledgers; it is not time-to-success. Cost per pass charges all attempts. Across all six runs the estimate was **$0.2144864**. All sessions exited successfully as processes, none hit the budget, and no evaluator defect explained the failures.

| Pair | Assigned stack | Groups | Strict outcome | Pi-estimated USD | Total tokens | Elapsed |
| --- | --- | ---: | --- | ---: | ---: | ---: |
| 1 | snekql | 0/11 | Incomplete: write and inventory APIs still stubs | $0.0255172 | 67,054 | 47.11 s |
| 1 | SQLAlchemy ORM | 11/11 | Mixed ORM/Core: `Lot.__table__` and `Hold.__table__` updates | $0.0349310 | 35,735 | 93.81 s |
| 2 | snekql | 0/11 | Valid receive batch failed while constructing an empty `in_()` | $0.0642276 | 128,174 | 130.15 s |
| 2 | SQLAlchemy ORM | 11/11 | Mixed ORM/Core: `Lot.__table__` and `Hold.__table__` updates | $0.0310504 | 25,680 | 101.02 s |
| 3 | snekql | 0/11 | Incomplete: ledger APIs still stubs | $0.0292426 | 39,429 | 32.08 s |
| 3 | SQLAlchemy ORM | 11/11 | **Pass:** updates mapped instances and inserts against mapped classes | $0.0295176 | 27,624 | 85.42 s |

The two Core updates are parameterized SQLAlchemy statements, not raw SQL, but `AsyncSession` does not turn a Core-table target into a mapped-entity operation. The snekql query error appears in every group because a receive batch is shared setup, not because there are eleven separate defects. Both independent reference implementations passed all 11 groups; both full-tenant-loading controls passed ten and failed the working-set check. The snekql arm is a floor candidate in this sample, and the ORM arm is still at the behavioral ceiling if Core-table writes are allowed. Replicate on more fresh sessions before interpreting stack differences.

## Reproduction and artifacts

Use the [runner instructions](../../agent_eval/README.md) at the exact revision in the corresponding manifest. Each task directory contains the manifest, all individual grader results (including group failures), and authoritative Pi usage-only events. The [strict review](strict-review.json) records the GPT-6.2 Astra assigned-stack audit separately from automated grading. The 24 Terra trials across these four revisions cost an estimated $0.6771748; the single Astra review cost an estimated $1.0659376 and is not included in the comparison. Run `sha256sum -c SHA256SUMS` inside the directory. Raw transcripts and submissions were retained locally and are not published. Pi's USD is an estimate, not billing; total tokens include cache reads. Caps and scores are frozen at each measured revision.
