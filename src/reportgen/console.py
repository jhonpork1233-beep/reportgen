r"""What reportgen prints for people: the steps, then warnings, then one result line.

A render reads like this:

      ✓ Data       employee.json: valid JSON, 18 values
      ⚠ Schema     1 value does not match schema.json
      ✓ Template   template.html filled
      ✓ PDF        2 pages, 59 KB, 2.1 s

        Output       out\employee.pdf

    WARNINGS (1)
    ────────────────────────────────────────────────────────────
    1. A value does not match the schema
       Field        /salary
       Value        -5000
       Expected     0 or more
       Issue        -5000 is out of range. It must be at least 0.
       In the PDF   page 2
       In the data  employee.json, line 27, column 13
                    27 |   "salary": -5000,
                       |             ^
    ────────────────────────────────────────────────────────────

    ⚠ Result: PDF written with 1 warning.

An error has the same shape: the step that failed, an ERROR block with the problem, where
it is and how to fix it, then the result. A successful run prints to stdout and an error
to stderr. With --json only one JSON object is printed, and with --quiet only errors. On a
console that cannot show ✓, ⚠, ✗ or ─, plain ASCII marks are used instead.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import sys
import textwrap
from collections.abc import Iterable, Sequence
from contextvars import ContextVar
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

import click

from reportgen.errors import DataRejectedError, Issue, ReportgenError
from reportgen.limits import MB
from reportgen.sourcemap import printable

if TYPE_CHECKING:
    from reportgen.lint import LintReport
    from reportgen.pipeline import Prepared, RenderResult
    from reportgen.tracking import Unresolved
    from reportgen.usage import UnusedGroup

_FANCY = {"ok": "✓", "warn": "⚠", "fail": "✗", "none": "·", "rule": "─"}
_PLAIN = {"ok": "+", "warn": "!", "fail": "x", "none": "-", "rule": "-"}
_COLORS = {"ok": "green", "warn": "yellow", "fail": "red", "none": None}
STEP = 10  # width of a step's name
LABEL = 13  # width of the label column inside a block
NO_SCHEMA = "This template has no schema.json"  # shown in the Schema step, not as a warning

# A short title for each kind of warning, so a list of them can be read at a glance.
_WARNING_TITLES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), title)
    for pattern, title in (
        (r"^The template prints ", "A value is missing"),
        (r"more missing values were also left blank", "More missing values"),
        (r"^Control characters", "Invisible characters in the data"),
        (r"^Text direction control characters", "Text direction characters in the data"),
        (r"^Text runs off", "Text cut off at the page edge"),
        (r"did not run because JavaScript is off", "Scripts did not run"),
        (r"^Blocked \d+ request", "Requests blocked"),
        (r"^Removed an unsafe link", "Unsafe link removed"),
        (r"^page_of\(\) was asked", "Contents entry points nowhere"),
        (r"^reportgen added page numbers", "Page numbers did not fit"),
        (r"more than one element", "An id is used twice"),
        (r"^The data has a top level key", "A key clashes with a template name"),
        (r"^safe_html removed", "Markup removed by safe_html"),
        (r"is saved as UTF-16", "File encoding"),
        (r"^SOURCE_DATE_EPOCH", "Date setting ignored"),
        (r"OS sandbox is not available", "Browser sandbox off"),
        (r"not written by reportgen|^Could not write", "Unused list not saved"),
        (r"has unknown settings", "Unknown template settings"),
        (r"^The template sits directly in", "Template location"),
        (r"came out empty", "Empty page"),
        (r"notes like these", "More notes"),
        (r"^The template reads ", "Name not in the schema"),
    )
)

_CURRENT: ContextVar[Output | None] = ContextVar("reportgen_output", default=None)


def _rejected_json(exc: ReportgenError) -> dict[str, Any]:
    """The problems --strict found while filling the template, for --json."""
    if not isinstance(exc, DataRejectedError):
        return {}
    return {
        "calculations_as_written": [asdict(u) for u in exc.unresolved],
        "missing_values": exc.missing,
    }


def warning_title(text: str) -> str:
    return next((title for pattern, title in _WARNING_TITLES if pattern.search(text)), "Note")


def pages_text(pages: tuple[int, ...], *, used: bool | None = None) -> str:
    """Say where a value was printed: page 2, pages 2 and 5, or pages 2, 5, 9 and 3 more.

    With no page, say only what is known: the template never read the value, or reportgen
    could not follow it to a page (it was used in a condition, an attribute, or together
    with another flagged value), so the page is unknown.
    """
    if not pages:
        if used is False:
            return "not printed (the template does not use this value)"
        return "page unknown (reportgen could not follow this value to a page)"
    if len(pages) == 1:
        return f"page {pages[0]}"
    shown = [str(p) for p in pages[:6]]
    if len(pages) > 6:
        return f"pages {', '.join(shown)} and {len(pages) - 6} more"
    return f"pages {', '.join(shown[:-1])} and {shown[-1]}"


def excerpt(path: Path, line: int, column: int) -> list[str]:
    """The line of the data file with a caret under the column."""
    try:
        if path.stat().st_size > 64 * MB:
            return []
        with path.open(encoding="utf-8-sig", errors="replace") as handle:
            found = next(itertools.islice(handle, line - 1, None), None)
    except OSError:
        return []
    if found is None:
        return []
    text = found.rstrip("\r\n").replace("\t", " ")
    start = max(0, column - 1 - 50)
    snippet = text[start : start + 90]
    caret = column - 1 - start
    gutter = f"{line} | "
    return [gutter + printable(snippet, 100), " " * (len(gutter) - 2) + "| " + " " * caret + "^"]


def count(n: int, noun: str) -> str:
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


def size_text(size: int) -> str:
    return f"{size / 1024:,.0f} KB" if size < MB else f"{size / MB:.1f} MB"


def current_output() -> Output:
    output = _CURRENT.get()
    if output is None:
        raise RuntimeError("no Output is active")  # commands always run inside guarded()
    return output


class Output:
    """Everything the CLI prints goes through here, so --json and --quiet stay consistent."""

    def __init__(self, *, as_json: bool, quiet: bool, debug: bool, command: str = "") -> None:
        self.as_json = as_json
        self.quiet = quiet
        self.debug = debug
        self.command = command
        self.width = max(60, min(shutil.get_terminal_size((100, 24)).columns - 1, 100))
        # render and validate print steps, and a failure adds the step that failed.
        self.stepped = command in {"render", "validate"}
        self.data_name: str | None = None
        self.schema_name: str | None = None
        self.entry_name: str | None = None

    def activate(self) -> object:
        return _CURRENT.set(self)

    @staticmethod
    def deactivate(token: Any) -> None:
        _CURRENT.reset(token)

    # Writing, with marks and colours the stream can show.

    @property
    def talking(self) -> bool:
        return not self.as_json and not self.quiet

    @staticmethod
    def _stream(err: bool) -> TextIO:
        return sys.stderr if err else sys.stdout

    def _marks(self, err: bool) -> dict[str, str]:
        encoding = getattr(self._stream(err), "encoding", None) or "ascii"
        try:
            "".join(_FANCY.values()).encode(encoding)
        except (UnicodeEncodeError, LookupError):
            return _PLAIN
        return _FANCY

    def style(self, text: str, *, err: bool = False, **kwargs: Any) -> str:
        stream = self._stream(err)
        if not stream.isatty() or "NO_COLOR" in os.environ:
            return text
        return click.style(text, **kwargs)

    def mark(self, kind: str, *, err: bool = False) -> str:
        symbol = self._marks(err)[kind]
        color = _COLORS[kind]
        return self.style(symbol, err=err, fg=color, bold=True) if color else symbol

    def echo(self, text: str = "", *, err: bool = False) -> None:
        click.echo(text, err=err)

    def rule(self, *, err: bool = False) -> str:
        return self.style(self._marks(err)["rule"] * min(self.width, 72), err=err, dim=True)

    def wrapped(self, prefix: str, text: str, indent: int, *, err: bool = False) -> None:
        """Print text after a prefix, wrapped to the terminal and indented under itself."""
        room = max(30, self.width - indent)
        chunks = textwrap.wrap(
            printable(text, 4000), room, break_long_words=True, break_on_hyphens=False
        ) or [""]
        self.echo(prefix + chunks[0], err=err)
        for chunk in chunks[1:]:
            self.echo(" " * indent + chunk, err=err)

    def emit_json(self, payload: dict[str, Any]) -> None:
        if self.as_json:
            # Plain ASCII, so a reader decodes it correctly whatever encoding it assumes.
            click.echo(json.dumps(payload, ensure_ascii=True, indent=2))

    # The building blocks: steps, sections, numbered blocks and the result line.

    def step(
        self, kind: str, name: str, detail: str, *, err: bool = False, width: int = STEP
    ) -> None:
        self.stepped = True
        if not (self.talking or err):
            return
        self.wrapped(f"  {self.mark(kind, err=err)} {name:<{width}} ", detail, 5 + width, err=err)

    def section(self, title: str, amount: str | int | None = None, *, err: bool = False) -> None:
        text = title if amount is None else f"{title} ({amount})"
        self.echo(err=err)
        self.echo(self.style(text, err=err, bold=True), err=err)
        self.echo(self.rule(err=err), err=err)

    def block(
        self,
        title: str,
        rows: Sequence[tuple[str, str]],
        extra: Iterable[str] = (),
        *,
        number: int | None = None,
        err: bool = False,
    ) -> None:
        if title:
            head = f"{number}. {title}" if number is not None else title
            self.echo(self.style(head, err=err, bold=True), err=err)
        for label, value in rows:
            self.wrapped(f"   {label:<{LABEL}}", value, 3 + LABEL, err=err)
        for line in extra:
            self.echo(" " * (3 + LABEL) + line, err=err)
        self.echo(self.rule(err=err), err=err)

    def result(self, kind: str, text: str, *, err: bool = False) -> None:
        if not (self.talking or err):
            return
        self.echo(err=err)
        head = f"{self.mark(kind, err=err)} {self.style('Result:', err=err, bold=True)} "
        self.wrapped(head, text, 10, err=err)

    # Issues and warnings.

    def issue_block(
        self, issue: Issue, data_path: Path | None, *, number: int, in_pdf: bool, err: bool
    ) -> None:
        """One problem in the data: what, where in the file, and where in the PDF."""
        rows: list[tuple[str, str]] = []
        if issue.pointer or issue.value is not None:
            label = f"  ({issue.label})" if issue.label else ""
            rows.append(("Field", issue.where() + label))
        if issue.value is not None:
            rows.append(("Value", issue.value))
        if issue.expected:
            rows.append(("Expected", issue.expected))
        rows.append(("Issue", issue.message))
        if issue.hint:
            rows.append(("Fix" if not issue.pointer else "Hint", issue.hint))
        if in_pdf and issue.value is not None:
            rows.append(("In the PDF", pages_text(issue.pages, used=issue.used)))
        extra: list[str] = []
        if issue.line is not None:
            name = data_path.name if data_path else "the data"
            rows.append(("In the data", f"{name}, line {issue.line}, column {issue.column}"))
            if data_path is not None and issue.column is not None:
                extra = excerpt(data_path, issue.line, issue.column)
        title = "A value does not match the schema" if issue.expected else "A problem in the data"
        self.block(title, rows, extra, number=number, err=err)

    def warnings(
        self,
        issues: Sequence[Issue],
        issue_total: int,
        notes: Sequence[str],
        data_path: Path | None,
        *,
        in_pdf: bool,
        unresolved: Sequence[Unresolved] = (),
    ) -> None:
        if not self.talking or not (issue_total or notes or unresolved):
            return
        self.section("WARNINGS", issue_total + len(unresolved) + len(notes))
        number = 0
        for issue in issues:
            number += 1
            self.issue_block(issue, data_path, number=number, in_pdf=in_pdf, err=False)
        hidden = issue_total - len(issues)
        if hidden:
            self.wrapped(
                "   ",
                f"And {count(hidden, 'more value')} that do not match the schema. "
                "reportgen validate lists every one.",
                3,
            )
            self.echo(self.rule())
        for calculation in unresolved:
            number += 1
            self.calculation_block(calculation, number=number)
        for note in notes:
            number += 1
            self.block(warning_title(note), [("Issue", note)], number=number)

    def calculation_block(
        self, calculation: Unresolved, *, number: int, printed: bool = True, err: bool = False
    ) -> None:
        """A calculation the data could not answer: what the template asked and the PDF shows.

        printed is False under --strict, where the calculation stopped the PDF instead.
        """
        rows = [
            ("Expression", calculation.expression),
            ("PDF output" if printed else "Would print", calculation.output),
            ("Issue", calculation.issue),
        ]
        if calculation.where:
            rows.append(("Where", calculation.where))
        if printed:
            rows.append(("In the PDF", pages_text(calculation.pages, used=True)))
        if calculation.count > 1:
            rows.append(("How often", f"{calculation.count:,} times"))
        rows.append(("Fix", calculation.fix))
        title = (
            "Calculation printed as written" if printed else "A calculation the data cannot answer"
        )
        self.block(title, rows, number=number, err=err)

    def unused(
        self, groups: Sequence[UnusedGroup], capped: bool, report: Path | None, data_name: str
    ) -> None:
        if not self.talking or not groups:
            return
        total = sum(g.count for g in groups)
        self.section("UNUSED VALUES", f"at least {total:,}" if capped else f"{total:,}")
        self.wrapped(
            "   ",
            f"The template never read these values in {data_name}, so they are not in the PDF.",
            3,
        )
        shown = groups[:10]
        width = min(max(len(g.pattern or "(whole document)") for g in shown), 36)
        for group in shown:
            field = printable(group.pattern or "(whole document)", 60)
            where = ""
            if group.line:
                where = (
                    f", first at line {group.line}" if group.count > 1 else f", line {group.line}"
                )
            detail = f"{count(group.count, 'value')}{where}: {group.example}"
            self.wrapped(f"   {field:<{width}}  ", detail, 5 + width)
        if len(groups) > len(shown):
            self.echo(f"   And {count(len(groups) - len(shown), 'more field')}.")
        if report is not None:
            self.wrapped("   ", f"Every value, one by one, is in {report.resolve()}", 3)
        self.echo(self.rule())

    # Whole reports for each command.

    def prepared_steps(self, prepared: Prepared, *, schema_step: bool = True) -> None:
        """The Data and Schema steps, printed as soon as the data is read and checked."""
        loaded = prepared.loaded
        self.data_name = loaded.path.name
        self.entry_name = prepared.bundle.entry.name
        self.step("ok", "Data", f"{loaded.path.name}: valid JSON, {count(loaded.values, 'value')}")
        schema = prepared.bundle.schema_path
        self.schema_name = schema.name if schema else None
        if not schema_step:
            return
        if schema is None:
            self.step(
                "none", "Schema", "none: the template has no schema.json, so only basic checks ran"
            )
        elif prepared.data_issue_total:
            n = prepared.data_issue_total
            verb = "does" if n == 1 else "do"
            self.step("warn", "Schema", f"{count(n, 'value')} {verb} not match {schema.name}")
        else:
            self.step("ok", "Schema", f"{loaded.path.name} matches {schema.name}")

    def render_summary(self, result: RenderResult, data_path: Path) -> None:
        notes = [w for w in result.warnings if not w.startswith(NO_SCHEMA)]
        blank = sum(1 for w in notes if w.startswith("The template prints "))
        filled = f"{self.entry_name or 'the template'} filled"
        if blank:
            filled += f"; {count(blank, 'printed value')} left blank"
        written = sum(u.count for u in result.unresolved)
        if written:
            filled += f"; {count(written, 'calculation')} printed as written"
        self.step("warn" if blank or written else "ok", "Template", filled)
        pages = f"{count(result.pages, 'page')}, {size_text(result.size_bytes)}"
        self.step("ok", "PDF", f"{pages}, {result.seconds:.1f} s")
        self.numbers_step(result)
        if not self.talking:
            return
        self.echo()
        self.wrapped(f"    {'Output':<{LABEL}}", str(result.output.resolve()), 4 + LABEL)
        if result.unused_report is not None:
            unused_list = str(result.unused_report.resolve())
            self.wrapped(f"    {'Unused list':<{LABEL}}", unused_list, 4 + LABEL)
        self.warnings(
            result.data_issues,
            result.data_issue_total,
            notes,
            data_path,
            in_pdf=True,
            unresolved=result.unresolved,
        )
        self.unused(result.unused, result.unused_capped, result.unused_report, data_path.name)
        total = result.data_issue_total + len(result.unresolved) + len(notes)
        text = "PDF written." if not total else f"PDF written with {count(total, 'warning')}."
        unused = sum(g.count for g in result.unused)
        if unused:
            amount = (
                f"At least {unused:,} values" if result.unused_capped else count(unused, "value")
            )
            text += f" {amount} {'was' if unused == 1 else 'were'} not used."
        self.result("warn" if total else "ok", text)

    def numbers_step(self, result: RenderResult) -> None:
        """Say so when reportgen numbered the pages; a template's own numbers need no line."""
        if result.page_numbers != "added":
            return
        missing = result.numbers_missing
        shown = result.pages - len(missing)
        if not shown:
            self.step("warn", "Numbers", "page numbers did not fit: no room at the bottom")
            return
        detail = "page numbers added at the bottom right, because the template has none"
        if missing:
            where = pages_text(tuple(missing))
            verb = "has" if len(missing) == 1 else "have"
            detail += f"; {where} {verb} no room for one, so {shown} of {result.pages} show it"
        self.step("ok", "Numbers", detail)

    def validate_summary(self, prepared: Prepared, data_path: Path) -> None:
        notes = [w for w in prepared.warnings if not w.startswith(NO_SCHEMA)]
        self.warnings([], 0, notes, data_path, in_pdf=False)
        name = prepared.bundle.name
        if prepared.bundle.schema_path is None:
            text = (
                f"{data_path.name} is valid JSON. The template has no schema.json, so there "
                "was nothing more to check."
            )
        else:
            text = f'{data_path.name} matches the template "{name}".'
        self.result("warn" if notes else "ok", text)

    def lint_summary(self, report: LintReport) -> None:
        if not self.talking:
            return
        for kind, lines in (
            ("ok", report.passed),
            ("warn", report.warnings),
            ("fail", report.errors),
        ):
            for line in lines:
                self.wrapped(f"  {self.mark(kind)} ", line, 4)
        if report.ok:
            extra = f" with {count(len(report.warnings), 'warning')}" if report.warnings else ""
            self.result("warn" if report.warnings else "ok", f'"{report.template}" passed{extra}.')
        else:
            self.result(
                "fail", f'"{report.template}" failed with {count(len(report.errors), "error")}.'
            )

    # Failures.

    def failure(self, exc: ReportgenError, data_path: Path | None = None) -> int:
        code = int(exc.exit_code)
        if self.as_json:
            self.emit_json(
                {
                    "ok": False,
                    "exit_code": code,
                    "error": exc.message,
                    "where": exc.where,
                    "hint": exc.hint,
                    "issues": [asdict(i) for i in exc.issues],
                    "total_issues": exc.total_issues,
                    "data_warnings": [asdict(i) for i in exc.data_issues],
                    "data_warning_total": exc.data_issue_total,
                    **_rejected_json(exc),
                }
            )
            return code
        sys.stdout.flush()
        if self.stepped:
            self.step("fail", *self._failed_step(code, exc), err=True)
        if code == 4:
            self._problems(exc, data_path)
        else:
            self.section("ERROR", err=True)
            rows = [("Problem", exc.message)]
            if exc.where:
                rows.append(("Where", exc.where))
            if exc.hint:
                rows.append(("Fix", exc.hint))
            self.block("", rows, err=True)
            for number, issue in enumerate(exc.issues, start=1):
                self.issue_block(issue, data_path, number=number, in_pdf=False, err=True)
            self._hidden(exc)
        trace = getattr(exc, "debug_trace", None)
        if self.debug and trace:
            self.echo(str(trace), err=True)
        if exc.data_issues:
            total = exc.data_issue_total or len(exc.data_issues)
            self.section("SCHEMA WARNINGS", total, err=True)
            for number, issue in enumerate(exc.data_issues, start=1):
                self.issue_block(issue, data_path, number=number, in_pdf=False, err=True)
        self.result("fail", self._failed_result(code, data_path), err=True)
        return code

    def _problems(self, exc: ReportgenError, data_path: Path | None) -> None:
        """Every problem in the data. --strict adds calculations and missing values."""
        rejected = exc if isinstance(exc, DataRejectedError) else None
        total = rejected.problem_count if rejected else exc.total_issues
        self.section("PROBLEMS", total, err=True)
        self.wrapped("   ", exc.message, 3, err=True)
        self.echo(self.rule(err=True), err=True)
        for number, issue in enumerate(exc.issues, start=1):
            self.issue_block(issue, data_path, number=number, in_pdf=False, err=True)
        self._hidden(exc)
        if rejected:
            number = len(exc.issues)
            for calculation in rejected.unresolved:
                number += 1
                self.calculation_block(calculation, number=number, printed=False, err=True)
            for note in rejected.missing:
                number += 1
                self.block(warning_title(note), [("Issue", note)], number=number, err=True)
        if exc.hint:
            self.wrapped("   ", exc.hint, 3, err=True)

    def _hidden(self, exc: ReportgenError) -> None:
        hidden = exc.total_issues - len(exc.issues)
        if hidden > 0:
            self.wrapped("   ", f"And {count(hidden, 'more problem')}.", 3, err=True)
            self.echo(self.rule(err=True), err=True)

    def _failed_step(self, code: int, exc: ReportgenError) -> tuple[str, str]:
        if code == 3:
            return "Data", "could not be read"
        if isinstance(exc, DataRejectedError):
            return "Strict", f"{count(exc.problem_count, 'problem')} in the data, so no PDF"
        if code == 4:
            n = exc.total_issues
            verb = "does" if n == 1 else "do"
            return (
                "Schema",
                f"{count(n, 'value')} {verb} not match {self.schema_name or 'the schema'}",
            )
        if code == 5:
            return "Template", "stopped"
        if code == 6:
            return "PDF", "not printed"
        if code == 7:
            return "Output", "could not be written"
        return "Run", "stopped by a bug in reportgen"

    def _failed_result(self, code: int, data_path: Path | None) -> str:
        if self.command == "validate" and code == 4:
            name = data_path.name if data_path else "The data"
            return f"{name} does not match the template's schema (exit 4)."
        if self.command == "render":
            return f"No PDF written (exit {code})."
        return f"Stopped (exit {code})."
