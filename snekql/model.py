"""Table model declaration and materialization behavior."""

lazy import annotationlib
lazy import inspect
lazy import warnings
lazy from collections.abc import Callable, Mapping
lazy from types import EllipsisType, GenericAlias
lazy from typing import (
    Any,
    ClassVar,
    Literal,
    Protocol,
    Self,
    TypeGuard,
    TypeVar,
    cast,
    dataclass_transform,
    get_args,
    get_origin,
)

lazy from snekql._checks import BoundCheck, CheckExpression, _CheckBinder, bind_checks
lazy from snekql._declaration_binding import _OnceBinding
lazy from snekql._server_defaults import validate_server_default
lazy from snekql.constraints import ForeignKeyConstraint
lazy from snekql.defaults import LiteralDefault
lazy from snekql.errors import (
    FrozenModelError,
    LexicalDecimalWarning,
    LexicalDurationWarning,
    ModelDeclarationError,
    ModelValidationError,
    SnekqlError,
)
lazy from snekql.expressions import Aggregate, _Aggregate
lazy from snekql.indexes import NormalizedIndex, require_index_declaration
lazy from snekql.storage import (
    PENDING_GENERATION,
    Attr,
    Blob,
    CurrentTimestamp,
    FKAttr,
    ForeignKey,
    Integer,
    Real,
    StorageBackend,
    Text,
    _DeferredFKAttr,
    _finalize_model_columns,
    _resolve_model_hint,
    _UnboundOwner,
    column_admits_none,
    column_lacks_canonical_decimal,
    column_lacks_order_preserving_duration,
)

type BackendFamily = StorageBackend

_MODEL_BASE_MARKER = sentinel("_MODEL_BASE_MARKER")

StateT = TypeVar("StateT")
T = TypeVar("T")


class Pending:
    """Marker state for application-constructed table models.

    >>> state: type[Pending] = Pending
    >>> state.__name__
    'Pending'
    """


class Row:
    """Marker state for complete table-model values.

    A generated column may be `T | PENDING_GENERATION` on `Pending` instances but
    `T` on `Row` instances. Rows come from database results or validated
    snapshots; the state does not prove database persistence.

    >>> state: type[Row] = Row
    >>> state.__name__
    'Row'
    """


class Table[StateT]:
    """Base type shared by concrete table models in any lifecycle state.

    Query builders use this shallow base to constrain model-like generic
    parameters without requiring runtime construction behavior yet.
    """

    @classmethod
    def __owner_type__(cls) -> type[Self]:
        return cls

    @classmethod
    def __owner_invariant__(cls, owner: Self) -> Self:
        """Pin model-class inference to this exact owner type."""

        return owner

    def __state_type__(self) -> StateT:
        """Typing-only witness for this model instance's lifecycle state."""

        raise NotImplementedError

    @classmethod
    def count_all(cls) -> Aggregate[Self, int]:
        """Aggregate the whole table as ``COUNT(*)``.

        The star form has no column to hang a method on, so it lives on the
        model. ``count_all`` (vs a column's ``.count()``, which counts non-NULL
        values) reads as "count every row" and is unlikely to collide with a
        user column name -- a column that shadowed it would break the call.
        """

        return cast(
            "Aggregate[Self, int]",
            _Aggregate(func="COUNT", column=None, owner=cls),
        )


# Public column aliases carry query scope as an explicit model argument. Their
# descriptor instance owners are lifecycle-wide Table types: the descriptor is
# only reachable through its declaring model, while Pending versus Row
# selects the write or read value overload.
type Col[T] = Attr[
    Table[Pending],
    Table[Row],
    _UnboundOwner,
    T,
    T,
]

type GenCol[T] = Attr[
    Table[Pending],
    Table[Row],
    _UnboundOwner,
    T | PENDING_GENERATION,
    T,
]

# Target records the referenced model so `references` can require a matching
# target column.
type FKCol[Target, T] = FKAttr[
    Table[Pending],
    Table[Row],
    _UnboundOwner,
    T,
    T,
    Target,
]


class _PendingOnlyAlias(GenericAlias):
    """Keep Row specialization usable as an annotation, never a constructor."""

    def __call__(self, **values: object) -> object:
        if self.__args__ != (Pending,):
            msg = "construct Pending values; use complete for Row snapshots"
            raise ModelValidationError(msg)
        # Framework-created aliases always target model classes.
        return cast("Callable[..., object]", self.__origin__)(**values)


class ReadType[Result]:
    """Declare the type returned when an operation produces a whole model.

    Declare `__row_type__: ClassVar[ReadType[User[Row]]]` inside User.
    The declaration is checked when the class is created; no value is assigned
    by application code.
    """

    def __get__(
        self, instance: object, owner: type[object]
    ) -> Callable[[], type[Result]]:
        def row_type() -> type[Result]:
            # The validated GenericAlias represents Result without being a type instance.
            return cast("type[Result]", _PendingOnlyAlias(owner, Row))  # ty: ignore[disjoint-cast]

        return row_type


