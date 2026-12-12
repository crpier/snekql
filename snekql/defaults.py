"""Internal schema tokens, separate from Python constructor defaults."""

lazy from dataclasses import dataclass


@dataclass(frozen=True, repr=False)
class LiteralDefault[T]:
    """An explicitly declared SQL literal, including SQL NULL."""

    value: T
