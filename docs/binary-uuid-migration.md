# Migrate older UUID Blob data

A UUID read can succeed while equality filters miss rows. A 36-byte ASCII
UUID and the corresponding 16-byte binary UUID are different stored values.
Inspect and back up the data before changing it.

To use UUID byte order, declare the serializer explicitly:

```python
from typing import Annotated
from uuid import UUID

from pydantic import PlainSerializer
from snekql import mariadb


def uuid_bytes(value: UUID) -> bytes:
    return value.bytes


BinaryUUID = Annotated[UUID, PlainSerializer(uuid_bytes, return_type=bytes)]

# Inside Account:
account_id: mariadb.Col[BinaryUUID] = mariadb.Blob(nullable=False)
```

Inserts, updates, equality and membership bind these same bytes. The column
constructor alone does not choose this serialization. Check that the actual
driver values parse as the intended UUIDs before relying on typed reads.

Before deploying against existing UUID Blob data:

1. Stop old writers and back up the affected data. Inventory raw stored values,
   including related UUID keys and foreign-key columns.
2. Validate candidate ASCII values as UUIDs. Do not convert arbitrary Blob data
   based on length alone. Resolve duplicate logical UUIDs represented by different
   byte strings before conversion, especially with unique keys.
3. Rewrite audited values to `UUID.bytes`, coordinating related keys and
   constraints. Find legacy rows by an independent stable key or their existing
   raw bytes, not by the binary UUID predicate.
4. Verify raw 16-byte storage, logical reads, equality/IN lookups and referential
   integrity before resuming writers. Prevent older application versions from
   restoring text-encoded values.

For a table with an independent integer `id`, a controlled application rewrite
can fetch the UUID by `id` and update that same row by `id`:

```python
async with database.transaction() as tx:
    account_id = await tx.fetch_one(
        select(Account.account_id).where(Account.id.eq(row_id))
    )
    await tx.execute(
        update(Account)
        .set(Account.account_id.to(account_id))
        .where(Account.id.eq(row_id))
    )
```

This example handles one already audited row. It is not a general foreign-key or
unique-key migration plan. Text UUID columns and MariaDB native `Uuid()` storage
should not be converted by this procedure. Custom serializers
may deliberately use another byte order or representation; audit those separately.

[All guides](README.md)
