"""The reportgen command line.

    reportgen render   TEMPLATE DATA [-o report.pdf]   print a report
    reportgen validate TEMPLATE DATA                   check data only, no browser
    reportgen lint     TEMPLATE                        check a template bundle
    reportgen templates                                list the built in templates
    reportgen doctor                                   check this machine can render

TEMPLATE is a template folder, its HTML file or a built in name, and DATA a JSON file;
the two may come in either order. What people see is printed by console.Output: the
steps, warnings and a result line on stdout, an error on stderr. With --json, stdout
carries exactly one JSON object, for success and failure alike. Exit codes are listed in
errors.ExitCode.
"""

from __future__ import annotations

import functools
import io
import os
import sys
import traceback
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

import click

from reportgen import __version__
from reportgen.browser import PAPER_SIZES
from reportgen.bundle import TEMPLATE_SUFFIXES, builtin_templates, resolve_bundle
from reportgen.console import Output, count, current_output
from reportgen.errors import DataValidationError, ExitCode, ReportgenError
from reportgen.limits import MB, Limits


def main() -> None:
    """Console entry point."""
    _configure_streams()
    try:
        code = cli.main(standalone_mode=False)
    except click.exceptions.Exit as exc:
        code = exc.exit_code
    except click.exceptions.Abort:
        click.echo("Stopped.", err=True)
        code = 130
    except click.ClickException as exc:
        exc.show()
        code = exc.exit_code
    except KeyboardInterrupt:
        click.echo("Stopped.", err=True)
        code = 130
    sys.exit(code if isinstance(code, int) else 0)


def _configure_streams() -> None:
    """Write UTF-8 to pipes and files, and never crash on a character a console cannot show.

    On Windows, Python writes pipes in the old ANSI code page, so a program reading our output
    as UTF-8 would get replacement characters for accented letters and escapes for other
    scripts. A terminal keeps its own encoding, and so does a stream whose encoding the user
    chose with PYTHONIOENCODING. Characters a stream cannot encode become escapes.
    """
    chosen = not sys.flags.ignore_environment and "PYTHONIOENCODING" in os.environ
    for stream in (sys.stdout, sys.stderr):
        if not isinstance(stream, io.TextIOWrapper) or stream.closed:
            continue
        keep = chosen or stream.isatty()
        stream.reconfigure(encoding=None if keep else "utf-8", errors="backslashreplace")


@click.group(context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100})
@click.version_option(__version__, prog_name="reportgen")
def cli() -> None:
    """Turn an HTML report template and a JSON file into a polished, safe PDF."""


def common_options[**P](func: Callable[P, int]) -> Callable[P, int]:
    """Add --json, --quiet and --debug to a command."""
    for option in (
        click.option("--debug", is_flag=True, help="Show internal details on failure."),
        click.option("-q", "--quiet", is_flag=True, help="Print errors only."),
        click.option(
            "--json",
            "as_json",
            is_flag=True,
            help="Print one JSON object on stdout instead of text.",
        ),
    ):
        func = option(func)
    return func


def limit_options[**P](func: Callable[P, int]) -> Callable[P, int]:
    """Add the resource limits that protect the machine from hostile input."""
    defaults = Limits()
    for option in (
        click.option(
            "--max-memory-mb",
            type=click.IntRange(256),
            default=defaults.max_memory_mb,
            show_default=True,
            help="Memory cap for the renderer and its browser.",
        ),
        click.option(
            "--timeout",
            type=click.FloatRange(5),
            default=defaults.timeout_seconds,
            show_default=True,
            help="Seconds before rendering is stopped.",
        ),
        click.option(
            "--max-pages",
            type=click.IntRange(1),
            default=defaults.max_pages,
            show_default=True,
            help="Largest PDF allowed.",
        ),
        click.option(
            "--max-input-mb",
            type=click.IntRange(1),
            default=defaults.max_input_bytes // MB,
            show_default=True,
            help="Largest data file accepted.",
        ),
    ):
        func = option(func)
    return func


