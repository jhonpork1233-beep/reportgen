"""The PDF shows only what the data says, and the unused list is what the template never read.

A calculation the data cannot answer, such as arithmetic on text, is printed as written,
fifty thousand + 1000, with a note naming the value and the template line, instead of a
value nobody wrote. A condition or a loop the data cannot answer stops the render with a
clear error. The read log behind DATA_unusedvalue.md records the template's actual lookups,
so a value is never called used because an equal value was printed elsewhere.
"""

from __future__ import annotations

import html
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from reportgen.bundle import resolve_bundle
from reportgen.console import pages_text as _pages
from reportgen.errors import ExitCode, TemplateError
from reportgen.jsonload import parse_json_text
from reportgen.limits import Limits
from reportgen.lint import lint_template
from reportgen.templating import (
    PageNumbers,
    ReportEnvironment,
    check_syntax,
    render_html,
    reserved_key_warnings,
)
from reportgen.tracking import ReadLog, Unresolved, mark_flagged, pointer_of, track_lists
from reportgen.usage import find_unused, unused_markdown


@pytest.fixture
def render(make_bundle: Callable[..., Path]) -> Callable[[str, Any], str]:
    """Render the way the pipeline does: lists tracked, missing values collected."""

    def go(source: str, data: Any) -> str:
        root = make_bundle({"template.html": source})
        return render_html(
            resolve_bundle(root),
            track_lists(data),
            page_numbers=PageNumbers(None, 3),
            limits=Limits(),
            missing=[],
        )

    return go


@pytest.fixture
def noted(make_bundle: Callable[..., Path]) -> Callable[[str, Any], tuple[str, list[Unresolved]]]:
    """Render and return the calculations printed as written, as the pipeline collects them."""

    def go(source: str, data: Any) -> tuple[str, list[Unresolved]]:
        root = make_bundle({"template.html": source})
        notes: list[Unresolved | None] = []
        out = render_html(
            resolve_bundle(root),
            track_lists(data),
            page_numbers=PageNumbers(None, 3),
            limits=Limits(),
            missing=[],
            unresolved=notes,
        )
        return out, [n for n in notes if n is not None]

    return go


@pytest.fixture
def unused(make_bundle: Callable[..., Path]) -> Callable[[str, Any], list[str]]:
    """The pointers of the values a template never read."""

    def go(source: str, data: Any) -> list[str]:
        root = make_bundle({"template.html": source})
        tracked, log = track_lists(data), ReadLog()
        render_html(
            resolve_bundle(root),
            tracked,
            page_numbers=PageNumbers(None, 3),
            limits=Limits(),
            missing=[],
            reads=log,
        )
        return find_unused(tracked, log)[0]

    return go


