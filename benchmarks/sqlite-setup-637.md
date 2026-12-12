# Verified SQLite startup · #637

December 12, 2026. Compare `1cb5eb6` with `59dd575` on Linux, CPython 3.15.0, SQLite 3.53.1 and aiosqlite 0.22.1. This is a local microbenchmark, not a deployment estimate.

| Median of four process medians, µs | Before | After |
| --- | ---: | ---: |
| Initialize a file-backed Database | 1,001 | 437 |
| Initialize, read one ID in a transaction, close | 1,640 | 1,075 |
| Read again on an open Database | 417 | 424 |

A native SQLite trace recorded the same ten setup statements in order. An independent count of aiosqlite `_execute` calls **after physical connect** fell from 26 to one; each read transaction stayed at five calls for BEGIN, SELECT and COMMIT. These include cursor operations and are not the agent benchmark's counters. The new path still owns an explicit open, a separate setup operation and a close. It doesn't skip settings, move connection creation to the event loop or make ordinary queries faster.

The extra setup call compared with the [#634 prototype](https://github.com/crpier/snekql/pull/636) is intentional. Cancelling an aiosqlite connect while a connector is still returning a handle can orphan the handle. Shield the open and let the driver take ownership, then queue setup. On interruption stop between settings and queue physical cleanup behind outstanding work. The previous callback-by-callback path remains the fallback for other driver versions.

## Method

Use `research/sqlite_open_634/measure.py` at `165248a` in #636 as a standalone harness. Import the package revision being tested and use only its `current` arm, not the experimental opener substitutions. Run the following in a fresh interpreter for each arm in order A B B A A B B A, where A is before and B is after. `seed` creates a closed, checkpointed 8 KiB WAL fixture. The timings exclude copying, imports, instrumentation and six warmups. Each call checks that the transaction reads `[7]`.

```python
import asyncio
import shutil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from research.sqlite_open_634.measure import counters, sample, seed


async def run(root: Path) -> None:
    source = root / "seed.db"
    seed(source, wal=True)
    print(await counters(shutil.copyfile(source, root / "count.db"), "current"))
    samples = []
    for i in range(126):
        result = await sample(shutil.copyfile(source, root / f"run-{i}.db"), "current")
        if i >= 6:
            samples.append(result)
    print({k: median(s[k] for s in samples) for k in samples[0]})


with TemporaryDirectory(dir="/var/tmp") as folder:
    asyncio.run(run(Path(folder)))
```

Local Btrfs, concurrent test load. In run order, initialization medians were 994, 1,009, 981, 1,033 µs before and 484, 439, 435, 434 µs after. One-shot medians were 1,629, 1,651, 1,610, 1,692 µs before and 1,188, 1,077, 1,071, 1,072 µs after. Earlier non-interleaved exploratory runs were sensitive to changes in system load (even the unchanged reused-read median nearly doubled between runs); don't compare those unmatched timings. The regression check in `tests/sqlite/test_worker_setup.py` asserts work, not time.