def guarded[**P](func: Callable[P, int]) -> Callable[P, int]:
    """Turn expected errors into exit codes, and bugs into exit 1 with a short message."""

    @functools.wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> int:
        out = Output(
            as_json=bool(kwargs.get("as_json")),
            quiet=bool(kwargs.get("quiet")),
            debug=bool(kwargs.get("debug")),
            command=func.__name__,
        )
        if "template" in kwargs and isinstance(kwargs.get("data"), Path):
            kwargs["template"], kwargs["data"] = _template_and_data(
                str(kwargs["template"]),
                kwargs["data"],  # type: ignore[arg-type]
            )
        data = kwargs.get("data")
        token = out.activate()
        try:
            return func(*args, **kwargs)
        except ReportgenError as exc:
            return out.failure(exc, data if isinstance(data, Path) else None)
        except (KeyboardInterrupt, click.exceptions.Abort):
            raise
        except Exception as exc:  # noqa: BLE001 - the last safety net for real bugs
            error = ReportgenError(
                f"Internal error: {type(exc).__name__}: {exc}",
                hint="This is a bug in reportgen. Run again with --debug and report the output.",
            )
            if out.debug:
                error.debug_trace = traceback.format_exc()  # type: ignore[attr-defined]
            return out.failure(error)
        finally:
            out.deactivate(token)

    return wrapper


def _template_and_data(template: str, data: Path) -> tuple[str, Path]:
    """Accept the two in either order: the JSON file is the data, the other is the template.

    reportgen render report.json template.html works as well as the documented order.
    """
    first, second = Path(template), data
    second_is_template = (
        second.suffix.lower() in TEMPLATE_SUFFIXES
        or second.is_dir()
        or str(second) in builtin_templates()
    )
    if first.suffix.lower() == ".json" and second_is_template:
        return str(second), first
    return template, data


def _limits(max_input_mb: int, max_pages: int, timeout: float, max_memory_mb: int) -> Limits:
    return Limits(
        max_input_bytes=max_input_mb * MB,
        max_pages=max_pages,
        timeout_seconds=timeout,
        max_memory_mb=max_memory_mb,
    )


@cli.command()
@click.argument("template")
@click.argument("data", type=click.Path(path_type=Path))
@click.option(
    "-o",
    "--output",
    type=click.Path(path_type=Path),
    help="Where to write the PDF. Default: the data file's name with .pdf.",
)
@click.option(
    "--paper",
    type=click.Choice(PAPER_SIZES, case_sensitive=False),
    help="Paper size when the template's CSS does not set one. Default: A4.",
)
@click.option(
    "--untagged", is_flag=True, help="Skip accessibility tags and bookmarks (smaller and faster)."
)
@click.option(
    "--strict",
    is_flag=True,
    help="Write no PDF when the data breaks the schema, lacks a value the template prints, "
    "or cannot answer a calculation; list every problem instead (exit 4). Also fail on "
    "blocked requests, unsafe links and unknown anchors.",
)
@click.option(
    "--allow-js",
    is_flag=True,
    help="Let the template run JavaScript. Use only with templates you trust.",
)
@click.option(
    "--allow-host",
    "allow_hosts",
    multiple=True,
    metavar="HOST",
    help="Allow https assets from this host (repeatable), e.g. fonts.gstatic.com.",
)
@click.option(
    "--require-sandbox",
    is_flag=True,
    help="Fail instead of running Chromium without its OS sandbox.",
)
@click.option(
    "--no-page-numbers",
    is_flag=True,
    help="Do not add page numbers when the template has none.",
)
@limit_options
@common_options
@guarded
def render(
    template: str,
    data: Path,
    output: Path | None,
    paper: str | None,
    untagged: bool,
    strict: bool,
    allow_js: bool,
    allow_hosts: tuple[str, ...],
    require_sandbox: bool,
    no_page_numbers: bool,
    max_input_mb: int,
    max_pages: int,
    timeout: float,
    max_memory_mb: int,
    as_json: bool,
    quiet: bool,
    debug: bool,
) -> int:
    """Print the TEMPLATE filled with DATA to a PDF.

    TEMPLATE is a template folder, its HTML file, or a built in name such as cve-report.
    DATA is the JSON file. The two may be given in either order.
    """
    from reportgen.pipeline import RenderOptions, render_report  # noqa: PLC0415 - fast --help

    out = current_output()
    target = output or Path(data.stem + ".pdf")
    options = RenderOptions(
        paper=paper,
        tagged=not untagged,
        allow_js=allow_js,
        allow_hosts=allow_hosts,
        strict=strict,
        require_sandbox=require_sandbox,
        page_numbers=not no_page_numbers,
        limits=_limits(max_input_mb, max_pages, timeout, max_memory_mb),
    )
    result = render_report(template, data, target, options, on_prepared=out.prepared_steps)
    out.emit_json(
        {
            "ok": True,
            "exit_code": 0,
            "output": str(result.output),
            "template": result.template,
            "pages": result.pages,
            "bytes": result.size_bytes,
            "sha256": result.sha256,
            "passes": result.passes,
            "seconds": result.seconds,
            "sandbox": result.sandbox,
            "data_warnings": [asdict(i) for i in result.data_issues],
            "data_warning_total": result.data_issue_total,
            "unused_values": [asdict(g) for g in result.unused],
            "unused_capped": result.unused_capped,
            "calculations_as_written": [asdict(u) for u in result.unresolved],
            "page_numbers": result.page_numbers,
            "page_numbers_missing": result.numbers_missing,
            "unused_report": str(result.unused_report) if result.unused_report else None,
            "warnings": result.warnings,
            "blocked": [{"url": u, "reason": r} for u, r in result.blocked],
            "timings": result.timings,
        }
    )
    out.render_summary(result, data)
    return int(ExitCode.OK)