@pytest.mark.parametrize(
    ("source", "raw", "printed", "issue"),
    [
        (
            "{{ salary + 1000 }}",
            '{"salary": "fifty thousand"}',
            "fifty thousand + 1000",
            '"fifty thousand" is text',
        ),
        ("{{ salary + 1000 }}", '{"salary": "50000"}', "50000 + 1000", '"50000" is text'),
        (
            "{{ a + b }}",
            '{"a": "50000", "b": "1000"}',
            "50000 + 1000",
            'glue them into "500001000"',
        ),
        ("{{ salary * 12 }}", '{"salary": "5000"}', "5000 * 12", "would repeat it 12 times"),
        ("{{ 2 * team }}", '{"team": ["Ada"]}', '2 * ["Ada"]', "would repeat it 2 times"),
        ("{{ salary - 1 }}", '{"salary": "5000"}', "5000 - 1", '"5000" is text'),
        ("{{ total / count }}", '{"total": 10, "count": 0}', "10 / 0", "divided by zero"),
        ("{{ salary + 1000 }}", "{}", "salary + 1000", "salary is not in the data"),
        ("{{ pay.salary + 1000 }}", '{"pay": {}}', "pay.salary + 1000", "pay.salary is not in"),
        ("{{ salary + 1 }}", '{"salary": null}', "null + 1", "salary is null"),
        ("{{ active + 1 }}", '{"active": true}', "true + 1", "true or false"),
        ("{{ (salary + 1000) * 12 }}", '{"salary": "x"}', "(x + 1000) * 12", '"x" is text'),
        ("{{ price + 1 }}", '{"price": 1.50}', "2.5", None),  # real numbers are worked out
        ("{{ salary | int }}", '{"salary": "abc"}', "abc", '"abc" is text'),
        ("{{ salary | float }}", '{"salary": "abc"}', "abc", '"abc" is text'),
        ("{{ salary | int }}", '{"salary": null}', "null", "The value is null"),
        ("{{ salary | decimal }}", '{"salary": "abc"}', "abc", '"abc" is text'),
        ("{{ flag | decimal }}", '{"flag": true}', "true", "true or false"),
        ("{{ a | round(2, 'half_up') }}", '{"a": "2.5"}', "2.5", '"2.5" is text'),
    ],
)
def test_a_calculation_the_data_cannot_answer_is_printed_as_written(
    noted: Callable[[str, Any], tuple[str, list[Unresolved]]],
    source: str,
    raw: str,
    printed: str,
    issue: str | None,
) -> None:
    out, notes = noted("<p>Pay</p>\n" + source, from_file(raw))
    assert html.unescape(out) == "<p>Pay</p>\n" + printed
    if issue is None:
        assert notes == []
        return
    assert len(notes) == 1
    note = notes[0]
    assert note.output == printed
    assert issue in note.issue
    assert (note.where or "").startswith("template.html line 2: ")
    assert note.fix
    for internal in ("Flagged", "Tracked", "StrictOnPrint", "AsWritten", "object is not"):
        assert internal not in note.issue + note.fix


@pytest.mark.parametrize(
    ("source", "raw", "words"),
    [
        (
            "{% if salary > 100000 %}High{% else %}Standard{% endif %}",
            '{"salary": "unknown"}',
            "compares text with a number using >",
        ),
        ("{% for x in count %}{{ x }}{% endfor %}", '{"count": 5}', "loops over a number"),
        ("{% for x in items %}{{ x }}{% endfor %}", '{"items": null}', "loops over null"),
        ("{% for x in flag %}{{ x }}{% endfor %}", '{"flag": true}', "loops over true or false"),
    ],
)
def test_a_decision_the_data_cannot_answer_stops_the_render(
    render: Callable[[str, Any], str], source: str, raw: str, words: str
) -> None:
    """Either branch of an if, or skipping a loop, would print what the data does not say."""
    with pytest.raises(TemplateError) as caught:
        render("<p>Pay</p>\n" + source, from_file(raw))
    error = caught.value
    assert error.exit_code == ExitCode.TEMPLATE
    assert words in error.message
    assert (error.where or "").startswith("template.html line 2: ")
    assert "No PDF was written" in (error.hint or "")
    for internal in ("Flagged", "Tracked", "StrictOnPrint", "object is not"):
        assert internal not in error.message


def test_loops_over_objects_and_text_still_work(render: Callable[[str, Any], str]) -> None:
    data = {"team": {"lead": "Ada", "size": 3}, "word": "abc"}
    source = "{% for k, v in team.items() %}{{ k }}={{ v }};{% endfor %}{% for c in word %}[{{ c }}]{% endfor %}"
    assert render(source, data) == "lead=Ada;size=3;[a][b][c]"


def test_text_written_in_the_template_joins_and_numbers_from_the_data_do_not(
    noted: Callable[[str, Any], tuple[str, list[Unresolved]]],
) -> None:
    data = {"first": "Ada", "last": "Lovelace", "a": "50000", "b": "1000"}
    out, notes = noted(
        '{{ "Ada" + " Lovelace" }}|{{ first + " " + last }}|{{ "50000" + "1000" }}|{{ a + b }}',
        data,
    )
    assert out == "Ada Lovelace|Ada Lovelace|500001000|50000 + 1000"
    assert [n.expression for n in notes] == ["a + b"]


