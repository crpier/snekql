# Candidate Laboratory #643

## Agreed test seams (recorded before the first test)

- **Imported typed consumers:** `ty` checks imported candidate interfaces and ordinary Python results. This does not certify data, SQL, or database state.
- **Compilation/schema:** observe emitted SQL, separate bindings, and diagnostics with their evidence limits. This does not execute queries or certify rows.
- **Real async transactions (SQLite and MariaDB):** observe reads, writes, rollback, and cleanup through candidate calls. This does not establish a static guarantee.

## Application slice

A site-scoped visit queue joins an optional reviewer. Both primary keys are site-relative; a wrong join can match a reviewer from a different site. A priority change must constrain **both** site and visit. The fixture has two sites with the same IDs, distinct reviewer names, visits without reviewers, nullable priorities, and a database `CHECK (priority >= 0)`.

Each author accepts `QueueFilter` and `PriorityChange` and returns the same ordinary `VisitSummary(visit_id: int, reviewer: str | None)` on the typed route. `reviewer=None` does not distinguish a missing joined row from a present legacy row with a NULL name. The status filter is omitted on Python `None`. For priorities, `None` means omit, `()` means match nothing, and a tuple containing `None` explicitly adds `IS NULL`, not a null binding in `IN`. Sorting is a two-choice allowlist. Parameters remain separate from SQL on both dialects.

```python
from research.candidate_lab_643 import builder, explicit_sql, template_sql
from research.candidate_lab_643.core import Dialect
from research.candidate_lab_643.filters import Sort
from research.candidate_lab_643.runner import fetch_sqlite
from research.candidate_lab_643.visits import QueueFilter

options = QueueFilter(8, status="queued", priorities=(1, None), sort=Sort.DESC)
# tx is an entered SQLite transaction on the visit fixture.
for author in (builder.queue, template_sql.queue, explicit_sql.queue):
    visits = await fetch_sqlite(tx, author(Dialect.SQLITE, options))
```

## What the prototypes compare

| Authoring seam | Pre-dispatch evidence | What could falsify the design |
| --- | --- | --- |
| **Relational builder** (`builder.py`) | Immutable projection/join/filter operations, checked against a finite declared mapping. A reviewer-side projection is widened under a left join; an update with a missing key part fails compilation. | Extracted helpers or routine joins/CTEs need a large typestate/interface or repeated scope work. A same-shaped composition that drops a filter is a correctness failure. |
| **Checked PEP 750 SQL** (`template_sql.py`) | Matches one realized template to a narrow grammar, checks visible declared columns, validates binding slots, and requires both update key parts. `CheckedSelect.structural` is checked SQL with no Python result contract; `.into_summary()` additionally compares the projection to the Python result expectation and attaches the same decoder as the other candidates. | Routine refactoring or SQL variations fall outside the checked grammar so often that users route around checks. Certifying a different shape than dispatched, treating ordinary strings as SQL syntax, or silently certifying unobserved branches disqualifies it. |
| **Minimal explicit-contract runner** (`explicit_sql.py`) | Native literal SQL and separate bindings. Small composition helpers handle filters. The sample update uses a fixed two-key literal; arbitrary trusted SQL has **no** scope or schema verifier. The CTE example executes on both backends without passing through a checker. | Late column/binding mistakes or substantially weaker repair feedback harm successful task completion enough to outweigh authoring simplicity, or explicit decoders grow into an equally large framework. |

The adapters share the existing snekql transaction and raw structural-fetch machinery, not a query AST. The same record decoder checks actual rows without Pydantic. snekql and its pinned drivers are reused as infrastructure, not an assertion that the prototypes work with arbitrary drivers. The typed test uses stock ty only: no SQL knowledge, plugin, fork, generated types, or static branch analysis.

### Evidence vocabulary and negative controls

- **Checked against a declaration:** builder output and the accepted template grammar support specific scope, binding, projection type and nullability claims *under the declared mapping*. Checked SQL can be used without a Python result check. Neither `Read` nor `Write` is a proof token or an authorization credential; these are trusted application-side execution inputs. No authoring surface proves the caller is allowed to use a given site ID, that rewritten joins encode application intent, or that a declared key is enforced on a live database.
- **Invalid for the requested contract:** the typed routes reject an outer-joined reviewer ID as a non-null `visit_id`, even though the same checked SQL can be structurally fetched. The checked update rejects a missing site guard; this does not mean that SQL is syntactically invalid. Where the template form is recognized, diagnostics identify the offending projection, key guard or hole and give a repair. Spans are zero-based, half-open offsets into assembled template text with each hole occupying one position; there is no mapping back to Python file/line spans across helpers. Builder diagnostics identify the operation or field, not a Python source span.
- **Unknown/unsupported:** the grammar does not understand CTEs, arbitrary expressions, joins or identifier holes, generally formatted SQL, or all possible Python branches. It rejects rather than accepts unverified template forms, discovers nothing about an untaken branch, and does not determine whether an unsupported statement would be valid SQL. The raw route executes the CTE explicitly without implying verification. The builder does not model CTEs. The membership helper only supports bounded positive membership (up to 16 numeric bindings); no `NOT IN`, general AST, or portability claim for collations or SQL coercion.
- **Stale evidence:** there is no live schema witness, catalog verifier or persisted evidence in this prototype, so nothing can be marked current and staleness is not detected. A declaration is not proven history. An independently supplied or future proof would need to name the covered backend, driver/session policy, schema revision, statements and expiry/invalidation rules.
- **Runtime-checked:** all typed fetch routes check actual driver values before returning records. A legacy SQLite `VARCHAR ... NOT NULL` can contain a BLOB in the test fixture: checked SQL without the decoder returns the structural bytes; every typed route rejects them at `result.reviewer` without printing the bytes. Exact row labels are checked on actual rows; a zero-row result does not attest agreement with the Python contract. snekql still checks duplicate labels and structural width. No custom coercion, cardinality operators, streaming or per-row performance claim.

