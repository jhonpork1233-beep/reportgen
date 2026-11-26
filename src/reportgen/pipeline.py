"""The whole render, from a template and a data file to a finished PDF on disk.

The parent process does the cheap, safe work first: find the template, load the data
safely and check it against the template's schema. Schema problems do not stop the render:
the PDF is printed, and each problem comes back as a warning with the value, what was
expected and the page it was printed on. Only data that cannot be read safely stops here.
With --strict the user asks for the opposite: any problem in the data, from the schema or
from filling the template, means no PDF, and every problem is listed (exit 4).
The worker process runs Jinja and Chromium; the parent watches its whole process tree,
stops it on the time or memory limit, then writes the PDF atomically, so a failed run
never leaves a half-written file.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil

from reportgen import errors
from reportgen.browser import PAPER_SIZES, PrintSettings
from reportgen.bundle import TemplateBundle, resolve_bundle
from reportgen.errors import (
    DataRejectedError,
    Issue,
    OutputError,
    RenderError,
    ReportgenError,
    UsageError,
)
from reportgen.jsonload import LoadedData, load_json_file
from reportgen.limits import MB, Limits
from reportgen.schema import check_data, load_schema
from reportgen.templating import reserved_key_warnings
from reportgen.tracking import Unresolved
from reportgen.usage import REPORT_MARK, UnusedGroup, group_unused, unused_markdown
from reportgen.worker import (
    JobResult,
    RenderJob,
    issue_from_json,
    job_to_json,
    result_from_json,
    run_render_job,
)


@dataclass(frozen=True)
class RenderOptions:
    paper: str | None = None
    tagged: bool = True
    allow_js: bool = False
    allow_hosts: tuple[str, ...] = ()
    strict: bool = False
    require_sandbox: bool = False
    page_numbers: bool = True  # add page numbers when the template has none
    in_process: bool = False  # skip the worker process (tests and debugging only)
    limits: Limits = field(default_factory=Limits)


@dataclass
class Prepared:
    bundle: TemplateBundle
    loaded: LoadedData
    warnings: list[str]
    data_issues: list[Issue] = field(default_factory=list)  # schema problems, shown first
    data_issue_total: int = 0
    data_check_capped: bool = False


@dataclass
class RenderResult:
    output: Path
    template: str
    pages: int
    size_bytes: int
    sha256: str
    passes: int
    seconds: float
    sandbox: bool
    warnings: list[str]
    blocked: list[tuple[str, str]]
    timings: dict[str, float]
    data_issues: list[Issue] = field(default_factory=list)  # with the pages they print on
    data_issue_total: int = 0
    unused: list[UnusedGroup] = field(default_factory=list)  # data the template never used
    unused_capped: bool = False  # the unused list stopped at usage.MAX_LISTED values
    unused_report: Path | None = None  # DATA_unusedvalue.md beside the PDF, when any
    unresolved: list[Unresolved] = field(default_factory=list)  # printed as written
    page_numbers: str = "template"  # "template", "added" by reportgen, or "off"
    numbers_missing: list[int] = field(default_factory=list)  # added, but no room on these


def prepare(template: str | Path, data_path: str | Path, limits: Limits) -> Prepared:
    """Find the template, load the data and check it against the schema. No browser.

    Schema problems are collected, not raised: the caller decides. Rendering prints anyway
    and reports them, unless --strict is on; the validate command treats them as failures.
    """
    bundle = resolve_bundle(template)
    loaded = load_json_file(Path(data_path), limits)
    prepared = Prepared(
        bundle=bundle,
        loaded=loaded,
        warnings=[*bundle.warnings, *loaded.warnings, *reserved_key_warnings(loaded.value)],
    )
    if bundle.schema_path is not None:
        check = check_data(loaded, load_schema(bundle.schema_path, limits), limits)
        prepared.data_issues = check.issues
        prepared.data_issue_total = check.total
        prepared.data_check_capped = check.capped
    return prepared


def render_report(
    template: str | Path,
    data_path: str | Path,
    output: str | Path,
    options: RenderOptions | None = None,
    on_prepared: Callable[[Prepared], None] | None = None,
) -> RenderResult:
    """Render one report. Raises a ReportgenError subclass for every expected failure.

    on_prepared is called once the data is read and checked, before the slower printing,
    so a caller can report progress.
    """
    options = options or RenderOptions()
    started = time.perf_counter()
    prepared = prepare(template, data_path, options.limits)
    if on_prepared is not None:
        on_prepared(prepared)
    output = Path(output)
    fixed_date, date_warning = _source_date_epoch()
    settings = PrintSettings(
        paper=_paper(options.paper or prepared.bundle.paper),
        tagged=options.tagged,
        allow_js=options.allow_js,
        allow_hosts=tuple(h.lower() for h in options.allow_hosts),
        require_sandbox=options.require_sandbox,
        max_asset_bytes=options.limits.max_asset_bytes,
    )
    temp = _temp_path(output)
    try:
        job = RenderJob(
            bundle=prepared.bundle,
            data=prepared.loaded.value,
            output_tmp=str(temp),
            settings=settings,
            limits=options.limits,
            strict=options.strict,
            fixed_date=fixed_date,
            flagged=tuple(dict.fromkeys(i.pointer for i in prepared.data_issues if i.value)),
            data_text=prepared.loaded.text,
            page_numbers=options.page_numbers,
            reject_data=options.strict and bool(prepared.data_issues),
        )
        result = run_render_job(job) if options.in_process else _run_in_worker(job)
        if not result.rejected:
            _replace(temp, output)
    except ReportgenError as exc:
        # The schema problems were found before the render failed; they still matter.
        exc.data_issues = prepared.data_issues
        exc.data_issue_total = prepared.data_issue_total
        raise
    finally:
        temp.unlink(missing_ok=True)
    if result.rejected:
        raise _rejection(prepared, result, Path(data_path))

    body = output.read_bytes()
    unused = group_unused(
        prepared.loaded.value,
        result.unused,
        lambda pointer: prepared.loaded.issue(pointer, "", options.limits, at_key=True).line,
    )
    report, report_warning = _write_unused_report(
        output, Path(data_path), prepared, unused, capped=result.unused_capped
    )
    return RenderResult(
        output=output,
        template=prepared.bundle.name,
        pages=result.pages,
        size_bytes=len(body),
        sha256=hashlib.sha256(body).hexdigest(),
        passes=result.passes,
        seconds=round(time.perf_counter() - started, 2),
        sandbox=result.sandbox,
        warnings=[*prepared.warnings, *date_warning, *result.warnings, *report_warning],
        blocked=result.blocked,
        timings=result.timings,
        data_issues=[
            replace(
                i,
                pages=tuple(result.flag_pages.get(i.pointer, ())),
                used=None if i.value is None else not _under(i.pointer, result.unused),
            )
            for i in prepared.data_issues
        ],
        data_issue_total=prepared.data_issue_total,
        unused=unused,
        unused_capped=result.unused_capped,
        unused_report=report,
        unresolved=result.unresolved,
        page_numbers=result.page_numbers,
        numbers_missing=result.numbers_missing,
    )


def _rejection(prepared: Prepared, result: JobResult, data_path: Path) -> DataRejectedError:
    """--strict: every problem in the data at once, and no PDF."""
    n = prepared.data_issue_total + len(result.unresolved) + len(result.missing)
    return DataRejectedError(
        f"--strict is on and {data_path.name} has {n} problem{'' if n == 1 else 's'} the "
        "template cannot print as it asks, so no PDF was written.",
        issues=prepared.data_issues,
        total_issues=prepared.data_issue_total,
        unresolved=result.unresolved,
        missing=result.missing,
        hint="Fix them and run again, or run without --strict to print the PDF with these "
        "as warnings.",
    )


def _under(pointer: str, unused: list[str]) -> bool:
    """Is this value one the template never read, or inside one?"""
    return any(u in ("", pointer) or pointer.startswith(u + "/") for u in unused)


def _write_unused_report(
    output: Path,
    data_path: Path,
    prepared: Prepared,
    unused: list[UnusedGroup],
    *,
    capped: bool = False,
) -> tuple[Path | None, list[str]]:
    """Write DATA_unusedvalue.md beside the PDF, named after the data file.

    employeedata.json gives employeedata_unusedvalue.md. reportgen only replaces or removes
    a file whose first line is its own mark, so a file someone else wrote under that name is
    never touched. A report left by an earlier render is removed when nothing went unused.
    The new report is written to a temporary file first and then moved into place.
    """
    report = output.parent / f"{data_path.stem}_unusedvalue.md"
    try:
        exists = report.exists()
        ours = exists and _written_by_reportgen(report)
        if exists and not ours:
            if not unused:
                return None, []
            return None, [
                f"{report.name} already exists and was not written by reportgen, so it was left "
                "as it is and the list of unused values was not saved. Rename that file to get "
                "the list."
            ]
        if not unused:
            if ours:
                report.unlink()
            return None, []
        temp = _temp_path(report)
        try:
            temp.write_text(
                unused_markdown(
                    unused,
                    pdf_name=output.name,
                    data_name=data_path.name,
                    template=prepared.bundle.name,
                    capped=capped,
                ),
                encoding="utf-8",
                newline="\n",
            )
            _replace(temp, report)
        finally:
            temp.unlink(missing_ok=True)
    except (OSError, ReportgenError) as exc:
        reason = exc.message if isinstance(exc, ReportgenError) else exc.strerror or exc
        return None, [f"Could not write {report.name}: {reason}."]
    return report, []


def _written_by_reportgen(path: Path) -> bool:
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            return handle.readline(200).rstrip("\r\n") == REPORT_MARK
    except OSError:
        return False


def _paper(name: str) -> str:
    for size in PAPER_SIZES:
        if size.lower() == name.lower():
            return size
    raise UsageError(f'Unknown paper size "{name}".', hint=f"Use one of {', '.join(PAPER_SIZES)}.")


def _source_date_epoch() -> tuple[datetime | None, list[str]]:
    """Honour SOURCE_DATE_EPOCH, the reproducible-builds convention for a fixed timestamp."""
    raw = os.environ.get("SOURCE_DATE_EPOCH")
    if not raw:
        return None, []
    try:
        return datetime.fromtimestamp(int(raw), UTC), []
    except (ValueError, OverflowError, OSError):
        return None, [f"SOURCE_DATE_EPOCH={raw[:20]!r} is not a whole number of seconds; ignored."]


def _temp_path(output: Path) -> Path:
    if output.is_dir():
        raise OutputError(f"{output} is a folder. Give a file name such as report.pdf.")
    parent = output.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(prefix=".reportgen-", suffix=".tmp", dir=parent)
    except OSError as exc:
        raise OutputError(f"Cannot write into {parent}: {exc.strerror}") from None
    os.close(handle)
    return Path(name)


def _replace(temp: Path, output: Path) -> None:
    """Move the finished file into place in one step, retrying briefly on Windows locks."""
    for attempt in range(6):
        try:
            temp.replace(output)
        except PermissionError:
            if attempt == 5:
                raise OutputError(
                    f"Cannot write {output}: another program has the file open.",
                    hint="Close the PDF in your viewer and run the command again.",
                ) from None
            time.sleep(0.25)
        except OSError as exc:
            raise OutputError(f"Cannot write {output}: {exc.strerror}") from None
        else:
            return


def _run_in_worker(job: RenderJob) -> JobResult:
    """Run the job in a separate Python process and stop its whole tree on a limit."""
    limits = job.limits
    with tempfile.TemporaryDirectory(prefix="reportgen-", ignore_cleanup_errors=True) as tmp:
        job_file, result_file, log_file = (
            Path(tmp) / n for n in ("job.json", "result.json", "log")
        )
        job_file.write_text(json.dumps(job_to_json(job), ensure_ascii=False), encoding="utf-8")
        command = [sys.executable, "-I", "-m", "reportgen.worker", str(job_file), str(result_file)]
        with log_file.open("wb") as log:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT
            )
            watched = psutil.Process(process.pid)
            deadline = time.monotonic() + limits.timeout_seconds
            try:
                while True:
                    try:
                        process.wait(timeout=0.25)
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    if time.monotonic() > deadline:
                        raise RenderError(
                            f"Rendering took longer than {limits.timeout_seconds:.0f} s "
                            "and was stopped.",
                            hint="If the report is genuinely this large, raise --timeout.",
                        )
                    if _tree_memory(watched) > limits.max_memory_mb * MB:
                        raise RenderError(
                            f"Rendering used more than {limits.max_memory_mb:,} MB and was "
                            "stopped.",
                            hint="If the report is genuinely this large, raise --max-memory-mb.",
                        )
            except BaseException:
                _kill_tree(watched)
                process.wait(timeout=30)
                raise
        if not result_file.is_file():
            tail = log_file.read_text(encoding="utf-8", errors="replace")[-1500:]
            crash = RenderError(
                f"The renderer stopped unexpectedly (exit code {process.returncode}).",
                hint="Run with --debug to see its output.",
            )
            crash.debug_trace = tail  # type: ignore[attr-defined]
            raise crash
        payload = json.loads(result_file.read_text(encoding="utf-8"))
    return _unwrap(payload)


def _unwrap(payload: dict[str, Any]) -> JobResult:
    status = payload.get("status")
    if status == "ok":
        return result_from_json(payload["result"])
    if status == "error":
        error_class = getattr(errors, str(payload.get("class")), RenderError)
        if not (isinstance(error_class, type) and issubclass(error_class, ReportgenError)):
            error_class = RenderError
        raise error_class(
            payload["message"],
            hint=payload.get("hint"),
            issues=[issue_from_json(i) for i in payload.get("issues", [])],
            where=payload.get("where"),
        )
    crash = ReportgenError(
        f"The renderer crashed: {payload.get('message')}", hint="Run with --debug for details."
    )
    crash.debug_trace = payload.get("trace", "")  # type: ignore[attr-defined]
    raise crash


def _tree_memory(process: psutil.Process) -> int:
    total = 0
    try:
        members = [process, *process.children(recursive=True)]
    except psutil.Error:
        return 0
    for member in members:
        try:
            total += member.memory_info().rss
        except psutil.Error:
            continue
    return total


def _kill_tree(process: psutil.Process) -> None:
    try:
        members = [*process.children(recursive=True), process]
    except psutil.Error:
        return
    for member in members:
        try:
            member.kill()
        except psutil.Error:
            continue
    psutil.wait_procs(members, timeout=10)