def test_a_flagged_value_inside_a_calculation_is_traced(
    noted: Callable[[str, Any], tuple[str, list[Unresolved]]],
) -> None:
    data, _ = mark_flagged({"pay": {"salary": "fifty thousand"}}, ["/pay/salary"])
    out, notes = noted("{{ pay.salary * 12 }}", data)
    assert out == "fifty thousand * 12"
    assert notes[0].pointers == ("/pay/salary",)
    assert notes[0].expression == "pay.salary * 12"


def test_an_exact_decimal_and_an_ordinary_number_are_worked_out_exactly(
    render: Callable[[str, Any], str],
) -> None:
    assert render("{{ (a | decimal) * b }}", from_file('{"a": 10.25, "b": 0.18}')) == "1.8450"


@pytest.mark.parametrize(
    ("source", "data", "expected"),
    [
        ("{{ price * qty }}", {"price": 2.5, "qty": 4}, "10.0"),
        ("{{ '-' * 3 }}", {}, "---"),  # repeating the template's own text invents nothing
        ("{{ '★' * stars }}", {"stars": 2}, "★★"),
        ("{{ 3 * '=' }}", {}, "==="),
        ("{{ first + ' ' + last }}", {"first": "Ada", "last": "Lovelace"}, "Ada Lovelace"),
        ("{{ a ~ b }}", {"a": "10", "b": "2"}, "102"),  # ~ joins text on purpose
        ("{{ salary | int(0) }}", {"salary": "abc"}, "0"),  # a fallback given on purpose
        ("{{ salary | int }}", {"salary": "42"}, "42"),
        ("{{ salary | float }}", {"salary": "2.5"}, "2.5"),
        ("{{ (codes + [code]) | join(',') }}", {"codes": ["a"], "code": "b"}, "a,b"),
    ],
)
def test_real_arithmetic_and_deliberate_conversions_still_work(
    render: Callable[[str, Any], str], source: str, data: Any, expected: str
) -> None:
    assert render(source, data) == expected


def test_repeating_template_text_is_still_capped(render: Callable[[str, Any], str]) -> None:
    with pytest.raises(TemplateError, match="sandbox forbids"):
        render("{{ '-' * count }}", {"count": 10**9})


def test_a_value_is_used_only_if_the_template_read_it(
    unused: Callable[[str, Any], list[str]],
) -> None:
    # The same text twice: printing name must not make secret look used.
    assert unused("<p>{{ name }}</p>", {"name": "Ada", "secret": "Ada"}) == ["/secret"]
    assert unused("{% if active %}on{% endif %}", {"active": True, "x": 1}) == ["/x"]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("{% if show %}{{ x }}{% endif %}", ["/items", "/title", "/x"]),  # never ran
        ("{% if not show %}{{ x }}{% endif %}", ["/items", "/title"]),
        ("{% for i in items %}{{ title }}{% endfor %}", ["/show", "/x"]),
        ("{% macro m() %}{{ title }}{% endmacro %}{{ m() }}", ["/items", "/show", "/x"]),
        ("{% set t = title %}{{ t }}", ["/items", "/show", "/x"]),
        ("{% if show is defined %}{{ x }}{% endif %}", ["/items", "/title"]),
    ],
)
def test_a_name_counts_only_where_the_template_really_uses_it(
    unused: Callable[[str, Any], list[str]], source: str, expected: list[str]
) -> None:
    data = {"show": False, "x": 1, "items": [1], "title": "T"}
    assert sorted(unused(source, data)) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("{{ tags | length }}", ["/tags"]),  # counting a list reads none of its items
        ("{% if tags %}some{% endif %}", ["/tags"]),
        ("{% for t in tags %}{{ t }}{% endfor %}", []),
        ("{{ tags | join(', ') }}", []),
        ("{{ tags | first }}", ["/tags/1", "/tags/2"]),
        ("{{ tags | last }}", ["/tags/0", "/tags/1"]),
        ("{{ tags[1] }}", ["/tags/0", "/tags/2"]),
        ("{{ tags[1:] | join(',') }}", ["/tags/0"]),
        ("{% for t in tags | reverse %}{{ t }}{% endfor %}", []),
        ("{% if 'go' in tags %}yes{% endif %}", []),
        ("{{ (tags + ['x']) | join(',') }}", []),
        ("{{ tags }}", []),
    ],
)
def test_lists_record_which_items_were_read(
    unused: Callable[[str, Any], list[str]], source: str, expected: list[str]
) -> None:
    assert unused(source, {"tags": ["go", "rust", "zig"]}) == expected


