# What SQLite can promise on open · #634

**Keep the stock writer defaults.** For a live file owned by another application, an explicit **open existing database for reading** policy is feasible. It can refuse missing files, prevent writes to the main database and leave its journal mode alone. It **cannot guarantee an untouched directory**. Separately, moving setup onto the SQLite worker looks worthwhile for short-lived connections. Reuse an existing `Database` first.

This is an offline experiment, not a feature. No package code, public interface, migration behavior, benchmark grader or recorded history changed. It follows the file-level discrepancy reported in [#632](https://github.com/crpier/snekql/pull/632). The production guarantees are in [engine settings](../../docs/engine-settings.md) and [connection lifecycle](../../docs/connection-lifecycle.md).

## File behavior

The existing `db.transaction(read_only=True)` applies SQLite's `query_only` to a transaction **after** the database is opened. File creation and journal selection can already have happened. The [reader experiment](opening.py) passes a percent-escaped absolute path with `mode=ro` to the native connector. It sets and verifies `query_only`, foreign keys and busy timeout, checks UTF-8, and never requests WAL or a synchronous level. It does not trust a path-existence check or accept a caller's URI options.

| Initial condition | Observed result |
| --- | --- |
| Missing path | Production initialization followed by a read-only transaction created the file. The experimental reader failed without creating it. |
| Existing DELETE journal | Production changed the persistent header from `0101` to `0202` (WAL). The reader kept `0101`, returned the row and left no sidecars. A separate test compared the entire file byte-for-byte. |
| Existing WAL, no sidecars | The reader left the header in WAL mode but created `-wal` and `-shm`; both were still present after close. |
| Directory without write permission, no sidecars | On this unprivileged Linux run the reader could read DELETE but opening WAL failed with `SQLITE_READONLY_DIRECTORY`. |
| Live WAL writer | With the base file at 7 and a committed WAL update to 8, the reader saw **8**. An intentionally invalid `immutable=1` control saw **7**. In another test a read transaction retained its snapshot across a concurrent commit and a subsequent transaction saw the new value. |
| Extra pool connection | With the first lease occupied and `read_only=False` on the second, a real insert failed and the sole ID stayed 7. A native UPDATE also failed after disabling `query_only` directly. |

These are different promises. [SQLite's WAL rules](https://sqlite.org/wal.html#readonly) allow a read-only handle to depend on shared sidecars or directory write permission. [Immutable mode](https://sqlite.org/uri.html#uriimmutable) disables locking and change detection; the stale result illustrates why **never fall back to it on a live file**. For a strict no-filesystem-effects requirement, have the owner supply an isolated, consistent snapshot, not an ordinary copy of a live main file without its WAL. Do not change the source database's journal to make a reader work.

### Recommended contract, not implemented

Make file access a property of the **database**, not of the first transaction. Use an opt-in file-only configuration; reject `:memory:`, creation, write-capable transaction requests, migrations and durability selection on that route. Apply it on every initial open, pool expansion and replacement. If SQLite cannot read safely, fail without switching to write mode. Preserve normal snapshots and validation. Explicitly document sidecars and directory requirements. This protects the main database, not against malicious native SQL, arbitrary attachments, filesystem path substitution or disk activity from temporary storage. Keep trusted SQL and file selection under application control.

## Initialization work

Today, opening a file runs `SELECT 1`, four setting assignments and five checks. Each of the four assignments takes two driver queue calls (execute and close); each of the six reads takes three (execute, fetch, close). The result is **26 queue calls in addition to opening the connection**. The worker experiment uses the same ten SQL statements and the same setting definitions and comparisons inside the driver connector before returning the handle. It changes where setup runs, not which settings are required. The reader has a different policy and is not the like-for-like speed comparison.

| Path | Setup SQL | Queue calls after open for setup | Initialize | Open + one read + close | Read on reused database |
| --- | ---: | ---: | ---: | ---: | ---: |
| Current runtime | 10 | 26 | 0.973 ms | 1.601 ms | 0.409 ms |
| Same policy, setup on worker | 10 | 0 | 0.369 ms | 1.000 ms | 0.412 ms |
| Experimental reader | 8 | 0 | 0.369 ms | 0.961 ms | 0.414 ms |

The matched writer took about **62% less time to initialize** and **38% less time end-to-end** on the one-row workload. All paths still opened one physical connection. The zero means no *additional* `_execute` calls during setup, not zero SQL, zero scheduling or zero I/O. Each ordinary transaction took five queue calls for three statements (BEGIN, SELECT and COMMIT), unchanged by the experiment. These counts include fetches and cursor closes unlike the agent benchmark's SQL-dispatch metric. No claim about agent tokens, general query speed, cold system caches, application throughput or tail latency follows.

For applications, keep one `Database` per intended lifetime and open short transactions on it. For the library, consider a **separate** worker-side setup change for the ordinary file policy. Do not drop read-back checks, duplicate policy definitions, or use a global patch in production. Preserve the supported driver fallback and ordinary memory behavior. First prove cancellation and partial-open cleanup on the driver thread, acquire deadlines and late opens, pool replacement, exact error types/redaction and observer behavior. The probe only tested successful opens, selected failures and settings; it does not establish lifecycle parity. Production adoption needs its own review.

## Reproduction

```sh
TMPDIR=/var/tmp uv run --frozen python -m research.sqlite_open_634.measure --repeats 120
uv run --frozen snektest tests/experimental/test_sqlite_open_634.py
```

[Recorded output](results.json), December 12, 2026. Three fresh Python processes on Linux, local Btrfs, unprivileged, Python 3.15.0, SQLite 3.53.1 and aiosqlite 0.22.1. The table shows the median of the three per-process medians. Current initialization ranged from 0.969–0.974 ms across those medians and the matched worker from 0.359–0.372 ms. All file observations and counts matched across processes. Timings are local evidence, not CI assertions.

[Measurement code](measure.py) rotates arm order, discards six warm-ups per arm, and measures 120 samples per arm per process. Each sample starts with a fresh copy of the same **closed**, checkpointed 8 KiB WAL-mode fixture. The timed operation opens a real snekql database, reads one typed ID in a transaction and closes. Reuse is a separate second transaction after an untimed first read on another open handle. Setup, read and close medians need not sum to the median total. All paths check the result. Counting runs separately from timing using a SQLite trace callback and the driver's queue method. The harness temporarily substitutes only the two opener references for experimental arms in a dedicated process; do not run it inside an application. All targets are disposable. [Controls](../../tests/experimental/test_sqlite_open_634.py) include URI-sensitive filenames, UTF-16 rejection, both synchronous settings and foreign keys.
