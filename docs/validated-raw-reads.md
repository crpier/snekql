# Read validated rows from raw SQL

Use `sqlite.raw(..., params=..., result=...)` to run a trusted `SELECT` and
get typed rows. This standalone SQLite example needs Python 3.15 or newer and
`snekql[aiosqlite]`. It uses an in-memory database with no setup files.

Save this as `validated_raw_reads.py`:

```python
import asyncio

from pydantic import BaseModel, ConfigDict

from snekql import sqlite


class Payment(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    payment_id: int
    amount_cents: int


PAYMENTS = """
WITH payments(payment_id, amount_cents) AS (
    VALUES (1, 150), (2, 200), (3, 250), (4, :bad_amount)
)
SELECT payment_id, amount_cents
FROM payments
WHERE payment_id <= :last_id
ORDER BY payment_id
"""


def payment_query(last_id: int) -> sqlite.RawStatement[Payment]:
    return sqlite.raw(
        PAYMENTS,
        params={"last_id": last_id, "bad_amount": "00400"},
        result=Payment,
    )


async def main() -> None:
    async with await sqlite.Database.initialize(database=":memory:") as db:
        try:
            async with db.transaction() as tx:
                rows = await tx.fetch_all(payment_query(last_id=3))
                print("Buffered:", [row.amount_cents for row in rows])

                async with tx.fetch_chunks(payment_query(last_id=4), size=2) as chunks:
                    async for chunk in chunks:
                        print("Chunk:", [row.amount_cents for row in chunk])
        except sqlite.ResultValidationError as exc:
            print(f"Rejected row {exc.row_index} during {exc.operation}")
        except sqlite.RawResultShapeError:
            print("Unexpected result shape")


if __name__ == "__main__":
    asyncio.run(main())
```

Run with context-aware warnings enabled at Python startup:

```sh
python -X context_aware_warnings=1 validated_raw_reads.py
```

Expected output:

```text
Buffered: [150, 200, 250]
Chunk: [150, 200]
Rejected row 3 during fetch_chunks
```

- **Bind values.** Keep SQL text trusted and pass values in `params`.
- **Validate the whole row.** `fetch_all` returns `list[Payment]`, and each
  chunk is a `list[Payment]`. Match SQL aliases to model fields. The model's
  `strict=True` applies even with `parse="default"`: it rejects the text
  `"00400"` rather than converting it. `extra="forbid"` rejects undeclared fields.
- **Keep the stream inside the transaction.** A chunk is validated before it
  is yielded, so the valid third payment in the second chunk is not emitted.
  The first chunk was already consumed. If partial output is unacceptable,
  stage it until the stream succeeds.
- **Report the failure, not the row.** `row_index` is zero-based across the
  entire read, and `operation` identifies the fetch method. A shape error
  (such as duplicate aliases, even with zero rows) has no row index; report a
  fixed message instead. The successful values printed here are demo data.

See [Raw SQL](raw-sql.md) for backend placeholders, diagnostics, and why result
validation does not make arbitrary SQL read-only.
