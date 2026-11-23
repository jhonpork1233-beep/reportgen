"""The command line as people meet it: real processes, real exit codes, real streams."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from conftest import CVE_EXAMPLE, INVOICE_EXAMPLE

pytestmark = pytest.mark.render


def run(*args: object, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "reportgen", *(str(a) for a in args)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, **(env or {})},
        timeout=300,
        check=False,
    )


def test_version() -> None:
    result = run("--version")
    assert result.returncode == 0
    assert "reportgen" in result.stdout


def test_render_writes_a_pdf(tmp_path: Path) -> None:
    out = tmp_path / "invoice.pdf"
    result = run("render", "invoice", INVOICE_EXAMPLE, "-o", out)
    assert result.returncode == 0, result.stderr
    assert out.read_bytes().startswith(b"%PDF")
    for step in ("✓ Data", "✓ Schema", "✓ Template", "✓ PDF"):
        assert step in result.stdout
    assert "1 page," in result.stdout
    assert "✓ Result: PDF written." in result.stdout


def test_the_html_file_and_the_json_file_work_in_either_order(tmp_path: Path) -> None:
    html = Path(INVOICE_EXAMPLE).parents[1] / "template.html"
    for args in ([html, INVOICE_EXAMPLE], [INVOICE_EXAMPLE, html], [INVOICE_EXAMPLE, "invoice"]):
        out = tmp_path / "either.pdf"
        result = run("render", *args, "-o", out)
        assert result.returncode == 0, result.stderr
        assert "invoice.json: valid JSON" in result.stdout
        out.unlink()


def test_render_json_mode_prints_one_object(tmp_path: Path) -> None:
    result = run("render", "invoice", INVOICE_EXAMPLE, "-o", tmp_path / "j.pdf", "--json")
    payload = json.loads(result.stdout)
    assert result.returncode == 0
    assert payload["ok"] is True
    assert payload["pages"] == 1
    assert len(payload["sha256"]) == 64
    assert payload["blocked"] == []


def bad_sample(tmp_path: Path, cve_data: dict[str, Any]) -> Path:
    cve_data["findngs"] = cve_data.pop("findings")
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(cve_data, indent=2), encoding="utf-8")
    return path


def test_schema_errors_show_file_line_and_caret(tmp_path: Path, cve_data: dict[str, Any]) -> None:
    result = run("validate", "cve-report", bad_sample(tmp_path, cve_data))
    assert result.returncode == 4
    assert "✗ Schema" in result.stderr
    assert "PROBLEMS (" in result.stderr
    assert "bad.json, line" in result.stderr
    assert 'Did you mean "findings"?' in result.stderr
    assert "^" in result.stderr
    assert "bad.json does not match the template's schema (exit 4)." in result.stderr


def test_validate_reports_schema_errors_in_json_mode(
    tmp_path: Path, cve_data: dict[str, Any]
) -> None:
    result = run("validate", "cve-report", bad_sample(tmp_path, cve_data), "--json")
    payload = json.loads(result.stdout)
    assert result.returncode == payload["exit_code"] == 4
    assert payload["ok"] is False
    assert {i["pointer"] for i in payload["issues"]} >= {"/findngs", ""}


def test_render_prints_anyway_and_lists_data_warnings(
    tmp_path: Path, cve_data: dict[str, Any]
) -> None:
    cve_data["findings"][0]["cvss"]["score"] = 11.5
    path = tmp_path / "high.json"
    path.write_text(json.dumps(cve_data, indent=2), encoding="utf-8")
    out = tmp_path / "high.pdf"

    human = run("render", "cve-report", path, "-o", out)
    assert human.returncode == 0, human.stderr
    assert out.read_bytes().startswith(b"%PDF")
    assert "⚠ Schema" in human.stdout
    assert "WARNINGS (1)" in human.stdout
    assert re.search(r"Value\s+11\.5", human.stdout)
    assert re.search(r"In the PDF\s+pages? \d+", human.stdout)
    assert "⚠ Result: PDF written with 1 warning." in human.stdout

    machine = run("render", "cve-report", path, "-o", out, "--json")
    payload = json.loads(machine.stdout)
    assert machine.returncode == payload["exit_code"] == 0
    flagged = [w for w in payload["data_warnings"] if w["pointer"] == "/findings/0/cvss/score"]
    assert flagged
    assert flagged[0]["value"] == "11.5"
    assert flagged[0]["pages"]


@pytest.mark.parametrize(
    ("args", "code"),
    [
        (["render", "cve-report", "{tmp}/missing.json"], 3),
        (["render", "{tmp}/no-such-template", CVE_EXAMPLE], 5),
        (["render", "cve-report", CVE_EXAMPLE, "-o", "{tmp}"], 7),
        (["render"], 2),
        (["render", "cve-report", CVE_EXAMPLE, "--paper", "B9"], 2),
    ],
)
def test_exit_codes(tmp_path: Path, args: list[object], code: int) -> None:
    filled = [str(a).replace("{tmp}", str(tmp_path)) for a in args]
    result = run(*filled)
    assert result.returncode == code, result.stderr
    assert "Traceback" not in result.stderr


def test_hostile_text_cannot_break_an_old_windows_console(
    tmp_path: Path, cve_data: dict[str, Any]
) -> None:
    hostile = "fin\U0001f600dings" + chr(0x202E) + "exe.pdf"
    cve_data[hostile] = cve_data.pop("findings")
    path = tmp_path / "hostile.json"
    path.write_text(json.dumps(cve_data), encoding="utf-8")
    result = run("validate", "cve-report", path, env={"PYTHONIOENCODING": "cp1252"})
    assert result.returncode == 4
    assert "Traceback" not in result.stderr
    assert chr(0x202E) not in result.stderr  # direction override printed as an escape


def test_piped_output_is_utf8_and_json_output_is_ascii(
    tmp_path: Path, cve_data: dict[str, Any]
) -> None:
    # An accented letter (a single invalid byte in the old ANSI code page) and a Chinese
    # character (not in that code page at all) must both reach a program reading UTF-8.
    key = "f" + chr(0xED) + "ndings" + chr(0x4E2D)
    cve_data[key] = cve_data.pop("findings")
    path = tmp_path / "accents.json"
    path.write_text(json.dumps(cve_data), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}
    command = [sys.executable, "-m", "reportgen", "validate", "cve-report", str(path)]

    human = subprocess.run(command, capture_output=True, env=env, timeout=300, check=False)
    assert human.returncode == 4
    assert f'"{key}"' in human.stderr.decode("utf-8")  # strict decoding

    machine = subprocess.run(
        [*command, "--json"], capture_output=True, env=env, timeout=300, check=False
    )
    assert machine.stdout.isascii()
    messages = [issue["message"] for issue in json.loads(machine.stdout)["issues"]]
    assert any(f'"{key}"' in message for message in messages)


def test_templates_lint_and_doctor() -> None:
    listing = run("templates")
    assert "cve-report" in listing.stdout
    assert "invoice" in listing.stdout
    assert run("lint", "cve-report").returncode == 0
    doctor = json.loads(run("doctor", "--json").stdout)
    assert {c["name"] for c in doctor["checks"]} >= {"Python", "Playwright", "Chromium"}


def test_lint_flags_risky_html_and_broken_examples(tmp_path: Path) -> None:
    root = tmp_path / "risky"
    (root / "examples" / "invalid").mkdir(parents=True)
    (root / "template.html").write_text(
        '<script>x()</script><link rel="stylesheet" href="https://cdn.example.org/a.css">'
        "<p>{{ titel }}</p>",
        encoding="utf-8",
    )
    (root / "schema.json").write_text(
        json.dumps(
            {
                "type": "object",
                "properties": {"title": {"type": "string"}},
                "required": ["title"],
                "additionalProperties": False,
            }
        ),
        encoding="utf-8",
    )
    (root / "examples" / "ok.json").write_text('{"title": "x"}', encoding="utf-8")
    (root / "examples" / "invalid" / "passes.json").write_text('{"title": "y"}', encoding="utf-8")
    result = run("lint", root, "--json")
    payload = json.loads(result.stdout)
    assert result.returncode == 5
    assert any("<script>" in w for w in payload["warnings"])
    assert any("another site" in w for w in payload["warnings"])
    assert any('"titel"' in w and '"title"' in w for w in payload["warnings"])
    assert any("should be rejected but passes" in e for e in payload["errors"])


def test_a_stopped_render_still_lists_the_schema_problems(tmp_path: Path) -> None:
    bundle = tmp_path / "pay"
    bundle.mkdir()
    (bundle / "template.html").write_text(
        "{% if salary > 100 %}<p>high</p>{% endif %}", encoding="utf-8"
    )
    schema = {"type": "object", "properties": {"salary": {"type": "number"}}}
    (bundle / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
    data = tmp_path / "pay.json"
    data.write_text('{"salary": "fifty thousand"}', encoding="utf-8")
    result = run("render", bundle, data, "-o", tmp_path / "pay.pdf")
    assert result.returncode == 5
    assert "✗ Template" in result.stderr
    assert "compares text with a number" in result.stderr
    assert "Where        template.html line 1: {% if salary > 100 %}" in result.stderr
    assert "SCHEMA WARNINGS (1)" in result.stderr
    assert "/salary" in result.stderr
    assert "✗ Result: No PDF written (exit 5)." in result.stderr


def test_a_console_without_the_marks_gets_plain_ones(tmp_path: Path) -> None:
    out = tmp_path / "plain.pdf"
    result = run(
        "render", "invoice", INVOICE_EXAMPLE, "-o", out, env={"PYTHONIOENCODING": "cp1252"}
    )
    assert result.returncode == 0, result.stderr
    assert "  + Data" in result.stdout
    assert "+ Result: PDF written." in result.stdout


def test_a_calculation_printed_as_written_is_a_warning_not_a_failure(tmp_path: Path) -> None:
    (tmp_path / "report.html").write_text("<p>{{ salary + 1000 }}</p>", encoding="utf-8")
    (tmp_path / "data.json").write_text('{"salary": "fifty thousand"}', encoding="utf-8")
    result = run(
        "render", tmp_path / "report.html", tmp_path / "data.json", "-o", tmp_path / "w.pdf"
    )
    assert result.returncode == 0, result.stderr
    assert "⚠ Template" in result.stdout
    assert "1. Calculation printed as written" in result.stdout
    assert "Expression   salary + 1000" in result.stdout
    assert "PDF output   fifty thousand + 1000" in result.stdout
    assert "In the PDF   page 1" in result.stdout
    assert "⚠ Result: PDF written with 1 warning." in result.stdout
