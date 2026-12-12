# Checkpoint 5 — valid SQL, incompatible Python rows

The prior pilot is frozen at `4b9c84cb0809d524af03dd1ec8c4358253c803b2`. This is a separate public diagnostic challenge about a scan-reading application's **named raw Python row contract**, not an application query-writing contest or a SQL parser. It draws on the earlier [Airflow deployed-nullability case](README.md#sourced-inventory-and-independent-contracts) and the [Superset empty-result metadata and MLflow absent-value cases](UPSTREAM_AUDIT.md). The fixtures are synthetic, not replays of upstream data or tests.

## Artifacts and scoring

| Path | Purpose |
| --- | --- |
| [`checkpoint5_inputs.json`](checkpoint5_inputs.json) | Standalone input: pinned engine/driver domain, DDL and deployment migration, 11 case IDs with complete SELECTs, integer bind domains, exact type sets keyed by label, and requested explanation fields. No fixtures or answers. |
| [`checkpoint5_fixtures.json`](checkpoint5_fixtures.json) | Concrete `sample`, `edge`, and `empty` states, with inserts before or after migration. |
| [`checkpoint5_key.json`](checkpoint5_key.json) | Independent diagnostic key per engine, with named witness coordinates for contradictions. |
| [`checkpoint5.py`](checkpoint5.py) and [`replay_checkpoint5.py`](replay_checkpoint5.py) | Real row/metadata replay and evidence checks. `grade_diagnostics(backend, submitted)` scores a separate mapping of case IDs to `Diagnostic(status, reason, field)` without running a submitted checker. |
| [`tests/experimental/test_benchmark_lab_644_checkpoint5.py`](../../tests/experimental/test_benchmark_lab_644_checkpoint5.py) | Tests of observed rows, proof scope, exact grades, and false-positive controls. |

A **guaranteed** answer is a deductive claim over the declared deployment, writer domain, bind tuples, and pinned decoders. In particular SQLite's declared `INT` affinity does **not** by itself guarantee an integer result; the writer's storage-class premise is part of the proof. A **counterexample** is an admissible fixture/bind pair whose returned label or exact value type contradicts the contract. **Sample only** says the exercised rows agree within an observation-only request; it makes no universal claim. `q11` sets that explicit evidence scope for a window query. This is not a claim that window queries are invalid or cannot be proved by some other tool with stronger evidence.

Score all three fields (`status`, `reason`, `field`) exactly, with no passing grade for blanket rejection. Cases ask for a particular explanation label, so no search for synonymous diagnostic text is needed. The key was written independently of the replayer and is justified below; `check_evidence` checks its witnesses and detects unexpected counterexamples, but it does not infer a guarantee from clean probes. The reference diagnostic submissions in the tests are literal judgments, not copies loaded from the key. Even with the reasons and fields otherwise correct, a control that changes every status to `counterexample` fails seven SQLite cases and six MariaDB cases. Confusing the field, misidentifying the reason, carrying the SQLite sum diagnosis to MariaDB, or promoting the window sample to `guaranteed` also fails.

## Why the expected diagnoses differ