@dataclass_transform(
    field_specifiers=(Integer, Real, Text, Blob, ForeignKey),
    kw_only_default=True,
    frozen_default=True,
)
class ModelMeta(type):
    """Typing/runtime hook for direct public column descriptors.

    Intended runtime behavior:
    - treat public column descriptors like `email: Col[str] = Text(...)`
      as both constructor fields and query descriptors
    - use descriptor `__set__` typing for constructor/write values
    - bind public descriptors directly on the model class
    - store values in hidden internal storage keyed by public names
    - keep fetched-state generated values narrowed relative to pending-state values
    """

    def __new__(
        mcls,
        name: str,
        bases: tuple[type, ...],
        namespace: dict[str, object],
        **kwargs: object,
    ) -> type:
        is_model_base = namespace.get("__snekql_framework_base__") is _MODEL_BASE_MARKER
        if not is_model_base:
            ModelMeta._validate_model_bases(bases)
            ModelMeta._validate_model_namespace(namespace)
        try:
            model_class = super().__new__(mcls, name, bases, namespace, **kwargs)
        except RuntimeError as error:
            if isinstance(error.__cause__, ModelDeclarationError):
                raise error.__cause__ from error
            raise
        model_metadata = cast("Any", model_class)
        if not is_model_base:
            model_metadata.__tablename__ = ModelMeta._resolve_table_name(
                name,
                namespace,
            )
        backend = ModelMeta._resolve_backend_family(bases, namespace)
        model_metadata.__snekql_backend__ = backend
        model_metadata.__snekql_localns__ = ModelMeta._capture_declaring_localns(
            is_model_base=is_model_base,
        )
        if not is_model_base:
            ModelMeta._bind_row_type(model_class, backend)
        columns = frozendict(ModelMeta._bind_columns(model_class))
        model_metadata.__snekql_columns__ = columns
        deferred = any(
            isinstance(column, _DeferredFKAttr) for column in columns.values()
        )
        if not is_model_base:
            ModelMeta._prepare_column_contracts(
                cast("type[Table[Any]]", model_class),
                columns,
                deferred=deferred,
            )
        if deferred:
            ModelMeta._defer_model_declarations(
                cast("type[Table[Any]]", model_class),
                namespace,
                columns,
            )
            _finalize_model_columns(columns)
            return model_class
        if not is_model_base:
            ModelMeta._validate_column_contracts(
                columns, model_metadata.__snekql_backend__
            )
        _finalize_model_columns(columns)
        if is_model_base:
            model_metadata.__snekql_indexes__ = ()
        else:
            model_metadata.__snekql_indexes__ = ModelMeta._bind_indexes(
                model_class,
                namespace,
                columns,
            )
        model_metadata.__snekql_foreign_keys__ = (
            ()
            if is_model_base
            else ModelMeta._bind_foreign_keys(model_class, namespace, columns)
        )
        model_metadata.__snekql_checks__ = (
            ()
            if is_model_base
            else ModelMeta._bind_checks(
                model_class, namespace, columns, model_metadata.__snekql_backend__
            )
        )
        return model_class

    @staticmethod
    def _bind_record(model_class: type[object]) -> bool:
        """Concrete records own their read type; install field hints before binding."""
        is_record = any(
            vars(base).get("__snekql_record__") is _MODEL_BASE_MARKER
            for base in model_class.__bases__
        )
        hints = {
            key: value.record_hint
            for key, value in vars(model_class).items()
            if isinstance(value, Attr) and value.record_hint is not None
        }
        if hints and not is_record:
            msg = "constructor-owned column types require Record"
            raise ModelDeclarationError(msg)
        if is_record:
            if {"__init__", "__new__", "__snekql_record__"} & vars(model_class).keys():
                msg = "Record declarations cannot replace construction"
                raise ModelDeclarationError(msg)
            annotations = annotationlib.get_annotations(
                model_class, format=annotationlib.Format.STRING
            )
            if hints.keys() & annotations.keys():
                msg = "use either a column annotation or a typed constructor, not both"
                raise ModelDeclarationError(msg)
            if hints:
                type.__setattr__(model_class, "__snekql_hints__", hints)
            if "__row_type__" in vars(model_class) or "__row_type__" in annotations:
                msg = "Record already describes its own concrete result type"
                raise ModelDeclarationError(msg)
        return is_record

    @staticmethod
    def _bind_row_type(model_class: type[object], backend: BackendFamily) -> None:
        """Require the class-body declaration to name this model's Row state."""
        if ModelMeta._bind_record(model_class):
            return
        name = model_class.__name__
        guidance = (
            f"declare __row_type__: ClassVar[{backend}.ReadType[{name}[{backend}.Row]]] "
            f"in the {name} class body (import {backend} from snekql and ClassVar from typing)"
        )
        try:
            annotation = _resolve_model_hint(model_class, "__row_type__")
        except (NameError, TypeError, ModelDeclarationError) as error:
            msg = f"could not resolve __row_type__; {guidance}"
            raise ModelDeclarationError(msg) from error
        if get_origin(annotation) is not ClassVar:
            raise ModelDeclarationError(guidance)
        declaration = get_args(annotation)[0]
        if get_origin(declaration) is not ReadType:
            msg = f"__row_type__ requires a ReadType annotation; {guidance}"
            raise ModelDeclarationError(msg)
        result = get_args(declaration)[0]
        if get_origin(result) is not model_class or get_args(result) != (Row,):
            msg = f"__row_type__ must name this model's Row specialization; {guidance}"
            raise ModelDeclarationError(msg)
        type.__setattr__(model_class, "__row_type__", ReadType())

    @staticmethod
    def _prepare_column_contracts(
        model_class: type[Table[Any]],
        columns: Mapping[str, Attr[Any, Any, Any, Any, Any]],
        *,
        deferred: bool,
    ) -> None:
        """Keep eager validation ordering while freezing logical contracts for deferred models."""
        if not deferred:
            ModelMeta._validate_foreign_key_backends(model_class, columns)
        ModelMeta._validate_column_nullability(columns)

    @staticmethod
    def _defer_model_declarations(
        model_class: type[Table[Any]],
        namespace: dict[str, object],
        columns: Mapping[str, Attr[Any, Any, Any, Any, Any]],
    ) -> None:
        """Capture frozen declarations now; validate physical facts after Python binds the class."""
        model_metadata = cast("Any", model_class)
        captured_namespace = {
            key: list(value) if isinstance(value, list) else value
            for key, value in namespace.items()
            if key in ("__indexes__", "__foreign_keys__", "__checks__")
        }

        def finish() -> None:
            ModelMeta._validate_foreign_key_backends(model_class, columns)
            ModelMeta._validate_column_contracts(
                columns, model_metadata.__snekql_backend__
            )
            model_metadata.__snekql_indexes__ = ModelMeta._bind_indexes(
                model_class,
                captured_namespace,
                columns,
            )
            model_metadata.__snekql_foreign_keys__ = ModelMeta._bind_foreign_keys(
                model_class,
                captured_namespace,
                columns,
            )
            model_metadata.__snekql_checks__ = ModelMeta._bind_checks(
                model_class,
                captured_namespace,
                columns,
                model_metadata.__snekql_backend__,
            )

        binding = _OnceBinding(model_class.__qualname__, finish)
        for column in columns.values():
            if not isinstance(column, _DeferredFKAttr):
                continue
            annotation = _resolve_model_hint(model_class, column.name or "")
            origin = get_origin(annotation)
            if getattr(origin, "__name__", None) != "FKCol":
                msg = "callable foreign keys require FKCol[Target, T] annotations"
                raise ModelDeclarationError(msg)
            target_argument = get_args(annotation)[-2]
            target = get_origin(target_argument) or target_argument
            if not isinstance(target, type) or not issubclass(target, Table):
                msg = "callable foreign key annotation must name a table model"
                raise ModelDeclarationError(msg)
            column.bind_target(target, binding)
        model_metadata.__snekql_binding__ = binding

    @staticmethod
    def _validate_column_contracts(
        columns: Mapping[str, Attr[Any, Any, Any, Any, Any]],
        backend: BackendFamily,
    ) -> None:
        """Validate temporal meanings and warn about remaining lexical value hazards."""

        for name, column in columns.items():
            validate_server_default(column, backend)
            column.validate_temporal_declaration(backend)
            if column_lacks_canonical_decimal(column):
                warnings.warn(
                    (
                        f"Decimal column {name!r} uses text equality, not numeric "
                        "equality; use integer minor units or native Decimal "
                        "storage for ordering"
                    ),
                    LexicalDecimalWarning,
                    stacklevel=4,
                )
            if column_lacks_order_preserving_duration(column):
                warnings.warn(
                    (
                        f"Text duration column {name!r} compares lexically; store "
                        "durations over Integer() for an order-preserving wire form"
                    ),
                    LexicalDurationWarning,
                    stacklevel=4,
                )

    @staticmethod
    def _capture_declaring_localns(*, is_model_base: bool) -> dict[str, Any] | None:
        """Snapshot the defining scope's locals for later annotation resolution.

        The types a model validates against and its foreign-key targets are
        declared only in column annotations (`Col[T]` / `FKCol[Target, T]`),
        which carry no runtime value. Resolving them with `get_type_hints` needs
        the names visible where the model was declared -- including
        function-local types that module globals do not see -- so every concrete
        model snapshots its declaring scope.
        """

        if is_model_base:
            return None
        # Walk past this helper, __new__, and any PEP 695 type-parameter scopes
        # (a generic `class Order[S]` inserts a synthetic frame carrying
        # ``.type_params``) to reach the scope where the model was declared.
        current = inspect.currentframe()
        frame = current.f_back.f_back if current and current.f_back else None
        while frame is not None:
            if ".type_params" not in frame.f_locals:
                return dict(frame.f_locals)
            frame = frame.f_back
        return None

    @staticmethod
    def _validate_model_bases(bases: tuple[type, ...]) -> None:
        """Reject inheritance forms that would blur v1 table model semantics."""

        for base in bases:
            if isinstance(base, ModelMeta):
                if (
                    vars(base).get("__snekql_framework_base__")
                    is not _MODEL_BASE_MARKER
                ):
                    msg = f"cannot subclass concrete model: {base.__name__}"
                    raise ModelDeclarationError(msg)
                continue
            if base.__name__ == "Generic":
                continue
            msg = f"model mixin bases are not supported: {base.__name__}"
            raise ModelDeclarationError(msg)

    @staticmethod
    def _validate_model_namespace(namespace: dict[str, object]) -> None:
        """Validate class-body contents before freezing snekql metadata."""

        annotations = ModelMeta._namespace_annotations(namespace)
        for annotated_name, annotation in annotations.items():
            annotated_value = namespace.get(annotated_name)
            if isinstance(annotated_value, Attr):
                continue
            if annotated_name in {"__tablename__", "__indexes__", "__foreign_keys__"}:
                continue
            if ModelMeta._is_classvar_annotation(annotation):
                continue
            msg = f"unsupported model annotation: {annotated_name!r}"
            raise ModelDeclarationError(msg)
        for attribute_name, attribute_value in namespace.items():
            if isinstance(attribute_value, property):
                msg = f"computed properties are not supported: {attribute_name!r}"
                raise ModelDeclarationError(msg)
            if getattr(attribute_value, "__isabstractmethod__", False):
                msg = f"abstract members are not supported: {attribute_name!r}"
                raise ModelDeclarationError(msg)
            if attribute_name == "__indexes__" and not isinstance(
                attribute_value,
                (list, classmethod),
            ):
                msg = "__indexes__ must be a list or a classmethod returning a list"
                raise ModelDeclarationError(msg)

    @staticmethod
    def _namespace_annotations(namespace: dict[str, object]) -> dict[str, object]:
        # Under PEP 649/749 (default in 3.14) the class namespace passed to the
        # metaclass carries a deferred `__annotate__` function rather than a
        # materialized `__annotations__` dict, unless the declaring module opted
        # into stringized annotations via `from __future__ import annotations`.
        # Resolve via the annotate function when present so generated-column
        # detection works regardless of that opt-in import. STRING format keeps
        # validation can inspect names without evaluating forward references.
        annotate = annotationlib.get_annotate_from_class_namespace(namespace)
        if annotate is not None:
            annotations_object = annotationlib.call_annotate_function(
                annotate,
                annotationlib.Format.STRING,
            )
        else:
            annotations_object = namespace.get("__annotations__", {})
        if not isinstance(annotations_object, dict):
            return {}
        return cast("dict[str, object]", annotations_object)

    @staticmethod
    def _bind_columns(
        model_class: type,
    ) -> dict[str, Attr[Any, Any, Any, Any, Any]]:
        columns: dict[str, Attr[Any, Any, Any, Any, Any]] = {}
        for attribute_name, attribute_value in tuple(model_class.__dict__.items()):
            if not isinstance(attribute_value, Attr):
                continue
            column = cast("Attr[Any, Any, Any, Any, Any]", attribute_value)
            if not ModelMeta._is_sql_identifier(attribute_name):
                msg = f"invalid column identifier: {attribute_name!r}"
                raise ModelDeclarationError(msg)
            column.is_generated = ModelMeta._is_generated_annotation(
                model_class,
                attribute_name,
            )
            ModelMeta._validate_column_declaration(attribute_name, column)
            columns[attribute_name] = column
        return columns

    @staticmethod
    def _validate_foreign_key_backends(
        model_class: type[Table[Any]],
        columns: Mapping[str, Attr[Any, Any, Any, Any, Any]],
    ) -> None:
        """Require physical foreign keys to target the declaring backend."""

        backend = require_model_backend(model_class)
        for name, column in columns.items():
            target = column.foreign_key_target
            if target is None:
                continue
            target_model = target.owner
            if target_model is None:
                msg = f"foreign key target for {name!r} is not bound to a model"
                raise ModelDeclarationError(msg)
            target_backend = require_model_backend(
                cast("type[Table[Any]]", target_model)
            )
            if target_backend != backend:
                msg = (
                    f"backend mismatch: {backend} model {model_class.__name__} "
                    f"cannot reference {target_backend} model {target_model.__name__}"
                )
                raise ModelDeclarationError(msg)

    @staticmethod
    def _bind_checks(
        model_class: type,
        namespace: dict[str, object],
        columns: Mapping[str, Attr[Any, Any, Any, Any, Any]],
        backend: BackendFamily,
    ) -> tuple[BoundCheck, ...]:
        """Evaluate a synchronous declaration once against frozen column metadata."""
        if "__checks__" not in namespace:
            return ()
        declaration = namespace["__checks__"]
        if not isinstance(declaration, classmethod):
            msg = "__checks__ must be a classmethod"
            raise ModelDeclarationError(msg)
        if inspect.iscoroutinefunction(
            declaration.__func__
        ) or inspect.isasyncgenfunction(declaration.__func__):
            msg = "__checks__ must be synchronous"
            raise ModelDeclarationError(msg)
        return bind_checks(
            declaration.__get__(None, model_class)(), model_class, columns, backend
        )

    @staticmethod
    def _bind_foreign_keys(
        model_class: type,
        namespace: dict[str, object],
        columns: Mapping[str, Attr[Any, Any, Any, Any, Any]],
    ) -> tuple[ForeignKeyConstraint[Any, Any], ...]:
        """Freeze explicit relationships after columns and candidate keys are bound."""
        declarations = namespace.get("__foreign_keys__", [])
        if not isinstance(declarations, list):
            msg = "__foreign_keys__ must be a list"
            raise ModelDeclarationError(msg)
        constraints: list[ForeignKeyConstraint[Any, Any]] = []
        for declaration in declarations:
            if not isinstance(declaration, ForeignKeyConstraint):
                msg = (
                    "__foreign_keys__ entries must be ForeignKeyConstraint declarations"
                )
                raise ModelDeclarationError(msg)
            for column in declaration.columns:
                if column.owner is not model_class or not any(
                    column is owned for owned in columns.values()
                ):
                    msg = "foreign key columns must belong to the declaring model"
                    raise ModelDeclarationError(msg)
            ModelMeta._validate_foreign_key_target(model_class, declaration, columns)
            constraints.append(declaration)
        return tuple(constraints)

    @staticmethod
    def _validate_foreign_key_target(
        model_class: type,
        declaration: ForeignKeyConstraint[Any, Any],
        columns: Mapping[str, Attr[Any, Any, Any, Any, Any]],
    ) -> None:
        """Require a single target candidate key and compatible local storage."""
        target_model = declaration.references[0].owner
        if target_model is None or not issubclass(target_model, Table):
            msg = "foreign key target must be bound to a table model"
            raise ModelDeclarationError(msg)
        target_columns = (
            columns
            if target_model is model_class
            else require_model_columns(target_model)
        )
        for target in declaration.references:
            if target.owner is not target_model or not any(
                target is owned for owned in target_columns.values()
            ):
                msg = "foreign key targets must belong to one table model"
                raise ModelDeclarationError(msg)
        # Concrete model bases were validated before descriptors were bound.
        if require_model_backend(
            cast("type[Table[Any]]", model_class)
        ) != require_model_backend(target_model):
            msg = "foreign key backend mismatch"
            raise ModelDeclarationError(msg)
        target_names = tuple(target.name for target in declaration.references)
        primary_key = tuple(
            name for name, column in target_columns.items() if column.primary_key
        )
        # Model binding stores immutable normalized indexes on every table.
        target_indexes = cast(
            "tuple[NormalizedIndex, ...]",
            getattr(target_model, "__snekql_indexes__", ()),
        )
        unique_target = (
            target_names == primary_key
            or (len(target_names) == 1 and declaration.references[0].unique)
            or any(
                index.unique
                and index.column_names == target_names
                and not any(index.prefix_lengths or ())
                and index.where is None
                for index in target_indexes
            )
        )
        if not unique_target:
            msg = "foreign key target must match a complete ordered primary key or unique index"
            raise ModelDeclarationError(msg)
        for local, target in zip(
            declaration.columns, declaration.references, strict=True
        ):
            for attribute in (
                "storage_class",
                "storage_type_name",
                "text_length",
                "text_collation",
                "datetime_precision",
                "decimal_precision",
                "decimal_scale",
            ):
                if getattr(local, attribute) != getattr(target, attribute):
                    msg = (
                        f"foreign key storage mismatch for {local.name!r}: {attribute}"
                    )
                    raise ModelDeclarationError(msg)
            if "SET NULL" in (declaration.on_delete, declaration.on_update) and (
                local.primary_key or not local.nullable
            ):
                msg = "SET NULL requires every foreign key column to be nullable"
                raise ModelDeclarationError(msg)

    @staticmethod
    def _bind_indexes(
        model_class: type,
        namespace: dict[str, object],
        columns: Mapping[str, Attr[Any, Any, Any, Any, Any]],
    ) -> tuple[NormalizedIndex, ...]:
        indexes_object = namespace.get("__indexes__", [])
        if isinstance(indexes_object, classmethod):
            if inspect.iscoroutinefunction(
                indexes_object.__func__
            ) or inspect.isasyncgenfunction(indexes_object.__func__):
                msg = "__indexes__ must be synchronous"
                raise ModelDeclarationError(msg)
            indexes_object = indexes_object.__get__(None, model_class)()
        if not isinstance(indexes_object, list):
            msg = "__indexes__ must be a list or a classmethod returning a list"
            raise ModelDeclarationError(msg)
        index_declarations = cast("list[object]", indexes_object)
        column_names_by_id = {id(column): name for name, column in columns.items()}
        table_name = cast("str", cast("Any", model_class).__tablename__)
        indexes: list[NormalizedIndex] = [
            NormalizedIndex(
                column_names=(column_name,),
                name=f"ux_{table_name}_{column_name}",
                unique=True,
            )
            for column_name, column in columns.items()
            if column.unique
        ]
        indexes.extend(
            NormalizedIndex(
                column_names=(column_name,),
                name=f"ix_{table_name}_{column_name}",
                unique=False,
            )
            for column_name, column in columns.items()
            if column.index
        )
        table_indexes: list[NormalizedIndex] = []
        for index_object in index_declarations:
            index = require_index_declaration(
                index_object, backend=cast("Any", model_class).__snekql_backend__
            )
            column_names: list[str] = []
            for column in index.columns:
                if column.owner is not model_class:
                    msg = "index columns must belong to the declaring model"
                    raise ModelDeclarationError(msg)
                try:
                    column_names.append(column_names_by_id[id(column)])
                except KeyError as error:
                    msg = "index columns must be declared model columns"
                    raise ModelDeclarationError(msg) from error
            index_name = index.name
            if index_name is None:
                prefix = "ux" if index.unique else "ix"
                index_name = f"{prefix}_{table_name}_{'_'.join(column_names)}"
            elif not ModelMeta._is_sql_identifier(index_name):
                msg = f"invalid index identifier: {index_name!r}"
                raise ModelDeclarationError(msg)
            normalized_index = NormalizedIndex(
                column_names=tuple(column_names),
                name=index_name,
                unique=index.unique,
                prefix_lengths=index.prefix_lengths,
                where=None
                if index.where is None
                else _CheckBinder(
                    model_class, columns, cast("Any", model_class).__snekql_backend__
                ).bind(index.where),
            )
            indexes.append(normalized_index)
            table_indexes.append(normalized_index)
        ModelMeta._validate_index_set(indexes)
        return tuple(table_indexes)

    @staticmethod
    def _validate_index_set(indexes: list[NormalizedIndex]) -> None:
        names: set[str] = set()
        column_lists: set[
            tuple[tuple[str, ...], tuple[int | None, ...], CheckExpression | None]
        ] = set()
        for index in indexes:
            if index.name in names:
                msg = f"duplicate index name: {index.name!r}"
                raise ModelDeclarationError(msg)
            names.add(index.name)
            indexed_parts = (
                index.column_names,
                index.prefix_lengths or (None,) * len(index.column_names),
                index.where,
            )
            if indexed_parts in column_lists:
                msg = f"duplicate index column list: {index.column_names!r}"
                raise ModelDeclarationError(msg)
            column_lists.add(indexed_parts)

    @staticmethod
    def _resolve_backend_family(
        bases: tuple[type, ...],
        namespace: dict[str, object],
    ) -> BackendFamily:
        configured_backend = namespace.get("__snekql_backend__")
        if configured_backend in {"mariadb", "sqlite"}:
            return cast("BackendFamily", configured_backend)
        for base in bases:
            inherited_backend = getattr(base, "__snekql_backend__", None)
            if inherited_backend in {"mariadb", "sqlite"}:
                return cast("BackendFamily", inherited_backend)
        return "sqlite"

    @staticmethod
    def _resolve_table_name(name: str, namespace: dict[str, object]) -> str:
        table_name = namespace.get("__tablename__", ModelMeta._infer_table_name(name))
        if not isinstance(table_name, str) or not ModelMeta._is_sql_identifier(
            table_name,
        ):
            msg = f"invalid table identifier: {table_name!r}"
            raise ModelDeclarationError(msg)
        return table_name

    @staticmethod
    def _is_generated_annotation(model_class: type, name: str) -> bool:
        try:
            annotation = _resolve_model_hint(model_class, name)
        except NameError, TypeError:
            return False
        alias_name = cast(
            "str | None",
            getattr(get_origin(annotation), "__name__", None),
        )
        return alias_name == "GenCol"

    @staticmethod
    def _validate_column_declaration(
        name: str,
        column: Attr[Any, Any, Any, Any, Any],
    ) -> None:
        if column.unique and column.primary_key:
            msg = f"primary-key columns cannot be unique: {name!r}"
            raise ModelDeclarationError(msg)
        if column.index and column.unique:
            msg = f"unique columns are already indexed: {name!r}"
            raise ModelDeclarationError(msg)
        if column.index and column.primary_key:
            msg = f"primary-key columns are already indexed: {name!r}"
            raise ModelDeclarationError(msg)
        if column.auto_increment and (
            not column.primary_key or column.storage_type_name != "Integer"
        ):
            msg = f"auto-increment requires an integer primary-key column: {name!r}"
            raise ModelDeclarationError(msg)
        if column.default is CurrentTimestamp or isinstance(
            column.default, LiteralDefault
        ):
            msg = f"Use server_default for SQL defaults: {name!r}"
            raise ModelDeclarationError(msg)
        if column.default is PENDING_GENERATION and not column.is_generated:
            msg = f"PENDING_GENERATION requires a generated (GenCol) column: {name!r}"
            raise ModelDeclarationError(msg)
        if column.auto_increment and column.server_default is not None:
            msg = f"auto_increment cannot be combined with server_default: {name!r}"
            raise ModelDeclarationError(msg)

    @staticmethod
    def _validate_column_nullability(
        columns: Mapping[str, Attr[Any, Any, Any, Any, Any]],
    ) -> None:
        """SQL nullability is independent of the value contract except for keys."""
        for name, column in columns.items():
            if not column.primary_key:
                continue
            if column.nullable:
                msg = f"primary-key column {name!r} cannot be nullable"
                raise ModelDeclarationError(msg)
            if column_admits_none(column):
                msg = f"primary-key column {name!r} cannot include None"
                raise ModelDeclarationError(msg)

    @staticmethod
    def _infer_table_name(class_name: str) -> str:
        characters: list[str] = []
        previous_was_lower_or_digit = False
        for character in class_name:
            if character.isupper() and previous_was_lower_or_digit:
                characters.append("_")
            characters.append(character.lower())
            previous_was_lower_or_digit = character.islower() or character.isdigit()
        return "".join(characters)

    @staticmethod
    def _is_classvar_annotation(annotation: object) -> bool:
        if isinstance(annotation, str):
            return annotation.startswith(("ClassVar[", "typing.ClassVar["))
        return get_origin(annotation) is ClassVar

    @staticmethod
    def _is_sql_identifier(value: str) -> bool:
        if value == "":
            return False
        first_character = value[0]
        if not (first_character.isalpha() or first_character == "_"):
            return False
        return all(character.isalnum() or character == "_" for character in value)


