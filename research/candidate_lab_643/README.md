# Candidate Laboratory #643

## Agreed test seams (recorded before the first test)

- **Imported typed consumers:** `ty` checks imported candidate interfaces and ordinary Python results. This does not certify data, SQL, or database state.
- **Compilation/schema:** observe emitted SQL, separate bindings, and diagnostics with their evidence limits. This does not execute queries or certify rows.
- **Real async transactions (SQLite and MariaDB):** observe reads, writes, rollback, and cleanup through candidate calls. This does not establish a static guarantee.

Revision uses these same three seams: compile a second application from its declarations, check imported typed consumers, and run a real second SQLite workflow. MariaDB lowering for the second mapping is compilation evidence, not execution evidence. No new seam is added.

Checkpoint 3 and its review revision use those same seams: compilation/schema covers native preparation, catalog facts, staleness and range lowering; native transactions check side effects, text dispatch, range semantics and runtime decoding; imported typed consumers check that preflight is not a typed read and that a builder bound cannot be `None`.

Round 4 stays at these seams: the offline command's JSON is compilation/schema evidence; real fixture transactions exercise the separate runtime query and decoder; the ordinary typed consumer remains a stock ty check, not an SQL proof.

Checkpoint 5 uses the same seams: compilation/schema checks an actual dispatch against a separate result record and live fixture observations; a typed consumer checks the independent runtime result; native transactions supply counterexamples without being part of result preflight.

## Application slices

The **visit queue** (`visits.py`, with trusted SQL in `explicit_sql.py`) is site-scoped and joins an optional reviewer. Both primary keys are site-relative; a wrong join can match a reviewer from a different site. A priority change must constrain **both** site and visit. The fixture has two sites with the same IDs, distinct reviewer names, visits without reviewers, nullable priorities, and a database `CHECK (priority >= 0)`.

Each author accepts `QueueFilter` and `PriorityChange` and returns the same ordinary `VisitSummary(visit_id: int, reviewer: str | None)` on the typed route. `reviewer=None` does not distinguish a missing joined row from a present legacy row with a NULL name. The status filter is omitted on Python `None`. For priorities, `None` means omit, `()` means match nothing, and a tuple containing `None` explicitly adds `IS NULL`, not a null binding in `IN`. Sorting is a two-choice allowlist. Parameters remain separate from SQL on both dialects.

```python
from research.candidate_lab_643 import explicit_sql, visits
from research.candidate_lab_643.core import Dialect
from research.candidate_lab_643.filters import Sort
from research.candidate_lab_643.runner import fetch_sqlite
from research.candidate_lab_643.visits import QueueFilter

options = QueueFilter(8, status="queued", priorities=(1, None), sort=Sort.DESC)
# tx is an entered SQLite transaction on the visit fixture.
for author in (visits.build_queue, visits.check_queue, explicit_sql.queue):
    summaries = await fetch_sqlite(tx, author(Dialect.SQLITE, options))
```

The **specimen catalogue** (`specimens.py`) declares unrelated `specimen` and `cabinet` tables, a one-column optional join, a text `section` read scope, and a single text `barcode` write guard. `SpecimenCard(title: str, mass: int, room: str | None)` has a different width, labels, and decoder. Both authoring routes read the same cards and commit scoped `mass_g` updates in real SQLite; a non-target row remains unchanged. The separate compilation tests check MariaDB SQL and parameter order for both reads and writes, including an apostrophe in a bound barcode. They do **not** run the specimen catalogue on MariaDB.

## Reusable versus application-owned

Both applications supply immutable `Table`, `Field`, `QueryMapping` and `LeftJoin` declarations plus a `ResultContract[T]` (expected labelled scalar/nullability facts and an explicit decoder). The reusable interfaces do not import either application:

- Builder: `select(mapping, **labels).left_join().where_eq(...).where_in(...).where_lt(...).order_by(...).compile(dialect, result)` as needed; `update(table, column, value).where_eq(...).compile(dialect)`.
- Checked templates: `check_select(dialect, mapping, template)` returns a structural statement or `.into(result)`; `check_update(dialect, table, template)` uses the same table policy. The grammar is identical for both applications. It resolves identifiers against declarations, validates the complete ON relationship, and checks each realized predicate and bind position before dispatch.