def test_fields_inside_list_items_are_tracked_one_by_one(
    unused: Callable[[str, Any], list[str]],
) -> None:
    data = {"people": [{"name": "A", "age": 1}, {"name": "B", "age": 2}]}
    source = "{% for p in people %}{{ p.name }}{% endfor %}"
    assert unused(source, data) == ["/people/0/age", "/people/1/age"]


def test_names_the_template_sets_itself_are_not_read_from_the_data(
    make_bundle: Callable[..., Path],
) -> None:
    root = make_bundle(
        {
            "template.html": (
                "{% set ns = namespace(codes=[]) %}{% for f in findings %}"
                "{% if f.bad %}{% set code = 'B' %}{% else %}{% set code = 'G' %}{% endif %}"
                "{% set ns.codes = ns.codes + [code] %}{% endfor %}{{ title }}"
            )
        }
    )
    assert check_syntax(resolve_bundle(root)) == {"findings", "title"}
    report = lint_template("cve-report")
    assert report.ok
    assert not [w for w in report.warnings if '"code"' in w]


def test_the_pdf_location_says_why_a_value_has_no_page() -> None:
    assert _pages((2,)) == "page 2"
    assert _pages((2, 5)) == "pages 2 and 5"
    assert _pages((), used=False).startswith("not printed (the template does not use")
    assert _pages((), used=True) == "page unknown (reportgen could not follow this value to a page)"


def from_file(raw: str) -> Any:
    """Data as the loader reads it from a file, numbers keeping their spelling."""
    return parse_json_text(raw, Limits())


def test_numbers_print_as_the_file_writes_them(render: Callable[[str, Any], str]) -> None:
    data = from_file('{"a": 1.50, "b": 1e3, "c": 0.000001, "d": 3.14159265358979323846}')
    assert (
        render("{{ a }} {{ b }} {{ c }} {{ d }}", data)
        == "1.50 1e3 0.000001 3.14159265358979323846"
    )
    assert render("{{ a * 2 }} {{ a | number(2) }} {{ 'x' ~ a }}", data) == "3.0 1.50 x1.50"


def test_true_lists_and_objects_print_as_json(render: Callable[[str, Any], str]) -> None:
    data = from_file('{"t": true, "l": ["go", 1.50], "o": {"k": "v"}, "n": null}')
    printed = html.unescape(render("{{ t }} {{ l }} {{ o }} [{{ n }}]", data))
    assert printed == 'true ["go", 1.50] {"k": "v"} []'
    assert render("{{ 'x' ~ t ~ n }} {{ t | string }} {{ [t, 2, n] | join(',') }}", data) == (
        "xtrue true true,2,"
    )


def test_css_string_keeps_the_whole_text(render: Callable[[str, Any], str]) -> None:
    title = "T" * 400 + "END"
    assert render("{{ t | css_string }}", {"t": title}) == f'"{title}"'


def test_a_data_key_named_like_a_helper_is_explained_and_still_reachable(
    render: Callable[[str, Any], str],
) -> None:
    data = {"data": {"name": "Ada"}, "page_of": 3, "x": 1}
    warnings = reserved_key_warnings(data)
    assert len(warnings) == 2
    assert 'Write data["data"] to reach it' in warnings[0]
    assert render("{{ data['data'].name }} {{ data['page_of'] }}", data) == "Ada 3"