class _RowValue[Result: Table[Row]](Protocol):
    """A model's declared result type is available on classes and instances."""

    @classmethod
    def __row_type__(cls) -> type[Result]: ...


class _RowDeclaration[Family, Result: Table[Row]](_RowValue[Result], Protocol):
    """Keep complete-value construction tied to a backend-owned declaration."""

    @property
    def __class__(self) -> type[ModelMeta]: ...

    @property
    def __mro__(self) -> tuple[type[object], ...]: ...

    @classmethod
    def __backend_family_type__(cls) -> Family: ...


class Model[StateT](Table[StateT], metaclass=ModelMeta):
    """Base class for declaring table models.

    >>> class User[S = Pending](Model[S]):
    ...     __row_type__: ClassVar[ReadType[User[Row]]]
    ...     email: Col[str] = Text()
    """

    __snekql_backend__: ClassVar[Literal["sqlite"]] = "sqlite"
    __snekql_columns__: ClassVar[Mapping[str, Attr[Any, Any, Any, Any, Any]]]
    __snekql_framework_base__: ClassVar[object] = _MODEL_BASE_MARKER
    __snekql_localns__: ClassVar[dict[str, Any] | None]
    __snekql_indexes__: ClassVar[tuple[NormalizedIndex, ...]]
    __tablename__: ClassVar[str]

    type Col[T] = Attr[Table[Pending], Table[Row], _UnboundOwner, T, T]
    type GenCol[T] = Attr[
        Table[Pending], Table[Row], _UnboundOwner, T | PENDING_GENERATION, T
    ]
    type FKCol[Target, T] = FKAttr[
        Table[Pending], Table[Row], _UnboundOwner, T, T, Target
    ]

    def __new__[Concrete: Model[Pending]](  # noqa: PYI019 - the Pending bound excludes Row constructors
        cls: type[Concrete], **_values: object
    ) -> Concrete:
        if getattr(cls, "__snekql_record__", None) is _MODEL_BASE_MARKER:
            msg = "Record is a result; use complete for a snapshot or Model for inserts"
            raise ModelValidationError(msg)
        return object.__new__(cls)

    def __init__(self, **values: object) -> None:
        self._snekql_populate(values)

    def _snekql_populate(
        self,
        values: dict[str, object],
    ) -> None:
        require_model_columns(self.__class__)
        remaining_values = dict(values)
        storage = cast(
            "dict[str, object]",
            object.__getattribute__(self, "__dict__"),
        )
        storage["_snekql_frozen"] = False
        storage["_snekql_state"] = "Pending"
        for name, column in self.__class__.__snekql_columns__.items():
            if name in remaining_values:
                value = remaining_values.pop(name)
            else:
                try:
                    value = column.build_default()
                except SnekqlError:
                    raise
                except Exception as error:
                    msg = f"default factory failed for {name!r}"
                    raise ModelValidationError(
                        msg,
                    ) from error
            if isinstance(value, EllipsisType):
                msg = f"missing required value for {name!r}"
                raise ModelValidationError(msg)
            setattr(self, name, column.validate_model_value(value))
        if remaining_values:
            names = ", ".join(sorted(remaining_values))
            msg = f"unknown model values: {names}"
            raise ModelValidationError(msg)
        storage["_snekql_frozen"] = True

    def __setattr__(self, name: str, value: object) -> None:
        if getattr(self, "_snekql_frozen", False):
            msg = "table models are immutable"
            raise FrozenModelError(msg)
        super().__setattr__(name, value)

    def __repr__(self) -> str:
        state = self._snekql_state_name()
        field_reprs: list[str] = []
        for name in self.__class__.__snekql_columns__:
            value = getattr(self, name)
            if value is PENDING_GENERATION:
                continue
            field_reprs.append(f"{name}={value!r}")
        fields = ", ".join(field_reprs)
        return f"{self.__class__.__name__}[{state}]({fields})"

    def __eq__(self, other: object) -> bool:
        if self.__class__ is not other.__class__:
            return False
        other_model = cast("Model[Any]", other)
        for name in self.__class__.__snekql_columns__:
            if getattr(self, name) != getattr(other_model, name):
                return False
        return True

    def __hash__(self) -> int:
        msg = f"unhashable type: {self.__class__.__name__!r}"
        raise TypeError(msg)

    def _snekql_state_name(self) -> str:
        storage = cast(
            "dict[str, object]",
            object.__getattribute__(self, "__dict__"),
        )
        state = storage.get("_snekql_state", "Uninitialized")
        return cast("str", state)

    @classmethod
    def __backend_family_type__(cls) -> BackendFamily:
        """Typing-only witness for backend-family propagation."""

        return cls.__snekql_backend__

    @classmethod
    def __class_getitem__(cls, state: object) -> GenericAlias:
        if isinstance(state, tuple) and len(state) == 1:
            state = state[0]
        if state is Pending or state is Row:
            return _PendingOnlyAlias(cls, state)
        if isinstance(state, TypeVar) or state is Any:
            return GenericAlias(cls, state)
        msg = "use Pending or Row as the model state"
        raise ModelDeclarationError(msg)


