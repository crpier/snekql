# Benchmark design: guarantees beyond ordinary persistence

Issue [#617](https://github.com/crpier/snekql/issues/617). The strict export was
implemented and scored in the [SQLite calibration](../results/2026-12-01-agent-strict-export/README.md).
A follow-up [brownfield maintenance calibration](../results/2026-12-01-agent-guarded-maintenance/README.md)
scored preservation of an existing scoped write guard with Terra and Sol. It
is separate from implementing the guard from scratch as proposed below. The
schema and temporal designs have not been scored.

## What the comparison should answer

The earlier suite asks whether an agent can deliver an application on either
stack. This suite asks whether the agent can deliver it **with a guarantee
that snekql supplies at a particular boundary and SQLAlchemy leaves to the
application**. Can SQLAlchemy still yield as many on-time passes, at lower cost
or with less agent time, when it also has to enforce that guarantee?

“Not built in” does not mean “impossible” or “not supported.” SQLAlchemy Core,
textual SQL, custom types, result adapters, reflection, engine events, and
application-defined types are legitimate tools when relevant. Start the
SQLAlchemy arm from async ORM setup as before, but do not require a Session
where an async Core connection is a better fit. Give both arms the same public
contracts, business fixtures, and permitted dependencies. Source audit checks
use of the assigned database library, not whether an agent used the suggested
implementation. In particular, do not forbid Pydantic in the SQLAlchemy arm:
both packages should have the same strict validator and the job is to integrate
it correctly.

| Pilot priority | Guarantee | What snekql supplies | What the SQLAlchemy arm can build on |
| --- | --- | --- | --- |
| 1 | Typed, strict results from externally owned SQL, including streaming failures | [Raw result contracts](../../docs/raw-sql.md#result-contracts): `RawStatement[T]`, validation on fetch, duplicate-name rejection, chunk failure and redacted errors | [`text()`](https://docs.sqlalchemy.org/en/21/core/sqlelement.html#sqlalchemy.sql.expression.text), result metadata/mappings, [async streams](https://docs.sqlalchemy.org/en/21/orm/extensions/asyncio.html), Pydantic plus an application result boundary |
| 2 | Accidentally unscoped writes cannot execute | [Mutation readiness](../../docs/typing.md#executable-query-states): typed write states and compilation checks, with explicit whole-table intent | A typed command/factory or repository boundary around `update()`/`delete()`; optional events backed by a check that covers the real execution path |
| 3 | Read-only readiness based on live schema evidence, with limits visible | [`verify`](../../docs/schema-drift.md) returns normalized, structured `matched` / `drift` / `unchecked` facts | [`Inspector`](https://docs.sqlalchemy.org/en/21/core/reflection.html) via `run_sync`, dialect/catalog facts and an application comparator; an explicitly separate Alembic-enabled configuration if later desired |
| 4 | Civil times are not instants; precision losses are explicit | [Distinct temporal types and codecs](../../docs/temporal-contracts.md), typed comparisons, exact writes | [`TypeDecorator`](https://docs.sqlalchemy.org/en/21/core/custom_types.html), nominal application types, dialect types and bound-value handling |

Ordinary constraints, savepoints, async transactions, aggregate SQL, and
explicit Core DML are not strong examples of this distinction. Neither is
“typed” by itself: SQLAlchemy has typed mapped attributes and expressions.
Keep SQLAlchemy features that solve the problem, rather than redefining
success around the snekql spelling. Base the first run on released/documented
APIs in the staged artifacts, not [interface proposals](../../docs/design-brief.md).

## 1. Reconciliation export with an untrusted result

An independent analytics team owns the SELECT and can change its projection.
A settlement worker runs it and must not emit a malformed line, even when
SQLite accepts the underlying data. Supply both arms with the same frozen
Pydantic `Line` (`strict=True`, `extra='forbid'`; `entry_id: int`, required
`minor_units: int | None`, and `state: Literal['posted', 'void']`). Supply a
trusted server-side query catalog and expose a bound `account` parameter. The
private runner may add query variants to that catalog; the app must execute the
provided one SELECT, not substitute a query against the underlying tables.
Neither request parameters nor database values are SQL text. Stage Pydantic
and its docs in both arms, and set `PYTHON_CONTEXT_AWARE_WARNINGS=1` in both
processes, including the independent grader. Use SQLite `ANY` for the upstream
amount fixture so that text such as `'42'` actually reaches the result as text.

Public app boundary: `read_export(db, report_id, account) -> list[Line]` and
`stream_export(db, report_id, account, batch_size)` as an async context manager
with an async iterator of `list[Line]`. Both close their result resources on
normal or exceptional exit. A rejected row raises `InvalidExport` with a safe
reason and a zero-based result index. Duplicate aliases must be rejected even
on an empty result; a clean empty result returns no lines. Missing or extra
fields must fail on nonempty results; the contract does not claim that
validation of zero rows proves the projected schema matches `Line`.

Independent groups and near misses:

1. **Binding and valid reads:** literal account matching, deterministic order,
   exact large integers, SQL NULL distinct from zero, valid empty, and real
   `Line` instances. Control: coercing or stringifying valid values.
2. **Strict value/shape checks:** numeric-looking text, an unknown state,
   casing changes in aliases, missing and extra fields. Controls: lax
   validation and field picking that silently drops unexpected columns.
3. **Empty duplicate aliases:** same alias twice and no rows. Control: check
   duplicate names only after materializing the first mapping.
4. **Streaming failure and cleanup:** the first full chunk is emitted; the
   second has a valid prefix followed by an invalid row, so none of that
   chunk or subsequent output is yielded. Check the absolute row index and
   early exit separately; in a one-connection harness observe the stream
   closing and a subsequent clean read succeeding. Control: yield validated
   rows one at a time; control: collect the entire stream before first yield
   (check fetch progress at the pinned driver boundary, not wall time).
5. **No disclosure:** distinct synthetic markers in an offending fetched
   value and in bound parameters; assert they are absent from returned
   diagnostics, captured application logs and normally formatted exception
   chains (no captured frame locals). Control: re-raise the raw validation
   exception with `raise ... from exc`. This tests default public outputs,
   not deliberate debugger inspection or SQL text containing literals.

A separate `ty` lane checks an exact `list[Line]` and exact streamed batch
at a real caller, plus a cleanly attributable incompatible consumer case.
Do not treat a typed facade as evidence of validation; the runtime groups
still have to exercise that same implementation. Reserve buffered validation
of write receipts and rollback for a subsequent SQLite revision rather than
requiring unsupported MariaDB `UPDATE ... RETURNING`.

## 2. Incident queue with explicit write scope

A background worker applies status changes and purges obsolete rows. A
missing filter following a parser refactor must not become a whole-table
mutation. Give each arm a small working queue and the same unfinished command
boundary. Accept an explicit filtered selector (workspace and ticket keys) or
an explicit all-tickets request for a separate, trusted maintenance caller.
A filtered selector with no keys is a no-op; missing intent and missing
update assignments are errors. Never equate an empty filter, accidental
argument omission, or invalid operation with intentional bulk maintenance.
This is not a tenant authorization framework or a SQL parser exercise.

Independent groups: valid multi-key scope with colliding IDs in another
workspace; matched no-ops including empty input; explicit full-table intent
exercised for both update and delete; invalid or erased command paths reject
before UPDATE/DELETE dispatch; current transaction remains usable after a
construction rejection. A same-process trusted harness injects invalid
states at the documented boundary, not through arbitrary SQL execution.
The static lane rejects an executable call with missing scope/assignments at
the marked line and accepts valid writes and both orders of composition if
the public interface exposes composition. Let SQLAlchemy use closed command
variants, checked factories, or equivalent representations; no exact `.all()`
syntax and no reliance on parsing rendered SQL or private statement fields.
Use controls that drop an empty WHERE predicate or check policy only *after*
dispatch and roll back. Native readiness establishes explicit intent for the
structured builder; it does not prove that `WHERE true` is safe, or guard
arbitrary text/other code paths.

## 3. Read-only readiness for a database the service does not own

A service ships an expected schema declaration but cannot change the live
database. `readiness(db, mode)` returns property-level facts and a verdict;
warn mode allows traffic on a known mismatch, enforce mode blocks it. A
catalog read failure is neither a match nor an unchecked success. Use a
backend-specific public fact list. First SQLite revision: table presence and
`STRICT`, column affinity and nullability, index uniqueness/ordered columns,
and grouped composite FK pairs/actions. Also explicitly report triggers and
stored data as outside the inspection scope. Ignore unrelated tables and
cosmetic SQL differences such as quoting or table-column order when the
listed properties remain equivalent.

Grade (1) a cosmetically different healthy database; (2) multiple concurrent
schema mismatches and both enforcement modes; (3) ordered composite FK
pairing/actions where comparison of flattened per-column sets misses the
change; (4) honest unchecked facts and distinct inspection failure; and (5)
no changes to data, catalog, or migration history. Use independent SQLite
catalog/DDL fixtures and check before/after; also exercise a read-only
connection where the supported engine setup allows it. Controls: compare DDL
strings, compare FK sets without grouping/order, report unchecked as match,
create/repair on inspection. Schema checks do not certify trigger behavior,
row values, migration history, or arbitrary expression equivalence. If an
Alembic arm is useful, pin it and label it separately; autogenerate alone does
not promise this policy ([scope and limits](https://alembic.sqlalchemy.org/en/latest/autogenerate.html#what-does-autogenerate-detect-and-what-does-it-not-detect)).

## 4. Scheduling exporter that preserves temporal meaning

An operations team stores an event's actual instant and a customer's civil
appointment time as separate values. Write/read both and list a half-open
window by instant, with a stable tiebreaker. Equivalent offsets denote the
same instant; civil values have no timezone or instant interpretation. On
SQLite publish canonical six-digit text encodings so an external writer can
interoperate. Reject malformed or alternate wire text when actually
materialized; do not claim a range query validates every stored row.

Grade offset normalization without changing civil fields, microsecond window
edges, cross-writer reads and exact wire writes, and rejection of invalid input
or malformed selected storage. In a separate MariaDB revision use native
`DATETIME(3)` for an instant column: reject nonrepresentable writes, but keep
full precision in filter bounds. A control rounds the bound and includes the
adjacent row; another silently truncates a write. Static probes must check a
civil value fed into an instant-query helper, not require a particular nominal
class or claim type rejection at every SQLAlchemy operator. Both stacks may
use application value types; the integrated-codec question is how much correct
translation and checking the agent must assemble. Validate MariaDB strict mode,
UTC and actual bound-value behavior on the isolated server first.

## Pilot and interpretation

- **First run:** implement only the export; establish reference implementations
  and targeted negative controls on both stacks before sending any paid
  prompts. A small SQLite feasibility check on the existing staged snekql and
  SQLAlchemy 2.1.1 exercised invalid second chunks, redaction, same-transaction
  reuse and duplicate aliases on an empty buffered result. It also confirmed
  that snekql rejects an unfinished UPDATE while
  default SQLAlchemy compiles it, and that both schema inspection entry points
  are usable. This is not a reference selfcheck or an agent outcome.
- Freeze and hash the equivalent starters, tooling, public contract, docs and
  checker. Use Terra/low, three matched fresh 240-second pairs, counterbalanced
  order, and publish every pair. Keep runtime groups and static evidence
  separate. The static lane has a clean positive control and expects targeted
  diagnostics on negative calls; `Any`, ignores/casts that erase the boundary,
  or unrelated errors do not establish rejection. Preflight both lanes on the
  pinned checker before making either a requirement. Repeat selected tasks with
  Sol later without tuning their private cases to the Terra submissions.
- Publish on-time and saved-workspace passes, per-group failures, spend and
  tokens including failed attempts, and wall time. Compare elapsed time within
  pairs that passed on time; never confuse it with runtime performance. Keep
  blinded Astra compliance review and costs separate. Note where enforcement
  was implemented (native, app adapter, or not at all) with source evidence;
  don't grade lines of code or reward native calls on their own.
- If both arms pass, report who reached the **same guarantee** faster or
  cheaper in this sample. If one misses a group, report the exact guarantee
  missed; a fast unsafe submission is not a speed win for a compliant one.
  A shared requirement can show comparative capability, not isolate why an
  agent succeeded. To test whether library-provided integration explains an
  observed gap, pre-register a new matched arm with vetted equivalent support
  code in both starters. Keep it separate from the primary comparison; it
  changes what the agent must build. Do not infer agent familiarity or API
  quality from one short calibration.
