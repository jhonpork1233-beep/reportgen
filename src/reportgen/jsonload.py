"""Read a data file safely.

The steps, in order:
1. refuse files over the size limit before reading them;
2. decode strictly as UTF-8 (a UTF-8 BOM is skipped; UTF-16 with a BOM is converted);
3. parse with Python's json module plus hooks that reject duplicate keys, NaN, Infinity,
   out-of-range numbers, and turn a RecursionError on deep nesting into a clean error;
   every decimal number keeps its spelling from the file (values.JsonFloat);
4. walk the parsed tree without recursion and reject what cannot be printed or read:
   nesting past the depth limit, broken characters, huge strings. Control characters
   and text direction characters are printed as they are, with a warning saying where.

Measured on Python 3.13: without these hooks the json module accepts NaN and lone
surrogates (which later crash UTF-8 output) and crashes with RecursionError on deep input.
"""

from __future__ import annotations

import codecs
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reportgen.errors import InputError, Issue
from reportgen.limits import MB, Limits
from reportgen.sourcemap import SourceMap, escape_token, label_for, printable, scan
from reportgen.values import JsonFloat

_LONE_SURROGATE = re.compile("[\ud800-\udfff]")
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_BIDI_CONTROL = re.compile(f"[{chr(0x202A)}-{chr(0x202E)}{chr(0x2066)}-{chr(0x2069)}]")
_MAX_PROBLEMS = 200


