# SQLite workflow: write a batch and query a book catalogue

With Python 3.15+ and `snekql[aiosqlite]` installed, print the complete program
and run it. Choose a new filename; `>` replaces an existing file.

```bash
snekql --example sqlite_workflow > books.py
python books.py
```

Or just run `python -m snekql.examples.sqlite_workflow`. The example creates a
temporary database, opens it once, and reuses it across transactions. The write
failure is deliberate. You should see:

```text
Created: 1
Write failed; transaction rolled back
After rollback: 12
Page: [(2, 8), (3, 8)]
Popular genres: [('art', 3)]
Books in popular genres: [1, 2, 3]
Cheapest per genre: [2, 3, 4]
```

## Write and read safely

- Use `await tx.execute(q.insert(book).returning())` for the generated ID.
  The returned row has an `int` ID; the input is unchanged. Use `insert_many`
  for the remaining books. The write is committed when the transaction exits
  normally, not when `returning()` produces a row.
- Catch `q.ExecutionError` **outside** the transaction. Here a duplicate ID
  undoes the preceding price change too. A new transaction sees 12, not 1.
  A file survives [connection replacement](connection-lifecycle.md); a private
  `:memory:` database does not.
- Use `fetch_one_or_none` for a lookup by unique ID. For a page, filter on
  `Book.id.gt(last_id)`, order by the same unique key, then apply `limit` in
  SQL. Avoid fetching the whole catalogue and slicing it in Python.

## Choose the shape of the result

1. **One row per genre:** group once. `where` filters books before grouping;
   `having` filters the resulting groups. Select related counts and sums in
   the same query. Order and limit the groups before fetching them.
2. **Individual books in qualifying genres:** turn the grouped query into a
   [CTE](ctes.md) and join on its key. Keep the label object: `totals.column(genre)`
   refers to the output of the CTE, while `Book.genre` refers to the outer book.
3. **Cheapest books, including ties:** use a second [role for Book](joins.md)
   and `q.not_exists(cheaper)`. Compare the two genres with `eq_col` and the
   prices with `lt_col`. Neither of the two art books priced at 8 has a cheaper
   rival, so both survive. No price history needs to be loaded into Python.

The setup DDL is only for the disposable example. Deploy [migrations](migrations.md)
separately. Ordinary file-backed SQLite initialization can create a missing file
and enables [WAL](engine-settings.md), even if your application only runs SELECTs.
For reads from an existing file without changing journal mode, use
[`sqlite.ReadOnlyConfig`](engine-settings.md#read-an-existing-sqlite-file).
