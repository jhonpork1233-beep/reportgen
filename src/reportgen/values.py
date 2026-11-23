"""Values from the data, printed the way the data file wrote them.

A decimal number keeps its spelling from the file: 1.50 prints as 1.50 and 1e3 as 1e3,
not as Python's 1.5 and 1000.0, and a number with more digits than a binary float holds
prints every digit. The value still works in calculations; a calculated result is a new
number and prints as calculated.

value_text() is the one rule for turning a value into text, used when a value is printed,
joined with ~, passed to | string or | join: true and false as the JSON file writes them,
null as nothing, numbers in their spelling from the file, lists and objects as JSON.
"""

from __future__ import annotations

import json
import math
from decimal import Decimal, InvalidOperation
from typing import Any


class JsonFloat(float):
    """A decimal number from the data file that remembers how the file wrote it."""

    __slots__ = ("text",)
    text: str | None

    def __new__(cls, value: float | str, text: str | None = None) -> JsonFloat:
        number = super().__new__(cls, value)
        number.text = text
        return number

    def __str__(self) -> str:
        return self.text if self.text is not None else float.__repr__(self)


def exact_decimal(value: Any) -> Decimal | None:
    """The exact decimal a number stands for, or None when the value is not a number.

    A number from the file gives the decimal it was written as, so 0.1 is exactly 0.1. A
    calculated float gives its shortest spelling, which is the number people read.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, JsonFloat) and value.text is not None:
        return Decimal(value.text)
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value)) if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            number = Decimal(value.strip())
        except InvalidOperation:
            return None
        return number if number.is_finite() else None
    return None


def value_text(value: Any) -> str:
    """The text of a value, as the data file would write it."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, dict | list | tuple):
        return json_text(value)
    return str(value)


def json_text(value: Any) -> str:
    """A value written as JSON, numbers in their spelling from the data file."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, dict):
        inner = ", ".join(f"{json_text(str(k))}: {json_text(v)}" for k, v in value.items())
        return "{" + inner + "}"
    if isinstance(value, list | tuple):
        return "[" + ", ".join(json_text(item) for item in value) + "]"
    if isinstance(value, int | float | Decimal):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)
