# Strict reconciliation export: SQLite calibration

Can coding agents using SQLAlchemy still match snekql when required to enforce
a result boundary snekql supplies natively? **In this sample, yes.** Both
stacks passed every behavior and typing check. SQLAlchemy took less agent time
and cost less in all three matched pairs. This measures the cost of producing a
submission, not how fast the submission runs.

## Setup

The [contract](../../agent_eval/assets/reconciliation_export.md) requires
executing a deployment-owned SELECT, binding the account, and returning the
supplied strict `Line` objects. Streaming must validate a complete chunk before
yielding it, fetch incrementally, and close resources on failure or early exit.
Duplicate result names fail even with zero rows. The primary tests cover valid
binding/reads, strict values and shape, empty duplicate aliases, streaming and
cleanup, and redacted diagnostics. An independent `ty` lane checks exact
buffered and streamed types and targeted rejection of incorrect call-site
assumptions. The [selfcheck](selfcheck.log) records both reference passes and
targeted controls on each stack. An `Any`-erased reference passes all runtime
groups and fails both static checks on each stack.

Six fresh GPT-6.1 Terra sessions ran at `low` thinking with a 240-second cap.
Arms within each pair were serial and up to two pairs could overlap. snekql
went first twice; SQLAlchemy went first once. Both arms used CPython 3.15.0,
SQLite 3.53.1, aiosqlite 0.22.1, Pydantic 2.14.0, `ty` 0.0.84, and Pi 1.7.0.
snekql was built from the benchmark branch's package source, which matches
`ed476ea` (snekql 0.9.0), on benchmark runner `aa9d98a`. This is not the
`42072a1` package/docs build used in the earlier post-fix skew rerun. The raw
result implementation is unchanged between those revisions, but the bundled
docs differ; do not treat discovery costs as version-independent. SQLAlchemy
2.1.1 could use ORM or Core, including `text()` for this task. The [manifest](terra/manifest.json) records the package
versions and asset, docs, driver, wheel, and checker hashes. The public model,
validation note and checker configuration were shared and read-only.

## Outcomes and usage

| Stack | On-time behavior | Saved behavior | Typing | Astra compliant | Median agent time | Total tokens | Pi-estimated USD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| snekql | 3/3 | 3/3 | 3/3 | 3/3 | 41.47 s | 229,811 | $0.0721766 |
| SQLAlchemy | 3/3 | 3/3 | 3/3 | 3/3 | 20.39 s | 30,552 | $0.0327040 |

| Pair | First stack | snekql time | SQLAlchemy time | snekql cost | SQLAlchemy cost |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | snekql | 35.93 s | 19.11 s | $0.0253918 | $0.0103170 |
| 2 | SQLAlchemy | 41.47 s | 32.44 s | $0.0223378 | $0.0135258 |
| 3 | snekql | 45.24 s | 20.39 s | $0.0244470 | $0.0088612 |

There were no timeouts or infrastructure errors. All timings include the
agent's tools and tests, not the grader. Complete participant usage summed to
260,363 tokens and $0.1048806 across six trials. About 86% of the token gap was
cache-read tokens; ordinary input was 46,826 vs. 18,926 tokens. Costs include
all trials and are Pi estimates, not billing. [Per-trial results](terra/results.json)
retain every group vector; [sanitized usage](terra/pi-usage.jsonl) retains
usage-bearing events and settlement records without content or tool output.

## What the agents built

- **All three snekql submissions used the native guarantee.** Each attached
  `validate=Line` to the catalog statement, used `fetch_all` and `fetch_chunks`,
  and translated snekql's shape and validation errors into the public error.
- **All three SQLAlchemy submissions assembled the guarantee.** Each used
  `AsyncSession.stream(text(sql), ...)`, checked labels at result setup,
  called `Line.model_validate` per row, withheld a chunk until all rows
  validated, and reused that path for the buffered read. None needed to
  leave SQLAlchemy for a direct driver.
- **The main observed difference in agent work was lookup, not a correctness
  failure.** All three snekql runs opened the raw-SQL guide and inspected
  package source for error behavior. The three SQLAlchemy runs went from
  inspecting the shared starter to writing the implementation without library
  doc or source lookups in the observed tool log (one then revised its types).
  The arms completed 21 vs. 8 Bash calls. That describes these traces; it
  does not establish that training familiarity, documentation, or API design
  caused the gap.

Blinded [Astra grades](astra-code-grades.json) cite stack use for every saved
app; all six were compliant and no additional risks were reported. The tool-free
review used 16,953 tokens and $0.1754000, separate from the participant budget.
It does not replace behavior or typing tests. No submissions or raw transcripts
are published. Verify the campaign and grading exports with `SHA256SUMS` in
this directory and in `terra/`.

Both stacks hit a correctness ceiling in this small pilot. The next distinct
comparison is the guarded-mutation design, where the database must never see
an incomplete write. A focused raw-result example would be a separate
experimental intervention, not an explanation retrofitted to this result.
MariaDB and other agent models have not been tested for this task.