class _RejectedError(ValueError):
    """Raised inside a json hook. The source map then finds where it happened."""

    def __init__(self, message: str, hint: str, *, duplicate_key: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.duplicate_key = duplicate_key


_WORD = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_ZERO_STARTED_NUMBER = re.compile(r"(?<![0-9.eE+-])-?0$")


@dataclass
class LoadedData:
    """A parsed data file plus what is needed to point at problems inside it."""

    value: Any
    text: str
    path: Path
    warnings: list[str] = field(default_factory=list)
    values: int = 0  # how many values the file holds, objects and lists included
    _map: SourceMap | None = None
    _map_done: bool = False

    def source_map(self, limits: Limits) -> SourceMap | None:
        """Positions of every value, computed once and only when an error needs them."""
        if not self._map_done:
            self._map_done = True
            if len(self.text) <= limits.source_map_max_bytes:
                self._map = scan(self.text, max_int_digits=limits.max_int_digits)
        return self._map

    def issue(
        self,
        pointer: str,
        message: str,
        limits: Limits,
        *,
        hint: str | None = None,
        at_key: bool = False,
    ) -> Issue:
        """Build an Issue with line, column and a human label when they can be found."""
        smap = self.source_map(limits)
        position = smap.locate(pointer, prefer_key=at_key) if smap else None
        return Issue(
            pointer=pointer,
            message=message,
            line=position[0] if position else None,
            column=position[1] if position else None,
            hint=hint,
            label=label_for(self.value, pointer),
        )


def load_json_file(path: Path, limits: Limits) -> LoadedData:
    """Load and check a data file, or raise InputError explaining exactly what is wrong."""
    raw = _read_capped(path, limits)
    text, warnings = _decode(raw, path)
    value = _parse(text, path, limits)
    loaded = LoadedData(value=value, text=text, path=path, warnings=warnings)
    _check_tree(loaded, limits)
    return loaded


def _read_capped(path: Path, limits: Limits) -> bytes:
    try:
        if path.is_dir():
            raise InputError(f"{path} is a folder, not a JSON file.")
        size = path.stat().st_size
    except FileNotFoundError:
        raise InputError(
            f"Data file not found: {path}", hint="Check the path and try again."
        ) from None
    except OSError as exc:
        raise InputError(f"Cannot read {path}: {exc.strerror}") from None

    if size > limits.max_input_bytes:
        raise InputError(
            f"{path.name} is {size / MB:.1f} MB, over the "
            f"{limits.max_input_bytes / MB:.0f} MB limit.",
            hint="If the file is genuine, raise the limit with --max-input-mb.",
        )
    try:
        with path.open("rb") as handle:
            raw = handle.read(limits.max_input_bytes + 1)
    except OSError as exc:
        raise InputError(f"Cannot read {path}: {exc.strerror}") from None
    if len(raw) > limits.max_input_bytes:
        raise InputError(f"{path.name} grew past the size limit while it was being read.")
    if not raw.strip():
        raise InputError(f"{path.name} is empty.")
    return raw


def _decode(raw: bytes, path: Path) -> tuple[str, list[str]]:
    warnings: list[str] = []
    if raw.startswith(codecs.BOM_UTF8):
        raw = raw[len(codecs.BOM_UTF8) :]
    elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            text = raw.decode("utf-16")
        except UnicodeDecodeError:
            raise InputError(f"{path.name} starts like UTF-16 but is not valid UTF-16.") from None
        warnings.append(
            f"{path.name} is saved as UTF-16, which Windows PowerShell 5.1 writes by default. "
            "It was converted; save it as UTF-8 to silence this warning."
        )
        return text, warnings
    try:
        return raw.decode("utf-8"), warnings
    except UnicodeDecodeError as exc:
        line = raw.count(b"\n", 0, exc.start) + 1
        hint = "Save the file as UTF-8."
        if b"\x00" in raw[:4]:
            hint = "The file looks like UTF-16 or UTF-32 without a byte order mark. " + hint
        raise InputError(
            f"{path.name} is not valid UTF-8: unexpected byte 0x{raw[exc.start]:02X} "
            f"on line {line} (byte offset {exc.start}).",
            hint=hint,
        ) from None


def parse_json_text(text: str, limits: Limits) -> Any:
    """Parse JSON text that was already loaded and checked, with the same rules.

    The worker process uses this: numbers must keep their spelling from the file, which
    passing the parsed value between processes as JSON would lose.
    """
    return _parse(text, Path("data.json"), limits)


def _parse(text: str, path: Path, limits: Limits) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise _RejectedError(
                    f'The key "{printable(key, 60)}" appears twice in the same object.',
                    "JSON readers disagree about which value wins, so the file is refused "
                    "instead of guessed at. Keep one of them.",
                    duplicate_key=True,
                )
            result[key] = value
        return result

    def constant(name: str) -> Any:
        raise _RejectedError(
            f"{name} is not allowed in strict JSON.", "Use null, or leave the value out."
        )

    def parse_float(token: str) -> float:
        number = JsonFloat(token, token)
        if not math.isfinite(number):
            raise _RejectedError(
                f"The number {token[:24]} is too large.",
                "Numbers must be finite. Store a value this large as a string.",
            )
        return number

    def parse_int(token: str) -> int:
        digits = len(token.lstrip("-"))
        if digits > limits.max_int_digits:
            raise _RejectedError(
                f"This integer has {digits} digits, more than the fixed limit of "
                f"{limits.max_int_digits}.",
                "Store a number this long as a string.",
            )
        return int(token)

    try:
        return json.loads(
            text,
            object_pairs_hook=pairs,
            parse_constant=constant,
            parse_float=parse_float,
            parse_int=parse_int,
        )
    except json.JSONDecodeError as exc:
        message, hint = _explain_syntax(exc.msg, text, exc.pos)
        issue = Issue(pointer="", message=message, line=exc.lineno, column=exc.colno, hint=hint)
        raise InputError(f"{path.name} is not valid JSON.", issues=[issue]) from None
    except RecursionError:
        raise InputError(
            f"{path.name} is nested too deeply to read safely.",
            hint=f"Nesting is limited to {limits.max_depth} levels, a fixed limit.",
        ) from None
    except _RejectedError as exc:
        raise InputError(
            f"{path.name} is not strict JSON.",
            issues=[_locate_rejection(text, exc, limits)],
        ) from None


def _locate_rejection(text: str, rejected: _RejectedError, limits: Limits) -> Issue:
    """The json hooks know what went wrong but not where; the source map knows where."""
    smap = scan(text, max_int_digits=limits.max_int_digits)
    found: tuple[str, tuple[int, int]] | None = None
    if rejected.duplicate_key and smap.duplicate_keys:
        found = smap.duplicate_keys[0]
    elif smap.non_standard_numbers:
        pointer, position, _token = smap.non_standard_numbers[0]
        found = (pointer, position)
    if found is None:
        return Issue(pointer="", message=rejected.message, hint=rejected.hint)
    pointer, (line, column) = found
    return Issue(
        pointer=pointer, message=rejected.message, line=line, column=column, hint=rejected.hint
    )


_Explained = tuple[str, str | None]

# Python's messages that need no look at the text, by the start of the message.
_SYNTAX_ANSWERS: tuple[tuple[str, _Explained], ...] = (
    (
        "Extra data",
        (
            "More text follows the end of the JSON value.",
            "A data file holds exactly one JSON value. Look for a second document or stray text.",
        ),
    ),
    (
        "Unterminated string",
        (
            "This string is never closed.",
            "Add the closing double quote. If the file ends here, it was probably cut off.",
        ),
    ),
    (
        "Invalid \\uXXXX",
        ("This escape is not followed by four hex digits.", r"Write \u and then four hex digits."),
    ),
    ("Expecting ':' delimiter", ("Expected a colon after the property name.", None)),
)
_ESCAPES = (
    r"The escapes are \" \\ \/ \b \f \n \r \t and \u with four hex digits. "
    r"A backslash itself is written \\."
)


def _explain_syntax(expected: str, text: str, pos: int) -> _Explained:
    """Python's parser says what it expected. Say what is wrong instead, and how to fix it."""
    ahead = text[pos : pos + 60]
    if expected.startswith("Illegal trailing comma") or (
        ahead[:1] in {"]", "}"} and text[:pos].rstrip().endswith(",")
    ):
        return "There is a comma after the last item.", "JSON has no trailing commas. Remove it."
    if ahead.startswith(("//", "/*", "#")):
        return "JSON does not allow comments.", "Remove the comment, or keep the note in a string."
    for start, answer in _SYNTAX_ANSWERS:
        if expected.startswith(start):
            return answer
    if expected.startswith("Invalid \\escape"):
        return f'"{printable(ahead[:2], 10)}" is not an escape JSON allows.', _ESCAPES
    if expected.startswith("Invalid control character"):
        return _raw_control_character(ahead)
    if expected == "Expecting ',' delimiter":
        return _missing_comma(text, pos, ahead)
    if expected.startswith("Expecting property name"):
        return _bad_property_name(ahead)
    if expected == "Expecting value":
        return _bad_value(text, pos, ahead)
    return expected, None


def _raw_control_character(ahead: str) -> _Explained:
    code = ord(ahead[:1] or " ")
    what, escape = {
        0x0A: ("a line break", r"\n"),
        0x0D: ("a carriage return", r"\r"),
        0x09: ("a tab", r"\t"),
    }.get(code, (f"the control character U+{code:04X}", "\\u" + f"{code:04x}"))
    return f"A string contains {what} typed directly.", f"Write it as {escape} instead."


def _missing_comma(text: str, pos: int, ahead: str) -> _Explained:
    zero = _ZERO_STARTED_NUMBER.search(text[:pos])
    if zero and ahead[:1].isdigit():
        number = re.match(r"-?[0-9]+", text[zero.start() : zero.start() + 40])
        token = number.group() if number else ahead[:1]
        return (
            f"The number {token} starts with a zero.",
            f"JSON numbers have no leading zeros. Write {int(token)}, or keep the zeros in a "
            f'string: "{token}".',
        )
    return (
        "Expected a comma or a closing bracket here.",
        r"Check for a missing comma, or a double quote inside a string that needs to be \".",
    )


def _bad_property_name(ahead: str) -> _Explained:
    if ahead.startswith("'"):
        return "Property names need double quotes.", "Replace the single quotes."
    word = _WORD.match(ahead)
    if word:
        name = word.group()[:40]
        return f"The property name {name} needs double quotes.", f'Write "{name}".'
    return "Expected a property name in double quotes here.", None


def _bad_value(text: str, pos: int, ahead: str) -> _Explained:
    if not text[pos:].strip():
        return "The file ends where a value should be.", "It was probably cut off."
    if ahead.startswith("'"):
        return "Text values need double quotes.", "Replace the single quotes."
    word = _WORD.match(ahead)
    if not word:
        return (
            "Expected a value here.",
            "A value is text in double quotes, a number, true, false, null, an object or an array.",
        )
    name = word.group()[:40]
    if name == "undefined":
        return "undefined is not a JSON value.", "Use null, or leave the value out."
    if name in {"True", "False", "None"}:
        return f"{name} is not a JSON value.", "JSON writes true, false and null in lower case."
    return f"{name} is not a JSON value.", "Text values need double quotes around them."


def _check_tree(loaded: LoadedData, limits: Limits) -> None:
    """Walk every value without recursion and reject what no report should contain."""
    problems: list[tuple[str, str, bool]] = []  # (pointer, message, problem is in a key)
    bidi: list[str] = []
    controls: list[tuple[str, str]] = []  # (pointer, the first control character there)
    stack: list[tuple[Any, str, int]] = [(loaded.value, "", 0)]
    nodes = 0

    def check_text(text: str, pointer: str, *, is_key: bool) -> None:
        what = "This key" if is_key else "This text"
        if len(text) > limits.max_string_chars:
            problems.append(
                (
                    pointer,
                    f"{what} is {len(text):,} characters long; the limit is "
                    f"{limits.max_string_chars:,}, which is fixed.",
                    is_key,
                )
            )
        if _LONE_SURROGATE.search(text):
            problems.append(
                (
                    pointer,
                    f"{what} contains a broken character (an unpaired UTF-16 surrogate).",
                    is_key,
                )
            )
        control = _CONTROL.search(text)
        if control:
            controls.append((pointer + (" (in the key)" if is_key else ""), control.group()))
        if _BIDI_CONTROL.search(text):
            bidi.append(pointer)

    while stack and len(problems) < _MAX_PROBLEMS:
        value, pointer, depth = stack.pop()
        nodes += 1
        if nodes > limits.max_nodes:
            raise InputError(
                f"{loaded.path.name} holds more than {limits.max_nodes:,} values.",
                hint="This limit is fixed. Split the data into smaller files.",
            )
        if depth > limits.max_depth:
            problems.append(
                (pointer, f"Nested deeper than {limits.max_depth} levels, a fixed limit.", False)
            )
            continue
        if isinstance(value, dict):
            for key, child in value.items():
                child_pointer = f"{pointer}/{escape_token(key)}"
                check_text(key, child_pointer, is_key=True)
                stack.append((child, child_pointer, depth + 1))
        elif isinstance(value, list):
            stack.extend(
                (child, f"{pointer}/{index}", depth + 1) for index, child in enumerate(value)
            )
        elif isinstance(value, str):
            check_text(value, pointer, is_key=False)

    loaded.values = nodes
    if bidi:
        shown = ", ".join(bidi[:5]) + (" and more" if len(bidi) > 5 else "")
        loaded.warnings.append(
            "Text direction control characters (U+202A to U+202E, U+2066 to U+2069) can make "
            f"text display in a misleading order. Found at {shown}."
        )
    if controls:
        loaded.warnings.append(_control_warning(controls))
    if problems:
        issues = [
            loaded.issue(pointer, message, limits, at_key=is_key)
            for pointer, message, is_key in problems
        ]
        issues.sort(key=_issue_order)
        raise InputError(
            f"{loaded.path.name} contains values that cannot go into a report safely.",
            issues=issues,
        )


def _control_warning(controls: list[tuple[str, str]]) -> str:
    """Control characters are printed as they are; say where they are and what they do.

    They have no visible form: Chromium prints NUL, BEL or ESC as nothing and a vertical
    tab, form feed or DEL as a space. U+0080 to U+009F usually come from text converted
    from Windows-1252 the wrong way, so the warning names the character that was meant.
    """
    places = ", ".join(
        f"{printable(pointer, 80)} (U+{ord(char):04X})" for pointer, char in controls[:5]
    )
    more = f" and {len(controls) - 5} more places" if len(controls) > 5 else ""
    message = (
        f"Control characters, which have no visible form, were found at {places}{more}. "
        "The PDF shows nothing or a space where they are."
    )
    mangled = next((c for _p, c in controls if 0x80 <= ord(c) <= 0x9F), None)
    if mangled is not None:
        meant = bytes([ord(mangled)]).decode("cp1252", errors="replace")
        guess = ""
        if meant != chr(0xFFFD):
            guess = f' U+{ord(mangled):04X} was probably meant to be "{meant}".'
        message += (
            " Characters from U+0080 to U+009F usually mean the text was converted from "
            f"Windows-1252 the wrong way.{guess}"
        )
    return message


def _issue_order(issue: Issue) -> tuple[int, int, str]:
    return (issue.line or 0, issue.column or 0, issue.pointer)
