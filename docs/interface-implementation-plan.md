# Implement the interface, one working query at a time

**#603 / draft #609 · 2026-12-12 · implementation record.** The
[interface design](design-checkpoint.md) defines behavior; the
[default contract](default-nullability-contract.md) defines the backend lists.
Keep the work in this pair. Do not copy the research overlays into production.

## Start with `Item.active`

The first observable change is deliberately small. A SQLite `Integer` field with
Python `default=True` and SQL `server_default=False` must accept omission, produce
`True` in Python and bind that concrete value on INSERT. An independent writer
omitting the column must get zero. This exercises the split without requiring a
new read mode, changing JSON or relaxing any constraint.

1. Start with a failing imported consumer using the `active` declaration from
   [Item](design-checkpoint.md#one-example-from-declaration-to-result). Check the
   exact field type, then make the declaration work at runtime as well. Removing
   only `default=True` must make the argument required even though the SQL fallback
   remains. Do not turn the SQL parameter into a dataclass omission signal.
2. Check construction with omission and explicit `False`. Carry the independent
   SQL fact from the SQLite `Integer` signatures and implementation in `storage.py`
   into the bound column in `model.py`. Do not replace the Python value with a
   pending marker. No application validator or factory runs to bind the SQL literal.
3. Check public `scaffold`, then `database.verify` against independently specified
   tables with matching and differing defaults. Check actual insertion through
   `tx.execute` and selection through `tx.fetch_one`, including the independent
   writer case. Use the same physical fact for rendering and comparison, not two
   translations of the Python default.
4. Add the counterexample `default=False` **without** a SQL default. An existing
   `DEFAULT 0` is still different. Repeat for MariaDB `Boolean` on an isolated
   server. This closes the original ambiguity; it does not yet complete Item.

Each step is a red → green cycle, not a batch of tests in advance. Use public
results for assertions. File names below are implementation landmarks, not test
interfaces. Keep negative controls isolated so an unrelated import or overload
failure cannot pass the test.

## Baseline and integration order

The planning pass inspected `origin/main` at `16d0d5a` separately from the design
branch at `8e2b105`. The implementation integrated that mainline at `fb7f69b`
before editing production. This retained the JSON alias and discriminator cases,
transaction cleanup, limited single-row reads, collection membership and row-witness
diagnostics.

**Observed red:** In a clean export of `16d0d5a`, ty 0.0.84 checked the first two
Python blocks of the checkpoint as a model module and an imported consumer inside
`async def example(tx: db.Transaction)`. It reported three `no-matching-overload`
sites: `Integer(server_default=False)`, `fetch_one(parse="no")` and
`fetch_all(parse="strict")`. Removing each keyword separately eliminated only
its diagnostic. Omitting all three yielded zero diagnostics. This measures call
acceptance, not inferred result precision, runtime support or a successful write.

**Existing controls:** 209 tests passed on that export across class-body models,
literal defaults, nullable table presence, optional JSON on both backends, named
projections and raw validation. The draft's 18 typing research checks and seven
Pydantic/driver checks also passed there. These are baseline counts, **not** tests
of the target. Several existing tests deliberately specify a different contract.

## Then complete the worked example

### 1. Separate SQL facts from Python values

- Carry omission, explicit SQL NULL and a concrete SQL default as distinct states.
  Use the backend constructors in `storage.py` and `mariadb/storage.py`, keeping
  their field-specifier typing. Share only the actual declaration facts. Check
  factories, `GenCol`, explicit pending, `complete`, foreign keys and aliases;
  exercise explicit overrides and absent generated values through RETURNING.
- Audit every use of `nullable` **before** changing the ordinary-column default.
  `ModelMeta` currently derives physical permission from the annotation; `Attr`
  also uses that flag to accept or reject a Python `None`. Changing only the
  default could let a successful `Col[str]` read return `None`. Send actual values,
  including `None`, to the application's Pydantic contract instead. Preserve
  pending handling separately. Keep primary and composite keys, identity, foreign
  key constraints, DDL and catalog checks on the physical facts.
- Keep a third fact for **query-introduced absence**. Audit `_materialization_shape.py`,
  `_output_provenance.py`, `_named_projection.py` and expression propagation. A
  nullable SQL source with a non-null logical contract must remain selectable into
  a non-null field; bad data fails at read time. A LEFT JOIN can genuinely add an
  absent side. Test both a missing row and a present row with all NULL fields.
- Give `describe`, `_schema_plan.py`, backend DDL and `_schema_shape.py` one view
  of the bound facts. Metadata inspection runs no factory and performs no I/O.
  Keep published schema expectations explicit in fixtures; do not rewrite applied
  history or infer live changes from application annotations.

**Exit:** `Item` constructs with a pending ID, required dictionary, defaulted bool
and optional note. A non-null Python field over nullable storage rejects an actual
SQL NULL on a parsed read; the inverse accepts Python `None` and leaves SQL
enforcement to the database. Constructor and query types do not follow SQL flags.

### 2. Establish the parameter and result paths

- At field binding retain the application and full Pydantic contracts. Share an
  adapter when identical. For `Json[T]` validate application values as `T`, but
  use the full declaration for driver input and round-trip dumping. Preserve
  unrelated metadata, nested markers, constraints and custom serializers. No
  choice based on the input object's runtime type.
- Follow a value through `storage.py`, `_model_materialization.py` and
  `_query_compile.py`. Bind Python-mode `round_trip=True` output unchanged for
  inserts, assignments, conflicts, predicates and membership. Check a validator
  with a visible transformation so accidental double application is detectable.
  Explicitly test the `Json[str]` distinction, both null inputs, and a driver that
  cannot bind an application serializer's output.
- The current `_json_wire.py` handles aliases, computed keys and discriminated
  unions. Compare the chosen public Pydantic behavior with those actual fixtures
  before removing code. A round-trip flag alone is **not** a proof of alias
  compatibility. If a valid document can quietly populate the wrong field, stop
  that path rather than silently accepting it. Preserve UTC versus civil meaning
  and test explicit UUID, time and Decimal serializers before changing their paths.

**Exit:** SQLite and MariaDB insert and read the payload without an intermediate
JSON conversion. Pending objects remain unchanged. Parsed field selections and
whole rows agree. The Python Boolean path does not turn an arbitrary number into
truth by hand.

### 3. Deliver all three read modes on Item

- Carry a single per-execution policy through `runtime.py`, `_query_plan.py`,
  `_query_codec.py` and `_query_materialize.py`. Don't mutate a reusable query or
  let a cached decoder retain another call's policy. Start with `fetch_one` on the
  same Item in all modes; then cover lists, optional rows, streaming and RETURNING.
- Resolve shape and presence before parsing. `parse="no"` packages raw slots
  directly, avoiding `Attr.decode`, aggregate normalization and model/projection
  construction. Validate row width and never expose hidden presence slots.
- Check the exact public types with ty: `Item[db.Row]`, `list[dict[str, int]]`
  for selected payloads, and `db.Unparsed[Item[db.Row]]` for an unchecked row.
  Reject unchecked field access as a trusted model and insertion of a result.
  A dynamic mode includes the unchecked alternative at the call level; a list
  isn't a mix of trusted and unchecked rows. Keep `Unparsed` free of runtime
  wrappers. Require negative diagnostic locations as well as clean positives.

**Exit:** run the complete Item example against SQLite, then the equivalent
MariaDB model with native `Boolean` and `Json`. Check default parsing of `1`,
strict rejection of a driver integer for bool, strict success for the selected
JSON field and raw mapping contents. Record actual driver types per backend.

## Extend without creating a second policy

| Order | Public behavior to prove | Implementation focus and stop condition |
| --- | --- | --- |
| 4. Result shapes and failures | Scalar, tuple, joined, named, raw, chunked and RETURNING results across all modes. | Reuse the execution policy in `_value_decode.py`, `_named_projection.py`, `_raw.py` and the backend raw factories. Keep native raw parameters; `result=` describes the packaged row. Preserve shape and cardinality errors. Reject a leaked value or a partially delivered failing batch. |
| 5. Effects and diagnostics | Invalid rows fail a list. A stream closes after withholding its failing batch. Escaping and caught RETURNING errors have different transaction outcomes. | Exercise transaction and savepoint contexts, commit evidence and redacted public errors. Check row offsets across batches, cancellation, cursor release and a following query. Don't implement implicit rollback or replay on a parse failure. |
| 6. Operations | SQLite text Decimal equality is textual; ordering, ranges, extrema and arithmetic fail before I/O. Native numeric operations and ordinary integers retain their own semantics. | Follow labels, both sides of comparisons, joins, aliases, CTEs, aggregates and set operations through `expressions.py`, `_value_expression.py` and `_output_provenance.py`. Retain runtime guards. Reject a bypass or an ordinary integer regression, not just an incorrect direct method call. |
| 7. Backend defaults | Complete the [positive lists](default-nullability-contract.md#initial-supported-forms), including safe quotes, explicit NULL, UTC clocks and negative cases. | Check backend rendering, independent catalog drift and actual omission, not just generated SQL against itself. Keep unverifiable MariaDB Decimal/JSON forms unavailable. Do not report unknown expressions or indistinguishable clauses as verified. |
| 8. Public surface | Read-only `describe`, exports, examples, safe inspection and practical consumer checks agree. | Synchronize backend exports, guides, bundled examples and affected decision records. Measure representative scalar, structured and streaming reads without weakening correctness. No implicit I/O. |

## Public test boundaries and completion

The earlier typing work covered imported model construction and typed query results;
the driver research covered Pydantic and binding directly. The maintainer confirmed these three public boundaries together:

- **Imported models and query consumers:** ty plus public constructors, `complete`
  and `describe` catch type/state and declaration errors, not database behavior.
- **Query compilation and schema:** `compile`, `scaffold` and `database.verify`
  check SQL, bindings and catalog evidence, not the validity of all stored data.
- **Real transactions:** SQLite and disposable MariaDB through the public builder
  and raw methods check actual read/write effects, invalid data, streams, errors
  and cleanup, not every server version or deployment environment.

Prioritize the focused suites closest to the change, then run the repository gates:

```bash
PYTHON_CONTEXT_AWARE_WARNINGS=1 uv run snektest tests
uv run ty check
uv run ruff check .
uv run ruff format --check .
git diff --check
```

Before the first change that invalidates a research baseline, preserve its original
fixtures and evidence and move the relevant positive and negative controls onto the
real package. Don't keep an experiment that depends on a missing feature as a
permanent production test, silently skip it, or weaken its expectations to pass.
Report any unsupported cases, tests not run and remaining evidence in #603 / #609.

## Implementation evidence

The draft implements the [declaration and result decisions](adr/0024-independent-declaration-and-result-contracts.md).
Use these entry points to check individual claims, rather than treating a passing
research overlay as a passing implementation:

- [Item declarations](../tests/fixtures/interface_items.py), [imported callers](../tests/fixtures/interface_consumer.py.txt)
  and [the typing harness](../tests/experimental/test_split_defaults_610.py)
  cover both namespaces, including rejected inputs and unchecked misuse. The
  [transaction examples](../tests/runtime/test_interface_item.py) exercise the
  same declarations against both drivers.
- [SQLite defaults](../tests/runtime/test_independent_defaults_603.py) and
  [MariaDB defaults](../tests/runtime/test_independent_defaults_603_mariadb.py)
  use independent SQL writers, catalog checks and deliberate drift. Compare with
  [declaration inspection](../tests/test_describe.py), which never runs a factory.
- [Driver values](../tests/runtime/test_pydantic_values_603_drivers.py),
  [parse failures and cleanup](../tests/runtime/test_parse_603.py),
  [native reads](../tests/runtime/test_parse_603_mariadb.py) and
  [join presence](../tests/runtime/test_join_presence_609.py) check what actually
  reaches the application. Presence witnesses are private; grouping, DISTINCT
  and UNION collapse on visible values. A scalar subquery still has SQL's single
  NULL result for both an empty subquery and a selected NULL.
- [Decimal controls](../tests/experimental/test_decimal_storage_capabilities_606.py)
  exercise the package rather than a second storage generic. Storage identity is
  not always visible to ty, so runtime guards are part of the contract.
- Run `uv run --frozen python -m benchmarks.interface_reads` for a local SQLite
  smoke measurement: scalar IDs, whole Item results and 100-row batches over
  1,000 rows. It times complete reads within one transaction, not startup,
  insertion or a comparison against a previous release.
