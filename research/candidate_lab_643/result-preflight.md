# Checkpoint 5: a result contract can disagree with valid SQL

Native preparation and result compatibility are separate. A SELECT that the backend can prepare can have duplicate labels, different labels from the Python record, or an incompatible non-NULL representation under the pinned driver. A catalog `NOT NULL` flag alone also cannot justify a non-optional field projected from a LEFT JOIN. These checks are independent of whether the SQL came from a builder, a template, or handwritten SQL. No authoring API or earlier probe changed.

## Use the standalone check

Pass the **actual** `Read[T]` (complete SQL, dialect and native binds) and a separate ordinary dataclass type. For example, on the fixture in `tests/experimental/test_candidate_lab_643_results.py`:

```python
from dataclasses import dataclass

from research.candidate_lab_643.core import Dialect, raw_read
from research.candidate_lab_643.preflight import sqlite_fixture_probe
from research.candidate_lab_643.result_preflight import check_result


@dataclass(frozen=True)
class Card:
    reading: int
    calibration: str | None


read = raw_read(
    Dialect.SQLITE,
    "SELECT i.reading AS reading, c.caption AS calibration "
    "FROM instrument i LEFT JOIN calibration c ON i.calibration_id = c.id "
    "WHERE i.id = ?",
    (1,),
    lambda row: row,
)
async with sqlite_fixture_probe(path, ("instrument", "calibration")) as probe:
    outcome = await check_result(probe, read, Card)
```

Use the MariaDB fixture probe and `%s` on MariaDB. This operation does not construct `Card`, call the `Read` decoder, or execute the submitted SELECT. It uses the existing SQLite `EXPLAIN` or MariaDB `PREPARE`/deallocate path and the sampled catalogs. A separate application read may still use an explicit typed decoder with the ordinary runtime adapters.

Use trusted dataclasses with resolved `int`, `str` or `Decimal` annotations, including unions of those types and `None`. The labels are the dataclass field names, irrespective of order. Annotations describe accepted exact **driver values before any conversion** in this experiment; defaults, constructor behavior, custom converters and type-level restrictions are not interpreted. String annotations and unsupported annotations remain unknown, not evaluated.

## What the evidence means

| Layer | What the check uses | What it does not prove |
| --- | --- | --- |
| Native preparation | Exactly the supplied dispatch and binding tuple; the existing fixture procedure only | Row execution, driver results, or general SQL support |
| Explicit result labels | Each `AS` label in the fully recognized SELECT, including repeated labels | Cursor metadata for unrecognized SQL or record construction |
| Catalog facts | The sampled source column's native type and declared nullability | Presence of joined rows, NULLs in a particular result, or stored value classes |
| Non-NULL category | MariaDB direct `INT`/`BIGINT`, `VARCHAR`/`TEXT`, and `DECIMAL(p,s)` map to `int`, `str`, and `Decimal` on the pinned stock driver. SQLite recognized integer and text declarations provide **nominal** categories only; SQLite `DECIMAL` is unknown here. Each fact carries its basis. | Value conversion for arbitrary expressions, SQLite storage class, custom converter settings, or that any qualifying row exists |
| Result NULL evidence | A directly projected column can lose its catalog `NOT NULL` guarantee when its source is on the optional side of a LEFT JOIN. A recognized `WHERE` predicate can exclude NULL for its own column and prove its alias is present on remaining rows. The catalog flag is kept separately. | That OUTER JOIN misses or catalog-permitted NULLs actually occur; foreign-key, CHECK, or arbitrary predicate implication |
| Observed values | Only a separate ordinary transaction and decoder see or validate real values | Correctness of another invocation |

- **Supported** means the declared labels and recognized evidence agree within the subset (including nominal evidence on SQLite). It is not a proof token or a reason to skip decoding. A looser annotation that admits the observed category or NULL is not itself a finding.
- **Invalid** means a label/duplicate mismatch or a MariaDB non-NULL driver category outside the annotation in the recognized direct projection. The latter is a mismatch of representation promises, not a claim that the WHERE clause returns a violating row. Native preparation failures are returned separately.
- **Unknown** includes unsupported SQL or fields, unsampled metadata, conflicting nominal SQLite types, and strict non-NULL requirements not discharged by the recognized rules. A nullable declaration and a LEFT JOIN are *possibilities*, not proof NULL appears. The checker suggests adjusting the contract or adding an explicit restriction only when discarding NULL rows is intended.
- **Stale**: optionally reuse `prepared=prior.native` to compare a different contract without re-preparing. The existing preflight check requires the same active probe, exact dispatch/bind values and types, and unchanged sampled catalog facts. Known changes return a stale finding; check fresh after inspecting the change. Neither fresh nor reused evidence locks the schema through dispatch.

