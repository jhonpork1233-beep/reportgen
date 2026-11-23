"""Validate data against the template's JSON Schema and explain every problem in words.

All problems are collected in one pass and reported together, sorted by where they appear
in the file. jsonschema's raw messages are rewritten into plain sentences, and schema
authors can supply their own wording with an "errorMessage" keyword (a string, or an
object keyed by the failing keyword, the convention used by ajv-errors).
"""

from __future__ import annotations

import ast
import difflib
import json
import re
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from itertools import islice
from pathlib import Path
from typing import Any

import referencing.exceptions
from jsonschema import Draft202012Validator, validators
from jsonschema.exceptions import SchemaError, ValidationError, best_match

from reportgen.errors import DataValidationError, InputError, Issue, TemplateError
from reportgen.jsonload import LoadedData, load_json_file
from reportgen.limits import Limits
from reportgen.sourcemap import escape_token, pointer_from_path, printable, resolve
from reportgen.values import json_text

_MAX_COLLECTED = 10_000  # bound the work on a file full of errors


def _unique_item_properties(
    validator: Any, keys: Any, instance: Any, _schema: Any
) -> Iterator[ValidationError]:
    """uniqueItemProperties (the ajv-keywords convention): listed properties must not repeat.

    Plain JSON Schema cannot say "no two findings share an id". This keyword can, and a
    duplicate is reported at the second occurrence, naming where the first one was.
    """
    if not validator.is_type(instance, "array") or not isinstance(keys, list):
        return
    for key in keys:
        first_seen: dict[str, int] = {}
        for index, item in enumerate(instance):
            if not isinstance(item, dict) or key not in item:
                continue
            marker = json.dumps(item[key], sort_keys=True, ensure_ascii=False)
            if marker in first_seen:
                yield ValidationError(
                    f'{printable(marker, 60)} is used for "{key}" more than once; '
                    f"it first appears in item {first_seen[marker]}.",
                    path=[index, key],
                )
            else:
                first_seen[marker] = index


ReportValidator = validators.extend(  # type: ignore[no-untyped-call]
    Draft202012Validator, {"uniqueItemProperties": _unique_item_properties}
)


def load_schema(path: Path, limits: Limits) -> dict[str, Any]:
    """Read a JSON Schema file and check that it is itself a valid Draft 2020-12 schema."""
    try:
        loaded = load_json_file(path, limits)
    except InputError as exc:
        raise TemplateError(
            f"The template's schema {path.name} cannot be read: {exc.message}",
            issues=exc.issues,
        ) from None
    schema = loaded.value
    if not isinstance(schema, dict):
        raise TemplateError(f"{path.name} must contain a JSON object, not a {_json_type(schema)}.")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        where = pointer_from_path(exc.absolute_path) or "the top level"
        raise TemplateError(
            f"{path.name} is not a valid JSON Schema: {printable(exc.message, 200)}",
            hint=f"The problem is at {where} of the schema.",
        ) from None
    return schema


@dataclass(frozen=True)
class DataCheck:
    """What checking the data against the schema found. Empty issues means it matches."""

    issues: list[Issue]  # the first limits.max_errors_shown, sorted by position
    total: int
    capped: bool  # counting stopped early because there were too many problems


def check_data(loaded: LoadedData, schema: dict[str, Any], limits: Limits) -> DataCheck:
    """List every way the data breaks the schema, without deciding what to do about it.

    Rendering reports these as warnings and still prints the PDF; the validate command
    and lint treat them as failures (see validate_data).
    """
    validator = ReportValidator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
    try:
        errors = list(islice(validator.iter_errors(loaded.value), _MAX_COLLECTED))
    except referencing.exceptions.Unresolvable as exc:
        raise TemplateError(
            f"The schema refers to {getattr(exc, 'ref', exc)}, which cannot be resolved.",
            hint="reportgen never fetches remote schemas. Put every definition in schema.json.",
        ) from None

    issues: list[Issue] = []
    seen: set[tuple[str, str]] = set()
    for error in errors:
        for pointer, message, hint, at_key, expected in _explain(error):
            if (pointer, message) in seen:
                continue
            seen.add((pointer, message))
            issue = loaded.issue(pointer, message, limits, hint=hint, at_key=at_key)
            found, value = resolve(loaded.value, pointer)
            single = found and not at_key and not isinstance(value, dict | list)
            shown = _preview(value) if single else None  # a whole object is not "a value"
            issues.append(replace(issue, value=shown, expected=expected))
    issues.sort(key=lambda i: (i.line or 0, i.column or 0, i.pointer))
    return DataCheck(
        issues=issues[: limits.max_errors_shown],
        total=len(issues),
        capped=len(errors) >= _MAX_COLLECTED,
    )


