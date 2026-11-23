"""Find where each value sits in a JSON text, so errors can name a line and column.

Python's json module reports positions only for syntax errors. Schema errors and the
loader's own safety checks know the JSON Pointer of the bad value but not its position,
so this module scans the text once and maps every pointer to (line, column).

It only runs when there is an error to report, so it never slows down a good render.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

_TOKEN = re.compile(
    r"""
      (?P<ws>[ \t\n\r]+)
    | (?P<str>"(?:[^"\\]|\\.)*")
    | (?P<num>-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)
    | (?P<lit>true|false|null|NaN|-?Infinity)
    | (?P<punct>[{}\[\]:,])
    """,
    re.VERBOSE | re.DOTALL,
)

Position = tuple[int, int]  # (line, column), both counted from 1


def escape_token(token: str | int) -> str:
    """Escape one reference token for a JSON Pointer (RFC 6901)."""
    return str(token).replace("~", "~0").replace("/", "~1")


def pointer_from_path(path: Iterable[str | int]) -> str:
    """Build a JSON Pointer such as /findings/3/id from a sequence of keys and indexes."""
    return "".join("/" + escape_token(part) for part in path)


@dataclass
class _Frame:
    kind: str  # "obj" or "arr"
    pointer: str
    index: int = 0
    key: str | None = None
    keys: set[str] = field(default_factory=set)
    expect_key: bool = True


@dataclass
class SourceMap:
    """Positions of values and keys, plus the problems the scan noticed on the way."""

    values: dict[str, Position] = field(default_factory=dict)
    keys: dict[str, Position] = field(default_factory=dict)
    duplicate_keys: list[tuple[str, Position]] = field(default_factory=list)
    non_standard_numbers: list[tuple[str, Position, str]] = field(default_factory=list)

    def locate(self, pointer: str, *, prefer_key: bool = False) -> Position | None:
        """Position of the value at pointer, or of its key when prefer_key is set."""
        if prefer_key and pointer in self.keys:
            return self.keys[pointer]
        return self.values.get(pointer) or self.keys.get(pointer)


def scan(text: str, *, max_int_digits: int = 64) -> SourceMap:  # noqa: PLR0912, PLR0915
    """Scan JSON text once and record where everything is.

    The text is assumed to be close to valid JSON: the scanner stops quietly at the first
    character it cannot tokenize, keeping whatever it has mapped so far.
    """
    result = SourceMap()
    stack: list[_Frame] = []
    line, line_start, pos, end = 1, 0, 0, len(text)

    def here(offset: int) -> Position:
        return (line, offset - line_start + 1)

    def next_value_pointer() -> str:
        if not stack:
            return ""
        top = stack[-1]
        if top.kind == "arr":
            return f"{top.pointer}/{top.index}"
        return f"{top.pointer}/{escape_token(top.key or '')}"

    while pos < end:
        match = _TOKEN.match(text, pos)
        if match is None:
            break
        kind, token, start = match.lastgroup, match.group(), pos
        pos = match.end()

        if kind == "ws":
            newlines = token.count("\n")
            if newlines:
                line += newlines
                line_start = start + token.rfind("\n") + 1
            continue

        top = stack[-1] if stack else None

        if kind == "str" and top is not None and top.kind == "obj" and top.expect_key:
            key = json.loads(token)
            pointer = f"{top.pointer}/{escape_token(key)}"
            if key in top.keys:
                result.duplicate_keys.append((pointer, here(start)))
            top.keys.add(key)
            top.key = key
            top.expect_key = False
            result.keys[pointer] = here(start)
            continue

        if kind == "punct":
            if token == ":":
                continue
            if token == ",":
                if top is not None:
                    if top.kind == "obj":
                        top.expect_key = True
                    else:
                        top.index += 1
                continue
            if token in "}]":
                if stack:
                    stack.pop()
                continue

        # Anything else starts a value.
        pointer = next_value_pointer()
        result.values[pointer] = here(start)
        if kind == "punct" and token == "{":
            stack.append(_Frame("obj", pointer))
        elif kind == "punct" and token == "[":
            stack.append(_Frame("arr", pointer))
        elif (kind == "lit" and token in {"NaN", "Infinity", "-Infinity"}) or (
            kind == "num" and _number_is_unsafe(token, max_int_digits)
        ):
            result.non_standard_numbers.append((pointer, here(start), token))

    return result


_LABEL_KEYS = ("id", "name", "title")


def unescape_token(token: str) -> str:
    """Undo escape_token."""
    return token.replace("~1", "/").replace("~0", "~")


def printable(text: str, limit: int = 80) -> str:
    """Make text safe to print: control, direction and broken characters become escapes.

    Error messages quote values from untrusted data, and a raw ESC or U+202E could rewrite
    the user's terminal or reorder the message.
    """
    out = "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in text[:limit])
    return out + ("..." if len(text) > limit else "")


def resolve(document: Any, pointer: str) -> tuple[bool, Any]:
    """Follow a JSON Pointer. Returns (found, value); found is False when a step is missing."""
    node = document
    for raw in pointer.split("/")[1:] if pointer else []:
        token = unescape_token(raw)
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            return False, None
    return True, node


def label_for(document: Any, pointer: str) -> str | None:
    """A human name for where pointer lands, e.g. the "id" of the enclosing finding."""
    if not pointer:
        return None
    label: str | None = None
    node = document
    for raw in pointer.split("/")[1:]:
        token = unescape_token(raw)
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            break
        if isinstance(node, dict):
            for key in _LABEL_KEYS:
                candidate = node.get(key)
                if isinstance(candidate, str) and candidate.strip():
                    label = printable(candidate, 60)
                    break
    return label


def _number_is_unsafe(token: str, max_int_digits: int) -> bool:
    if any(c in token for c in ".eE"):
        try:
            return not math.isfinite(float(token))
        except (OverflowError, ValueError):
            return True
    return len(token.lstrip("-")) > max_int_digits
