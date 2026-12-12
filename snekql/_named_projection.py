"""Named result contracts independent from table declarations."""

lazy from dataclasses import dataclass
lazy from types import UnionType
lazy from typing import Any, Literal, TypeAliasType, Union, get_args, get_origin

lazy from pydantic import BaseModel

lazy from snekql._output_domain import output_domain
lazy from snekql._output_label import _OutputLabel
lazy from snekql.errors import (
    ParseMode,
    QueryCompilationError,
    QueryConstructionError,
    _InvalidValueError,
)
lazy from snekql.storage import (
    _annotation_admits_none,
    _unwrap_annotated,
)


def _annotation_members(annotation: object) -> tuple[object, ...]:
    """Reduce unions and literal constraints to their possible logical domains."""
    if isinstance(annotation, TypeAliasType) and not annotation.__type_params__:
        return (annotation.__value__,)
    if get_origin(annotation) is Literal:
        return tuple(type(value) for value in get_args(annotation))
    if get_origin(annotation) in (Union, UnionType):
        return get_args(annotation)
    return ()


def _accepts_annotation(source: object, target: object, remaining: int = 64) -> bool:
    """Compare logical domains; value constraints remain runtime validation."""
    source, target = _unwrap_annotated(source), _unwrap_annotated(target)
    if remaining <= 0 or target is Any or source is Any or source == target:
        return True
    if members := _annotation_members(source):
        return all(
            _accepts_annotation(member, target, remaining - 1) for member in members
        )
    if members := _annotation_members(target):
        return any(
            _accepts_annotation(source, member, remaining - 1) for member in members
        )
    if get_origin(source) is not None and get_origin(source) == get_origin(target):
        source_args, target_args = get_args(source), get_args(target)
        return len(source_args) == len(target_args) and all(
            _accepts_annotation(left, right, remaining - 1)
            for left, right in zip(source_args, target_args, strict=True)
        )
    if source in (bool, int) and target in (int, float):
        return source is int
    source_class, target_class = (
        get_origin(source) or source,
        get_origin(target) or target,
    )
    # Opaque and specialized alias domains defer to strict result validation.
    return not (
        isinstance(source_class, type) and isinstance(target_class, type)
    ) or issubclass(source_class, target_class)


@dataclass(frozen=True)
class NamedProjection:
    """Bind ordered SQL output labels to one application result contract."""

    labels: tuple[str, ...]
    result_type: type[BaseModel]
    output_tokens: tuple[_OutputLabel[Any, Any, Any] | None, ...] = ()

    def check_binding(self, label: str, operand: object, *, nullable: bool) -> None:
        """Check known source domains; opaque expression values validate on fetch."""
        domain = output_domain(operand)
        logical = domain.logical
        nullable = nullable or domain.nullable is True
        target = self.result_type.model_fields[label].annotation
        admits_none = (
            _annotation_admits_none(target) is not False
            if isinstance(get_origin(target), TypeAliasType)
            else _accepts_annotation(type(None), target)
        )
        if not _accepts_annotation(logical, target) or (nullable and not admits_none):
            msg = "projection binding is incompatible with its result field"
            raise QueryConstructionError(msg)

    def materialize(self, values: tuple[object, ...], *, parse: ParseMode) -> object:
        """Validate logical values by name, or expose the original raw slots."""
        if len(values) != len(self.labels):
            msg = "named result width does not match its contract"
            raise QueryCompilationError(msg)
        mapping = dict(zip(self.labels, values, strict=True))
        if parse == "no":
            return mapping
        try:
            row = self.result_type.model_validate(
                mapping,
                strict=True if parse == "strict" else None,
                by_alias=False,
                by_name=True,
            )
        except Exception as error:
            raise _InvalidValueError(error, labels=self.labels) from None
        if not isinstance(row, self.result_type):
            raise _InvalidValueError(TypeError())
        return row
