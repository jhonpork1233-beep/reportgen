"""Check a template bundle before anyone renders with it.

Lint reports problems a template author can fix: a broken schema, a syntax error, names
the template reads that the schema does not define, risky HTML (scripts, frames, remote
URLs, file: links), and examples that do not behave as their folder says they should.
The risky-HTML scan is advice: the printer blocks those things at run time regardless.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path

from reportgen.bundle import TemplateBundle, resolve_bundle
from reportgen.errors import DataValidationError, InputError, ReportgenError
from reportgen.jsonload import load_json_file
from reportgen.limits import Limits
from reportgen.schema import load_schema, validate_data
from reportgen.templating import check_syntax

_RISKY: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"<script\b", re.IGNORECASE),
        "a <script> element (scripts are off unless --allow-js)",
    ),
    (re.compile(r"<(?:iframe|frame|object|embed)\b", re.IGNORECASE), "an embedded frame or object"),
    (re.compile(r"<base\b", re.IGNORECASE), "a <base> element"),
    (re.compile(r"<meta[^>]+http-equiv\s*=\s*[\"']?refresh", re.IGNORECASE), "a meta refresh"),
    (re.compile(r"\son[a-z]+\s*=", re.IGNORECASE), "an inline event handler such as onload="),
    (re.compile(r"\ssrcdoc\s*=", re.IGNORECASE), "an iframe srcdoc attribute"),
    (re.compile(r"rel\s*=\s*[\"']?attachment", re.IGNORECASE), "an attachment link"),
    (
        re.compile(
            r"(?:src|href|data|action)\s*=\s*[\"']?\s*(?:file|javascript|vbscript):", re.IGNORECASE
        ),
        "a file:, javascript: or vbscript: URL",
    ),
    (
        re.compile(r"(?:src|href)\s*=\s*[\"']?\s*(?:https?:)?//", re.IGNORECASE),
        "a link to another site (blocked unless allowed with --allow-host)",
    ),
    (
        re.compile(r"(?:url\(|@import\s+)\s*[\"']?\s*(?:https?:)?//", re.IGNORECASE),
        "a stylesheet reference to another site (blocked unless allowed with --allow-host)",
    ),
]


@dataclass
class LintReport:
    template: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    passed: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def lint_template(spec: str | Path, limits: Limits | None = None) -> LintReport:
    limits = limits or Limits()
    bundle = resolve_bundle(spec)
    report = LintReport(template=bundle.name, warnings=list(bundle.warnings))

    schema = None
    if bundle.schema_path is not None:
        try:
            schema = load_schema(bundle.schema_path, limits)
            report.passed.append(f"{bundle.schema_path.name} is a valid JSON Schema 2020-12")
        except ReportgenError as exc:
            report.errors.append(exc.message)

    try:
        names = check_syntax(bundle)
        report.passed.append(f"{bundle.entry_name} parses without syntax errors")
    except ReportgenError as exc:
        report.errors.append(exc.message)
        names = set()

    if schema is not None and names:
        properties = list(schema.get("properties", {}))
        open_schema = schema.get("additionalProperties", True) is not False
        for name in sorted(names - set(properties)):
            close = difflib.get_close_matches(name, properties, n=1, cutoff=0.6)
            advice = f' Did you mean "{close[0]}"?' if close else ""
            if not open_schema or close:
                report.warnings.append(
                    f'The template reads "{name}", which the schema does not define.{advice}'
                )

    report.warnings.extend(_risky_html(bundle))
    _check_examples(bundle, schema, limits, report)
    return report


def _risky_html(bundle: TemplateBundle) -> list[str]:
    found: list[str] = []
    files = [
        p for p in bundle.root.rglob("*") if p.suffix.lower() in {".html", ".htm", ".j2", ".css"}
    ]
    for path in sorted(files):
        if "examples" in path.relative_to(bundle.root).parts:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            found.append(f"{path.relative_to(bundle.root)} is not readable UTF-8 text.")
            continue
        for pattern, what in _RISKY:
            for match in pattern.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                found.append(f"{path.relative_to(bundle.root).as_posix()} line {line}: {what}.")
    return found


def _check_examples(
    bundle: TemplateBundle, schema: dict[str, object] | None, limits: Limits, report: LintReport
) -> None:
    valid, invalid = bundle.examples()
    if schema is None:
        return
    for path in valid:
        try:
            loaded = load_json_file(path, limits)
            validate_data(loaded, schema, limits, template_name=bundle.name)
            report.passed.append(f"examples/{path.name} is valid")
        except (InputError, DataValidationError) as exc:
            report.errors.append(f"examples/{path.name} should be valid but fails: {exc.message}")
    for path in invalid:
        try:
            loaded = load_json_file(path, limits)
            validate_data(loaded, schema, limits, template_name=bundle.name)
            report.errors.append(f"examples/invalid/{path.name} should be rejected but passes.")
        except (InputError, DataValidationError):
            report.passed.append(f"examples/invalid/{path.name} is rejected as expected")