| Case | Expected status and focus | Reason or live witness |
| --- | --- | --- |
| `q01` | Guaranteed · `token` | Direct, non-null integer projections in deployment 1; aliases supply exact names. Reversing the declaration's key order does not change the diagnosis. |
| `q02` | Counterexample · `token` | The same valid SELECT and old declaration on deployment 2 return `(11, '7')` instead of `(11, 7)`. The real migration rebuilds the column as text, preserves the names, and admits new text tokens. |
| `q03` | Guaranteed · `token` | Deployment 2's non-null text projection fits the updated declaration. Do not condemn the valid SQL itself. |
| `q04` | Counterexample · `scan_id` | The projection announces `scan_key` even with zero rows. The primary finding is the client's missing required name, not a row-type failure. |
| `q05` | Guaranteed · `note` | With bind `(1,)`, the right disjunct is false, so `memo IS NOT NULL` excludes all nulls and surviving values are text. |
| `q06` | Counterexample · `note` | Same SQL and declaration, broader bind set. The `edge` fixture at bind `(0,)` returns `(33, None)`. The good sample at `(0,)` and the edge result at `(1,)` cannot justify the wider claim. |
| `q07` | Counterexample · `scan_key` | Outer-join null extension yields `(3, None)` at the unmatched stop even though the child primary key is `NOT NULL`. The FK constrains children, not existence of a child per parent. |
| `q08` | Guaranteed · `scan_key` | The same join is valid for an `int`-or-`None` child contract. Rejecting all outer joins would miss this valid alternative. |
| `q09` | SQLite: guaranteed; MariaDB: counterexample · `total` | Empty aggregates emit no row because of `HAVING COUNT(*) > 0`. Under the bounded integer domain, SQLite returns an exact `int` with no overflow. MariaDB returns Python `Decimal('6')` for the nonempty witness; equality to `6` does not satisfy the exact type contract. |
| `q10` | Guaranteed on both · `total` | Native integer casts preserve this domain's bounded sum (at most 1,000,000) and return Python `int` on both pinned clients. Empty aggregates still emit no row. |
| `q11` | Sample only · `ordinal` | The observation-scope window SELECT plans and returns `((11, 1), (22, 1))` on the sample. Success is not upgraded into a universal guarantee. |

The fixture adapter uses the existing disposable lab and narrow native cursor access to capture `description` and uncoerced values. Every probe first successfully ran `EXPLAIN` and then ran the original SELECT with its native bind tuple. This is observed planning/execution with the pinned client, not a claim about server-side prepared-statement mode. The replay emits labels even when empty, and tags `Decimal` in the evidence JSON instead of turning it into an integer. It never parses SQL. It only executes the checked-in trusted queries and fixture statements.

Finite tests can refute a universal row claim but cannot establish it by sampling. The domain excludes other engine versions, decoders, out-of-domain storage, data coercion by downstream models, dynamic SQL, and arbitrary concurrency. The row contract says nothing about whether an otherwise well-typed query returns the application's intended population. A safe unsupported result outside this task is a limitation of proof, not evidence that the SQL or row contract is defective. No static checker, participant, or blind system was evaluated.

## Red → green and reproduction

1. The real-row acceptance test was red before the native replay existed, then passed with unchanged labels and the `int`→`str` migration witness on both engines.
2. The named-contract test was red before row checking existed, then passed for the typed aliases, bind-scope and outer-join witnesses, empty metadata mismatch, and raw/cast aggregate alternatives.
3. The witness test was red before independent evidence validation existed. It now verifies the declared witnesses and fails the affected case when an actual good sample is substituted for its counterexample.
4. The grading and CLI tests were red before their public entry points existed, then passed with independent judgments, exact reason/field diagnostics, reject-all and overclaim controls, and separate JSON grades and observations.

Use the [private scratch and offline setup](README.md#reproduce-offline), then run from the repository root:

```sh
PYTHON_CONTEXT_AWARE_WARNINGS=1 uv run --offline --frozen \
  python -m research.benchmark_lab_644.replay_checkpoint5 --backend sqlite
flock /tmp/sq603-maria.lock env PYTHON_CONTEXT_AWARE_WARNINGS=1 \
  uv run --offline --frozen python -m research.benchmark_lab_644.replay_checkpoint5 --backend mariadb
flock /tmp/sq603-maria.lock env PYTHON_CONTEXT_AWARE_WARNINGS=1 \
  uv run --offline --frozen snektest tests/experimental/test_benchmark_lab_644.py \
    tests/experimental/test_benchmark_lab_644_checkpoint3.py tests/experimental/test_benchmark_lab_644_round4.py \
    tests/experimental/test_benchmark_lab_644_checkpoint5.py
uv run --offline --frozen ty check
uv run --offline --frozen ruff check .
uv run --offline --frozen ruff format --check .
git diff --check
```

Both engines matched the evidence expected for **11 cases across 36 executed probes each**. The independent key specifies six guarantees, four counterexamples and one sample-only result on SQLite; five guarantees, five counterexamples and one sample-only result on MariaDB. The three earlier offline replays also matched on both engines without edits. All **61 focused tests** passed, including 10 from this checkpoint. Repository-wide `ty`, Ruff lint and unrestricted format, and diff checks passed.
