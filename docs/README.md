# snekql guides

New here? Start with [your first query](getting-started.md). It is a complete
SQLite script you can copy and run without a server.
To query an existing SQLite file without creating it or changing its journal mode,
see [read-only access and WAL sidecars](engine-settings.md#read-an-existing-sqlite-file).
For generated IDs, rollback, pagination and grouped reports, run the
[SQLite workflow](sqlite-workflow.md).
For bulk upserts and dynamic filters, run the [SQLite batch writer](sqlite-batch-writer.md).

Using a coding agent? [Install the included skill or add consumer instructions](agent-instructions.md)
so it reads these guides for snekql tasks.

## Learn the basics

Read these in order, or jump to the task you have now:

1. [Getting started](getting-started.md): install, create a table, insert, and read.
2. [Models](models.md): describe columns, defaults, and Pending/Row values.
3. [Queries](queries.md): filter, sort, insert, update, and delete.
4. [Connections and transactions](transactions.md): commit, roll back, stream, and close.
5. [Raw-SQL migrations](migrations.md): keep database changes in reviewed SQL.

For a separate opt-in workflow, read [recorded migrations](recorded-migrations.md)
and [recorded recovery](recorded-migration-recovery.md). The experimental runner
does not replace or convert raw-SQL histories; keep deployment targets separate.

[Why not an ORM?](why-not-orm.md) explains what snekql deliberately leaves out.
[Choosing storage](storage.md) covers Python values versus database types.
[Dates and datetimes](temporal-contracts.md) covers temporal meanings and upgrades.

## Write more involved queries

- [Joins, aliases, and subqueries](joins.md)
- [Arithmetic, text functions, and CASE](expressions.md)
- [Result parsing, named projections and RETURNING](results.md)
- [CTEs](ctes.md), [UNION](unions.md), and [recursive queries](recursive-ctes.md)
- [Integer literals](literals.md) for constants in named query results
- [Validated raw reads](validated-raw-reads.md): run a typed SQLite read and stream chunks.
- [Raw SQL](raw-sql.md) and [reporting recipes](reporting.md)
- [Inspect SQL and query plans](inspecting-queries.md)

## Run an application

- [Web services, workers, and database fixtures](service-recipes.md)
- [Check a schema against your models](schema-drift.md)
- [Adopt an existing database](migration-baselines.md)
- [Change a schema while deploying application versions](rolling-migrations.md)
- [Recover an interrupted migration](migration-recovery.md)
- [Handle errors and decide whether a retry is safe](error-handling.md)
- [Security boundaries and hardening checklist](security.md)
- [Database settings and TLS](engine-settings.md)
- [Connection replacement, credential rotation, and shutdown](connection-lifecycle.md)
- [Pool measurements, logging, and OpenTelemetry](telemetry.md)
- [Run a temporary MariaDB server for tests](testing-mariadb.md)

## Look up a detail

- [API reference](api-reference.md): operations and every public export
- [Backend support](backend-capabilities.md): SQLite/MariaDB differences
- [Typing reference](typing.md): exact result types, declarations, and helper annotations
- [Type-checker support](typing-compatibility.md): ty contracts, validation, and known limits
- [MariaDB versions](mariadb-support.md)
- [Optional JSON fields](optional-json.md)

## Evaluate a release

- [Release checks and adoption checklist](adoption.md)
- [Compatibility policy](compatibility.md) and [changelog](../CHANGELOG.md)
- [Tested failures and environments](failure-matrix.md)

## Offline release documentation

Installed releases include curated guides at `snekql/docs/README.md`, readable
with `importlib.resources.files("snekql").joinpath("docs", "README.md")`.
The [release index](release-index.md) selects the shipped guides; repository-only
references are identified explicitly in the bundle.

## Work on snekql

Start with [contributing and local checks](contributing.md).
For dependency updates, use the [review procedure](dependency-maintenance.md).
The [2026-10-10 security review](security-review-2026-10-10.md) records the
structured-API hardening scope and validation. The
[second defensive review](security-review-2026-10-10-second-pass.md) records
failure-path and composition checks and their limitations. The
[third defensive review](security-review-2026-10-10-third-pass.md) covers
malformed legacy timestamp diagnostics and migration cleanup ownership.

Design documents include working proposals and decision records; they are
**not current usage instructions**:

- [Working purpose and interface design brief](design-brief.md)
- [Interface design](design-checkpoint.md): caller experience, behavior and evidence limits
- [Defaults and nullability](default-nullability-contract.md): declaration rules and per-backend SQL defaults
- [Implementation record](interface-implementation-plan.md#implementation-evidence): baseline, worked example and test evidence
- [Declaration comparison](declaration-design-sheet.md): historical alternatives and rationale
- [Design research inventory](design-research-index.md): experiments and preserved evidence
- [Architecture decisions](adr/)
- [Class-body proposal](class-body-interface-proposal.md)
- [Query composition design](query-composition-design.md)
- [Earlier schema compatibility audit](schema-compatibility-audit.md)

[Back to the project README](../README.md)

- [Python 3.15 and lazy imports](lazy-imports.md)
- [Python 3.15 native-contract evaluation](python315-native-contracts.md)
