"""End to end: real PDFs, read back and checked page by page."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from pypdf import PdfReader

from conftest import CVE_EXAMPLE, INVOICE_EXAMPLE, pdf_texts
from reportgen.errors import RenderError
from reportgen.pipeline import RenderOptions, RenderResult, render_report
from reportgen.toc import read_layout

pytestmark = pytest.mark.render
FAST = RenderOptions(in_process=True)


@pytest.fixture(scope="module")
def sample(tmp_path_factory: pytest.TempPathFactory) -> tuple[RenderResult, list[str], Any]:
    """The built-in sample, rendered once through the real worker process."""
    out = tmp_path_factory.mktemp("render") / "sample.pdf"
    result = render_report("cve-report", CVE_EXAMPLE, out)
    data = json.loads(CVE_EXAMPLE.read_text(encoding="utf-8"))
    return result, pdf_texts(out), data


def test_sample_renders_cleanly(sample: tuple[RenderResult, list[str], Any]) -> None:
    result, texts, _ = sample
    assert result.warnings == []
    assert result.blocked == []
    assert result.pages == len(texts) >= 20
    assert result.passes == 2  # placeholders, then real numbers that did not move anything


def test_every_page_but_the_cover_is_numbered(
    sample: tuple[RenderResult, list[str], Any],
) -> None:
    _, texts, _ = sample
    total = len(texts)
    assert f"1 / {total}" not in texts[0]
    for number, text in enumerate(texts[1:], start=2):
        assert f"{number} / {total}" in text, f"page {number} has no footer"


def test_contents_page_numbers_agree_three_ways(
    sample: tuple[RenderResult, list[str], Any],
) -> None:
    result, texts, data = sample
    ids = [f["id"] for f in data["findings"]]
    findings_start = next(i for i, t in enumerate(texts) if "02 FINDINGS" in t and i > 2)

    # A contents entry may wrap onto a second line, so its page number is the first number
    # that ends a line after the CVE ID. The first mention of each ID is in the contents.
    printed: dict[str, int] = {}
    parts = re.split(r"(CVE-\d{4}-\d+)", "\n".join(texts[1:findings_start]))
    for cve, after in zip(parts[1::2], parts[2::2], strict=True):
        number = re.search(r"(\d+)[ \t]*(?:\r?\n|$)", after)
        if number and cve not in printed:
            printed[cve] = int(number.group(1))

    landed = {
        cve: next(
            n + 1
            for n in range(findings_start, len(texts))
            if re.search(rf"(^|\n){cve}( /|\r?\n)", texts[n])
        )
        for cve in ids
    }
    anchors = read_layout(result.output.read_bytes()).anchors

    reader = PdfReader(result.output)
    bookmarks: dict[str, int] = {}

    def walk(items: list[Any]) -> None:
        for item in items:
            if isinstance(item, list):
                walk(item)
            else:
                bookmarks[item.title.strip()] = reader.get_destination_page_number(item) + 1

    walk(reader.outline)
    by_cve = {title.split()[1]: page for title, page in bookmarks.items() if " CVE-" in title}
    for finding in data["findings"]:
        cve = finding["id"]
        assert printed[cve] == landed[cve] == anchors[cve] == by_cve[cve], cve
    assert bookmarks["Executive summary"] == anchors["summary"]


def test_metadata_comes_from_the_data(sample: tuple[RenderResult, list[str], Any]) -> None:
    result, _, data = sample
    with pikepdf.open(result.output) as pdf:
        info = pdf.docinfo
        assert str(info["/Title"]) == data["report"]["title"]
        assert str(info["/Author"]) == data["report"]["prepared_by"]
        stamp = data["report"]["generated_at"]
        assert str(info["/CreationDate"]) == "D:" + re.sub(r"[-:T]", "", stamp)
        assert str(info["/Producer"]).startswith("reportgen")
        assert pdf.Root.PageMode == pikepdf.Name.UseOutlines
        assert "/StructTreeRoot" in pdf.Root  # tagged for screen readers


def test_only_the_bundled_fonts_are_embedded(
    sample: tuple[RenderResult, list[str], Any],
) -> None:
    result, _, _ = sample
    names: set[str] = set()
    with pikepdf.open(result.output) as pdf:
        for page in pdf.pages:
            for font in page.Resources.get("/Font", {}).values():
                base = str(font.get("/BaseFont", "")).split("+")[-1]
                names.add(base)
                descriptor = font.get("/FontDescriptor") or font.DescendantFonts[0].FontDescriptor
                assert any(k in descriptor for k in ("/FontFile", "/FontFile2", "/FontFile3"))
    assert names
    assert all(n.startswith(("Archivo", "SourceSerif4", "JetBrainsMono")) for n in names), names


def test_nothing_local_leaks_into_the_pdf(sample: tuple[RenderResult, list[str], Any]) -> None:
    result, texts, _ = sample
    home = str(Path.home())
    with pikepdf.open(result.output) as pdf:
        uris = [
            str(annotation.A.URI)
            for page in pdf.pages
            for annotation in page.obj.get("/Annots", [])
            if "/A" in annotation and "/URI" in annotation.A
        ]
        metadata = " ".join(str(v) for v in pdf.docinfo.values())
    assert uris and all(u.startswith("https://") for u in uris)
    for haystack in [*texts, metadata]:
        assert "file:" not in haystack
        assert home not in haystack


def test_same_input_gives_the_same_bytes(tmp_path: Path) -> None:
    first = render_report("cve-report", CVE_EXAMPLE, tmp_path / "a.pdf", FAST)
    second = render_report("cve-report", CVE_EXAMPLE, tmp_path / "b.pdf", FAST)
    assert first.sha256 == second.sha256


def test_untagged_mode_still_numbers_the_contents(tmp_path: Path) -> None:
    options = RenderOptions(in_process=True, tagged=False)
    result = render_report("cve-report", CVE_EXAMPLE, tmp_path / "u.pdf", options)
    with pikepdf.open(result.output) as pdf:
        assert "/StructTreeRoot" not in pdf.Root
    anchors = read_layout(result.output.read_bytes()).anchors
    assert anchors["summary"] == 3


def test_the_invoice_uses_the_same_code(tmp_path: Path) -> None:
    result = render_report("invoice", INVOICE_EXAMPLE, tmp_path / "invoice.pdf", FAST)
    text = pdf_texts(result.output)[0]
    assert result.pages == 1
    assert "505,040.00" in text
    assert result.warnings == []


def test_any_folder_with_html_is_a_template(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle(
        {
            "template.html": "<!doctype html><html><head><title>{{ name }}</title></head><body>"
            "{% for i in items %}<p>{{ i }}</p>{% endfor %}</body></html>",
        }
    )
    result = render_report(
        root, write_json({"name": "Plain", "items": ["one", "two"]}), tmp_path / "plain.pdf", FAST
    )
    assert "one" in pdf_texts(result.output)[0]
    assert any("no schema.json" in w for w in result.warnings)
    with pikepdf.open(result.output) as pdf:
        assert str(pdf.docinfo["/Title"]) == "Plain"


@pytest.mark.parametrize(
    "page_css",
    [
        pytest.param("@page { size: A4; margin: 0 } .cover { height: 297mm }", id="one-page-tall"),
        # Found by the stress lab: a cover taller than the page area spills a strip of its
        # background onto page 2, and the forced break leaves the rest of that page empty.
        pytest.param("@page { size: A4; margin: 15mm } .cover { height: 290mm }", id="spills-over"),
    ],
)
def test_blank_pages_are_reported(
    page_css: str,
    make_bundle: Callable[..., Path],
    write_json: Callable[..., Path],
    tmp_path: Path,
) -> None:
    root = make_bundle(
        {
            "template.html": (
                f"<!doctype html><html><head><style>{page_css}"
                " .cover { background: #123; break-after: page }</style></head>"
                "<body><div class='cover'></div>"
                "{% for i in range(40) %}<p>{{ text }} {{ i }}</p>{% endfor %}</body></html>"
            )
        }
    )
    result = render_report(root, write_json({"text": "after"}), tmp_path / "b.pdf", FAST)
    assert any(w.startswith("Page 2 came out empty or nearly empty") for w in result.warnings)


def test_unknown_anchor_warns_and_strict_fails(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": "<p>See page {{ page_of('missing') }}</p>"})
    data = write_json({"x": 1})
    result = render_report(root, data, tmp_path / "w.pdf", FAST)
    assert any("missing" in w for w in result.warnings)
    with pytest.raises(RenderError):
        render_report(root, data, tmp_path / "s.pdf", RenderOptions(in_process=True, strict=True))


def test_page_limit(tmp_path: Path) -> None:
    from reportgen.limits import Limits  # noqa: PLC0415

    options = RenderOptions(in_process=True, limits=Limits(max_pages=5))
    with pytest.raises(RenderError, match="over the 5 page limit"):
        render_report("cve-report", CVE_EXAMPLE, tmp_path / "x.pdf", options)
    assert not (tmp_path / "x.pdf").exists()  # a failed render never leaves a file behind


def test_duplicate_ids_warn_and_the_report_is_still_printed(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    data = write_json({"x": 1})
    ambiguous = make_bundle(
        {
            "template.html": (
                "<p><a href='#a'>a</a> {{ page_of('a') }}</p><h2 id='a'>One</h2><h2 id='a'>Two</h2>"
            )
        },
        name="ambiguous",
    )
    result = render_report(ambiguous, data, tmp_path / "a.pdf", FAST)
    assert result.output.exists()
    assert any("point to the first element" in w for w in result.warnings)
    unused = make_bundle({"template.html": "<p id='x'>1</p><p id='x'>2</p>"}, name="unused")
    result = render_report(unused, data, tmp_path / "u.pdf", FAST)
    assert any("more than one element" in w for w in result.warnings)


EMPLOYEE_SCHEMA = {
    "type": "object",
    "required": ["name", "salary"],
    "properties": {
        "name": {"type": "string"},
        "salary": {"type": "number", "minimum": 0},
        "team": {"type": "string", "enum": ["Red", "Blue"]},
    },
}
EMPLOYEE_PAGE = (
    "<!doctype html><html><head><title>{{ name }}</title></head><body>"
    "<h1>{{ name }}</h1><p class='{{ team }}'>Team {{ team }}</p>"
    "<h2 style='break-before: page'>Pay</h2><p>Salary: {{ salary | number(0) }}</p>"
    "</body></html>"
)


def test_schema_problems_never_stop_the_render_and_say_where_they_print(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": EMPLOYEE_PAGE, "schema.json": json.dumps(EMPLOYEE_SCHEMA)})
    data = write_json({"name": "Asha", "salary": -5000, "team": "Green"})
    result = render_report(root, data, tmp_path / "e.pdf", FAST)
    texts = pdf_texts(result.output)
    assert len(texts) == 2
    assert "-5,000" in texts[1]  # printed as given, through the number filter
    issues = {i.pointer: i for i in result.data_issues}
    salary = issues["/salary"]
    assert (salary.value, salary.expected, salary.pages) == ("-5000", "0 or more", (2,))
    team = issues["/team"]  # printed once in text (page 1) and once inside an attribute
    assert team.pages == (1,)
    assert result.data_issue_total == 2


def test_a_value_the_data_lacks_prints_blank_with_a_warning(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": "<p>Name: {{ name }}</p>\n<p>Age: {{ age }}</p>"})
    result = render_report(root, write_json({"name": "Asha"}), tmp_path / "m.pdf", FAST)
    assert "Name: Asha" in pdf_texts(result.output)[0]
    warning = next(w for w in result.warnings if "left blank" in w)
    assert '"age"' in warning
    assert "template.html line 2" in warning


def test_headings_without_ids_still_become_bookmarks(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle(
        {
            "template.html": (
                "<!doctype html><html><body><h1>Overview</h1><p>{{ x }}</p>"
                "<h2 style='break-before: page'>Details</h2><p>more</p></body></html>"
            )
        }
    )
    result = render_report(root, write_json({"x": 1}), tmp_path / "b.pdf", FAST)
    reader = PdfReader(result.output)
    titles = [
        (item.title, reader.get_destination_page_number(item) + 1)
        for item in [reader.outline[0], *reader.outline[1]]
    ]
    assert titles == [("Overview", 1), ("Details", 2)]


def test_without_a_known_date_the_pdf_carries_none_and_stays_reproducible(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": "<h1>Dateless</h1><p>{{ x }}</p>"})
    data = write_json({"x": 1})
    first = render_report(root, data, tmp_path / "a.pdf", FAST)
    second = render_report(root, data, tmp_path / "b.pdf", FAST)
    assert first.sha256 == second.sha256
    with pikepdf.open(first.output) as pdf:
        assert "/CreationDate" not in pdf.docinfo


def test_values_the_template_never_uses_are_listed_beside_the_pdf(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle(
        {
            "template.html": (
                "<h1>{{ name }}</h1>{% if tags %}<p>{{ tags | join(', ') }}</p>{% endif %}"
                "{% for p in projects %}<p>{{ p.title }}</p>{% endfor %}"
                "<p>{{ links | tojson }}</p>"
            )
        }
    )
    data = write_json(
        {
            "name": "Asha",
            "age": "19",
            "tags": ["go", "rust"],
            "address": {"city": "Kochi", "pin": "682001"},
            "projects": [{"title": "A", "budget": 100}, {"title": "B", "budget": 250}],
            "links": {"home": "https://example.org"},  # printed through tojson: not unused
        },
        "employeedata.json",
    )
    result = render_report(root, data, tmp_path / "u.pdf", FAST)
    groups = {g.pattern: g for g in result.unused}
    assert set(groups) == {"/age", "/address", "/projects/*/budget"}
    assert groups["/projects/*/budget"].count == 2
    assert groups["/address"].example == '{"city": "Kochi", "pin": "682001"}'  # what is in it
    assert result.unused_report == tmp_path / "employeedata_unusedvalue.md"  # named after the JSON
    report = result.unused_report.read_text(encoding="utf-8")
    assert "| `/age` | 1 | 1 |" in report  # the summary: field, how many, first line
    assert "### `/projects/*/budget` (2 values)" in report
    assert "| `/projects/0/budget` | A | 1 | `100` |" in report  # every value, with its item
    assert "| `/projects/1/budget` | B | 1 | `250` |" in report

    everything = make_bundle({"template.html": "<p>{{ data | tojson }}</p>"}, name="all")
    result = render_report(everything, data, tmp_path / "u.pdf", FAST)
    assert result.unused == []
    assert not (tmp_path / "employeedata_unusedvalue.md").exists()  # the stale one is removed


def test_a_file_reportgen_did_not_write_is_never_replaced_or_removed(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": "<p>{{ name }}</p>"})
    data = write_json({"name": "Ada", "secret": "Ada"}, "people.json")  # same text, unread
    mine = tmp_path / "people_unusedvalue.md"
    mine.write_text("my own notes\n", encoding="utf-8")
    result = render_report(root, data, tmp_path / "p.pdf", FAST)
    assert [g.pattern for g in result.unused] == ["/secret"]
    assert result.unused_report is None
    assert any("not written by reportgen" in w for w in result.warnings)
    assert mine.read_text(encoding="utf-8") == "my own notes\n"

    everything = make_bundle({"template.html": "<p>{{ data | tojson }}</p>"}, name="all")
    result = render_report(everything, data, tmp_path / "p.pdf", FAST)
    assert result.unused == []
    assert mine.read_text(encoding="utf-8") == "my own notes\n"  # not removed either
    assert not list(tmp_path.glob(".reportgen-*"))


def test_reportgen_replaces_and_removes_only_its_own_report(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    from reportgen.usage import REPORT_MARK  # noqa: PLC0415

    root = make_bundle({"template.html": "<p>{{ name }}</p>"})
    report = tmp_path / "people_unusedvalue.md"
    render_report(
        root, write_json({"name": "Ada", "secret": 1}, "people.json"), tmp_path / "p.pdf", FAST
    )
    first = report.read_text(encoding="utf-8")
    assert first.splitlines()[0] == REPORT_MARK
    assert "/secret" in first

    render_report(
        root, write_json({"name": "Ada", "other": 2}, "people.json"), tmp_path / "p.pdf", FAST
    )
    second = report.read_text(encoding="utf-8")
    assert "/other" in second and "/secret" not in second

    render_report(root, write_json({"name": "Ada"}, "people.json"), tmp_path / "p.pdf", FAST)
    assert not report.exists()
    assert not list(tmp_path.glob(".reportgen-*"))


def test_transformed_values_keep_their_page_and_unprinted_ones_say_why(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    schema = {
        "type": "object",
        "properties": {
            "salary": {"type": "number", "minimum": 0},
            "team": {"enum": ["Red", "Blue"]},
            "bonus": {"type": "number", "minimum": 0},
            "nickname": {"type": "string", "maxLength": 3},
        },
    }
    page = (
        "<!doctype html><html><body><h1>{{ name }}</h1><p>Rounded {{ salary | round }}</p>"
        "<p>Team {{ team | upper }}</p>"
        "<h2 style='break-before: page'>Year</h2><p>Yearly {{ salary * 12 }}</p>"
        "{% if bonus < 0 %}<p>No bonus this year</p>{% endif %}</body></html>"
    )
    root = make_bundle({"template.html": page, "schema.json": json.dumps(schema)})
    data = write_json(
        {"name": "Asha", "salary": -5000, "team": "Green", "bonus": -1, "nickname": "Ashaaa"}
    )
    result = render_report(root, data, tmp_path / "t.pdf", FAST)
    texts = pdf_texts(result.output)
    assert "TEAM GREEN" not in texts[0] and "Team GREEN" in texts[0]
    assert "-60000" in texts[1]
    found = {i.pointer: (i.pages, i.used) for i in result.data_issues}
    assert found == {
        "/salary": ((1, 2), True),  # through round and through * 12
        "/team": ((1,), True),  # through upper
        "/bonus": ((), True),  # read in a condition only: page unknown
        "/nickname": ((), False),  # never read: not printed
    }


def test_only_the_final_print_decides_what_was_used(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle(
        {
            "template.html": (
                "<h1 id='x'>Title</h1>{% if 'x' in toc_pages %}<p>Page {{ toc_pages['x'] }}</p>"
                "{% else %}<p>{{ draft_note }}</p>{% endif %}"
            )
        }
    )
    data = write_json({"draft_note": "printed only before the page numbers were known"})
    # Page numbers off: adding them would cost one more print and blur the count below.
    options = RenderOptions(in_process=True, page_numbers=False)
    result = render_report(root, data, tmp_path / "d.pdf", options)
    assert result.passes == 2
    assert "Page 1" in pdf_texts(result.output)[0]
    assert [g.pattern for g in result.unused] == ["/draft_note"]


def test_text_that_looks_like_reportgen_markers_cannot_break_the_render(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    lookalike = "" + "0" + "" + "fake" + "" + " and " + "" + "99"
    root = make_bundle({"template.html": EMPLOYEE_PAGE, "schema.json": json.dumps(EMPLOYEE_SCHEMA)})
    data = write_json({"name": lookalike, "salary": -5000, "team": "Red"})
    result = render_report(root, data, tmp_path / "m.pdf", FAST)
    assert "fake" in pdf_texts(result.output)[0]
    assert [(i.pointer, i.pages) for i in result.data_issues] == [("/salary", (2,))]

    plain = make_bundle({"template.html": "<p>{{ name }}</p>"}, name="plain")  # no schema
    result = render_report(plain, data, tmp_path / "n.pdf", FAST)
    assert "fake" in pdf_texts(result.output)[0]


def test_numbers_keep_their_spelling_through_the_worker_process(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": "<p>{{ a }} {{ b }} {{ c }} {{ t }}</p>"})
    data = write_json('{"a": 1.50, "b": 1e3, "c": 3.14159265358979323846, "t": true}')
    result = render_report(root, data, tmp_path / "n.pdf")  # the real worker, not in process
    assert "1.50 1e3 3.14159265358979323846 true" in pdf_texts(result.output)[0]


def test_control_characters_print_as_nothing_and_are_reported(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": "<p>[{{ t }}]</p>"})
    result = render_report(root, write_json('{"t": "a\\u0000b\\u0007c"}'), tmp_path / "c.pdf", FAST)
    # Nothing shows. Depending on the system's fonts, the character is dropped, becomes a
    # space, or stays in the PDF's hidden text layer, so the check ignores all three.
    assert "[abc]" in re.sub(r"[\x00-\x1f ]", "", pdf_texts(result.output)[0])
    assert any("/t (U+0000)" in w for w in result.warnings)


def test_text_cut_off_at_the_page_edge_is_reported(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": "<p>{{ token }}</p><p>short</p>"})
    data = write_json({"token": "A" * 120 + "MIDDLE" + "B" * 120})
    result = render_report(root, data, tmp_path / "o.pdf", FAST)
    warning = next(w for w in result.warnings if "runs off the right edge" in w)
    assert "of page 1 and is cut off there" in warning
    assert "overflow-wrap: anywhere" in warning


def test_scripts_that_did_not_run_are_reported_and_allow_js_runs_them(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle(
        {
            "template.html": (
                "<p id='x'>placeholder</p><script>"
                "document.getElementById('x').textContent = 'written by the script';</script>"
            )
        }
    )
    data = write_json({"a": 1})
    off = render_report(root, data, tmp_path / "off.pdf", FAST)
    assert "placeholder" in pdf_texts(off.output)[0]
    assert any("1 script, which did not run because JavaScript is off" in w for w in off.warnings)
    on = render_report(
        root, data, tmp_path / "on.pdf", RenderOptions(in_process=True, allow_js=True)
    )
    assert "written by the script" in pdf_texts(on.output)[0]
    assert not any("did not run" in w for w in on.warnings)


def test_page_numbers_work_for_any_id(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle(
        {
            "template.html": (
                "<p>A {{ page_of(a) }} B {{ page_of(b) }} C {{ page_of(c) }}</p>"
                "<h2 id='{{ a }}' style='break-before: page'>one</h2>"
                "<h2 id='{{ b }}' style='break-before: page'>two</h2>"
                "<h2 id='{{ c }}' style='break-before: page'>three</h2>"
            )
        }
    )
    data = write_json({"a": "Finding 1", "b": "ВЕБ-01", "c": 'x"y<z'})
    result = render_report(root, data, tmp_path / "ids.pdf", FAST)
    assert "A 2 B 3 C 4" in pdf_texts(result.output)[0]
    assert not any("no element in the page has" in w for w in result.warnings)


def test_a_value_joined_to_text_keeps_its_page(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    page = (
        "<!doctype html><html><body><h1>{{ name }}</h1>"
        "<h2 style='break-before: page'>Pay</h2><p>{{ 'INR ' ~ salary }}</p></body></html>"
    )
    root = make_bundle({"template.html": page, "schema.json": json.dumps(EMPLOYEE_SCHEMA)})
    data = write_json({"name": "Asha", "salary": -5000})
    result = render_report(root, data, tmp_path / "j.pdf", FAST)
    assert {i.pointer: i.pages for i in result.data_issues} == {"/salary": (2,)}


def test_schema_problems_are_kept_when_the_render_stops(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    from reportgen.errors import TemplateError  # noqa: PLC0415

    page = "<p>{{ name }}</p>{% if salary > 100 %}<p>high</p>{% endif %}"
    root = make_bundle({"template.html": page, "schema.json": json.dumps(EMPLOYEE_SCHEMA)})
    data = write_json({"name": "Asha", "salary": "fifty thousand"})
    with pytest.raises(TemplateError) as caught:
        render_report(root, data, tmp_path / "s.pdf", FAST)
    assert [i.pointer for i in caught.value.data_issues] == ["/salary"]
    assert caught.value.data_issue_total == 1


def test_values_sent_to_the_pdf_metadata_count_as_used(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle(
        {
            "template.html": "<p>{{ name }}</p>",
            "template.toml": '[pdf]\nkeywords = "/keywords"\nauthor = "/meta/author"\n',
        }
    )
    data = write_json({"name": "Ada", "keywords": ["x", "y"], "meta": {"author": "A", "z": 1}})
    result = render_report(root, data, tmp_path / "k.pdf", FAST)
    assert [g.pattern for g in result.unused] == ["/meta/z"]


def cve_variant(cve_data: dict[str, Any], change: Callable[[dict[str, Any]], None]) -> str:
    data = json.loads(json.dumps(cve_data))
    change(data)
    return json.dumps(data)


def test_the_cve_report_prints_only_what_the_data_says(
    cve_data: dict[str, Any], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    def change(data: dict[str, Any]) -> None:
        data["report"].pop("tlp", None)
        data["report"].pop("prepared_by", None)
        data["findings"][0].pop("kev", None)
        data["findings"][1].pop("affected", None)
        data["findings"][2]["severity"] = "Unknown"
        data["findings"][3]["rank"] = 0

    data = write_json(cve_variant(cve_data, change))
    result = render_report("cve-report", data, tmp_path / "facts.pdf", FAST)
    text = " ".join(pdf_texts(result.output))
    assert "TLP:" not in text  # no sharing level is claimed
    assert "Prepared by" not in text and "PREPARED BY" not in text
    assert "Not stated" in text  # KEV listing for the first finding
    assert "The data lists no affected products." in text
    assert "?1" in text and "OTHER" in text.upper()
    assert any(i.pointer == "/findings/2/severity" for i in result.data_issues)


def test_the_cve_report_prints_with_no_findings(
    cve_data: dict[str, Any], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    data = write_json(cve_variant(cve_data, lambda d: d.update(findings=[])))
    result = render_report("cve-report", data, tmp_path / "none.pdf", FAST)
    text = " ".join(pdf_texts(result.output))
    assert "No findings in this report." in text
    assert "n/a" in text
    assert result.data_issues == []


def test_every_column_of_the_invoice_adds_up(
    write_json: Callable[..., Path], tmp_path: Path
) -> None:
    invoice = json.loads(INVOICE_EXAMPLE.read_text(encoding="utf-8"))
    invoice["items"] = [
        {"description": f"Item {n}", "quantity": 1, "unit_price": 0.125} for n in range(3)
    ]
    invoice.pop("discount", None)
    invoice["tax"] = {"label": "VAT", "rate": 0.0725}
    result = render_report("invoice", write_json(invoice), tmp_path / "inv.pdf", FAST)
    text = pdf_texts(result.output)[0]
    # Each line 0.125 rounds half up to 0.13; the subtotal is the printed lines, 0.39; tax
    # 0.39 x 7.25% = 0.028275 rounds to 0.03; the total is 0.42.
    assert text.count("0.13") == 3
    assert "0.125" in text  # the unit price as given, never rounded
    assert "Subtotal 0.39" in " ".join(text.split())
    assert "VAT 7.25%" in text
    assert "0.03" in text
    assert "0.42 INR" in text


def test_a_calculation_printed_as_written_names_its_page_and_never_stops(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    page = (
        "<!doctype html><html><body><h1>{{ name }}</h1>"
        "<h2 style='break-before: page'>Pay</h2><p>Next year: {{ salary + 1000 }}</p>"
        "{% for row in rows %}<p>{{ row.hours * 2 }}</p>{% endfor %}</body></html>"
    )
    root = make_bundle({"template.html": page, "schema.json": json.dumps(EMPLOYEE_SCHEMA)})
    data = write_json(
        {"name": "Asha", "salary": "fifty thousand", "rows": [{"hours": "3"}, {"hours": "4"}]}
    )
    result = render_report(root, data, tmp_path / "w.pdf", FAST)
    texts = pdf_texts(result.output)
    assert "Next year: fifty thousand + 1000" in texts[1]
    first, rows = result.unresolved
    assert (first.expression, first.output, first.pages) == (
        "salary + 1000",
        "fifty thousand + 1000",
        (2,),
    )
    assert first.pointers == ("/salary",)
    assert (rows.expression, rows.count, rows.pages) == ("row.hours * 2", 2, (2,))
    # The schema flags the salary, and the calculation shows where that text landed.
    salary = next(i for i in result.data_issues if i.pointer == "/salary")
    assert salary.pages == (2,)