Diagnostics carry a fixed `code`, a `location` such as `projection[2]`, a half-open character span where applicable, and repair guidance. They do not echo SQL, bindings, backend errors or returned values. `facts` separately exposes explicit output labels and sampled schema metadata so the caller can relate each finding to the query. No database or application data is inferred from those labels.

## Deliberate SQL boundary

The recognizer fully matches at most 8,192 characters: uppercase keywords, simple lowercase unquoted identifiers, an aliased table, explicit `alias.column AS label` projections, and optionally one `LEFT JOIN` or `JOIN`/`INNER JOIN` with conjoined cross-alias column equalities. Optional `WHERE` is a conjunction of `alias.column IS NOT NULL` and `alias.column = <dialect marker>`. These predicates must be true of any surviving row, even when a bound NULL yields an empty result. A restriction on one right-side column can remove the artificial NULLs for the right alias, but does **not** make a different catalog-nullable column non-null. No additional inference from ON equalities is attempted. Comments, quoted names, wildcards, OR, CTEs, ordering and other shapes receive no result facts, even if they prepare successfully.

One opaque projection form (`FUNC(alias.column) AS label`) is understood for **labels only**. All category and NULL facts for that SELECT remain unknown, including on adjacent direct projections: SQLite can emit a synthetic aggregate row containing NULL in a bare, declared-NOT-NULL column, even after the underlying WHERE eliminates all inputs. This is intentionally more conservative than trying to classify functions or prove their semantics. The recognizer does not augment the checked-template authoring grammar and is not an SQL sandbox.

## Controls, red → green, and reproduction

- SQLite's first live trace was red before the result operation existed. Matching optional contracts then passed and a stricter LEFT JOIN contract reported `unknown/result.nullability` at the projected field, despite a non-null catalog column. Separate execution confirmed both a matched caption and a NULL caption. Both engines then verified the `IS NOT NULL` positive and weaker-filter controls; the positive compilation/schema case had been red as an unsupported shape before adding explicit restriction rules.
- Native preparation accepted both duplicate aliases and incorrect result names on both engines. The result check rejected them. An OR outside the recognized conjunction stayed unknown. The aggregate trace was initially red because an aliased aggregate had no per-field facts; recognizing its label now yields explicit unknowns. A mixed aggregate on SQLite actually returned two NULLs, including its adjacent bare field. Preparing an opaque `ABS` expression succeeded without evaluating it; a separate ordinary read of that same SQL and binds failed on integer overflow.
- MariaDB changed `reading` from `BIGINT` to `VARCHAR` without changing the query or binds. Prior evidence became stale, fresh preparation succeeded, and the same integer contract became invalid; `int | str` accepted the new direct category. Ordinary execution later returned a `str`. The same `DECIMAL` field separately returned a `Decimal` on MariaDB and a `float` on SQLite; SQLite did not receive a positive Decimal result finding.
- SQLite stored a REAL in the declared integer-affinity `reading` field. Fresh native preparation and the declaration-level comparison were still supported; the same actual dispatch failed the ordinary exact-integer decoder. Stock ty checked the imported ordinary runtime consumer, not database values.

Run from the checkout root with the private frozen environment described in [README.md](README.md). These two commands are independent focused repetitions; the MariaDB test uses only its disposable Unix-socket server:

```sh
uv run --frozen --no-sync snektest tests/experimental/test_candidate_lab_643_results.py::sqlite_nonnull_catalog_does_not_discharge_left_join_nullability
flock /tmp/sq603-maria.lock env PYTHON_CONTEXT_AWARE_WARNINGS=1 \
  uv run --frozen --no-sync snektest tests/experimental/test_candidate_lab_643_results.py
```

**Falsifiers:** a supported finding for an incompatible direct MariaDB value under the same pinned runtime settings, an incorrect explicit label, a false non-null deduction within the recognized fragment, or an unsafe action to obtain evidence would invalidate the corresponding claim. If typical statements fall outside this narrow fragment, this check may not repay its maintenance cost. The evidence supports detecting bounded contradictions, not picking an authoring winner or replacing runtime validation.