In each native engine and through all three authoring styles, the valid update is visible inside the transaction, then a later invalid priority hits the database CHECK. The error escapes the context; a new transaction sees the original values and can commit a valid update without changing the other site's row. A fresh SQLite connection to the same disposable file works if the transaction adapter discards the connection after a failure. The MariaDB fixture checks Unix socket shutdown and removal of the private data directory. These tests do not establish behavior when a failure is caught inside a transaction, under uncertain commit, or across arbitrary server versions/settings.

## Reproduction

Run from this checkout's root. The test server needs local `mariadbd`, `mariadb-install-db`, and `mariadb`; it uses a private Unix socket, not an existing service. Serialize the test server under the designated lock:

```sh
umask 077
scratch=$(mktemp -d /var/tmp/snekql-643.XXXXXXXX)
mkdir "$scratch/tmp"
export TMPDIR="$scratch/tmp" UV_CACHE_DIR="$scratch/uv-cache"
export UV_PROJECT_ENVIRONMENT="$scratch/venv" RUFF_CACHE_DIR="$scratch/ruff"
export XDG_CACHE_HOME="$scratch/xdg" PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1
export PYTHON_CONTEXT_AWARE_WARNINGS=1 UV_PYTHON_DOWNLOADS=never
uv sync --frozen --python "$(command -v python3.15)" --no-install-project

flock /tmp/sq603-maria.lock env PYTHON_CONTEXT_AWARE_WARNINGS=1 \
  uv run --frozen --no-sync snektest tests/experimental/test_candidate_lab_643.py \
  tests/experimental/test_candidate_lab_643_runtime.py

uv run --frozen --no-sync ty check research/candidate_lab_643 \
  tests/experimental/test_candidate_lab_643*.py
cp research/candidate_lab_643/typing_negative.py.txt "$TMPDIR/candidate_643_negative.py"
# Expected nonzero: two invalid-return-type and two invalid-argument-type diagnostics.
uv run --frozen --no-sync ty check --output-format concise "$TMPDIR/candidate_643_negative.py"
uv run --frozen --no-sync ruff check research/candidate_lab_643 tests/experimental/test_candidate_lab_643*.py
uv run --frozen --no-sync ruff format --check research/candidate_lab_643 tests/experimental/test_candidate_lab_643*.py
```

Reference run: CPython 3.15.0, SQLite 3.53.1 via aiosqlite 0.22.1, disposable MariaDB 13.0.2 via aiomysql 0.3.2 and PyMySQL 1.2.0, snektest 0.16.0, ty 0.0.84, Ruff 0.16.9. The reference run passed 15 snektest cases; the imported positive consumer passed ty and the negative consumer reported the four intended diagnostics. Ruff lint/format and diff checks passed. This is a cross-check on one installed environment, not backend qualification or a benchmark. Remove your private scratch directory after the run; do not attach databases or raw session logs.

## Future cold-guess study (not conducted or authorized here)

1. Pre-register equal-guarantee candidate comparisons, task families, neutral prompt pairs, exclusions and safe-success criteria. Vary controlled and legacy schema facts. Compare checked SQL with and without explicit contracts only on outcomes that account for the difference in guarantees. Keep standalone verification and database-first generation as separate unimplemented alternatives. Freeze material-regression thresholds after baseline-only measurements and before seeing candidate results.
2. Use independent fresh sessions with no visible examples or docs for the first attempt. Randomize comparable candidate exposure and prompt variants; give only the minimum import/receiver and problem context needed. Capture first syntax **and** intended semantics (e.g. handling duplicate lookup rows, NULL vs omission, sort authority); don't mistake luck in API spelling for correct reasoning. No-doc is a visible-context condition, not a claim about pretraining.
3. Freeze that attempt, then expose the actual diagnostic in a separate phase. Track next repair, convergence/divergence across attempts, unsafe bypasses, and eventual correct behavior. Separate discovery from documentation-assisted success and measure correctness independently from the stage that detected a defect. Count failed attempts in cost per success; report the denominator and time/effort, not just syntax preference.
4. Independent scoring should treat silent corruption or false guarantees as disqualifying. Share only aggregate evidence and redacted illustrative artifacts. Public examples can suggest conventions and priors for prompts, but cannot substitute for first attempts.
