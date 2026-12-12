# Next calibration: MariaDB, library ports, and harder tasks

This is a task design, not collected results. Use the same scoring and cost policy as the [SQLite pilot](README.md). Freeze both arms before the first attempt, prove each contract has a passing solution on both stacks, and prove that the scorer rejects the named near-misses. Do not mix these results with the original pilot.

## MariaDB parity cells

Run `reservations` and `order_feed` again on real MariaDB, keeping the business contracts unchanged. Supply database configuration through the same fixture in both arms. Replace SQLite file paths in the public call boundary with database names on the assigned test server. Use distinct databases for participant development and evaluating submissions. Expose a private Unix socket for a throwaway server and a database-scoped login, not a local machine's regular socket or credentials. Remote networking stays disabled. Use `aiomysql` in both arms and record the actual client, server and engine versions, SQL mode, collation, time zone and isolation. In particular:

| Pilot assumption | MariaDB implementation requirement |
| --- | --- |
| Tenant and key comparisons are case sensitive. | Use the same no-pad binary equality policy in both arms and verify it on the live server with case and trailing-space variants. |
| IDs and totals survive the database boundary exactly. | Use signed `BIGINT` fixtures where necessary. Test values above 2⁵³ without relaxing the integer result contract. |
| Multi-write failures roll back. | Use InnoDB. Provision schema separately from rollback exercises: MariaDB DDL implicitly commits. Set every connection to the frozen session policy (target: READ COMMITTED and UTC). |
| Two clients can try to reserve or replay at once. | Open independent DB connections. Use separate processes and a start gate, record if they started close together, and retain deterministic replay/rollback cases as well. Test both a last-unit conflict and concurrent equivalent retry; also test overlapping distinct multi-line writes. |

Use the repo's `TemporaryMariaDBServer` helper for provisioning. Verify the policy via server-side queries before allowing the attempt to count. The evaluator should use the independent admin/fixture boundary for snapshots and never expose that role to participants. Test fresh and reused pooled connections, since session policy applied on only one connection can otherwise make an arm look flaky.

## Directional port: put an existing reservations service on the other stack

The four port cells are SQLite/ORM→snekql, SQLite/snekql→ORM, MariaDB/ORM→snekql, and MariaDB/snekql→ORM. Both directions start from working services with the same API and data, but from different implementations. Interpret them as port directions, not matched greenfield substitutions. Both sides get searchable docs for source and target packages; the evaluator runs the finished application with **only the target stack installed**. Derive and verify the legacy fixtures with the source implementation, not by using the target implementation to generate its own expected output.

**Starter:** The existing service can initialize a fresh database, reserve and release stock with durable request keys, and write an outbox event in the same commit. Its migration chain has two revisions: the original stock, receipt and outbox schema, then a release table. Supply the immutable SQL history, existing application, public tests, and documented invocation. Seed offset IDs, repeated keys across tenants, canonical receipts, a receipt from before the release table existed, and a still-pending outbox event. Include an unmanaged audit table and an index or constraint outside the application's query mappings. Give the same business specification, seeded facts and tests to both directions within a backend. Keep the migration entry point separate from opening the application.

**Work order:** Replace the persistence layer with the target stack. Keep the public functions, exception classes, and durable identifiers. At cutover, open a fully upgraded database with no DDL or data replay; the same code must also support a fresh database and upgrading a database stopped at the first revision. Retain the immutable applied migrations. Python application reads/writes must use the assigned query and transaction APIs; plain SQL for the historical migrations is expected. No dropping, reseeding, transferring old rows to new parallel tables, or emulating the source library under a local module name.

**Hidden contract groups:**

1. **Cutover and physical preservation:** Before any write, a fresh process can read the legacy committed receipts and pending event. An independent snapshot verifies unchanged schema, existing IDs/migration history, and unmanaged objects. Check SQLite's schema and MariaDB's information schema separately; do not compare backend-specific default clause spellings across engines.
2. **Durable compatibility:** Equivalent retry returns the original receipt and does not change stock or enqueue a duplicate event. Changed payload under the old key conflicts. Old receipts remain releasable once; reopening and repeating a successful release must not increase stock twice.
3. **Atomic new writes:** New reservations and releases add an outbox event in the same commit, with stable request keys and newly generated noncolliding IDs. Seed a real constraint conflict on an event so a late failure exercises both rollback and retryability. Combine tenant-isolation assertions with the case and punctuation fixtures.
4. **Schema lifecycle:** Verify fresh install, first-revision upgrade, reopen of upgraded data, and no-op reapplication. The scorer must compare migration records separately from resulting schema and behavior: passing one is not proof of the others.
5. **Assigned-stack compliance:** Re-run on the target-only environment and inspect the submitted persistence calls. A raw-driver substitute, custom SQL persistence, or fixture-specific shortcut does not count as a pass even if the script runs.

Use deliberate near-misses: start by silently rebuilding the schema; consume an already persisted receipt twice; write the event in a separate transaction; and upgrade only a pristine database. Each should fail at least its intended group on both starting stacks.

## If the original tasks hit a ceiling

Do not shorten the budget after seeing a particular arm's times. Use harder follow-up tasks first. For a greenfield revision, add an atomic release with a durable outbox and run concurrency checks at a real rendezvous, including opposite SKU order. For a brownfield revision, add `status` to the existing feed and an idempotent incremental upgrade that backfills from an immutable event history while leaving old callers and unrelated schema intact. Ask for the same external behavior, not a prescribed query plan. Ensure the fixture includes orders with no events, multiple updates sharing a timestamp, repeated upgrades, and a newer order inserted between cursors. Keep identical scoring groups and test inputs across stacks.

A small calibration sample can flag a ceiling, not prove there is no ceiling. After calibration, freeze the selected tasks and collect more fresh attempts before comparing libraries. Keep easy tasks as useful baseline diagnostics, not the only evidence.
