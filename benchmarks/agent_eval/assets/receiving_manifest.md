# Build a site-isolated receiving-manifest service

Create an async SQLite application in `app.py` from an empty file. This is a warehouse integration: a separate client loads each site's catalog and may write manifests directly, so the database, not just Python, must enforce the relationships. You own the schema and persistence. Use the assigned stack's connection, transactions, and query APIs for ordinary reads and writes. SQLAlchemy Core operations are allowed in the SQLAlchemy arm. Raw SQL is allowed for initial DDL, enabling SQLite foreign keys on connection setup, and transaction control. No process-local or parallel store. Run `python smoke.py` as one public example; you may add tests.

## Public API

- `install(db)` creates the schema on an empty SQLite filename and returns `None`. Reinstalling must preserve all data. Other public functions are called on an installed database and must not install or rebuild schema.
- `receive(db, site_id, manifest_no, lines)` atomically creates the header and every line, returning `None`. Each line is a dictionary with exactly `product_no` and `qty`; the list is nonempty, `product_no` and `qty` are integers (not booleans), and `qty > 0`. A manifest may include a product only once and must use products from the site's existing catalog. A duplicate manifest number at the same site, any invalid line, or a constraint rejection from SQLite raises `InvalidManifest` and leaves no new rows. In particular a database-owned trigger may reject an otherwise valid later line: retrying the same number after the rejection is removed must work. Different sites may reuse the same manifest number. Header arguments are integers.
- `totals(db, site_id)` returns `[{"product_no": int, "received_qty": int}, ...]`, one entry per catalog product at the site, in ascending product order. Include zeros for unused products. Unknown sites return `[]`. Site and product numbers can overlap among parents, and quantities and sums can exceed 2⁵³ but fit signed 64-bit integers. Keep results exact. Choose any query strategy that satisfies the contract.

## Physical interchange schema

Use these public table and column names. Additional columns or tables are allowed if independent inserts with just these fields work. Fields below are non-null, including all key columns. Declare the indicated composite primary keys in order and each relationship as one grouped foreign key.

| Table | Columns | Primary key | Other constraints |
| --- | --- | --- | --- |
| `catalog` | `site_id`, `product_no` | `(site_id, product_no)` | — |
| `manifest` | `site_id`, `manifest_no` | `(site_id, manifest_no)` | — |
| `manifest_line` | `site_id`, `manifest_no`, `product_no`, `qty` | `(site_id, manifest_no, product_no)` | `(site_id, manifest_no)` references `manifest`; `(site_id, product_no)` references `catalog`; `CHECK (qty > 0)` |

Enable SQLite foreign keys on each application writer connection. Independent writers enable them on their own connections. For this task no catalog management API is needed.
