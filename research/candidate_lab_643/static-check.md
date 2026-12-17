# Round 4: offline source diagnostics backed by native snapshots

This standalone check leaves the builder, checked-template and explicit runner APIs unchanged. It does **not** make the tiny template grammar accept window functions. The example uses an ordinary Python t-string factory for a CTE and a `ROW_NUMBER()` report, a reusable prefix in a sibling module, and a separate typed [runtime caller](static_example/consumer.py). The same report can be run without ever invoking this checker.

## Authoring contract

Put one factory in a small UTF-8 `.py` module, optionally starting with a docstring. After `from string.templatelib import Template`, it may import one uppercase constant without aliasing from one plain sibling module (`from .fragments import RANKED`). That sibling may contain a docstring and the one assignment to a hole-free t-string. No package initialization or other imports are inspected; use normal package resolution with no shadowing or global mutation. For example, the actual [factory](static_example/report.py) uses the following pattern:

```python
from string.templatelib import Template

from .fragments import RANKED


def latest_sample(station: int, detailed: bool) -> Template:
    if detailed:
        return (
            RANKED
            + t"SELECT sample_id, quality FROM ranked WHERE station_id = {station} AND position = 1"
        )
    return (
        RANKED
        + t"SELECT sample_id FROM ranked WHERE station_id = {station} AND position = 1"
    )
```

A return can be a t-string alone or the imported fragment plus a t-string. Use ordinary annotated `int` parameters as plain, unformatted binding holes, and a `bool` parameter to select an optional early return followed by a fallback return. No decorators, defaults, computed expressions, calls, loops, assignments in the factory, or general import resolution. The checker reads only the selected source and its declared sibling, as bounded regular files; call sites and module initialization elsewhere are not analyzed.

**What is static:** Python AST analysis finds the sibling fragment, resolves admissible hole names, and discovers both arms from the boolean branch. It does not import, compile to executable bytecode, or call the application. No caller supplies a list of instantiated SQL cases. **What is enumerated:** at most two derived SQL strings, each lowered with the selected dialect and probed with one deterministic synthetic integer tuple (`1`, `2`, … in integer parameter declaration order, repeated at each use). Neither native preparation nor offline matching covers *all* runtime values, dynamically computed SQL or callers that change the rendering. The SQL itself goes to the existing native probe, not a new SQL parser or a ty plugin.

## Capture, then check offline

Capture only already-reviewed SQL against a **private disposable fixture** using the existing probe. The capture side calls `migration_revision(migrations)` on the ordered migration manifest actually applied, then `await capture_snapshot(source, function, probe, revision)`. Use `sqlite_fixture_probe` or `mariadb_fixture_probe` with the named tables. The probe never executes the submitted query. The code below is a minimal SQLite reproduction, assuming the private frozen environment and `TMPDIR` from [README.md](README.md). The MariaDB integration case uses the same capture API over the disposable Unix socket and must run under the designated lock.

```sh
export REPORT_SOURCE=research/candidate_lab_643/static_example/report.py
revision=$(uv run --frozen --no-sync python - <<'PY'
import asyncio
import json
import os
from pathlib import Path

from research.candidate_lab_643.preflight import sqlite_fixture_probe
from research.candidate_lab_643.source_snapshot import capture_snapshot, migration_revision
from snekql import sqlite

migrations = {"001_sample": """
CREATE TABLE station_sample (
    station_id BIGINT NOT NULL, sample_id BIGINT NOT NULL,
    sampled_at BIGINT NOT NULL, quality BIGINT NOT NULL,
    PRIMARY KEY (station_id, sample_id)
);
"""}
revision = migration_revision(migrations)
folder = Path(os.environ["TMPDIR"])
source = Path(os.environ["REPORT_SOURCE"])

async def capture():
    path = folder / "source-demo.sqlite3"
    async with await sqlite.Database.initialize(database=path, pool_size=1) as db:
        await db.migrate(migrations)
        async with sqlite_fixture_probe(path, ("station_sample",)) as probe:
            evidence = await capture_snapshot(source, "latest_sample", probe, revision)
    (folder / "source-demo.json").write_text(json.dumps(evidence), encoding="utf-8")
    path.unlink()

asyncio.run(capture())
print(revision)
PY
)

uv run --frozen --no-sync python -m research.candidate_lab_643.source_check \
  --source "$REPORT_SOURCE" --function latest_sample \
  --snapshot "$TMPDIR/source-demo.json" --backend sqlite --revision "$revision"
```