@pytest.mark.parametrize(
    ("source", "raw", "expected"),
    [
        ("{{ (a | decimal) * (b | decimal) }}", '{"a": 10.25, "b": 0.18}', "1.8450"),
        (
            "{{ ((a | decimal) * (b | decimal)) | round(2, 'half_up') }}",
            '{"a": 10.25, "b": 0.18}',
            "1.85",
        ),
        ("{{ a | round(2, 'half_up') }}", '{"a": 2.675}', "2.68"),
        ("{{ a | round(2) }}", '{"a": 2.675}', "2.67"),  # Jinja's own rounding is unchanged
        ("{{ a | round(0, 'half_up') }} {{ a | round }}", '{"a": 2.5}', "3.0 2.0"),
        ("{{ a | number(0) }}", '{"a": 2.5}', "2"),  # number() is unchanged too
        ("{{ a | decimal(0) }}", '{"a": "abc"}', "0"),
        ("{{ a | decimal }}", '{"a": "10.50"}', "10.50"),
        (
            "{{ a | number(2, exact=true) }} {{ b | number(2, exact=true) }}",
            '{"a": 1.239, "b": 5}',
            "1.239 5.00",
        ),
        ("{{ ((a | decimal) * 100) | number(0, exact=true) }}%", '{"a": 0.0725}', "7.25%"),
        ("{{ a | number(0, exact=true) }}", '{"a": 1234.5}', "1,234.5"),
    ],
)
def test_exact_decimals_and_rounding_asked_for_by_name(
    render: Callable[[str, Any], str], source: str, raw: str, expected: str
) -> None:
    assert render(source, from_file(raw)) == expected


def test_an_unknown_rounding_method_is_a_mistake_in_the_template(
    render: Callable[[str, Any], str],
) -> None:
    with pytest.raises(TemplateError, match='no method "sideways"'):
        render("{{ a | round(2, 'sideways') }}", from_file('{"a": 2.5}'))


def test_a_result_keeps_a_page_tag_only_when_one_flagged_value_went_in() -> None:
    data, _ = mark_flagged({"a": 2, "b": 3, "c": 4}, ["/a", "/b"])
    a, b, c = data["a"], data["b"], data["c"]
    env = ReportEnvironment()
    join = "".join
    assert pointer_of(env.call_binop(None, "*", a, c)) == "/a"  # salary * 12
    assert pointer_of(env.call_binop(None, "*", a, b)) is None  # salary * exchange_rate
    joined = env.join_parts(join, ("INR ", a))  # "INR " ~ salary
    assert (joined, pointer_of(joined)) == ("INR 2", "/a")
    assert pointer_of(env.join_parts(join, (a, b))) is None


def test_the_unused_list_says_when_it_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    from reportgen import usage  # noqa: PLC0415

    monkeypatch.setattr(usage, "MAX_LISTED", 3)
    data = track_lists({f"k{i}": i for i in range(10)})
    found, capped = find_unused(data, ReadLog())
    assert (len(found), capped) == (3, True)
    groups = usage.group_unused(data, found, lambda _p: None)
    report = unused_markdown(
        groups, pdf_name="a.pdf", data_name="a.json", template="t", capped=True
    )
    assert "never read at least 3 values" in report
    assert "The list stops after 3 values" in report


def test_safe_html_says_what_it_removed(make_bundle: Callable[..., Path]) -> None:
    root = make_bundle({"template.html": "{{ notes | safe_html }}"})
    notes: list[str] = []
    out = render_html(
        resolve_bundle(root),
        {"notes": "<b>ok</b><script>x()</script><a href='http://e.org'>link</a>"},
        page_numbers=PageNumbers(None, 3),
        limits=Limits(),
        missing=[],
        notes=notes,
    )
    assert "<script>" not in out and "<b>ok</b>" in out
    assert notes == [
        "safe_html removed <script>, a link starting http: from a value (template.html line 1)"
    ]
