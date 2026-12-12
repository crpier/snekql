# Second search · #631

Research on a separate branch, not adoption. Carry forward #629's order: correctness and safety, actual type safety and diagnostics, then probability of success, cost per success including failures, elapsed time and reviewability. Real SQLite; use actual driver row transfers, not just returned data or SQL string length. Do not mix the two rounds' measurements.

## Four arms

1. `current`: unchanged production stage plus the short reference used in #629 confirmation (not a no-documentation arm).
2. `guided`: identical wheel, executable transaction, aggregate CTE and correlated query instead of the short reference. Compare to current to assess the change in guidance.
3. `candidate`: same guide topics on `9a33564` with one `Table` for insert, read and mutation and a typed `grouped` relation. Compare to guided to assess the two API changes as a package; not a factorial test of each feature.
4. `sqlalchemy`: async SQLAlchemy 2.1.1 with corresponding working examples, Core or ORM subject to the work order. The old development prompts restrict it to Core.

Each participant receives the assigned reference inline and in `STARTER.md`. The three working-example arms get `guide.py` and `demo.py` as well. Guides are optional, not part of the solution; the fixture setup is separate. All get the same type-check instruction and tooling, and normal offline docs. Verify real examples against the staged dependencies. The changing introduction is part of the treatment and is charged. Record actual uptake. No task-specific code or per-arm grading differences.

## Protocol

Use #629's exposed two assessments as **development only**, copied unchanged from `653a92d` under `development/` (old IDs and README refer to their original use). Two Terra attempts per arm per task. Check the original task contract and audit ty on submitted implementation modules excluding fixture and guide files. Separately replay history growth (8 vs 1,024 source rows with 8 winners) and a transaction trace. These additional observations do not rewrite old scores. Reject a choice that loses type safety or invalidates trusted results. Record the decision before opening the two independently written, fresh assessments. Only take an offline-viable design into confirmation. Do not optimize after disclosure.

On new work run three Terra attempts per arm per task, then two Sol attempts if available. All phases: four fresh sessions per block, rotating launch order, low thinking, 240 seconds each, no retries. Quarantine $5 for #629 ($0.9565734 recorded plus $4 for one unavailable price, rounded up). Use one locked $45 ledger for #631 across phases with live monitoring and $4 in-flight reserve per worker. Stop a phase at infrastructure failure and never continue across missing pricing. No other paid campaigns. Report incomplete blocks separately, preserve failed attempts and avoid interpreting tiny samples as broad rankings.

Public decisions and principles stay unchanged: results earn their types, no invented pending values, no magic persistence, no implicit schema ownership, SQL and transaction scope explicit, ordinary validated reads rather than trusting other writers. The prototype is a SQLite slice: no new batch behavior, MariaDB or migration API. `Table(...)` is reserved for checker signature extraction, not an actual constructor; it raises at runtime even when ty permits it. The public operation is `Book.insert(...)`. Class definitions cannot override the constructor. Grouping by several columns still needs the longer projection route. A future design has to address those limits separately.
