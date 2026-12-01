"""Pydantic's JSON wire contract for a declared column payload."""

lazy from collections.abc import Iterable, Iterator, Mapping
lazy from dataclasses import dataclass, field
lazy from typing import Any, cast

lazy from pydantic import TypeAdapter
lazy from pydantic_core import SchemaSerializer, SchemaValidator
lazy from pydantic_core.core_schema import CoreSchema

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


@dataclass(frozen=True, slots=True)
class JsonWireCodec:
    """Preserve JSON-mode validation while reading the keys our writer uses."""

    adapter: TypeAdapter[Any]
    round_trip: bool
    reader: SchemaValidator | None
    writer: SchemaSerializer | None

    @classmethod
    def from_adapter(cls, adapter: TypeAdapter[Any]) -> JsonWireCodec:
        if not adapter.pydantic_complete:
            adapter.rebuild()
        plan = _JsonSchemaPlan()
        schema = cast("CoreSchema", plan.visit(adapter.core_schema))
        # Do not reuse a model's existing validator or serializer: either can
        # bypass the corresponding wire-specific schema adjustments.
        return cls(
            adapter,
            plan.round_trip,
            SchemaValidator(schema, _use_prebuilt=False)
            if plan.reader_changed
            else None,
            SchemaSerializer(schema, _use_prebuilt=False)
            if plan.writer_changed and not plan.round_trip
            else None,
        )

    def decode(self, text: str) -> object:
        if self.reader is not None:
            return self.reader.validate_json(text, by_name=True, by_alias=True)
        return self.adapter.validate_json(text, by_name=True, by_alias=True)

    def encode(self, value: object) -> str:
        if self.writer is not None:
            return self.writer.to_json(value, warnings="error").decode()
        return self.adapter.dump_json(
            value, round_trip=self.round_trip, warnings="error"
        ).decode()


@dataclass(slots=True)
class _JsonSchemaPlan:
    """Specialize record keys and computed fields without mutating shared schemas."""

    round_trip: bool = False
    reader_changed: bool = False
    writer_changed: bool = False
    definitions: dict[str, dict[str, Any]] = field(default_factory=dict)

    def visit(
        self, schema: Mapping[str, Any], config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        kind = schema.get("type")
        if kind == "json":
            self.round_trip = True
        if kind in ("model", "dataclass", "typed-dict"):
            config = schema.get("config") or {}
        if kind == "definitions":
            self.definitions.update(
                (item["ref"], item) for item in schema["definitions"]
            )

        rewritten = dict(schema)
        if kind in ("model-fields", "typed-dict", "dataclass-args"):
            # DataclassSchema.fields lists field names, not child schemas;
            # its DataclassArgsSchema contains the actual fields.
            rewritten["fields"] = self._record_fields(schema["fields"], config or {})
        if kind == "tagged-union":
            rewritten["discriminator"] = self._discriminator(schema)
        for edge in _SCHEMA_EDGES.intersection(schema):
            rewritten[edge] = self._visit_child(
                edge, schema[edge], config if edge == "schema" else None
            )

        extra = schema.get("extra_behavior") or (config or {}).get(
            "extra_fields_behavior"
        )
        if schema.get("computed_fields") and extra in ("allow", "forbid"):
            # This record would reject these output-only keys or read them
            # back as extra input. Other records keep their computed output.
            rewritten["computed_fields"] = []
            self.writer_changed = True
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

    def _record_fields(
        self, fields: dict[str, Any] | list[Any], config: dict[str, Any]
    ) -> dict[str, Any] | list[Any]:
        by_alias = config.get("serialize_by_alias", False)
        if isinstance(fields, list):
            return [
                self._field(field["name"], field, by_alias=by_alias) for field in fields
            ]
        return {
            name: self._field(name, field, by_alias=by_alias)
            for name, field in fields.items()
        }

    def _field(
        self, name: str, field: dict[str, Any], *, by_alias: bool
    ) -> dict[str, Any]:
        rewritten = self.visit(field)
        wire_key = _wire_key(name, field, by_alias=by_alias)
        paths = _alias_paths(field.get("validation_alias"))
        if (paths and paths[0] != [wire_key]) or (not paths and wire_key != name):
            # Prefer the stored key, then try the original Pydantic alias(es).
            # Field names still work as fallbacks for externally written rows.
            rewritten["validation_alias"] = [[wire_key], *paths]
            self.reader_changed = True
        return rewritten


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
