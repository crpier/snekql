# Greenfield feature calibration: schema and reporting

Three GPT-6.2 Astra design agents proposed independent tasks for read queries,
transaction ownership, and schema/backend parity. This report covers the
SQLite implementations and fresh Terra calibrations. The [coverage map](../../agent_eval/greenfield-coverage.md)
retains the additional designs, including a borrowed-transaction import and
its MariaDB prerequisites. This is feature coverage, not another pool of
allocation-ledger replicates.

## Setup

Each revision ran two matched pairs of fresh GPT-6.1 Terra sessions, one per
stack in each pair, with low thinking and the same 240-second cap. Each stack
went first once, and the two pairs could overlap. Build the staged wheel from
`main` at `42072a1` as documented in [stage-summary.json](stage-summary.json);
runner revisions are in each manifest. The SQLAlchemy comparison uses async
SQLAlchemy and allows Core operations. No participants received grader feedback.

| Task / revision | Stack | On-time passes | Astra compliant | Aggregate Pi-estimated USD | Tokens | Median elapsed |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Receiving manifest | snekql | 2/2 | 2/2 | $0.0834078 | 150,431 | 51.60 s |
| Receiving manifest | SQLAlchemy | 2/2 | 2/2 | $0.0220666 | 14,565 | 27.99 s |
| Conference report | snekql | 2/2 | 2/2 | $0.0353344 | 76,776 | 35.04 s |
| Conference report | SQLAlchemy | 2/2 | 2/2 | $0.0192608 | 15,008 | 23.51 s |
| Bounded conference report | snekql | 2/2 | 2/2 | $0.0717198 | 201,099 | 56.35 s |
| Bounded conference report | SQLAlchemy | 2/2 | 2/2 | $0.0174884 | 13,442 | 23.49 s |

All 12 attempts passed on time and all 12 received a `compliant` code grade.
These are useful breadth checks and ceiling candidates, not substitutes for
the harder allocation-ledger benchmark. Terra used 471,321 tokens and an
estimated $0.2492778 across the 12 trials.

## What the tasks cover

- **Receiving manifest.** Independent SQLite clients can verify grouped foreign
  keys and check constraints without using the app. A trigger rejects an
  otherwise valid second line, so early header commits cannot pass. Both
  Terra snekql submissions used the migration runner and SQL migration DDL;
  both SQLAlchemy submissions used mapped table constraints and metadata
  setup. Ordinary reads and writes used the assigned libraries. This is
  different from a task that hands the agent an existing schema.
- **Conference report.** It checks independent counts across two child sets,
  event scoping, NULL vs zero, half-open time ranges, and named output. Both
  behavior-only snekql submissions transferred matching visit/feedback rows
  and folded them in Python, whereas both SQLAlchemy submissions grouped in
  the database. Those are valid alternatives under that revision. Astra
  identified the materialization risk in one snekql submission. This motivated
  a separately versioned report with an explicit row-transfer requirement,
  not a retroactive change to the original score.
- **Bounded conference report.** With the new cap of 12 fetched rows for
  two talks and 510 activity rows, both Terra snekql submissions switched to
  correlated scalar aggregates and passed. Both SQLAlchemy runs also passed
  using database-side aggregation. This shows that the requirement exercised a
  query capability the behavior-only snekql submissions had not used.

Both stacks' references pass all behavior groups. The schema controls isolate
missing database enforcement, an early commit, and a cross-site report; the
report controls expose raw-join fan-out and treating missing ratings as zero.
In the scaled revision, both full-fact Python controls retain all five
behavior passes and fail the additional transfer group. Transfer counts mean
rows fetched from the pinned driver, not SQL rows scanned or app latency.

## Independent code grades

A separate tool-free Astra session reviewed the saved code for every trial,
without participant identity, transcripts, times, or hidden results. Each
accepted grade has a snapshot hash and source citations under the [frozen
rubric](astra-rubric.md). It can flag concrete risks but does not award or
remove private-test passes. Grader usage is measured separately; see the
per-task `astra-code-grades.json`. The 12 code grades used 36,631 tokens and
an estimated $0.3779760, separate from Terra. No source packets or raw transcripts are
published. Costs are Pi estimates, not billing.

The unchanged budget and small samples can identify new failure modes or a
ceiling candidate, not a library ranking. Each task directory contains a
`terra/` campaign with `manifest.json`, `results.json`, and sanitized
`pi-usage.jsonl`; verify its checksums and the outer `SHA256SUMS` for the
rubric and code grades. MariaDB is still unscored for these tasks. The next distinct
feature test is borrowed-transaction ownership (item rollback versus outer
commit), not simply a larger instance of the same ledger.