These are two different authoring implementations. They share declaration/value checks, finite membership lowering, and execution adapters, not query syntax or an AST. For a third mapping, write its declarations, projection/decoder, queries, and fixtures; the reusable modules need no changes as long as those queries fit the subset. The query modules do not supply DDL, infer scope, or infer Python result types from SQL.

### Strict integer bound in reads (checkpoint 3 review)

For example, with a `parcel` table aliased as `p`, an integer `warehouse_id` equality scope, a nullable integer `weight_g`, and a `parcel_id` result contract:

```python
from research.candidate_lab_643 import builder, template_sql

warehouse, limit = 12, 4
built = (
    builder.select(mapping, parcel_id=parcel.col("parcel_id"))
    .where_eq(parcel.col("warehouse_id"), warehouse)
    .where_lt(parcel.col("weight_g"), limit)
    .compile(dialect, result)
)
checked = template_sql.check_select(
    dialect,
    mapping,
    t"SELECT p.parcel_id AS parcel_id FROM parcel p WHERE p.warehouse_id = {warehouse} AND p.weight_g < {limit}",
).into(result)
```

Both bind `(warehouse, limit)` separately from SQL. Use an exact Python `int` bound, including for a nullable integer column. `None`, `bool`, text and other types are rejected, not coerced or treated as omission. SQL `<` excludes rows at the boundary and rows with `NULL` in the compared column. The predicate is conjoined, never counts toward equality scope, does not narrow projection nullability in the checker, and is not supported in UPDATE. Other range operators remain outside this subset.

## What the prototypes compare

| Authoring seam | Pre-dispatch evidence | What could falsify the design |
| --- | --- | --- |
| **Relational builder** (`builder.py`) | Immutable projection/join/filter operations, checked against a caller-provided mapping. An optional-side projection is widened under a left join; an update with a missing declared guard fails compilation. | Extracted helpers or routine joins/CTEs need a large typestate/interface or repeated scope work. A same-shaped composition that drops a filter is a correctness failure. |
| **Checked PEP 750 SQL** (`template_sql.py`) | Matches one realized template to a narrow grammar, checks visible declared columns and binding slots, and requires exactly the declared write guards. `CheckedSelect.structural` is checked SQL without a Python result contract; `.into(result)` additionally checks the projection and attaches the application decoder. | Routine refactoring or SQL variations fall outside the checked grammar so often that users route around checks. Certifying a different shape than dispatched, treating ordinary strings as SQL syntax, or silently certifying unobserved branches disqualifies it. |
| **Minimal explicit-contract runner** (`explicit_sql.py`) | Native literal SQL and separate bindings. Small composition helpers handle filters. The sample update uses a fixed two-key literal; arbitrary trusted SQL has **no** scope or schema verifier. The CTE example executes on both backends without passing through a checker. | Late column/binding mistakes or substantially weaker repair feedback harm successful task completion enough to outweigh authoring simplicity, or explicit decoders grow into an equally large framework. |

The adapters share the existing snekql transaction and raw structural-fetch machinery, not a query AST. The same record decoder checks actual rows without Pydantic. snekql and its pinned drivers are reused as infrastructure, not an assertion that the prototypes work with arbitrary drivers. The typed test uses stock ty only: no SQL knowledge, plugin, fork, generated types, or static branch analysis.

### Evidence vocabulary and negative controls

