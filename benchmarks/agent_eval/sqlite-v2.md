# SQLite v2 calibration protocol (#617)

Question: can a fresh agent deliver correct, typed, maintainable application code against an existing or new SQLite database? This is a task calibration, not a population estimate or a comparison of database throughput. Do not pool these scores with the [December 1 measurements](README.md), which used a different snekql build, and in some cases different SQLAlchemy rules.

The [December 12 run](../results/2026-12-12-agent-sqlite-v2/README.md) used
`4ed407b`. The current port grader additionally verifies that a fresh write
succeeds after a retry, without assuming gapless receipt IDs. `--execute`
starts the full schedule again; it does not resume a partial run.

## Freeze before spending

Use the locked checkout and SQLAlchemy 2.1.1 docs (`doc/build` from `5b470bec3440c30f7d2d9cc49bcbc844aa304a99`). The first three commands below do not call a model. Choose fresh private paths outside the source tree. Run on a Linux host with bubblewrap, user namespaces, Pi authentication and the listed models available.

```sh
uv run --frozen python -m benchmarks.agent_eval.pilot stage /path/to/stage --sqlalchemy-docs /path/to/doc/build
uv run --frozen python -m benchmarks.agent_eval.pilot selfcheck /path/to/stage --suite sqlite-v2
uv run --frozen python -m benchmarks.agent_eval.calibrate /path/to/stage /path/to/plan
# Paid; use a different output directory and explicit authorization.
uv run --frozen python -m benchmarks.agent_eval.calibrate /path/to/stage /path/to/run --execute --max-usd 25
```

`calibrate` freezes both models, the planned serial blocks, limits, installed distributions and hashes of the evaluator, assets, wheel, offline docs and checker. The individual records include exact prompt and starter hashes; in the chained condition the starter is determined by the prior attempt. Preserve the plan, raw output and workspaces locally. Review source for stack compliance and sensitive material before publishing any submission. Do not publish raw sessions or database files. A self-check proves the intended controls work, not that any agent will pass.

## Workloads

| Work order | Independent acceptance evidence |
| --- | --- |
| [Allocation ledger](assets/allocation_ledger.md) with [I/O](assets/allocation_scale.md) and [working-set](assets/allocation_skew.md) constraints | Original hard greenfield anchor. Durability, atomicity, bounded reads and writes, historical views and independent writers. |
| [Settlement export](assets/reconciliation_export.md) | External SQL, exact financial totals beyond 64 bits, strict result shape, late errors in buffered and streamed reads, safe diagnostics, cleanup, positive and negative typed callers. |
| [Dispatch roster](assets/legacy_join.md) | Joined legacy data, cross-tenant keys, absent records versus malformed SQL NULL and JSON, typed consumers. Repeat with guidance below. |
| [Hold expiration](assets/hold_maintenance.md) | Receipt plus complete persisted state, no writes on empty work, existing behavior. |
| [Expiration preview](assets/hold_maintenance-followup.md) | Preserve all expiration tests while adding bounded, read-only workload reporting. Compare the human-written implementation with the previous agent's code. |
| [Library port](assets/library_port.md) | Existing reservation service, schema, opaque legacy data, retry, debit and late outbox rollback. Each target gets the opposite library's working source but only its target dependencies. Both directions use identical deployed fixtures and checks. Direction is confounded with source and target; this is not two replications of one task. |

Each solution uses the assigned library's async APIs. SQLAlchemy includes ORM and Core. No direct driver for application persistence. Raw SQL is limited to the explicit allowances in each work order. Calibration arms differ in installed library, documentation, idiomatic starters and prior model familiarity. Neither receives the application grader or reference solution. Checks observe outcomes, not a mandate to use a particular feature. Source review is separate from the automated score.

## Design and stopping rule

- GPT-6.1 Terra and GPT-6.2 Sol; low thinking, 240 seconds per attempt. No retries, steering, test feedback, or sample expansion. Two replicates per target per model for six tasks plus guided dispatch and chained preview: **64 attempts**. Pair order is seeded (617); each target goes first once per task and condition. Up to three serial blocks run concurrently; this can affect latency and provider caching.
- Standard dispatch uses normal local docs. Guided dispatch adds an explicit instruction to read a matched working book lookup, [snekql](assets/guide-snekql.md) or [SQLAlchemy](assets/guide-sqlalchemy.md). Both conditions use the same package and grading checks; alternate which condition runs first. This tests offering the guide, not whether an agent learned from it.
- The chained preview gets the preceding expiration submission's Python files except `smoke.py`, with a clean schema and smoke example. No transcript, answers, grades or databases transfer. Include imperfect predecessors rather than selecting only successes. Each step is a fresh agent. The independent preview uses the same work order on a known-good reference implementation; changes in predecessor quality can affect the comparison.
- The combined budget is for participant Pi **estimates**, not billing or development labor. `calibrate` observes completed usage records, reserving $4 per worker for an in-flight call and another $4 after each timeout. At the observed tariffs even the higher Sol tier (272k input at $4/M and 128k output at $15/M) fits the call reserve. Check model tariffs and limits again before reuse. Stop on unknown pricing, infrastructure failure, incomplete submitted usage or reaching the reserved threshold. A local monitor cannot enforce a provider invoice limit. Do not use the older `pilot run` command for this capped experiment.

## Reporting

An automated contract pass requires on-time submission, every behavior group, and both consumer checks where applicable. Report behavior separately. Classify timeout, infrastructure error, budget stop, observed `NotImplementedError`, other behavioral failure and typing-only failure separately. A failed setup may cause many groups to fail. Passing a saved timeout snapshot does not make it an on-time success.

For each model, task, condition and target, retain all attempts, Pi token categories including cache reads and writes, estimated cost, elapsed time and group outcomes. Count the cost of unsuccessful attempts in cost per pass; mark incomplete estimates and ratios unknown rather than inventing missing usage. Report median time of successes separately. Flag all-pass and no-pass submitted cells as possible ceilings and floors. With two attempts, even a split cell needs independent replication; do not infer a general library ranking. Freeze a new version before changing tests, instructions, or budgets. MariaDB, larger samples and further models require a separate decision.
