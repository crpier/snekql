# Greenfield feature coverage

These tasks measure whether fresh agents can build working applications using
comparable capabilities, not whether they reproduce one library's syntax.
SQLAlchemy's async mapped setup and Core operations are both allowed. A task's
public result and schema contracts are matched within a backend; neither query
shape nor use of a preferred feature is required unless the task publishes a
feature-specific requirement with comparable latitude in both stacks.

| Task | Observable skills | snekql counterpart | SQLAlchemy counterpart | Status |
| --- | --- | --- | --- | --- |
| Receiving manifest | Composite constraints, independent writers, repeatable install, atomic rollback after a meaningful late error | Composite FK/CHECK or migration DDL, transactions, batch inserts, correlated sums | Mapped constraint metadata or DDL, async transaction, batched inserts, grouped outer report | SQLite implementation and scorer controls |
| Conference-session report | Correlated child sets, aggregates, named rows, event isolation, half-open ranges, NULL distinct from zero | `scalar`, named `.project`, expressions | Scalar subqueries, labels, `.mappings()` | SQLite implementation and scorer controls |
| Bounded conference report | Same report, with DB-side reduction observable as a 12-row transfer budget | Correlated/grouped aggregates, named results | Scalar or grouped subqueries, mapped rows | Separate SQLite scaling revision |
| Allocation ledger | Idempotency, batched writes, expiry, snapshot cursors, versioned reads; separate bounded-I/O revision | Typed writes and reads, explicit transactions, batch conflict handling | Mapped or Core bulk writes and async queries | Existing SQLite calibrations, separate difficulty anchor |
| Contact-alias import | Borrowed transaction, per-item recovery, whole-call rollback without rolling back caller work | `Transaction.begin_nested()` or equivalent behavior | `AsyncSession.begin_nested()` or equivalent behavior | Designed, trusted caller needed |
| Catalog corrections | Exact changed-row receipt, rollback, edition isolation, empty-parent related view | Typed `RETURNING` on SQLite or keyed readback, named/whole-model left joins | Typed returning or readback, left joins, mapping | Designed |
| Helpdesk queue | Repeated table roles, unmatched vs NULL fields, mixed-sort keyset | Alias for owner, named projection over left join | `aliased`, `outerjoin`, labeled mapped columns | Designed |

## Next transactional task: contact aliases

`initialize(db)` creates the directory tables. `import_contacts(work, directory,
entries, mode)` receives a live caller-owned transaction/session. Each entry
contains a fresh integer contact ID and ordered integer alias IDs. Aliases are
unique per directory. `keep_valid` returns ordered `added` or `taken` outcomes;
a rejected entry leaves no contact or alias and reports the first unavailable
alias in input order. `atomic` raises `AliasTaken(index, alias)` and discards
only this call's work. The caller still controls its unrelated writes and
commit. An unrelated storage failure must escape, not become a `taken` result.

Private cases: directory scoping and order; alias prefix cleanup and reuse;
atomic failure between two caller marker writes; a successful import followed
by caller rollback; and a late unrelated failure that must escape. Controls
must separately catch early commit, rollback of the caller's transaction, and
mislabeling operational failure. Require matching outcomes, not a savepoint
count. The trusted same-process driver must establish a real outer SQLite
transaction before the first savepoint; a JSON-only wrapper cannot pass a live
unit of work, and releasing an outermost savepoint otherwise commits SQLite.

## Other independent tasks

- **Catalog corrections:** skip missing or unchanged rows, bump changed rows'
  exact revision, return post-images in input order, and roll everything back
  after a later rejected write. A separate `contents` report includes empty
  sections and excludes unpublished pages without dropping parents. Grade
  no-op, revision above 2⁵³, edition isolation, trigger rollback, and the
  separate related read. SQLite can use `UPDATE ... RETURNING`; keyed readback
  within the same transaction is valid. MariaDB may need the latter path. Do
  not grade matched or changed rowcounts as if equivalent.
- **Helpdesk queue:** join the same directory as opener (required) and owner
  (visible only if active). An active owner with a NULL name must retain their
  ID; inactive and missing owners must not remove tickets. Page by priority
  descending and ID ascending, using the old value boundary even if the cursor
  row is deleted. Controls: owner predicate in `WHERE` drops tickets; omitting
  the tied ID loses a ticket. Keep this live page distinct from frozen-ledger
  snapshots.
- **Readiness/raw-SQL variants:** specify comparable schema facts explicitly,
  or bind a site parameter in a named report and map exact result values. Keep
  migration-history integrity distinct from resulting physical schema. Allow
  snekql raw/validated results and the SQLAlchemy text/mappings counterpart only
  where the contract permits raw reads. Do not equate server-specific DDL
  recovery, row lock mechanisms, or result validation types with portability.

## Backend and grading gates

The new executable tasks currently run on SQLite only. Mirror them on real
MariaDB with `aiomysql`, a private server and scoped users/databases, verified
foreign keys/strict mode/UTC/isolation, and reference + negative-control runs
on both stacks before spending participant budget. Do not carry over aiosqlite
counter limits, SQLite writer-lock mechanics, or transactional DDL assumptions.

Keep private behavioral tests as the correctness oracle. Run the separate
Astra rubric on saved source to grade stack compliance and cite specific risks.
Treat unverified findings as candidates for *new* deterministic cases, not
changes to frozen scores. Keep participant and judge costs separate.