def validate_data(
    loaded: LoadedData, schema: dict[str, Any], limits: Limits, *, template_name: str
) -> None:
    """Raise DataValidationError listing every way the data breaks the schema."""
    check = check_data(loaded, schema, limits)
    if not check.issues:
        return
    raise DataValidationError(
        f'{loaded.path.name} does not match the template "{template_name}".',
        issues=check.issues,
        total_issues=check.total,
        hint="Counting stopped early because there were too many problems."
        if check.capped
        else None,
    )


# pointer, message, hint, point at the key, what the schema expects in a few words
_Explained = tuple[str, str, str | None, bool, str | None]


def _explain(error: ValidationError) -> list[_Explained]:
    """Turn one jsonschema error into one or more plain-language problems."""
    keyword = str(error.validator)
    pointer = pointer_from_path(error.absolute_path)
    instance = error.instance
    expected = error.validator_value
    custom = _custom_message(error)

    if keyword in {"oneOf", "anyOf"} and error.context:
        inner = best_match(error.context)
        if inner is not None:
            explained = _explain(inner)
            if custom:
                return [(p, custom, h, k, e) for p, _m, h, k, e in explained]
            return explained

    if keyword == "additionalProperties" and isinstance(instance, dict):
        node = error.schema if isinstance(error.schema, dict) else {}
        allowed = list(node.get("properties", {}))
        patterns = list(node.get("patternProperties", {}))
        extras = [
            key
            for key in instance
            if key not in allowed and not any(re.search(p, key) for p in patterns)
        ]
        return [
            (
                f"{pointer}/{escape_token(key)}",
                custom or f'Unknown property "{printable(key, 40)}".',
                _did_you_mean(key, allowed),
                True,
                "only the properties the schema defines",
            )
            for key in extras
        ]

    if keyword == "required":
        name = _quoted_name(error.message, " is a required property")
        message = custom or f'Missing required property "{printable(name, 40)}".'
        return [(pointer, message, None, False, f'a "{printable(name, 40)}" property')]

    message = custom or _sentence(keyword, instance, expected, error)
    hint = None
    if keyword == "enum" and isinstance(instance, str):
        options = [o for o in expected if isinstance(o, str)] if isinstance(expected, list) else []
        hint = _did_you_mean(instance, options)
    elif keyword == "pattern" and isinstance(instance, str) and isinstance(expected, str):
        hint = _lookalike_hint(instance, expected)
    return [(pointer, message, hint, False, _expected(keyword, expected))]


def _expected(keyword: str, expected: Any) -> str | None:
    """What a schema keyword asks for, in a few plain words, e.g. "0 or more"."""
    bounds = {
        "minimum": "{} or more",
        "exclusiveMinimum": "more than {}",
        "maximum": "{} or less",
        "exclusiveMaximum": "less than {}",
        "minLength": "at least {} characters",
        "maxLength": "at most {} characters",
        "minItems": "at least {} items",
        "maxItems": "at most {} items",
        "minProperties": "at least {} properties",
        "maxProperties": "at most {} properties",
    }
    if keyword in bounds:
        return bounds[keyword].format(expected)
    if keyword == "type":
        return _type_words(expected)
    if keyword == "enum" and isinstance(expected, list):
        more = " or others" if len(expected) > 6 else ""
        return "one of " + ", ".join(_preview(o) for o in expected[:6]) + more
    words: dict[str, Callable[[], str]] = {
        "const": lambda: f"exactly {_preview(expected)}",
        "pattern": lambda: f"text of the form {printable(str(expected), 60)}",
        "format": lambda: f"a valid {expected}",
        "uniqueItems": lambda: "no repeated items",
        "uniqueItemProperties": lambda: "a value used only once",
        "oneOf": lambda: "one of the allowed shapes",
        "anyOf": lambda: "one of the allowed shapes",
        "not": lambda: "a different value",
    }
    return words[keyword]() if keyword in words else None


