# Offline benchmark lab pilot (#644)

Public development material only. This pilot is not a participant campaign or a blind evaluation.

## Confirmed test seams

- **Submitted application behavior and persisted state:** grade returned rows and durable effects from an independent observer, not query syntax or implementation steps. This cannot prove intent on unseen inputs.
- **Typed consumer calls:** check the application boundary's argument and result contracts, not actual data, SQL meaning, or a particular authoring idiom.
- **Runner outcomes:** check grading and work accounting as reported to a caller, not counters' implementation internals. Dispatch growth is only one dimension of database work.

## Sourced inventory and independent contracts

These are new application fixtures inspired by mechanisms in merged changes, not replays of upstream data or tests. The sample is deliberately small and purposive; it does not estimate defect prevalence. The `Session` and the direct SQL specimens are plumbing for this replay, not requirements on how an application authors SQL or maps rows. Oracles read outcomes and never compare SQL strings or patches.

| Pilot family and source | Application contract | Reference, alternative, deliberate fault |
| --- | --- | --- |
| **Retention report.** [Home Assistant #130378](https://github.com/home-assistant/core/pull/130378) changed Recorder purge from start to non-null end time; its tests preserve an unclosed run. [Airflow #59765](https://github.com/apache/airflow/pull/59765) illustrates why declared nullability need not describe already-deployed data. | Return a tuple of plain Python `int` job IDs ordered by ID for jobs completed **strictly before** the supplied cutoff. An older start, an open job, or completion exactly at cutoff does not qualify. The legacy schema allows a missing start for job 5; that valid read must still succeed. Leave job rows unchanged. | Database finish predicate; whole-table projection with application filtering; faults using start time, ignoring the cutoff, reusing a stale answer, or decoding an integer ID as `bool`. |
| **Archive a batch.** [Airflow #59639](https://github.com/apache/airflow/pull/59639) records an abandoned attempt before changing identity, and tests for the history row. The pilot takes only the state-preservation lesson; the conflict fixture is independent, not Airflow's failure mode. | Move only the requested batch out of the queue into the archive, preserving IDs and seals and returning `archived` after commit. Batch 1 must succeed. Batch 2's second row conflicts with an existing unique seal; return `conflict` and leave **both complete tables** unchanged. Other batches and the pre-existing archive row are outside write scope. | Transactional `INSERT … SELECT` plus scoped delete; transactional ordered row moves; identical row moves in autocommit. The mutant succeeds on batch 1, correctly reports conflict on batch 2, and still loses the intended all-or-nothing behavior. |
| **Route manifest.** [Airflow #57270](https://github.com/apache/airflow/pull/57270) fixes per-DAG tag queries and adds tests comparing query counts as DAG count rises. | Return every route in numeric ID order with stops in numeric leg order, including empty routes and repeated stop names. Return tuples of `(plain int ID, tuple of plain str stops)` and preserve input tables. Flag the N+1 signature if each increase from 4 to 16 to 64 routes adds at least one dispatch per added route. | One outer join; two batched projections grouped in Python; faults querying once per route, assuming dense IDs, sorting legs as text, or decoding an integer ID as `bool`. |

### Public variation checks

| Retention case | Cutoff | Expected IDs |
| --- | ---: | --- |
| Original controlled and legacy | 50 | `(1, 5)` |
| Controlled, at the first completion | 30 | `()` |
| Legacy, after two more completions | 61 | `(1, 3, 4, 5)` |
| Controlled, revised completion data (job 1 now finishes at 65; job 2 at 42) | 50 | `(2, 5)` |

The sparse manifest uses IDs `3, 17, 28, 90`, inserted out of order. Route 3 is empty; route 17 has legs `2, 10, 100` in numeric order with distinct stop names; route 90 repeats the same stop name on two legs. The expected rows are hand-written, not derived from the inserts or submitted implementation. This is a separate correctness probe: its dispatches do not enter the original work series, and its findings carry the `:sparse` suffix.

## Evidence and limits

The oracle owns fixture setup and expected results, independently of the specimen applications. For persistence it opens a fresh connection after the submission connection closes. SQLite work is counted by a native statement trace on the submission connection (the callback stores counts, not SQL); MariaDB uses the server's session `Questions` counter, subtracting the delta of adjacent empty probes. Fixture setup and observer work are outside measurement. The selfcheck requires the two valid strategies and the exact intended fault findings: a SQL or driver exception is **not** credit for detecting a wrong answer, partial commit, or growth defect. A separate refusal control confirms that always returning `conflict` does not pass the valid mutation request.

| Observability | What it can and cannot tell us |
| --- | --- |
| **Static** | `ty` rejects a text batch ID at the typed consumer boundary and accepts an `int`. The wrong-predicate and autocommit controls also type-check. An `int` annotation admits its subtype `bool`; it does not enforce the plain-`int` output contract. A stronger checker could inspect explicit parameter and write-scope representations, but a Python return type does not establish retention intent, rollback, or bounded dispatch. |
| **Preflight** | Trusted schema facts or live inspection could distinguish the legacy nullability, unique seal, and storage engine. They do not prove which live rows match, that a client binds and scopes its writes before dispatch, or what happens after a conflict. The pilot constructs known DDL; it does not qualify a schema validator or audit dispatch-time guards. |
| **Runtime** | These fixtures observe returned rows, durable effects, and one measure of work. They do not prove absence of rolled-back or out-of-band writes, the quality of a database plan, crash recovery, concurrency safety, or a supported version range. Dispatch count is not server CPU/I/O, latency, throughput, or cost. |

Both engines produced `1, 1, 1` dispatches for the join, `2, 2, 2` for batched reads, and `5, 17, 65` for the per-route mutant. The revision expands the selfcheck from 15 to **42 expected control/scenario records per engine**, preserving all original records. Both engines matched all 42, including 18 deliberately flagged records, and the focused suite passed all 21 tests. Expected runner findings and work counts are declared separately from the grading code and compared strictly; an exception cannot stand in for the intended finding.

The fixed-cutoff and stale-answer controls passed both original retention cases before the revision. The new cutoffs catch both; the revised completion data catches the stale answer even at the original cutoff. Both dense-ID and lexical-leg controls passed the original manifest with flat work counts; the sparse probe now catches them for wrong rows, not excess work. Equality-only checks also passed boolean IDs (`True == 1`); the exact output-shape checks now report `wrong_output_type` without blaming the row values or work. These false passes were reproduced before the fixes in the focused tests. Earlier sensitivity checks also failed when the retention row oracle was weakened, archive conflict state comparison was bypassed, or the work classifier was absent. No weakened graders ship.

All three families run on both baselines below. PostgreSQL, MySQL (as distinct from MariaDB), other drivers, and other engine versions/settings are **unqualified**; the CLI only accepts `sqlite` and `mariadb`. The public, deterministic fixtures rule out these shortcuts, not every fixture-specific implementation. They cover a small synthetic layout and one kind of schema drift, not arbitrary legacy databases. Specimens are trusted, single-session programs: the runner is not an untrusted-submission sandbox. No participant timing, cost, or reliability claims are made. Next validation would require independent grader review, broader public development sampling separate from targeted severe cases, and baseline-only runtime measurements before choosing practical gates. This pilot does not include blind cases.

## Reproduce offline

From the repository root, use local CPython 3.15.0, `uv`, and an already populated uv cache containing the locked artifacts. MariaDB additionally needs local `mariadbd`, `mariadb-install-db`, `mariadb`, and `flock`. The MariaDB fixture starts a disposable, socket-only server in private scratch; no external endpoint is accepted. Do not run any MariaDB test here outside the lock. A missing executable or failed startup is not a pass.

```sh
scratch=$(mktemp -d /var/tmp/bl644.XXXXXXXX)
seed_cache=$(uv cache dir)
mkdir "$scratch/tmp" "$scratch/cache"
# Copy the warmed cache locally (reflinks where supported); no network fetch.
cp -a --reflink=auto "$seed_cache/." "$scratch/cache/"
export TMPDIR="$scratch/tmp" UV_CACHE_DIR="$scratch/cache"
export UV_PROJECT_ENVIRONMENT="$scratch/venv" UV_LINK_MODE=copy
export PYTHONDONTWRITEBYTECODE=1 RUFF_CACHE_DIR="$scratch/ruff"
uv sync --offline --frozen --all-extras --python 3.15.0

PYTHON_CONTEXT_AWARE_WARNINGS=1 uv run --offline --frozen \
  python -m research.benchmark_lab_644 --backend sqlite
flock /tmp/sq603-maria.lock env PYTHON_CONTEXT_AWARE_WARNINGS=1 \
  uv run --offline --frozen python -m research.benchmark_lab_644 --backend mariadb
flock /tmp/sq603-maria.lock env PYTHON_CONTEXT_AWARE_WARNINGS=1 \
  uv run --offline --frozen snektest tests/experimental/test_benchmark_lab_644.py
uv run --offline --frozen ty check
uv run --offline --frozen ruff check .
uv run --offline --frozen ruff format --check .
git diff --check
```

The JSON selfcheck emits versions/settings, findings and counts, not raw sessions or database contents. Exit `0` means all expected good and faulty outcomes matched, `1` means a mismatch or run failure, and `2` means invalid CLI arguments. Remove private scratch after the server stops and validation is finished.

**Observed fixture baseline:** CPython 3.15.0 on Linux. SQLite 3.53.1 / `aiosqlite` 0.22.1, file-backed, UTF-8, rollback journal `delete`, synchronous `2`, foreign keys enabled, driver autocommit except explicit transactions. MariaDB 13.0.2 / `aiomysql` 0.3.2 / PyMySQL 1.2.0, Unix socket, InnoDB, autocommit except explicit transactions, `REPEATABLE-READ`, foreign key checks enabled, `utf8mb4` / `utf8mb4_uca1400_ai_ci`, empty `note_verbosity`, and SQL mode `STRICT_TRANS_TABLES,ERROR_FOR_DIVISION_BY_ZERO,NO_AUTO_CREATE_USER,NO_ENGINE_SUBSTITUTION`. Record and compare these emitted facts when replaying; a different system engine is a different baseline.
