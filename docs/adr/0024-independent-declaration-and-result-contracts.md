# Keep application values, SQL declarations and result shape independent

A query mapping often describes a database we don't own. An application can require a
string even though another writer can store SQL NULL; it can also choose a different
default. Neither a Python annotation nor a successful schema check proves what a query
will return. See [the interface decision record](../design-checkpoint.md) for #603.

## Decisions and alternatives

- **Constructor and schema defaults are separate.** ADR 0007 used a marker in
  `default` to make server-generated inputs omittable under PEP 681. That prevented
  independent defaults and made a SQL fallback change the Python constructor.
  Use `server_default` for a supported SQL value, and `default` or `default_factory`
  for Python omission. The explicit `default=PENDING_GENERATION` on `GenCol` is
  intentional. The checker sees the default and readers see the INSERT omission.
- **Ordinary storage permits NULL unless declared otherwise.** An optional logical
  type does not imply a SQL constraint or constructor omission. Reject a bad driver
  value on a parsed read, not a useful mapping at declaration time. Distinguish an
  absent joined row from a stored NULL. Never infer migration ownership.
- **Pydantic owns the value contract.** Retain ADR 0005's storage constructors but
  not implicit storage-driven conversions. Application inputs for `Json[T]` are
  payloads; the driver contract still includes the JSON marker. Dump validated
  values in Python mode with round-trip semantics and bind the result unchanged.
  In particular, text Decimal uses an explicit string serializer, not a normalized
  Decimal alias. Equality is textual; refuse operations that imply numeric ordering.
- **Parsing belongs to an execution.** Default and strict parsing check real values;
  unchecked reads retain structure and cardinality without manufacturing model
  instances. `Unparsed[T]` identifies a whole unchecked result statically. Parsed
  errors expose bounded shape information, not fetched values. A RETURNING failure
  does not decide the transaction outcome.

This supersedes ADR 0007, the codec details in ADR 0005 and the Decimal-specific
recommendation in ADR 0010. It does not change the temporal meanings of ADR 0022 or
make query declarations a substitute for reviewed schema history.
