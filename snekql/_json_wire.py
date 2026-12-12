"""Let Pydantic read JSON record keys emitted by its round-trip serializer."""

lazy from collections.abc import Iterable, Iterator, Mapping
lazy from dataclasses import dataclass, field
lazy from typing import Any, cast

lazy from pydantic import TypeAdapter
lazy from pydantic_core import SchemaValidator, core_schema
lazy from pydantic_core.core_schema import CoreSchema

lazy from snekql.errors import ModelDeclarationError

# Traverse validation schemas, not default values, metadata, or the schemas
# describing custom serializer output. A default dict can look like a schema.
_SCHEMA_EDGES = frozenset(
    {
        "schema",
        "definitions",
        "items_schema",
        "keys_schema",
        "values_schema",
        "choices",
        "steps",
        "lax_schema",
        "strict_schema",
        "json_schema",
        "python_schema",
        "extras_schema",
        "extras_keys_schema",
        "arguments_schema",
        "var_args_schema",
        "var_kwargs_schema",
        "return_schema",
    }
)


def json_reader(adapter: TypeAdapter[Any]) -> TypeAdapter[Any] | SchemaValidator:
    """Read the full Json annotation, preferring emitted keys over input aliases."""
    if not adapter.pydantic_complete:
        adapter.rebuild()
    plan = _JsonSchemaPlan()
    schema = plan.visit(adapter.core_schema)
    if not plan.reader_changed:
        return adapter
    # Prebuilt model validators would bypass the adjusted validation aliases.
    return SchemaValidator(cast("CoreSchema", schema), _use_prebuilt=False)