def _lookalike_hint(value: str, pattern: str) -> str | None:
    """Explain a value that fails its pattern only because some characters merely look plain,
    such as full width digits in an ID that should be ASCII."""
    plain = unicodedata.normalize("NFKC", value)
    if plain == value:
        return None
    try:
        if re.search(pattern, plain) is None:  # the same test jsonschema applies
            return None
    except re.error:
        return None
    odd = next((c for c in value if unicodedata.normalize("NFKC", c) != c), None)
    example = f" such as U+{ord(odd):04X} ({unicodedata.name(odd, 'unnamed')})" if odd else ""
    return (
        f"It contains lookalike characters{example}. "
        f"Typed plainly it would be {_preview(plain)}, which matches."
    )


def _sentence(keyword: str, instance: Any, expected: Any, error: ValidationError) -> str:
    shown = _preview(instance)
    if keyword == "type":
        return f"Expected {_type_words(expected)}, got {_json_type(instance)} {shown}."
    if keyword == "enum":
        choices = list(expected) if isinstance(expected, list) else []
        options = ", ".join(_preview(o) for o in choices[:8])
        more = " and others" if len(choices) > 8 else ""
        return f"{shown} is not allowed. Use one of: {options}{more}."
    if keyword == "const":
        return f"Must be exactly {_preview(expected)}."
    if keyword == "pattern":
        return f"{shown} does not have the expected form (pattern {expected})."
    if keyword == "format":
        return f"{shown} is not a valid {expected}."
    if keyword in {"minLength", "maxLength"}:
        bound = "at least" if keyword == "minLength" else "at most"
        size = len(instance) if isinstance(instance, str) else 0
        return f"Must be {bound} {expected} characters long (it is {size})."
    if keyword in {"minItems", "maxItems"}:
        bound = "at least" if keyword == "minItems" else "at most"
        size = len(instance) if isinstance(instance, list) else 0
        return f"Must have {bound} {expected} items (it has {size})."
    if keyword in {"minimum", "exclusiveMinimum", "maximum", "exclusiveMaximum"}:
        words = {
            "minimum": "at least",
            "exclusiveMinimum": "greater than",
            "maximum": "at most",
            "exclusiveMaximum": "less than",
        }[keyword]
        return f"{shown} is out of range. It must be {words} {expected}."
    if keyword == "uniqueItems":
        return "Contains duplicate items."
    if keyword in {"minProperties", "maxProperties"}:
        bound = "at least" if keyword == "minProperties" else "at most"
        return f"Must have {bound} {expected} properties."
    if keyword in {"oneOf", "anyOf"}:
        return f"{shown} does not match any of the allowed shapes."
    if keyword == "not":
        return f"{shown} is not allowed here."
    return printable(error.message, 200)


def _custom_message(error: ValidationError) -> str | None:
    """A schema author's own wording, from "errorMessage" (string or per-keyword object)."""
    custom = error.schema.get("errorMessage") if isinstance(error.schema, dict) else None
    if isinstance(custom, str):
        return custom
    if isinstance(custom, dict):
        chosen = custom.get(str(error.validator))
        if isinstance(chosen, str):
            return chosen
    return None


def _did_you_mean(word: str, options: list[str]) -> str | None:
    lowered = {o.lower(): o for o in options}
    if word.lower() in lowered:
        return f'Did you mean "{lowered[word.lower()]}"? Names are case sensitive.'
    close = difflib.get_close_matches(word, options, n=1, cutoff=0.75)
    return f'Did you mean "{close[0]}"?' if close else None


def _quoted_name(message: str, suffix: str) -> str:
    """jsonschema writes repr(name) + suffix; read the name back safely."""
    head = message.rsplit(suffix, 1)[0]
    try:
        value = ast.literal_eval(head)
    except (ValueError, SyntaxError):
        return head
    return str(value)


def _preview(value: Any) -> str:
    return printable(json_text(value), 48)  # numbers as the data file spells them


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, int):
        return "an integer"
    if isinstance(value, float):
        return "a number"
    if isinstance(value, str):
        return "text"
    if isinstance(value, list):
        return "a list"
    if isinstance(value, dict):
        return "an object"
    return type(value).__name__


def _type_words(expected: Any) -> str:
    names = {
        "string": "text",
        "integer": "an integer",
        "number": "a number",
        "boolean": "true or false",
        "array": "a list",
        "object": "an object",
        "null": "null",
    }
    if isinstance(expected, list):
        return " or ".join(names.get(str(e), str(e)) for e in expected)
    return names.get(str(expected), str(expected))
