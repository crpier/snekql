# snekql benchmarks

Standalone benchmarks, kept separate from the `snektest` unit suite.
Existing benchmark families:

- **Application evolution** ([branch library](evolution/README.md)): replay
  an overdue report, a rolling schema upgrade and return scans on real SQLite
  files. Compare typed snekql and async SQLAlchemy implementations against the
  same expected results and stored data. No model calls or timing measurements.

- **Coding-agent outcomes** ([pilot protocol](agent_eval/README.md)): independent
  evaluation of changes agents make using snekql or async SQLAlchemy ORM, with
  Pi-estimated USD, tokens, and elapsed time. This is not a runtime benchmark.

- **Database correctness** ([dispatch desk](dispatch/README.md)): replay
  nullable filters and cursors, composite joins, ranking and failed lease
  creation on SQLite. Compare ordered answers and committed data against
  examples inspired by five upstream fixes. No timing or model calls.

- **Concurrency** (`benchmarks.run`): runtime behavior under concurrent async
  load — pool fairness, event-loop stalls, throughput/latency across pool sizes
  and workload mixes ([issue #66](https://github.com/crpier/snekql/issues/66)).
- **Construction** (`benchmarks.construction`): the pure-CPU cost of the
  immutable Query Builder, with no I/O. See
  [Query construction throughput](#query-construction-throughput) below. The
  [SELECT metadata measurements](select-metadata-481.md) cover construction-local
  reuse of whole-model namespace checks.

A new [comparative runtime command](comparison.md) measures equivalent validated
work across raw drivers, snekql and SQLAlchemy Core. It covers buffered point
reads, bounded streaming, indexed joins and verified bulk writes on both
backends, including shared-capacity contention, heartbeat diagnostics and
separate pool/memory profiles. See its measurement-scope limitations before
comparing numbers. The [current baseline](current-baseline-2026-10-26.md) and
[historical baseline](findings.md) publish individual trial
reports and noise-aware regression guidance. The [projection-decoding optimization](projection-decoding-479.md)
records the before/after measurements for #479.

## Running

```bash
# Everything available (SQLite + MariaDB if the binaries are installed)
uv run python -m benchmarks.run

# One backend, longer run, more seeded rows for the point-read/write/mixed
# workloads (`--rows`); the large-select probe is sized separately
# (`--large-select-rows`)
uv run python -m benchmarks.run --backend sqlite --duration 5 --rows 20000 \
    --large-select-rows 50000

# Tune the sweep
uv run python -m benchmarks.run --pool-sizes 1 4 16 --worker-counts 1 8 32
```

MariaDB scenarios spin up a throwaway server via the project's
`TemporaryMariaDBServer` helper; they are skipped (with a message) when the
MariaDB binaries are not installed. No external server or credentials are
needed.

Per-scenario database setup is handled by snektest fixtures
(`benchmarks/_fixtures.py`): a fixture handle doubles as an async context
manager, so the driver consumes it standalone with `async with` — no snektest
runner — while getting connect → migrate → seed setup and deterministic
teardown for free. The benchmarks themselves stay plain scripts (they emit
measurements, not pass/fail verdicts); only the setup half is on fixtures.

## What is measured

Each scenario runs `--workers` async tasks that repeatedly open a transaction
and run one operation for `--duration` seconds, while a 5 ms heartbeat task
records event-loop wake-up lateness. Reported per scenario:

- **throughput** — completed operations per second.
- **latency** — per-operation wall time (transaction acquire + execute), p50 /
  p99 / max in milliseconds. `max` captures starvation.
- **fairness** — Jain's index over per-worker completed-op counts. `1.0` means
  every worker got an equal share; values toward `1/workers` mean one worker
  monopolized the pool. The per-worker `min..max` op spread is printed too.
- **loop stall** — worst heartbeat lateness; a large value means a synchronous
  stretch (typically row materialization) blocked the event loop.

For focused codec measurements, the [temporal-classification optimization](temporal-classification-480.md)
records isolated encoding and verified-bulk results for #480.

## Historical findings, June 2026

These results predate current runtime hardening. They are historical evidence,
not current comparative measurements or universal pool-size recommendations.

### 1. SQLite pool fairness, historical fix

Before the fix, the SQLite pool used `condition.notify_all()` with no ordering,
so a task that released a connection could immediately re-acquire it ahead of
tasks already waiting (barging). Under `pool_size=1, workers=8` one worker
completed **2711** operations while another completed **1**, with a **~1 s** max
acquire latency (Jain ≈ 0.13).

The pool now serves waiters first-in-first-out (a ticket queue gates
acquisition). Same workload after the fix: per-worker spread **1167..1168**, max
latency **6 ms**, Jain **1.00**, with throughput unchanged. See
`tests/sqlite/test_pool_fairness.py`.

### 2. MariaDB pool fairness, superseded finding

The historical MariaDB runtime delegated admission to the underlying `aiomysql`
pool, which exhibited the same starvation when `workers > pool_size`: `pool=1, workers=32` reached
Jain **0.03** (one worker did 14848 ops, another did 1) with max latency equal
to the whole run. Current snekql places `FairAdmissionGate` before native pool
checkout. The wrapper-level admission queue is implemented; this is no longer an
open starvation finding. Rerun against the current revision before drawing
performance conclusions.

### 3. Cooperative `fetch_all` materialization, historical fix

`Transaction.fetch_all` materializes and validates every row synchronously after
`fetchall()`. Before the fix, selecting 20000 rows produced a **57 ms** (SQLite)
/ **115 ms** (MariaDB) event-loop stall — long enough to delay every other task
on the loop.

The materialization loop now awaits an `anyio` checkpoint every
`FETCH_ALL_YIELD_INTERVAL` (1000) rows, capping any single uninterrupted run.
The `large-select` scenario (20000-row `fetch_all`, 4 workers) over the SQLite
backend, before vs after:

| | max loop stall | p99 loop stall | throughput |
|---|---|---|---|
| baseline (`origin/main`) | 63.3 ms | 57.7 ms | 8.0 ops/s |
| cooperative yield | 11.9 ms | 9.2 ms | 8.0 ops/s |

~5x stall reduction with no measurable throughput cost. The driver `fetchall()`
itself is awaited (aiosqlite offloads to a thread, aiomysql awaits the buffered
read), so the synchronous Python-level materialization the checkpoint breaks up
is the stall this targets. `fetch_chunks(...)` still streams server-side and
keeps stalls negligible without buffering the whole result; it remains the
recommended path for large or unbounded reads. Reproduce with
`uv run python -m benchmarks.run --backend sqlite`. See issue #187.

## Pool-size guidance for async services

From the sweep (read-mostly point queries, one event loop):

- **Throughput scales with pool size only up to real parallelism.** SQLite
  serializes writes regardless of pool size; extra connections mainly help
  overlap read latency. MariaDB read throughput plateaus around a small pool
  (≈4–16) because the bottleneck becomes per-query round-trips, not connections.
- **Size the pool to expected concurrent in-flight transactions, not to total
  task count.** A pool far smaller than the worker count still completes all
  work fairly (post-fix), just with higher queueing latency.
- **Measure the current runtime:** sweep pool sizes and worker counts using the
  command above. The old recommendation to keep MariaDB pool size at least as
  large as peak task count was a starvation workaround, not capacity guidance;
  current fair admission no longer needs that workaround.
- **`acquire_timeout` is a backpressure control,** not a tuning knob: set it to
  the longest a request may reasonably wait for a connection, so overload
  surfaces as `PoolTimeoutError` instead of unbounded latency.
- **Use `fetch_chunks` for large reads** to avoid event-loop stalls; reserve
  `fetch_all` for bounded result sets.

## Query construction throughput

The [logical-annotation measurements](logical-annotations-481.md) cover repeated
type resolution in ordering, range predicates and numeric expressions.

`benchmarks.construction` measures how fast `select(...).where(...).limit(...)`
chains (and insert/update builds) turn into immutable query state — no database,
no async. It reports a throughput distribution over repeated trials and
per-query retained memory.

```bash
uv run python -m benchmarks.construction
```

Each workload is timed over 15 trials of 50 000 builds (after a 5 000-build
warmup), with the GC disabled inside each timed trial so a background collection
cannot land mid-sample. Reported per workload: median and mean builds/second,
the coefficient of variation (stdev / mean) across trials, and mean retained
bytes per built query (`tracemalloc` snapshot diff with every query held alive).

The [pagination-validation measurements](pagination-validation-481.md) cover
strict integer argument handling, including keyword/subtype and execution controls.

[Combined construction measurements](combined-construction-481.md) establish the
merged baseline; [column protocol dispatch](column-protocols-494.md) measures the
next compilation optimization, with execution controls and a SQLite follow-up.

### Variance

Within-run variance is small (CV typically < 1%). The larger source of noise is
**cross-run drift** from CPU frequency scaling / thermals: back-to-back full runs
of the same code can differ by ~5%, more than the within-run CV. So before/after
comparisons interleave the two builds (A/B/A) on the same machine state rather
than comparing one run to one run; the A runs must bracket the B run for a delta
to be real. Pin a core and disable turbo for the steadiest numbers.

### Finding: concrete-type checks before structural protocol checks

Profiling construction showed two dominant costs: `dataclasses.replace` on every
immutable builder transition, and `isinstance` against the `@runtime_checkable`
`SqlCompilable` / `DialectSelectable` protocols (each such check walks the
operand's attributes via `inspect.getattr_static`). The dialect-expression
protocols are a niche extension point (e.g. MariaDB JSON operators); the
overwhelmingly common operand is a plain `Attr` column, yet the hot construction
paths (`require_selectable`, `selectable_owner_model`,
`ensure_predicate_targets_models`) reached the expensive protocol check before
falling through to the column case.

Testing the concrete `Attr` (and `Aggregate` / `Scalar`) types *before* the
structural protocol check removes that cost for the common path. The reordering
is semantics-preserving: `Attr`/`Aggregate`/`Scalar` are disjoint from the
protocol-only dialect leaves, so every value still selects the same branch (the
full `snektest` suite passes unchanged, and per-query retained memory is
identical — the same state objects are built).

Before (`origin/main`) vs after, median builds/second (interleaved A/B/A, SQLite
models, Linux), with per-query bytes unchanged:

| workload | baseline | optimized | change | bytes/query |
|---|---|---|---|---|
| point_read (`select.where.limit`) | 102,827 | 141,367 | **+37%** | 530 |
| filtered (2×where + order_by + limit/offset) | 40,686 | 65,701 | **+62%** | 803 |
| projection (`select(col,col).where.limit`) | 56,595 | 111,008 | **+97%** | 515 |
| update (`set.where`) | 151,157 | 237,157 | **+57%** | 529 |
| insert (no protocol checks) | 260,119 | 263,160 | +1% (noise) | 441 |

`insert` builds touch no selectable/predicate scope check, so they are the
control: unchanged within noise, confirming the gain comes from the reordered
checks rather than run drift. `dataclasses.replace` remains the next bottleneck
to target.

The [immutable query-construction measurements](query-construction-481.md) cover
#481’s state-copy optimization, including the retained-intermediate memory tradeoff.

[Buffered SQLite worker dispatch](sqlite-buffered-496.md) measures the local
cleanup-safe driver adapter, including final-version controls, wide reads,
retained memory, and a longer repeat of an initially unfavorable scenario.

[Ordered model-row materialization](model-materialization-498.md) measures avoiding
per-row metadata lookup and mapping reconstruction, while retaining validation
and descriptor assignment, with wide-read and single-row controls.

[Derived-output decoder resolution](derived-decoders-500.md) measures resolving
built-in CTE wire-source chains once per execution, with flat/nested CTE reads,
ordinary projection controls, memory samples and preserved validation policies.

[Whole-source joined CTE decoding](joined-derived-502.md) measures execution-local
named-source decoders while preserving physical-model assignment and joined-row
presence witnesses, with wide/point controls and longer single-row follow-ups.

[Scalar-subquery decoder resolution](scalar-decoders-504.md) measures execution-local
source decoding while preserving scalar NULLs and validation, including initial
and final measurements, guard-order refinement and longer single-row controls.

[Ordinary MIN/MAX decoder resolution](extrema-decoders-506.md) measures grouped
extrema with preserved source-policy semantics, including unfavorable single-row
controls, CPU-affinity/reversed-order follow-ups, and separate memory/profiles.

[Ordinary SUM normalization](sum-decoders-508.md) measures execution-local numeric
policy resolution with SQLite/MariaDB contract tests, grouped numeric workloads,
and forward/reverse/pinned single-row controls with CPU-time accounting.

[Fixed COUNT/AVG decoders](fixed-aggregates-510.md) measures stateless numeric
decoder resolution, with native backend contract tests, wide grouped reads,
and retained unfavorable single-row results alongside matched control repeats.

[Derived SUM provenance decoding](derived-sum-512.md) measures binding the existing
numeric provenance path while retaining its per-value gate, with native backend
contracts, grouped reads, memory/profiles and unfavorable point-read controls.

[Resolved numeric classification](numeric-classification-514.md) retains derived
SUM's per-value gates while avoiding repeated annotation analysis, with rejected
initial layout costs, revised declaration memory, controls and reproducible data.

[Derived MIN/MAX decoding](derived-extrema-516.md) resolves retained projection
policies per execution, with clean-revision measurements, adverse one-row controls,
matched repeats, retained-output memory and reproducible scripts.

[Built-in value-expression decoding](value-expressions-518.md) binds native-domain
decoders per execution, with ordinary/extrema controls, adverse point-read results,
NULL-context regressions, output memory and reproducible scripts.

[Native integer literal decoding](literal-decoders-520.md) binds the retained
per-value policy per execution, with UNION/recursive regressions, unchanged output
retention, adverse repeated pinned controls and reproducible scripts.

[Whole-model RETURNING decoding](model-returning-522.md) reuses ordered decoding
with batch-local metadata, preserving descriptors/validation and publishing
SQLite UPDATE results, memory, mixed read controls and reproduction scripts.

[Single-field SELECT materialization](single-field-524.md) avoids projection
iteration while retaining collection/scalar/named shapes, with SQLite throughput,
unchanged retention, adverse one-row controls and reproduction scripts.

[Single-field RETURNING materialization](single-returning-526.md) selects direct
single-value decoding per batch, with SQLite UPDATE evidence, unchanged retention,
adverse point/control results and reproduction scripts.

[Inherited runtime column access](descriptor-access-528.md) removes typing-only
getter delegation, separating loaded-value access gains from mixed database
results, with static-contract tests and reproduction scripts.

[Joined span endpoint investigation](joined-spans-530.md) records a **shelved**
candidate: removed width calls, modest LEFT-join gains, mixed other throughput,
point-read declines and added plan memory. No production change proposed.

[Guarded multi-field iteration](multi-field-532.md) measures explicit SELECT and
RETURNING projections: repeated wide tuple gains, variable named results,
unchanged output retention and mixed point controls. StopIteration behavior and
all per-field/final contracts retained; no general point/backend gain claim.