In normal use, get `--revision` independently from the intended migration manifest, **not** by copying the evidence file's stored digest. The offline command reads no database, starts no server and imports no application. It prints a JSON array with `filename` (basename), 1-based `line` and UTF-8 byte `column`, `kind`, `code` and `repair`. Exit 0 means every derived case is `observed` for that snapshot; exit 1 also covers `invalid`, `unsupported`, `unverified` and `stale`. Python-source refusals identify the unsupported expression/declaration. Native name/syntax evidence points to the branch's t-string and directs the engineer to it or its fragment; native preparation doesn't identify the exact SQL token safely. For example, the SQLite negative case is `invalid/native.name` on the detailed branch's t-string and advises checking aliases and names against the fixture revision. The other branch remains `observed`.

### Provenance, lifetime, and limits

- V1 ties evidence to exact source bytes for the factory and fragment, the entry point, requested backend, ordered migration-manifest digest, observation method, and fingerprints of each derived dispatch and synthetic tuple. It records the actual engine and driver versions and a digest of sampled catalog column facts. Capture re-samples the catalog and compares successful preparation samples against it; the fixture is assumed quiescent. Snapshots contain fixed outcome codes, not SQL, values, driver exception text or catalog contents. The offline checker reconstructs repair text locally, not from snapshot strings.
- Evidence is historical and valid only for the selected source closure, migration digest and captured fixture environment. It has no wall-clock freshness promise or dispatch lease. Changes to source (including comments), target backend, protocol revision or requested migration digest require recapture. Supply fresh evidence after a driver/session/config change; the offline checker does not inspect a live environment, authenticate a snapshot, verify that the fixture truly applied the attested migration manifest, detect drift outside the sampled facts, or claim that unchanged catalog facts imply runtime compatibility. Keep snapshots private and trusted.
- The inherited preflight policy remains: SQLite prepares/binds with `EXPLAIN`; MariaDB prepares the pinned driver's rendered text, never executes it, and declines ambiguous `?`. No SQL sandbox, arbitrary SQL coverage, execution fallback, result-label/type/nullability inference, proof of access scope, or proof of arbitrary Python paths. Keep actual decoding at runtime.

## Observed controls

- SQLite: an error in the detailed branch was found from source even though that edited application was never called. The fallback branch still prepared. With valid source both branches passed, then changing only the sibling file made the earlier evidence stale.
- MariaDB: both valid branches prepared and returned their expected records when run separately at runtime. Renaming `quality` while leaving source unchanged made the old evidence stale for the new requested revision. Fresh capture rejected both branches because the missing column was in the common CTE.
- Unsupported top-level code in either module did not create its side-effect sentinel; a computed interpolation was refused with a location and no leaked expression. Removing recorded fixture versions also prevents an observed result. A legacy SQLite REAL in the declared integer-affinity `quality` column left native preparation and the sampled catalog unchanged but failed the ordinary integer decoder.
- TDD on the confirmed seams: the first SQLite CLI/native branch test failed before a standalone checker or capture adapter existed, then passed against real preparation output. The missing-version test initially returned exit 0 and now returns `unverified`. The imported consumer checks `Read[LatestSample]` and `int | None` with stock ty; no SQL inference is attributed to ty.

**Falsifiers:** a positive result for an undiscovered or stale branch, capture requiring application execution, or a repair that routinely cannot locate the offending branch would undercut this approach. If routine report composition needs imports/computation outside this small closure, this path may cover too little to justify maintaining source/snapshot pairs. Compare this evidence separately from authoring ergonomics or runtime correctness; no winner is selected.
