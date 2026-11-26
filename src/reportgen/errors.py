"""Exit codes, and the error types that carry them.

Every failure the tool can predict is one of these errors. The CLI turns an error into
its exit code and a readable message, so a traceback only appears for a real bug.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from reportgen.tracking import Unresolved


class ExitCode(IntEnum):
    """Process exit codes. Python's os.EX_* constants do not exist on Windows."""

    OK = 0
    INTERNAL = 1  # a bug in reportgen itself
    USAGE = 2  # wrong command line
    INPUT = 3  # data file unreadable, not JSON, unsafe, or over a limit
    SCHEMA = 4  # data does not match the template's schema
    TEMPLATE = 5  # template bundle missing, broken or unsafe
    RENDER = 6  # rendering failed, was blocked, or timed out
    OUTPUT = 7  # the PDF could not be written


@dataclass(frozen=True)
class Issue:
    """One problem found in the input, located as precisely as possible."""

    pointer: str  # JSON Pointer to the value, "" for the document root
    message: str
    line: int | None = None
    column: int | None = None
    hint: str | None = None
    label: str | None = None  # a human name for the enclosing item, e.g. a CVE ID
    value: str | None = None  # the offending value, shortened for display
    expected: str | None = None  # what the schema expects there, in a few words
    pages: tuple[int, ...] = ()  # pages of the PDF where the template printed the value
    used: bool | None = None  # did the template read the value at all (None: not a value)

    def where(self) -> str:
        """The pointer shown to people; the root gets a readable name."""
        return self.pointer or "(document root)"


class ReportgenError(Exception):
    """Base class for every expected failure."""

    exit_code: ExitCode = ExitCode.INTERNAL

    def __init__(
        self,
        message: str,
        *,
        hint: str | None = None,
        issues: list[Issue] | None = None,
        total_issues: int | None = None,
        where: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.where = where  # where in the template, e.g. "template.html line 7: {{ x * 2 }}"
        self.issues: list[Issue] = issues or []
        self.total_issues = total_issues if total_issues is not None else len(self.issues)
        # Schema problems in the data found before a render failed, shown after the error.
        self.data_issues: list[Issue] = []
        self.data_issue_total = 0


class UsageError(ReportgenError):
    exit_code = ExitCode.USAGE


class InputError(ReportgenError):
    exit_code = ExitCode.INPUT


class DataValidationError(ReportgenError):
    exit_code = ExitCode.SCHEMA


class DataRejectedError(DataValidationError):
    """render --strict found problems in the data, so no PDF was written.

    issues are the schema problems. The other two kinds only show while the template is
    filled: calculations the data cannot answer, and values the template prints but the
    data does not have.
    """

    def __init__(
        self,
        message: str,
        *,
        hint: str | None = None,
        issues: list[Issue] | None = None,
        total_issues: int | None = None,
        unresolved: Sequence[Unresolved] = (),
        missing: Sequence[str] = (),
    ) -> None:
        super().__init__(message, hint=hint, issues=issues, total_issues=total_issues)
        self.unresolved = list(unresolved)
        self.missing = list(missing)

    @property
    def problem_count(self) -> int:
        return self.total_issues + len(self.unresolved) + len(self.missing)


class TemplateError(ReportgenError):
    exit_code = ExitCode.TEMPLATE


class RenderError(ReportgenError):
    exit_code = ExitCode.RENDER


class OutputError(ReportgenError):
    exit_code = ExitCode.OUTPUT