- **Checked against a declaration:** builder output and the accepted template grammar support specific scope, binding, projection type and nullability claims *under the declared mapping*. Checked SQL can be used without a Python result check. Neither `Read` nor `Write` is a proof token or an authorization credential; these are trusted application-side execution inputs. No authoring surface proves the caller is allowed to use a given site ID, that rewritten joins encode application intent, or that a declared key is enforced on a live database.
- **Invalid for the requested contract:** the typed routes reject an outer-joined reviewer ID as a non-null `visit_id`, even though the same checked SQL can be structurally fetched. The checker rejects a visit join missing the site pairing. Updates reject missing or wrong scope predicates, including an attempt to update specimens by `section` rather than `barcode`. Such failures do not mean the SQL is syntactically invalid. Where the template form is recognized, diagnostics identify the offending projection, key guard or hole and give a repair. Spans are zero-based, half-open offsets into assembled template text with each hole occupying one position; there is no mapping back to Python file/line spans across helpers. Builder diagnostics identify the operation or field, not a Python source span.
- **Unknown/unsupported:** one explicitly aliased base table, at most one declared `LEFT JOIN` with ordered equality pairs, named column projections, conjoined equality, strict integer `<`, or integer membership predicates, one allowlisted sort direction on a column, and single-column updates with bare-name equality guards. Template text uses uppercase keywords, simple lowercase unquoted names and canonical internal spacing; values go in unformatted holes only. No CTEs, arbitrary expressions, identifier holes, SQL dialect parser, generalized formatting, or native syntax proof. The raw route executes a CTE without implying verification. The checker rejects unrecognized forms and discovers nothing about an untaken branch. Membership is positive only with a 16-numeric-binding limit per list and explicit `IS NULL`; no claim about total driver parameter limits, collations, or SQL coercion.
- **Stale evidence:** the authoring routes do not inspect a live schema. The separate checkpoint 3 probe observes selected catalog facts on pinned fixtures and detects certain changes to those facts, the issuing session, or the dispatch. It does not certify freshness at execution or persist a witness. A declaration, or a matching catalog sample, is not proven history.
- **Runtime-checked:** all typed fetch routes check actual driver values before returning records. A legacy SQLite `VARCHAR ... NOT NULL` can contain a BLOB in the test fixture: checked SQL without the decoder returns the structural bytes; every typed route rejects them at `result.reviewer` without printing the bytes. Exact row labels are checked on actual rows; a zero-row result does not attest agreement with the Python contract. snekql still checks duplicate labels and structural width. No custom coercion, cardinality operators, streaming or per-row performance claim.

In each native engine and through all three authoring styles, the valid update is visible inside the transaction, then a later invalid priority hits the database CHECK. The error escapes the context; a new transaction sees the original values and can commit a valid update without changing the other site's row. A fresh SQLite connection to the same disposable file works if the transaction adapter discards the connection after a failure. The MariaDB fixture checks Unix socket shutdown and removal of the private data directory. These tests do not establish behavior when a failure is caught inside a transaction, under uncertain commit, or across arbitrary server versions/settings.

## Checkpoint 3: independent native preflight

[Native preflight evidence](preflight.md) compares identical dispatch SQL and bindings from all three routes. On the disposable databases it separates non-executing preparation, catalog mismatches, known staleness, and actual decoded values. It includes a real schema evolution control and a grouped CTE report outside the reusable template grammar. The probe is fixture-only, not a prerequisite or a certification step for the authoring interfaces.

## Round 4: offline source checking

The standalone [source check and snapshot guide](static-check.md) shows a window report assembled from a sibling t-string fragment and a boolean branch. The command analyzes both paths without importing the app and matches them against separate native evidence. It does not extend the authoring grammars or certify live execution.

## Checkpoint 5: independent result preflight

[Result-contract preflight](result-preflight.md) compares a complete SELECT and its native bindings against a separate dataclass, after native preparation but before executing the SELECT. The experiment distinguishes label and pinned-driver category mismatches from unresolved NULL guarantees, and keeps SQLite nominal declarations separate from decoded values. Existing authoring APIs and prior checks are unchanged.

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
  tests/experimental/test_candidate_lab_643_runtime.py \
  tests/experimental/test_candidate_lab_643_second.py \
  tests/experimental/test_candidate_lab_643_preflight.py \
  tests/experimental/test_candidate_lab_643_range.py \
  tests/experimental/test_candidate_lab_643_static.py \
  tests/experimental/test_candidate_lab_643_results.py

uv run --frozen --no-sync ty check research/candidate_lab_643 \
  tests/experimental/test_candidate_lab_643*.py
