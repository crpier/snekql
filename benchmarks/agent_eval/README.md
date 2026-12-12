# Coding-agent benchmark

For the redesigned API see the [SQLite v2 protocol](sqlite-v2.md) and
[December 12 calibration results](../results/2026-12-12-agent-sqlite-v2/README.md).
The Sol sample is incomplete. The frozen port grader rejected legal SQLite
sequence gaps; the report separates its scores from the corrected replay.
SQLite v2 adds typed brownfield joins, both library ports, exact settlement balances,
a fresh-agent maintenance step and matched introductions. Its dedicated
`calibrate` command defaults to plan-only and shares one spending guard
across Terra and Sol. The older `pilot run` examples below are **not capped
by that guard**. Reproduce historical measurements at their frozen revisions.

This measures the output of a coding agent, not the throughput of its submitted application. The first experiment is a **SQLite calibration pilot**, not a ranking. The SQLAlchemy arm starts with **async SQLAlchemy ORM**. The first pilot used an ORM-only audit; in current behavioral comparisons, SQLAlchemy Core operations are allowed. Both arms use the same Python, SQLite and aiosqlite versions and the same public contracts and private test cases. The assigned persistence library, idiomatic starter implementation, and offline library documentation differ by arm.

**The December 1 results predate the interface redesign in #609.** `stage`
builds the wheel from your checkout, so running the commands below today tests a
different API and bundled documentation. `selfcheck` exercises references and
deliberately broken variants without running any agents. A passing self-check
does not update the recorded scores, costs or timings.

For historical reproduction, use the runner revision in each `manifest.json`
from PR #618. The runner revision and installed wheel can differ: the original
benchmark branch's package source matched `ed476ea`, including the strict-export
run. The post-fix skew, expanded greenfield and guarded-maintenance reports
identify `42072a1` as their staged package and docs. Use the individual reports
and recorded hashes where available, not the package version alone.

The [December 1, 2026 pilot report](../results/2026-12-01-agent-sqlite/README.md)
retains all 12 results and the Pi usage evidence. Both stacks hit the ceiling.
The [harder calibrations](../results/2026-12-01-agent-hard/README.md) include
three greenfield revisions; only one of six submissions strictly passed the
hardest working-set revision under the original ORM-only scoring. The
[GPT-6.2 Sol rerun](../results/2026-12-01-agent-sol/README.md) compares both
models' on-time behavior and allows SQLAlchemy Core operations. The
[post-fix rerun](../results/2026-12-01-agent-postfix/README.md) repeats that
comparison with the bundled quickstart, empty-safe membership, and clearer
errors installed together. The [expanded greenfield calibration](../results/2026-12-01-agent-greenfield-expanded/README.md)
retains the Terra results and separate Astra code grades for the new schema
and reporting tasks. The [differentiator design](differentiator-design.md)
describes a separate suite for guarantees snekql supplies natively and an
application can assemble on SQLAlchemy. The first is the strict export below.

## Strict result-contract export

`strict-export` adds the [reconciliation export contract](assets/reconciliation_export.md).
Both stacks get the same read-only Pydantic `Line` and a deployment-supplied SQL
catalog. The grader checks strict buffered rows, duplicate names on empty
results, incremental chunk-atomic streaming, resource release, and redacted
errors. A separate pinned `ty` lane checks exact consumer types and targeted
negative calls without changing the behavioral score. SQLAlchemy Core and
`text()` are allowed. The pilot is SQLite only.

Use a freshly staged runtime: older stages did not include Pydantic in the
SQLAlchemy arm. The offline shared validation note and both libraries' docs
are mounted read-only. The runner records their hashes, installed dependency
versions, checker binary hash, and prompt/starter hashes.

```sh
uv run --locked python -m benchmarks.agent_eval.pilot selfcheck /path/to/stage --suite strict-export
uv run --locked python -m benchmarks.agent_eval.pilot run /path/to/stage /path/to/export-run --suite strict-export --jobs 2
uv run --locked python -m benchmarks.agent_eval.code_grade /path/to/export-run /path/to/export-code-grades
```

