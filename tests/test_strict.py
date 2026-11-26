"""--strict: any problem in the data means no PDF, and every problem is listed.

Without --strict the same data prints with warnings; those tests live in test_render.py
and test_honest_values.py, and the last test here checks the default did not change.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from reportgen import worker
from reportgen.errors import DataRejectedError, ExitCode
from reportgen.pipeline import RenderOptions, render_report

STRICT = RenderOptions(in_process=True, strict=True)
SCHEMA = json.dumps(
    {
        "type": "object",
        "properties": {"salary": {"type": "number", "minimum": 0}},
    }
)
PAGE = "<h1>{{ name }}</h1><p>{{ salary }}</p>"


def rejected(root: Path, data: Path, out: Path) -> DataRejectedError:
    with pytest.raises(DataRejectedError) as caught:
        render_report(root, data, out, STRICT)
    assert caught.value.exit_code == ExitCode.SCHEMA
    assert not out.exists(), "a rejected render must not write a PDF"
    return caught.value


def test_a_value_that_breaks_the_schema_writes_no_pdf(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": PAGE, "schema.json": SCHEMA})
    error = rejected(root, write_json({"name": "Asha", "salary": -5000}), tmp_path / "s.pdf")
    assert [i.pointer for i in error.issues] == ["/salary"]
    assert error.issues[0].value == "-5000"
    assert error.problem_count == 1


def test_a_calculation_the_data_cannot_answer_writes_no_pdf(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": "<p>{{ salary + 100 }}</p>"})
    error = rejected(root, write_json({"salary": "fifty thousand"}), tmp_path / "c.pdf")
    assert [u.output for u in error.unresolved] == ["fifty thousand + 100"]
    assert error.unresolved[0].where is not None
    assert "line 1" in error.unresolved[0].where


def test_a_missing_value_writes_no_pdf_and_nothing_is_called_blank(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": "<p>{{ name }}</p><p>{{ role }}</p>"})
    error = rejected(root, write_json({"name": "Asha"}), tmp_path / "m.pdf")
    assert len(error.missing) == 1
    assert '"role"' in error.missing[0]
    assert "left blank" not in error.missing[0]  # no PDF, so nothing was left blank


def test_every_kind_of_problem_is_listed_at_once(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle(
        {
            "template.html": "<p>{{ salary }}</p><p>{{ bonus * 2 }}</p><p>{{ role }}</p>",
            "schema.json": SCHEMA,
        }
    )
    data = write_json({"salary": -5000, "bonus": "a lot"})
    error = rejected(root, data, tmp_path / "all.pdf")
    assert (len(error.issues), len(error.unresolved), len(error.missing)) == (1, 1, 1)
    assert error.problem_count == 3
    assert "has 3 problems" in error.message


def test_rejected_data_never_starts_the_browser(
    make_bundle: Callable[..., Path],
    write_json: Callable[..., Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_browser(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("Chromium was started for data --strict rejects")

    monkeypatch.setattr(worker, "ReportPrinter", no_browser)
    root = make_bundle({"template.html": PAGE, "schema.json": SCHEMA})
    rejected(root, write_json({"name": "Asha", "salary": -1}), tmp_path / "b.pdf")


@pytest.mark.render
def test_clean_data_under_strict_prints_as_usual(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": PAGE, "schema.json": SCHEMA})
    out = tmp_path / "ok.pdf"
    result = render_report(root, write_json({"name": "Asha", "salary": 50000}), out, STRICT)
    assert out.read_bytes().startswith(b"%PDF")
    assert result.data_issues == []


@pytest.mark.render
def test_without_strict_the_same_data_still_prints_with_warnings(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle(
        {
            "template.html": "<p>{{ salary }}</p><p>{{ bonus * 2 }}</p><p>{{ role }}</p>",
            "schema.json": SCHEMA,
        }
    )
    out = tmp_path / "warned.pdf"
    data = write_json({"salary": -5000, "bonus": "a lot"})
    result = render_report(root, data, out, RenderOptions(in_process=True))
    assert out.exists()
    assert result.data_issue_total == 1
    assert [u.output for u in result.unresolved] == ["a lot * 2"]
    assert any(w.startswith('The template prints "role"') for w in result.warnings)


@pytest.mark.render
def test_the_command_line_lists_the_problems_and_exits_4(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": "<p>{{ salary + 100 }}</p><p>{{ role }}</p>"})
    data = write_json({"salary": "fifty thousand"})
    out = tmp_path / "cli.pdf"
    command = [sys.executable, "-m", "reportgen", "render", str(root), str(data), "-o", str(out)]

    def run(*extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*command, "--strict", *extra],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            check=False,
        )

    human = run()
    assert human.returncode == 4
    assert "PROBLEMS (2)" in human.stderr
    assert "fifty thousand + 100" in human.stderr
    assert "No PDF written (exit 4)." in human.stderr
    assert not out.exists()

    machine = json.loads(run("--json").stdout)
    assert machine["ok"] is False
    assert machine["exit_code"] == 4
    assert machine["calculations_as_written"][0]["output"] == "fifty thousand + 100"
    assert len(machine["missing_values"]) == 1
