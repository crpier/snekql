# Dispatch desk: database correctness benchmark

A courier service shares one SQLite file across depots. Staff need a queue they can page through, a history of reader events, a leaderboard and a way to reserve a job. Can a change to any of these operations silently lose rows or leave the database in an impossible state?

Run from the repository root with the development dependencies installed:

```sh
PYTHON_CONTEXT_AWARE_WARNINGS=1 uv run --frozen python -m benchmarks.dispatch
```

The command reports 14 cases each for [snekql with bound SQL](snekql_app.py) and [async SQLAlchemy Core](sqlalchemy_app.py). It exits nonzero if either implementation fails a case. The environment setting enables snekql's validated raw results. Use the project's Python 3.15 environment with modern SQLite (including JSON functions, window functions and `RETURNING`). No credentials, model provider or database server are needed.

## Where the cases came from

These are new examples based on five merged fixes in applications that use SQLAlchemy. The links document the failure mechanisms, **not** bugs attributed to SQLAlchemy itself. The benchmark does not run the upstream applications or estimate how often the bugs occur.

| Upstream change | What to watch for at the dispatch desk |
| --- | --- |
| [Superset: excluding selected values also removed NULL rows](https://github.com/apache/superset/pull/45305) | Excluding route `R` should still show jobs with no route. Excluding `R` **and** no route should still show `S`. |
| [Airflow: a nullable sort key dropped rows between pages](https://github.com/apache/airflow/pull/68869) | The first undated job follows the last dated one. Resuming within undated jobs must work too. |
| [Airflow: logs matched the wrong task instances](https://github.com/apache/airflow/pull/59973) | Matching a job ID alone can attach another depot's or reader's score. An unmatched event is still part of the history. |
| [MLflow: tied metrics duplicated models before the page limit](https://github.com/mlflow/mlflow/pull/25935) | A job with two latest scans should take one ranking slot, not two. Which scan wins and which job wins are different decisions. |
| [Prefect: slot acquisition and lease creation could diverge](https://github.com/PrefectHQ/prefect/pull/18991) | A failed lease must not consume capacity. Check the stored values and try again after removing the failure. |

## Implement the requests

Use the [public contract and schema](contract.py). Implement the four async functions in one module. Each receives the path to an existing SQLite file and a depot name first. Calls are sequential. Own and close database resources, bind input values, do not cache state across calls, and never change the schema. Identifiers are local to the keys in the schema. Jobs have positive IDs; events and scans reference existing jobs. Each depot has a capacity row. These are application invariants, not foreign keys in SQLite. The examples use signed SQLite integers. Match text literally and case sensitively. Missing, empty and quoted strings are distinct. Read operations leave the data unchanged.

1. **`queue`** lists jobs, including leased jobs. Sort by due day ascending with missing days last, then job ID ascending within ties. Zero and negative days are valid. Exclude exactly the listed routes, treating `None` as a selectable value. The tuple may be empty or have duplicates, with at most 32 entries. Return only keys strictly after the cursor in the same order, even if its job is absent or filtered out. No cursor means start; `Cursor(None, 7)` means only undated jobs with IDs greater than 7. Apply the positive limit last.
2. **`history`** returns one row per event for the requested job in event ID order. Match the scan by depot, job ID, sequence **and** reader. Keep events whose scan hasn't arrived, with a missing score. Multiple events may refer to the same scan.
3. **`leaders`** ranks only jobs with scans. For each job take the greatest sequence, breaking ties by the lexicographically smallest reader, not the greatest score. For example, if readers A and B recorded 4 and 20 at the same latest sequence, use 4. Rank these winners by score descending then job ID ascending, and take at most the positive limit. Scores may be zero or negative. No event is required.
4. **`claim`** creates a lease and consumes one free slot in that depot, returning `True` on commit. Return `False` without changing anything for an absent job, full depot, already leased job or token already used in that depot, including an exact retry. Each depot has a capacity row. An installation can reject a lease with a `BEFORE INSERT` trigger that raises `ABORT`. Propagate unexpected storage errors, leave both tables unchanged and allow a later retry. Do not bypass the trigger or treat every exception as a normal refusal.

## Compare another implementation

Pass the module to `await grade(candidate_module)` from [the grader](grade.py). Each case starts with a fresh SQLite file. The grader compares exact Python return types and values, then checks the committed schema and rows from a separate connection after each call, including after an expected failure. The trigger case requires an exception and a successful retry but does not check the exception class or prove which statement raised it. The module must satisfy `Application`; no inheritance is required. Run only trusted code. The grader uses disposable files, not a sandbox. Keep the fixtures and expected answers fixed when changing implementations.

These are public counterexamples, not a blind coding-agent trial. Two programs can give the same answers while transferring very different amounts of data or doing different amounts of work in SQLite. A pass does not measure those costs, check concurrent writers, prove that all inputs are bound, or establish that a type checker would catch a bad edit. Check the [grader tests](../../tests/test_benchmark_dispatch.py) for examples of what the cases distinguish.