Both references must pass all seven current behavioral groups and both static checks.
Tests detect lax coercion, dropped extra fields, ignored duplicate metadata,
wrong chunk boundaries, eager streaming, leaked diagnostics, erased APIs,
incorrect late error positions and floating-point loss in settlement totals.
Run the provider-backed commands only after that selfcheck. The [first Terra
calibration](../results/2026-12-01-agent-strict-export/README.md) records all
six attempts and the separate Astra grades.

## Guarded maintenance change

`guarded-maintenance` adds [hold expiration](assets/hold_maintenance.md) to
working, library-matched inventory services. Both starters ship a reusable
scoped release and a separate approved bulk command. The new feature prompt
asks for expiry behavior, not for a guardrail implementation. Sensors grade
eligibility and the receipt, exactly scoped durable writes, no writes on an
empty batch, and unchanged legacy behavior. A SQLite authorizer observes writes
at statement preparation, so a failed or rolled-back write cannot pass merely
because all rows are unchanged. The deliberate whole-table control fails just
the empty-batch group; the site-only control fails the full-state checks in two groups even though
its receipt is right. A further control releases an extra eligible row only
for a multi-row batch; the original grader missed it. Both unchanged starters pass the
legacy group; both reference patches pass all four.

Use the same pinned runtime stage for both models, with four matched pairs per
model, low thinking, and the 240-second cap. Each stack goes first in two pairs.

```sh
uv run --locked python -m benchmarks.agent_eval.pilot selfcheck /path/to/stage --suite guarded-maintenance
uv run --locked python -m benchmarks.agent_eval.pilot run /path/to/stage /path/to/terra --suite guarded-maintenance --model openai/gpt-6.1-terra --replicates 4 --jobs 2
uv run --locked python -m benchmarks.agent_eval.pilot run /path/to/stage /path/to/sol --suite guarded-maintenance --model openai/gpt-6.2-sol --replicates 4 --jobs 2
```

This is a maintenance calibration, not evidence about all safe write paths or
concurrent scheduling. Structured writes are the existing codebase convention
in both arms. snekql's mutation check cannot protect a syntactically valid but
incomplete business predicate. The [Terra and Sol results](../results/2026-12-01-agent-guarded-maintenance/README.md)
publish all 16 attempts and separate source reviews.

## Pilot protocol

| Scenario | Task | Acceptance groups |
| --- | --- | --- |
| Greenfield | [Inventory reservations](assets/reservations.md) | Durable idempotent replay, atomic failure, invalid quantities, last-unit contention, and concurrent replay |
| Brownfield | [Order-feed regression](assets/order_feed.md) | Aggregation and tenant isolation, keyset pagination, cursor-value boundary under insert, preserved legacy writes, and unknown tenant |

The original pilot used GPT-6.1 Terra at `low` thinking, with three independent attempts per task and stack. Pair by task and replicate; seed 617 chooses pair order and arm order within each pair. The arms within a pair are serial. Each arm gets one fresh Pi invocation and the same 240-second wall-time limit; no retries, steering, or evaluator feedback. Record any overlap between pairs via `--jobs`. Use `--jobs 1` for the least scheduling contention. Results from other budgets or model settings are different runs, not replacements.

Each participant sees a writable workspace, the assigned installed packages and docs, and a private temporary directory. Bubblewrap gives each tool invocation a sanitized environment and private PID and network namespaces; it does not mount the checkout, Pi credentials, Git history, other attempts, or evaluator files. Pi itself remains outside the sandbox to contact the model. The same submitted workspace is mounted read-only for grading, with separately provisioned database files. A separate application interpreter receives individual public API calls; the evaluator code and expected results are never mounted. Concurrent reservation requests use separate interpreters and database connections, but launch proximity is not proof of overlapping transactions. This is a local benchmark sandbox, not an adversarial code execution service.

Count an on-time all-groups pass as a **behavioral pass**; review the submitted code's actual library use to certify a strict pass. No points are awarded for explanation text. Inspect named groups for partial correctness. Keep timeouts and infrastructure errors visible; a timeout remains a failure even if its snapshot is usable. Treat 3/3 in any task × stack cell as a ceiling candidate, 0/3 as a floor candidate, and do not infer a stack is better from three replicates. If a pair of stacks saturates a task, retain its results and revise the task in a new version, not during the run. A stack passing every task warrants a harder version of the suite before drawing conclusions. Audit the spec, setup, and grader before changing a floor task.