cp research/candidate_lab_643/typing_negative.py.txt "$TMPDIR/candidate_643_negative.py"
# Expected nonzero: two invalid-return-type and four invalid-argument-type diagnostics.
uv run --frozen --no-sync ty check --output-format concise "$TMPDIR/candidate_643_negative.py"
uv run --frozen --no-sync ruff check research/candidate_lab_643 tests/experimental/test_candidate_lab_643*.py
uv run --frozen --no-sync ruff format --check research/candidate_lab_643 tests/experimental/test_candidate_lab_643*.py
```

Reference run: CPython 3.15.0, SQLite 3.53.1 via aiosqlite 0.22.1, disposable MariaDB 13.0.2 via aiomysql 0.3.2 and PyMySQL 1.2.0, snektest 0.16.0, ty 0.0.84, Ruff 0.16.9. Checkpoint 2's schema-reuse revision passed 22 snektest cases. Checkpoint 3 passed those plus four native preflight cases; the imported positive consumers passed ty and the negative consumer reported five intended diagnostics (the original four plus rejecting a preparation observation as an executable read). The checkpoint 3 review adds six cases (32 total) and a sixth intended ty diagnostic for a `None` builder bound. Round 4 adds five cases (37 total) and a stock ty consumer for the new report. Checkpoint 5 adds eight result-preflight cases (45 total); the six expected negative typing diagnostics remain. Ruff lint/format and diff checks passed. This is a cross-check on one installed environment, not backend qualification or a benchmark. Remove your private scratch directory after the run; do not attach databases or raw session logs.

## Revision TDD record

At the compilation seam the specimen builder projection, scoped update and membership tests first failed on missing reusable operations. The specimen template SELECT and UPDATE tests first failed because the visit-only interfaces could not accept a mapping; the same tests passed after generalizing the grammar and applying the declared scope rules. At the transaction seam the specimen workflow first failed on missing application calls, then passed with calls to the same builder/checker and real SQLite. The queue's earlier compilation/driver controls were ported to the reusable interfaces, and the partial composite join is a regression control. The imported type assertions cover both records without claiming SQL-aware ty checks.

In the checkpoint 3 review, the same native transaction/compilation test first reached the old probe's false `Prepared` result for bare `?` after confirming the direct-read error and server PREPARE success. The SQLite parcel transaction test first failed at the missing builder operation. After the narrow reusable extension, the SQLite and MariaDB parcel workflows both returned only the below-bound row at one warehouse, and changing the bound excluded that row too. Compilation controls check the exact markers, ordering across nullable membership, rejection of wrong bounds and field kinds, and refusal to count a range as scope.

## Future cold-guess study (not conducted or authorized here)

1. Pre-register equal-guarantee candidate comparisons, task families, neutral prompt pairs, exclusions and safe-success criteria. Vary controlled and legacy schema facts. Compare checked SQL with and without explicit contracts only on outcomes that account for the difference in guarantees. Keep standalone verification and database-first generation as separate unimplemented alternatives. Freeze material-regression thresholds after baseline-only measurements and before seeing candidate results.
2. Use independent fresh sessions with no visible examples or docs for the first attempt. Randomize comparable candidate exposure and prompt variants; give only the minimum import/receiver and problem context needed. Capture first syntax **and** intended semantics (e.g. handling duplicate lookup rows, NULL vs omission, sort authority); don't mistake luck in API spelling for correct reasoning. No-doc is a visible-context condition, not a claim about pretraining.
3. Freeze that attempt, then expose the actual diagnostic in a separate phase. Track next repair, convergence/divergence across attempts, unsafe bypasses, and eventual correct behavior. Separate discovery from documentation-assisted success and measure correctness independently from the stage that detected a defect. Count failed attempts in cost per success; report the denominator and time/effort, not just syntax preference.
4. Independent scoring should treat silent corruption or false guarantees as disqualifying. Share only aggregate evidence and redacted illustrative artifacts. Public examples can suggest conventions and priors for prompts, but cannot substitute for first attempts.