def _complete_model[Family, Result: Table[Row]](
    model: _RowDeclaration[Family, Result],
    values: dict[str, object],
    *,
    backend: BackendFamily,
) -> Result:
    """Validate logical fields without decoding them or promising database persistence."""
    if not isinstance(model, type) or not issubclass(model, Model):
        msg = "complete requires a model declaration, not a specialization or instance"
        raise ModelValidationError(msg)
    if require_model_backend(model) != backend:
        msg = f"complete requires a {backend} model declaration"
        raise ModelValidationError(msg)
    columns = require_model_columns(model)
    if set(columns) != set(values):
        missing = sorted(set(columns) - set(values))
        unknown = sorted(set(values) - set(columns))
        msg = f"complete requires every model field; missing: {missing}; unknown: {unknown}"
        raise ModelValidationError(msg)
    if any(value is PENDING_GENERATION for value in values.values()):
        msg = "complete cannot contain unavailable generated values"
        raise ModelValidationError(msg)
    validated = {
        name: column.validate_model_value(values[name])
        for name, column in columns.items()
    }
    if any(value is PENDING_GENERATION for value in validated.values()):
        msg = "validation produced an unavailable generated value"
        raise ModelValidationError(msg)
    instance = object.__new__(model)
    storage = vars(instance)
    storage.update(validated)
    storage["_snekql_frozen"] = True
    storage["_snekql_state"] = "Row"
    # The class-body declaration names this exact Row type; every field validated.
    return cast("Result", instance)