@cli.command()
@click.argument("template")
@click.argument("data", type=click.Path(path_type=Path))
@click.option(
    "--max-input-mb",
    type=click.IntRange(1),
    default=Limits().max_input_bytes // MB,
    show_default=True,
    help="Largest data file accepted.",
)
@common_options
@guarded
def validate(
    template: str, data: Path, max_input_mb: int, as_json: bool, quiet: bool, debug: bool
) -> int:
    """Check DATA against TEMPLATE's schema without printing anything."""
    from reportgen.pipeline import prepare  # noqa: PLC0415

    out = current_output()
    prepared = prepare(template, data, Limits(max_input_bytes=max_input_mb * MB))
    out.prepared_steps(prepared, schema_step=not prepared.data_issues)
    if prepared.data_issues:  # checking is this command's whole job, so problems fail it
        raise DataValidationError(
            f'{data.name} does not match the template "{prepared.bundle.name}".',
            issues=prepared.data_issues,
            total_issues=prepared.data_issue_total,
            hint="Counting stopped early because there were too many problems."
            if prepared.data_check_capped
            else None,
        )
    out.emit_json(
        {
            "ok": True,
            "exit_code": 0,
            "template": prepared.bundle.name,
            "warnings": prepared.warnings,
        }
    )
    out.validate_summary(prepared, data)
    return int(ExitCode.OK)


@cli.command()
@click.argument("template")
@common_options
@guarded
def lint(template: str, as_json: bool, quiet: bool, debug: bool) -> int:
    """Check a template bundle: schema, syntax, risky HTML and its examples."""
    from reportgen.lint import lint_template  # noqa: PLC0415

    out = current_output()
    report = lint_template(template)
    code = int(ExitCode.OK if report.ok else ExitCode.TEMPLATE)
    out.emit_json(
        {
            "ok": report.ok,
            "exit_code": code,
            "template": report.template,
            "errors": report.errors,
            "warnings": report.warnings,
            "passed": report.passed,
        }
    )
    out.lint_summary(report)
    return code


@cli.command()
@common_options
@guarded
def templates(as_json: bool, quiet: bool, debug: bool) -> int:
    """List the templates that ship with reportgen."""
    out = current_output()
    found = [resolve_bundle(name) for name in builtin_templates()]
    out.emit_json(
        {
            "ok": True,
            "exit_code": 0,
            "templates": [
                {
                    "name": b.name,
                    "version": b.version,
                    "description": b.description,
                    "path": str(b.root),
                }
                for b in found
            ],
        }
    )
    if out.talking:
        width = max((len(b.name) for b in found), default=0)
        for bundle in found:
            out.wrapped(f"  {bundle.name:<{width}}  ", bundle.description, width + 4)
        out.result("ok", f"{count(len(found), 'built in template')}. Use the name as TEMPLATE.")
    return int(ExitCode.OK)


@cli.command()
@common_options
@guarded
def doctor(as_json: bool, quiet: bool, debug: bool) -> int:
    """Check that this machine can render, and print the fix for anything missing."""
    from reportgen.doctor import run_checks  # noqa: PLC0415

    out = current_output()
    checks = run_checks()
    ok = all(c.ok for c in checks)
    out.emit_json(
        {
            "ok": ok,
            "exit_code": 0 if ok else int(ExitCode.RENDER),
            "checks": [asdict(c) for c in checks],
        }
    )
    if out.talking:
        width = max(len(c.name) for c in checks)
        for check in checks:
            out.step("ok" if check.ok else "fail", check.name, check.detail, width=width)
            if check.fix:
                out.wrapped(" " * (5 + width) + "Fix: ", check.fix, 10 + width)
        failed = sum(1 for c in checks if not c.ok)
        if ok:
            out.result("ok", "This machine can render reports.")
        else:
            out.result("fail", f"{count(failed, 'check')} failed; the fixes are listed above.")
    return int(ExitCode.OK if ok else ExitCode.RENDER)
