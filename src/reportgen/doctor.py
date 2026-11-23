"""Check that this machine can render, and say exactly how to fix it when it cannot."""

from __future__ import annotations

import sys
import tempfile
import time
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path

from reportgen.bundle import builtin_templates, resolve_bundle
from reportgen.errors import ReportgenError


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    fix: str | None = None


def run_checks() -> list[Check]:
    checks = [_python()]
    checks.append(_playwright())
    if checks[-1].ok:
        checks.append(_chromium())
        if checks[-1].ok:
            checks.append(_end_to_end())
    checks.append(_writable())
    return checks


def _python() -> Check:
    info = sys.version_info
    ok = info >= (3, 12)
    return Check(
        "Python",
        ok,
        f"{info.major}.{info.minor}.{info.micro}",
        None if ok else "Install Python 3.12 or newer.",
    )


def _playwright() -> Check:
    try:
        return Check("Playwright", True, version("playwright"))
    except Exception:  # noqa: BLE001
        return Check("Playwright", False, "not installed", "Run: uv sync")


def _chromium() -> Check:
    from playwright.sync_api import Error, sync_playwright  # noqa: PLC0415 - slow import

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(chromium_sandbox=True)
            detail = f"Chromium {browser.version}, OS sandbox available"
            browser.close()
            return Check("Chromium", True, detail)
        except Error as exc:
            if "Executable doesn't exist" in exc.message:
                return Check(
                    "Chromium",
                    False,
                    "not installed for this Playwright version",
                    "Run: uv run playwright install --only-shell chromium",
                )
        try:
            browser = pw.chromium.launch(chromium_sandbox=False)
            detail = f"Chromium {browser.version}, OS sandbox NOT available"
            browser.close()
            return Check(
                "Chromium",
                True,
                detail,
                "Renders still work; run as a non-root user to get the OS sandbox.",
            )
        except Error as exc:
            return Check(
                "Chromium",
                False,
                exc.message.splitlines()[0],
                "On Linux run: uv run playwright install-deps chromium",
            )


def _end_to_end() -> Check:
    from reportgen.pipeline import render_report  # noqa: PLC0415 - avoid an import cycle

    names = builtin_templates()
    if not names:
        return Check("Sample render", False, "no built in template found", "Reinstall reportgen.")
    bundle = resolve_bundle(names[0])
    valid, _ = bundle.examples()
    if not valid:
        return Check("Sample render", False, "the built in template has no example data")
    with tempfile.TemporaryDirectory(prefix="reportgen-doctor-", ignore_cleanup_errors=True) as tmp:
        started = time.perf_counter()
        try:
            result = render_report(names[0], valid[0], Path(tmp) / "doctor.pdf")
        except ReportgenError as exc:
            return Check("Sample render", False, exc.message, exc.hint)
        seconds = time.perf_counter() - started
    return Check("Sample render", True, f"{names[0]}: {result.pages} pages in {seconds:.1f} s")


def _writable() -> Check:
    try:
        with tempfile.NamedTemporaryFile(dir=Path.cwd(), prefix=".reportgen-", delete=True):
            pass
    except OSError as exc:
        return Check(
            "Current folder writable",
            False,
            str(exc.strerror),
            "Run from a folder you can write to, or pass -o with another path.",
        )
    return Check("Current folder writable", True, str(Path.cwd()))