def require_model_columns(
    model: type[object],
) -> Mapping[str, Attr[Any, Any, Any, Any, Any]]:
    """Return frozen snekql column metadata for a table model."""

    binding = vars(model).get("__snekql_binding__")
    if isinstance(binding, _OnceBinding):
        binding.get()
    columns = getattr(model, "__snekql_columns__", None)
    if not isinstance(columns, frozendict):
        msg = "schema setup requires snekql table models"
        raise ModelDeclarationError(msg)
    return cast("Mapping[str, Attr[Any, Any, Any, Any, Any]]", columns)


def require_model_table_name(model: type[Table[Any]]) -> str:
    """Return the resolved SQLite table name for a table model."""

    table_name = getattr(model, "__tablename__", None)
    if not isinstance(table_name, str):
        msg = "schema setup requires snekql table models"
        raise ModelDeclarationError(msg)
    return table_name


def require_model_backend(model: type[Table[Any]]) -> BackendFamily:
    """Return the backend family declared by a table model."""

    backend = getattr(model, "__snekql_backend__", None)
    if backend not in {"mariadb", "sqlite"}:
        msg = "schema setup requires snekql table models"
        raise ModelDeclarationError(msg)
    return cast("BackendFamily", backend)


def is_complete[Result: Table[Row]](value: _RowValue[Result]) -> TypeGuard[Result]:
    """Check Row state and narrow to the model's declared Row type.

    `if is_complete(user):` makes generated fields available as their logical
    types. Pending values remain false even when all fields were supplied.
    This does not contact the database or change the value.
    """
    return isinstance(value, Model) and bool(vars(value).get("_snekql_state") == "Row")