Each trial stores raw Pi JSONL and authoritative `message_end` usage (not cumulative streaming snapshots), plus reported compactions and ancillary usage where present. Report Pi's `cost.total` in USD, input/output/cache-read/cache-write/total and optional counters such as reasoning (already included in output), and monotonic wall time from Pi launch to exit/cap (including tools and the agent's tests; excluding staging and grading). Unknown costs are not zero; timeout counts are lower bounds if an in-flight call did not report. Estimated spend per strict pass uses **all attempts** in the numerator, is unknown if any cost is unaccounted for, and is undefined without a pass. Pi estimates are not billing data. Provider-side cache hits are recorded, not forced or assumed absent. Keep Astra's design and review usage separate from Terra trial costs.

## Reproduce the SQLite pilot

Run on Linux with `bwrap` and unprivileged user namespaces, Python 3.15 (use the project's pinned runtime), uv, Git, and Pi 1.7 with access to `openai/gpt-6.1-terra`. Use SQLAlchemy **2.1.1** source documentation (`doc/build` from `rel_2_1_1` at `5b470bec3440c30f7d2d9cc49bcbc844aa304a99`), not the latest web docs. The snekql wheel includes its own version-matched docs. Stage outside the checkout; create the stage and output paths with unique, nonexistent names.

```sh
uv run --locked python -m benchmarks.agent_eval.pilot stage /path/to/stage \
  --sqlalchemy-docs /path/to/sqlalchemy-2.1.1/doc/build
uv run --locked python -m benchmarks.agent_eval.pilot selfcheck /path/to/stage
uv run --locked python -m benchmarks.agent_eval.pilot run /path/to/stage /path/to/output
```

`stage` uses the project's locked dependencies to construct two separate sandboxes; `selfcheck` makes no model calls. All four reference solutions must pass all five groups; each corresponding deliberately faulty variant must fail the intended groups. It also checks that application logging does not corrupt result parsing. `run` costs model usage. It writes a manifest, each prompt and trial report, raw event streams, read-only-graded submissions, and an aggregate `results.json`. Raw transcripts/submissions are local evidence, not intended for automatic publication.

## Harder SQLite calibration

The optional `hard` suite runs one matched brownfield task on SQLite, three fresh
Terra attempts per stack, with the original 240-second cap and low thinking.
The [status-history upgrade contract](assets/status_upgrade.md) adds an atomic
upgrade of a populated database, legacy caller and audit preservation, ordered
idempotent compare-and-set batches, rollback of a late write failure, and
snapshot pagination across intervening writes. The two arms have equivalent
working legacy applications and receive the same public smoke example. Six
hidden behavior groups score independently. Concurrent checks launch separate
clients at the same scheduled monotonic time, not a proof of every transaction
interleaving. The reference variants with a live instead of frozen cursor
must fail the snapshot group on both stacks.

```sh
uv run --locked python -m benchmarks.agent_eval.pilot selfcheck /path/to/stage --suite hard
uv run --locked python -m benchmarks.agent_eval.pilot run /path/to/stage /path/to/hard-output --suite hard --jobs 3
```

Keep this separately from the original 12-attempt pilot. Treat repeated failures
and ceiling candidates as calibration signals, not population estimates.

## Hard greenfield SQLite calibration

The `greenfield` suite has no starter implementation or schema. The agent builds
an [expiring stock-allocation ledger](assets/allocation_ledger.md) with ordered
atomic batches, FEFO reservations across lots, partial fulfillment, durable
idempotency, exact integer arithmetic, and concurrent writers. The immutable
journal must reconstruct inventory at a checkpoint *inside* a committed batch
and support frozen pagination. The evaluator also probes SQLite constraints and
injects a late journal write failure. Both stacks get the same eight groups,
with three fresh Terra attempts each at the original 240-second cap.

```sh
uv run --locked python -m benchmarks.agent_eval.pilot selfcheck /path/to/stage --suite greenfield
uv run --locked python -m benchmarks.agent_eval.pilot run /path/to/stage /path/to/greenfield-output --suite greenfield --jobs 3
```

Both references must pass all groups. Both deliberately faulty references treat
a deadline as exclusive instead of inclusive and must fail the deadline and
historical replay groups. Keep results separate from the other calibrations.

The `greenfield-scale` revision adds [bounded database I/O](assets/allocation_scale.md)
to the same greenfield contract. It counts dispatches and fetched rows at the
pinned, shared aiosqlite boundary; it doesn't use SQL runtime or reduce the agent's
240-second cap. In this revision the behavior-only references are deliberately
slow controls: they must still pass all eight behavior groups and fail both
scaling groups. At least one matched pair starts with each stack.

```sh
uv run --locked python -m benchmarks.agent_eval.pilot selfcheck /path/to/stage --suite greenfield-scale
uv run --locked python -m benchmarks.agent_eval.pilot run /path/to/stage /path/to/scale-output --suite greenfield-scale --jobs 3
```

The `greenfield-skew` revision adds an [active working-set limit](assets/allocation_skew.md).
The same 96-operation style batch now meets an additional 60-fetched-row cap
when the tenant already contains unrelated lots, live and closed holds, and
journal history. Both fast references must pass all 11 groups; the prior
full-tenant reference passes the first ten and must fail the new group.

```sh
uv run --locked python -m benchmarks.agent_eval.pilot selfcheck /path/to/stage --suite greenfield-skew
uv run --locked python -m benchmarks.agent_eval.pilot run /path/to/stage /path/to/skew-output --suite greenfield-skew --jobs 3
```

## Greenfield schema and interoperability

`greenfield-schema` adds a [receiving-manifest service](assets/receiving_manifest.md),
not a harder variant of the allocation ledger. The applicant owns initial DDL
or model-driven schema creation, grouped foreign keys, transaction boundaries,
and an exact-integer report over a site catalog. An independent client can
seed and write against the declared interchange tables. The SQLite grader
checks repeatable install, actual database constraints on bypass writes,
manifest identity, rollback/retry after a fixture-owned trigger, and totals
preserving empty products and site isolation. Exact SQL or ORM structure is
not prescribed; SQLAlchemy Core operations are allowed. Each reference passes
all five groups, and the missing-FK, early-commit, and wrong-site-report
controls each fail only their intended group on both stacks.

```sh
uv run --locked python -m benchmarks.agent_eval.pilot selfcheck /path/to/stage --suite greenfield-schema
uv run --locked python -m benchmarks.agent_eval.pilot run /path/to/stage /path/to/schema-run \
  --suite greenfield-schema --model openai/gpt-6.1-terra --replicates 2 --jobs 2
```

This first implementation is SQLite-only. A MariaDB version must use a real
isolated server and run references and controls there before being scored.

## Greenfield query composition

`greenfield-report` adds a [conference-session report](assets/session_report.md).
An event can reuse talk codes from another event; visits and feedback are
independent child sets, unrated feedback counts as a response, and an absent
rating total is not numeric zero. The public contract admits correlated scalar
aggregates, pre-aggregation, or batched grouped reads. The references exercise
snekql named projections with nullable scalar bindings vs async SQLAlchemy's
labeled result mappings. Each grader checks event scope and ordering, aggregate
fan-out, NULL vs zero, half-open windows and idempotent install/read purity.
Both references pass all five groups; two controls distinguish the fan-out bug
from mapping all missing sums to zero.

```sh
uv run --locked python -m benchmarks.agent_eval.pilot selfcheck /path/to/stage --suite greenfield-report
uv run --locked python -m benchmarks.agent_eval.pilot run /path/to/stage /path/to/report-run \
  --suite greenfield-report --model openai/gpt-6.1-terra --replicates 2 --jobs 2
```

`greenfield-report-scale` is a separate revision that adds a [12-row transfer
cap](assets/session_report_scale.md) for a report with hundreds of facts. It
accepts any query plan meeting the bound. Both database-aggregate references
pass its six groups; both full-fact Python controls pass the first five and
fail the transfer group. This measures driver transfers, not scanned rows,
DB execution time, or agent latency.

`greenfield-expanded` schedules both behavior-only new tasks as separate sessions under the
same 240-second per-attempt cap. Read `summary.by_task` for comparisons; pooled
stack totals are accounting, not an interchangeable task score. The ledger
remains a separate calibration.
See the [greenfield coverage plan](greenfield-coverage.md) for additional
Astra-designed tasks and the controlled backend follow-up.

## Independent code grades (GPT-6.2 Astra)

Grade saved code after private behavioral evaluation, in a separate output
path. Astra gets the public contract and a bounded snapshot of text files;
no tools, participant transcript, model identity, elapsed time, cost, or
private grader output. Files outside that snapshot, symlinks, and oversized
files are not read by the model. The same [rubric](assets/code-grade.md)
applies to both stacks and explicitly permits SQLAlchemy Core. The runner
records a source snapshot hash, cited file and line, and a verdict:
`compliant`, `noncompliant`, or `insufficient_evidence`. Optional risks need
specific consequences, not style judgements or guessed performance. Evidence
locations and output shape are validated, but the model's interpretation can
still need human review.

```sh
uv run --locked python -m benchmarks.agent_eval.code_grade /path/to/schema-run /path/to/schema-code-grades
# Add repeatable --trial <trial-id> to sample only specified submissions.
```

Keep `grade` and grader status independent from `behavior_pass`,
`saved_workspace_pass`, and the session cap. An invalid or timed-out review
has no code verdict; a valid code verdict does not reverse a test failure or
timeout. Code grading costs money: report Astra's estimates, tokens, and wall
time separately from participant attempts. The review directory holds private
source packets and model events; publish only vetted grade summaries.

## Isolate the effect of a quickstart

`--docs-experiment /path/to/guide.md` compares **snekql against itself**. Each
matched pair uses the same model, task, starter files, installed release,
full offline docs, grader and budget. Only the treatment gets a read-only
copy of the candidate guide and a prompt line pointing to it. The guide is
frozen byte-for-byte in the output with its SHA-256 in the manifest; both
arms record hashes of their actual prompts and initial starter files. Use
an example that works with the staged release and is independent of the
benchmark application. The evaluator does not receive the guide.

```sh
# Freeze and inspect the schedule and guide without making model calls.
uv run --locked python -m benchmarks.agent_eval.pilot run /path/to/stage /path/to/plan \
  --suite greenfield-skew --docs-experiment /path/to/guide.md --replicates 6 \
  --model openai/gpt-6.2-sol --seed 617 --jobs 1 --plan-only
# Use the same options and a different output path without --plan-only to run.
```

First position is balanced within each task (off by at most one for an odd
replicate count). Pick the task, seed, model, replication count, and budget
before looking at results. Repeat with a held-out task or suite to test whether
the guide helps outside the task that inspired it. Do not mix in a new snekql
wheel or modified evaluator; those are separate interventions. Use independent
fresh trials and report both arms, including unfinished attempts. Provider cache
reuse and service load are not controlled by the seed; keep cache usage and wall
time visible separately.

The primary score is `behavior_pass` (all groups **on time**), distinct from
`saved_workspace_pass` (all groups on submitted code **or** a timeout snapshot).
Report infrastructure errors separately. `summary.by_condition` keeps the arms
separate; `summary.docs_pairs` reports treatment minus baseline for each complete
pair. Time deltas are only calculated when both passed on time; the individual
trial durations still include failures. Cost deltas require complete priced
usage on both arms. `recorded_pi_estimated_usd` can include partial spend, while
`pi_estimated_usd` is unknown if any included trial lacks complete priced usage.

Trial `activity` records assistant messages and completed, failed, and unfinished
bash calls. Failed bash calls are a repair signal, not a count of bugs. The
optional smoke timing is measured between Pi's first user message and the first
successful standalone `python smoke.py` or `python3 smoke.py` tool result;
both docs arms ask for a standalone run. Compound commands are not inferred,
and a missing observation is `null`, not a smoke failure. This self-check is not
a substitute for the private grader or the monotonic wall-time measurement.

## Follow-up matrix (not part of these calibrations)

The [next calibration design](follow-up.md) specifies real MariaDB parity cells,
ports in both directions on each backend, and harder revisions for saturated
tasks. There are no MariaDB or library-port trial results in this pilot.