@dataclass(slots=True)
class _JsonSchemaPlan:
    """Specialize the reader without mutating shared schemas or the writer."""

    reader_changed: bool = False
    definitions: dict[str, dict[str, Any]] = field(default_factory=dict)

    def visit(
        self, schema: Mapping[str, Any], config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        kind = schema.get("type")
        if kind in ("model", "dataclass", "typed-dict"):
            config = schema.get("config") or {}
        if kind == "definitions":
            self.definitions.update(
                (item["ref"], item) for item in schema["definitions"]
            )

        rewritten = dict(schema)
        if kind == "tagged-union":
            rewritten["discriminator"] = self._discriminator(schema)
        for edge in _SCHEMA_EDGES.intersection(schema):
            rewritten[edge] = self._visit_child(
                edge, schema[edge], config if edge == "schema" else None
            )

        if kind in ("model-fields", "typed-dict", "dataclass-args"):
            return self._record(rewritten, config or {})
        return rewritten

    def _visit_child(self, edge: str, child: Any, config: dict[str, Any] | None) -> Any:
        if isinstance(child, dict):
            if edge == "choices":
                return {tag: self.visit(branch) for tag, branch in child.items()}
            return self.visit(child, config)
        if isinstance(child, list):
            return [self._visit_choice(branch) for branch in child]
        return child

    def _visit_choice(self, branch: Any) -> Any:
        if isinstance(branch, tuple):
            schema, label = branch
            return self.visit(schema), label
        return self.visit(branch)

    def _discriminator(self, schema: Mapping[str, Any]) -> Any:
        discriminator = schema["discriminator"]
        if callable(discriminator):
            return discriminator
        paths = _alias_paths(discriminator)
        if not paths or len(paths[0]) != 1 or not isinstance(name := paths[0][0], str):
            return discriminator
        # Pydantic tests the tag before calling any branch validator. Use the
        # same stored keys here as in the branches, retaining older input tags.
        keys = dict.fromkeys(self._branch_tag_keys(schema["choices"].values(), name))
        stored_paths = [[key] for key in keys]
        if stored_paths and stored_paths != paths[: len(stored_paths)]:
            self.reader_changed = True
            return [
                *stored_paths,
                *(path for path in paths if path not in stored_paths),
            ]
        return discriminator

    def _branch_tag_keys(
        self, choices: Iterable[dict[str, Any]], name: str
    ) -> Iterator[str]:
        """Follow nested discriminators and schema references to the records."""
        pending: list[tuple[dict[str, Any] | None, Mapping[str, Any]]] = [
            (choice, {}) for choice in reversed(tuple(choices))
        ]
        seen: set[int] = set()
        while pending:
            schema, config = pending.pop()
            if not isinstance(schema, dict) or id(schema) in seen:
                continue
            seen.add(id(schema))
            kind = schema.get("type")
            if kind in ("model", "typed-dict", "dataclass"):
                config = schema.get("config") or {}
            if kind == "definition-ref":
                pending.append((self.definitions.get(schema["schema_ref"]), config))
            elif kind == "tagged-union":
                branches = schema["choices"].values()
                pending.extend((branch, {}) for branch in reversed(tuple(branches)))
            elif kind in ("model-fields", "typed-dict", "dataclass-args"):
                if field := _record_field(schema["fields"], name):
                    yield _wire_key(
                        name, field, by_alias=config.get("serialize_by_alias", False)
                    )
            else:
                pending.append((schema.get("schema"), config))

    def _record(self, schema: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
        """Do not mix key layouts when an input alias names another stored field."""
        by_alias = config.get("serialize_by_alias", False)
        fields = schema["fields"]
        names = {f["name"]: f for f in fields} if isinstance(fields, list) else fields
        keys = {
            name: _wire_key(name, field, by_alias=by_alias)
            for name, field in names.items()
        }
        stored = set(keys.values())
        if len(stored) != len(keys):
            msg = "JSON fields must have distinct serialized keys"
            raise ModelDeclarationError(msg)
        inputs = {name: self.visit(field) for name, field in names.items()}
        paths = {
            name: _alias_paths(field.get("validation_alias")) or [[name]]
            for name, field in inputs.items()
        }
        if all(paths[name][0] == [name] == [key] for name, key in keys.items()):
            return _with_fields(schema, inputs)

        self.reader_changed = True
        aliases = {name: [[keys[name]], *paths[name], [name]] for name in inputs}
        owners: dict[str | int, str] = {}
        for name, choices in aliases.items():
            for path in choices:
                if owners.setdefault(path[0], name) != name:
                    return _separate_layouts(schema, inputs, keys, paths)
        return _with_fields(
            schema,
            {
                name: field | {"validation_alias": aliases[name]}
                for name, field in inputs.items()
            },
        )


def _separate_layouts(
    schema: dict[str, Any],
    inputs: dict[str, Any],
    keys: dict[str, str],
    paths: dict[str, list[list[str | int]]],
) -> dict[str, Any]:
    # Per-field fallback could read {"a":1,"b":2} as (1,1) if the writer
    # emits ("primary","a") but validation aliases are ("a","b"). Select
    # one key layout before Pydantic runs any of the field validators.
    def record(names: dict[str, str]) -> CoreSchema:
        fields = {
            name: field | {"validation_alias": names[name]}
            for name, field in inputs.items()
        }
        return cast("CoreSchema", _with_fields(schema, fields))

    stored = set(keys.values())
    external = {path[0] for aliases in paths.values() for path in aliases} - stored

    def layout(value: Any) -> str:
        if isinstance(value, dict) and not stored.issubset(value):
            if inputs.keys() <= value.keys():
                return "names"
            if external.intersection(value):
                return "input"
        return "stored"

    return dict(
        core_schema.tagged_union_schema(
            {
                "stored": record(keys),
                "names": record({name: name for name in inputs}),
                "input": cast("CoreSchema", _with_fields(schema, inputs)),
            },
            layout,
        )
    )


def _with_fields(schema: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    # Dataclass arguments use a list rather than a name-to-field mapping.
    return schema | {
        "fields": list(fields.values())
        if isinstance(schema["fields"], list)
        else fields
    }


def _record_field(
    fields: dict[str, dict[str, Any]] | list[dict[str, Any]], name: str
) -> dict[str, Any] | None:
    if isinstance(fields, list):
        return next((field for field in fields if field["name"] == name), None)
    return fields.get(name)


def _wire_key(name: str, field: dict[str, Any], *, by_alias: bool) -> str:
    return cast("str", field.get("serialization_alias", name)) if by_alias else name


def _alias_paths(alias: str | list[Any] | None) -> list[list[str | int]]:
    if alias is None:
        return []
    if isinstance(alias, str):
        return [[alias]]
    if alias and isinstance(alias[0], list):
        return cast("list[list[str | int]]", alias)
    return [alias]
