"""Page numbers: added when the template has none, left alone when it has its own."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from pypdf import PdfReader

from reportgen.pagenumbers import STYLE, add_page_numbers, template_numbers_pages
from reportgen.pipeline import RenderOptions, render_report
from reportgen.toc import read_layout

FAST = RenderOptions(in_process=True)
LINES = (
    "{% for n in range(lines) %}<p>Line {{ n }} of a long page of ordinary text.</p>{% endfor %}"
)


def pdf_texts(path: Path) -> list[str]:
    """Page texts read with pypdf, a second reader that keeps "3 / 12" on one line."""
    return [p.extract_text() for p in PdfReader(path).pages]


def shows(number: int, total: int, text: str) -> bool:
    return re.search(rf"(?<!\d){number}\s*/\s*{total}(?!\d)", text) is not None


def did_not_fit(warnings: list[str]) -> bool:
    return any(w.startswith("reportgen added page numbers") for w in warnings)


def any_number(texts: list[str]) -> bool:
    return any(re.search(r"\d\s*/\s*\d", text) for text in texts)


def page(style: str = "", body: str = LINES) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<style>{style}</style></head><body>{body}</body></html>"
    )


# What counts as the template numbering its own pages.


def test_counter_in_the_page_or_a_loaded_stylesheet_counts(tmp_path: Path) -> None:
    css = tmp_path / "assets" / "report.css"
    css.parent.mkdir()
    css.write_text("@page { @bottom-center { content: counter(page); } }", encoding="utf-8")
    assert template_numbers_pages("<style>x { content: counter( pages ) }</style>", tmp_path, [])
    assert template_numbers_pages("<p>no styles</p>", tmp_path, ["assets/report.css"])
    assert not template_numbers_pages("<p>no styles</p>", tmp_path, [])


def test_files_that_are_not_stylesheets_or_lie_outside_the_folder_do_not_count(
    tmp_path: Path,
) -> None:
    inner = tmp_path / "bundle"
    inner.mkdir()
    (inner / "notes.txt").write_text("counter(page)", encoding="utf-8")
    (tmp_path / "outside.css").write_text("counter(page)", encoding="utf-8")
    assert not template_numbers_pages("<p>x</p>", inner, ["notes.txt", "../outside.css"])


def test_the_style_goes_before_the_templates_own_and_after_the_doctype() -> None:
    with_head = add_page_numbers("<!doctype html><html><head><style>mine</style></head></html>")
    assert with_head.startswith("<!doctype html><html><head>" + STYLE)
    assert with_head.index(STYLE) < with_head.index("mine")
    assert add_page_numbers("<!DOCTYPE html><p>x</p>") == "<!DOCTYPE html>" + STYLE + "<p>x</p>"
    assert add_page_numbers("<p>x</p>") == STYLE + "<p>x</p>"
    assert add_page_numbers("<html lang='en'><body>x</body></html>").startswith(
        "<html lang='en'>" + STYLE
    )


# Real renders.


@pytest.mark.render
def test_a_template_without_numbers_gets_them_on_every_page(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": page("@page { size: A4; margin: 20mm }")})
    out = tmp_path / "plain.pdf"
    result = render_report(root, write_json({"lines": 140}), out, FAST)
    texts = pdf_texts(out)
    assert result.page_numbers == "added"
    assert result.numbers_missing == []
    assert not did_not_fit(result.warnings)
    assert len(texts) == result.pages >= 3
    for number, text in enumerate(texts, start=1):
        assert shows(number, len(texts), text), f"page {number} has no number"


@pytest.mark.render
def test_a_template_with_its_own_numbers_is_left_alone(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle(
        {
            "template.html": page().replace(
                "<style></style>", "<link rel='stylesheet' href='assets/print.css'>"
            ),
            "assets/print.css": "@page { margin: 18mm; "
            "@bottom-center { content: 'Page ' counter(page); } }",
        }
    )
    out = tmp_path / "own.pdf"
    result = render_report(root, write_json({"lines": 140}), out, FAST)
    texts = pdf_texts(out)
    assert result.page_numbers == "template"
    assert result.passes == 1  # no second print: the stylesheet already numbers the pages
    assert all(f"Page {n}" in text for n, text in enumerate(texts, start=1))
    assert not any_number(texts)


@pytest.mark.render
def test_no_page_numbers_turns_it_off(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": page("@page { margin: 20mm }")})
    out = tmp_path / "off.pdf"
    options = RenderOptions(in_process=True, page_numbers=False)
    result = render_report(root, write_json({"lines": 140}), out, options)
    assert result.page_numbers == "off"
    assert result.passes == 1
    assert not any_number(pdf_texts(out))


@pytest.mark.render
def test_a_full_bleed_cover_stays_clean_and_no_room_at_all_is_a_warning(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    cover = make_bundle(
        {
            "template.html": page(
                "@page { size: A4; margin: 20mm } @page :first { margin: 0 } "
                "body { margin: 0 } .cover { height: 287mm; break-after: page; }",
                "<section class='cover'><h1>Cover</h1></section>" + LINES,
            )
        },
        name="cover",
    )
    result = render_report(cover, write_json({"lines": 140}), tmp_path / "cover.pdf", FAST)
    assert result.numbers_missing == [1]
    assert not did_not_fit(result.warnings)

    bleed = make_bundle({"template.html": page("@page { size: A4; margin: 0 }")}, name="bleed")
    result = render_report(bleed, write_json({"lines": 140}), tmp_path / "bleed.pdf", FAST)
    assert result.numbers_missing == list(range(1, result.pages + 1))
    assert did_not_fit(result.warnings)


@pytest.mark.render
def test_contents_numbers_stay_right_when_reportgen_adds_page_numbers(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    body = (
        "{% for s in sections %}<p class='toc'>{{ s.title }} contents "
        "{{ page_of(s.id) }}</p>{% endfor %}"
        "{% for s in sections %}<h2 id='{{ s.id }}'>{{ s.title }}</h2>"
        "{% for n in range(s.lines) %}<p>{{ s.title }} line {{ n }}.</p>{% endfor %}"
        "{% endfor %}"
    )
    root = make_bundle({"template.html": page("@page { size: A4; margin: 20mm }", body)})
    sections = [
        {"id": f"s{i}", "title": f"Section {chr(65 + i)}", "lines": lines}
        for i, lines in enumerate([30, 75, 12, 90, 40])
    ]
    out = tmp_path / "toc.pdf"
    result = render_report(root, write_json({"sections": sections}), out, FAST)
    texts = pdf_texts(out)
    anchors = read_layout(out.read_bytes()).anchors
    assert result.page_numbers == "added"
    assert result.numbers_missing == []
    for section in sections:
        # The text reader may break a line anywhere, even between "Section" and its letter.
        title = r"\s+".join(section["title"].split())
        printed = re.search(rf"{title}\s+contents\W*(\d+)", texts[0])
        assert printed is not None
        assert int(printed.group(1)) == anchors[section["id"]], section["title"]


@pytest.mark.render
def test_the_command_line_says_when_it_numbered_the_pages(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": page("@page { margin: 20mm }")})
    data = write_json({"lines": 60})

    def run(*extra: object) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "reportgen", "render", root, data, "-o", tmp_path / "c.pdf"]
            + [str(e) for e in extra],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            check=False,
        )

    shown = run()
    assert shown.returncode == 0, shown.stderr
    assert "page numbers added at the bottom right" in shown.stdout
    off = run("--no-page-numbers", "--json")
    assert off.returncode == 0, off.stderr
    assert json.loads(off.stdout)["page_numbers"] == "off"
