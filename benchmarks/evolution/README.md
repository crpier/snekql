# Branch library: an application-evolution benchmark

A library rolls out renewals one branch database at a time. Staff need the same overdue list on both layouts. They then start scanning returns from that list. A stale scan must not overwrite an earlier return, and another branch can use the same local IDs.

This is a public **correctness** benchmark, not a timed contest or a blind coding-agent task. Each change builds on the same application. Implement the final interface once; the benchmark replays the original behavior and the new requests against it. It does not measure the effort to get from one version to the next.

## Run locally

From the repository root with the development dependencies installed:

```sh
PYTHON_CONTEXT_AWARE_WARNINGS=1 uv run --frozen python -m benchmarks.evolution
```

The environment variable enables snekql's validated raw results. No credentials, external database or model provider are required.

The two baselines deliberately solve the same problem differently:

- [snekql](snekql_app.py) uses bound SQL, a read-only connection for reports, and `result=Notice`. For layout 2 it looks up the first revision in descending sequence order.
- [Async SQLAlchemy Core](sqlalchemy_app.py) builds expressions, joins the row with the greatest sequence number, and constructs notices from the projected rows.

Both limit results in SQLite and use one conditional update for returns. This compares two complete application examples, not just the libraries: the SQL shape, row decoding and connection settings differ.

## Change requests

1. **Overdue list.** On layout 1, return the first `limit` open loans for `branch` with `due_day < today`, in ascending order by due day then loan ID. Return one `Notice(loan_id, due_day, member_name)` per loan. An anonymous loan has a null name. Do not lose rows when names coincide, and do not conflate an empty name with a missing one. Names and loan IDs are not globally unique. Match branches literally, case sensitively.
2. **Rolling upgrade.** Layout 2 adds due-date revisions. The entry with the highest `seq` for that branch and loan replaces the original due day for **filtering, ordering and display**. A correction can shorten a loan. Without a revision, use the original due day. Keep supporting layout 1; do not migrate it.
3. **Scan a return.** On either layout, record `day` for one open loan identified by `(branch, loan_id)`. Return `True` only if this call closed it. For an absent or already returned loan return `False` and change nothing. This includes a second scan on a different day. Staff can return a loan before it is overdue. The next report must reflect the committed change. Never delete history or modify other loans.

For example, loan 27 is due on day 8. Its first extension moves the due day to 20, then a correction moves it to 12. On day 15 the loan belongs on the list with due day 12, even if the extension was imported last. Scanning it removes it from the list; scanning it again tomorrow must leave the return day at 15.

A real example of why ordering matters is [MLflow's metric pagination fix](https://github.com/mlflow/mlflow/pull/25935): multiple matching rows could duplicate one model before the page limit, and tied sort keys needed a stable final ordering. The library scenario borrows those failure modes, not MLflow's schema or implementation.

## Application boundary

The caller supplies `path` to an existing SQLite file and its known `layout` (1 or 2). The file is local, writable and not concurrently modified. Days are integer day numbers; zero is a valid day, not a missing value. IDs, sequence numbers and limits are positive integers. A non-null member ID references an existing member in the same branch. Text uses SQLite's default BINARY collation. The exact tables are:

```sql
CREATE TABLE members (
    branch TEXT NOT NULL, member_id INTEGER NOT NULL, name TEXT NOT NULL,
    PRIMARY KEY (branch, member_id)
);
CREATE TABLE loans (
    branch TEXT NOT NULL, loan_id INTEGER NOT NULL, member_id INTEGER,
    due_day INTEGER NOT NULL, returned_day INTEGER,
    PRIMARY KEY (branch, loan_id)
);
-- Layout 2 only:
CREATE TABLE revisions (
    branch TEXT NOT NULL, loan_id INTEGER NOT NULL, seq INTEGER NOT NULL,
    due_day INTEGER NOT NULL, PRIMARY KEY (branch, loan_id, seq)
);
```

Implement these async functions in one module, using the shared frozen `Notice` dataclass and `Layout` type from `benchmarks.evolution.contract`:

```python
async def overdue(
    path: Path, layout: Layout, branch: str, today: int, limit: int
) -> list[Notice]: ...
async def check_in(
    path: Path, layout: Layout, branch: str, loan_id: int, day: int
) -> bool: ...
```

`Layout` is `Literal[1, 2]`. `Notice` has fields `loan_id: int`, `due_day: int`, `member_name: str | None` in that order. Each call owns and closes its database resources. Use bound inputs, no stored state between calls, and no schema changes. Reports must leave the application's stored data unchanged. The public contract does not prescribe a query language, transaction API or Python row representation inside a candidate.

## Add a candidate

Implement both functions in a new module. The module itself satisfies the [Application protocol](contract.py); no base class or adapter is required. Import it in [the CLI](__main__.py) and add a `(name, module)` pair to `_APPLICATIONS`. Update the CLI roster expectation in [the tests](../../tests/test_benchmark_evolution.py), not the expected application results. Run the benchmark and:

```sh
uv run --frozen ty check benchmarks/evolution
PYTHON_CONTEXT_AWARE_WARNINGS=1 uv run --frozen snektest tests/test_benchmark_evolution.py
```

To try a local design without registering it, call `await grade(candidate_module)` using `grade` from [benchmarks.evolution.grade](grade.py). Only run trusted code: the grader creates disposable databases, not a sandbox.

## What counts as a pass?

Each candidate gets four fresh SQLite files: reports on each layout and return scans on each layout. Within each stage, calls share a file. The grader checks exact return values and types against worked examples. It then opens the file separately to compare the committed schema and rows, including unrelated branches. A correct-looking `False` on a repeat scan is a failure if the stored return day changed. Each `StageResult` names the stage and gives the first failure or `None`. The CLI continues with the remaining stages and exits nonzero if any failed.

These are specific counterexamples, not a proof of correctness. A pass does not establish query efficiency, safety under concurrent writers, absence of transient writes, or correct resource cleanup. Review binding and resource ownership in the source. The workload is not a comparison of ORM performance.
