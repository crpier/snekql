"""An alternative declaration seam for concrete SQLite mappings (#629)."""

from operator import getitem
from typing import TypeForm, overload

from snekql.sqlite.model import Col
from snekql.storage import Integer, Text


@overload
def integer(*, primary_key: bool = False) -> Col[int]: ...
@overload
def integer[T](value: TypeForm[T], /, *, primary_key: bool = False) -> Col[T]: ...


def integer(value: TypeForm[object] = int, /, *, primary_key: bool = False) -> object:
    """INTEGER with an explicit logical type (default int)."""
    column = Integer(primary_key=primary_key)
    column.record_hint = getitem(Col, value)
    return column


@overload
def text(*, primary_key: bool = False) -> Col[str]: ...
@overload
def text[T](value: TypeForm[T], /, *, primary_key: bool = False) -> Col[T]: ...


def text(value: TypeForm[object] = str, /, *, primary_key: bool = False) -> object:
    """TEXT with an explicit logical type (default str)."""
    column = Text(primary_key=primary_key)
    column.record_hint = getitem(Col, value)
    return column
