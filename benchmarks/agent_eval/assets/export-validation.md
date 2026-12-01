# Shared validation note (Pydantic 2.14)

`Line` is supplied in `export_contract.py`. `Line.model_validate(mapping)`
accepts a mapping packaged from one driver row, not SQL text. This model
already uses strict input types, forbids extra fields, and has no default for
its nullable field. Successful validation returns a `Line` instance.

A Pydantic `ValidationError` may contain original values in `str(error)`,
`repr(error)`, structured details and a formatted exception chain. Do not log
or forward it as a cause when converting it to the supplied `InvalidExport`.
Errors in cursor metadata are separate from row validation; an empty result
has no rows on which a Pydantic model can run.

Python runs with context-aware warnings enabled. To check a normal caller you
can run `ty check --config-file /export-contract/ty.toml --python-version 3.15
--extra-search-path /packages --extra-search-path /export-contract caller.py`
(on one line). `ty` is pinned to 0.0.84 in both lanes.

Upstream API: <https://docs.pydantic.dev/latest/api/base_model/#pydantic.BaseModel.model_validate>.
