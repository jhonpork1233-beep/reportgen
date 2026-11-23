"""The template sandbox: hostile templates fail cleanly, data is never code."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from reportgen.bundle import resolve_bundle
from reportgen.errors import ExitCode, TemplateError
from reportgen.limits import Limits
from reportgen.sanitize import clean_html
from reportgen.templating import (
    PageNumbers,
    RenderedPage,
    css_string,
    format_date,
    format_percent,
    render_html,
    render_page,
)
from reportgen.tracking import DEFAULT_MARKS, FlagState, mark_flagged, place_flags


@pytest.fixture
def render(make_bundle: Callable[..., Path]) -> Callable[..., str]:
    def go(
        source: str,
        data: Any = None,
        *,
        files: dict[str, str] | None = None,
        limits: Limits | None = None,
        pages: PageNumbers | None = None,
        missing: list[str] | None = None,
    ) -> str:
        root = make_bundle({"template.html": source, **(files or {})})
        return render_html(
            resolve_bundle(root),
            {} if data is None else data,
            page_numbers=pages or PageNumbers(None, 3),
            limits=limits or Limits(),
            missing=missing,
        )

    return go


@pytest.fixture
def page(make_bundle: Callable[..., Path]) -> Callable[..., RenderedPage]:
    """Render like the worker does: flagged values marked, then turned into spans."""

    def go(source: str, data: Any, flags: int) -> RenderedPage:
        root = make_bundle({"template.html": source})
        return render_page(
            resolve_bundle(root),
            data,
            page_numbers=PageNumbers(None, 3),
            limits=Limits(),
            flag_count=flags,
        )

    return go


def test_data_is_never_evaluated(render: Callable[..., str]) -> None:
    out = render("<p>{{ v }}</p>", {"v": "{{ 7*7 }} {% raw %}<script>x</script>"})
    assert "49" not in out
    assert "{{ 7*7 }}" in out
    assert "&lt;script&gt;" in out


@pytest.mark.parametrize(
    "payload",
    [
        "{{ ''.__class__.__mro__[1].__subclasses__() }}",
        "{{ cycler.__init__.__globals__ }}",
        "{{ '{0.__init__.__globals__}'|attr('format')(cycler) }}",  # CVE-2025-27516
        "{{ data.update({'x': 1}) }}",
    ],
)
def test_sandbox_escapes_are_blocked(render: Callable[..., str], payload: str) -> None:
    with pytest.raises(TemplateError) as caught:
        render(payload, {"x": 0})
    assert caught.value.exit_code == ExitCode.TEMPLATE


def test_format_cannot_reach_python_internals(render: Callable[..., str]) -> None:
    with pytest.raises(TemplateError, match="sandbox forbids"):
        render("{{ '{0.__class__}'.format(1) }}")


def test_json_keys_win_over_dict_methods(render: Callable[..., str]) -> None:
    out = render("{% for x in d.items %}[{{ x }}]{% endfor %}", {"d": {"items": [1, 2]}})
    assert out == "[1][2]"


def test_optional_sections_are_quiet_but_typos_are_loud(render: Callable[..., str]) -> None:
    quiet = render(
        "{% if f.workaround %}W{% endif %}{% for r in f.refs %}{{ r }}{% endfor %}ok", {"f": {}}
    )
    assert quiet == "ok"
    with pytest.raises(TemplateError) as caught:
        render("line one\n{{ f.refrences }}", {"f": {"references": []}})
    assert "refrences" in caught.value.message
    assert "line 2" in (caught.value.where or "")


def test_null_prints_as_nothing(render: Callable[..., str]) -> None:
    assert render("[{{ x }}]", {"x": None}) == "[]"


@pytest.mark.parametrize(
    "source",
    ["{{ 'a' * 100000000 }}", "{{ [1] * 5000000 }}", "{{ 2 ** 100000 }}", "{{ lipsum() }}"],
)
def test_resource_bombs_are_refused(render: Callable[..., str], source: str) -> None:
    with pytest.raises(TemplateError):
        render(source)


def test_output_size_is_capped(render: Callable[..., str]) -> None:
    with pytest.raises(TemplateError, match="produced more than"):
        render(
            "{% for i in range(100000) %}0123456789{% endfor %}",
            limits=Limits(max_html_chars=50_000),
        )


@pytest.mark.parametrize(
    "source",
    [
        "{% include '../outside.html' %}",
        "{% include 'C:/Windows/win.ini' %}",
        "{% include '/etc/passwd' %}",
        "{% extends 'missing.html' %}",
    ],
)
def test_includes_stay_inside_the_bundle(render: Callable[..., str], source: str) -> None:
    with pytest.raises(TemplateError):
        render(source)


def test_includes_inside_the_bundle_work(render: Callable[..., str]) -> None:
    out = render("{% include 'parts/head.html' %}", files={"parts/head.html": "HEAD"})
    assert out == "HEAD"


def test_page_numbers_placeholder_then_real() -> None:
    first = PageNumbers(None, 3)
    assert first("summary") == "000"
    second = PageNumbers({"summary": 7}, 3)
    assert second("summary") == "7"
    assert second("unknown") == "?"
    assert second.missing == ["unknown"]


def test_page_of_takes_any_id_and_it_cannot_become_markup(render: Callable[..., str]) -> None:
    from reportgen.worker import _with_anchor_links  # noqa: PLC0415

    assert render("{{ page_of('x\" onclick=\"y') }}") == "000"  # only the number prints
    links = _with_anchor_links("<body></body>", ['x" onclick="y', "Finding 1", "ВЕБ-01"])
    assert 'href="#x%22%20onclick%3D%22y"' in links
    assert ' onclick="' not in links
    assert 'href="#Finding%201"' in links
    assert 'href="#%D0%92%D0%95%D0%91-01"' in links


def test_css_string_cannot_break_out() -> None:
    value = 'Q"; } body { display: none } </style><script>'
    escaped = str(css_string(value))
    assert escaped.startswith('"') and escaped.endswith('"')
    inner = escaped[1:-1]
    assert '"' not in inner
    assert "<" not in inner
    assert "}" not in inner
    assert str(css_string("A / B")) == '"A \\00002F  B"'


@pytest.mark.parametrize(
    ("value", "decimals", "expected"),
    [
        (0.99999, 1, ">99.9"),
        (1, 1, "100.0"),
        (0.5, 1, "50.0"),
        (0.00001, 1, "<0.1"),
        (0, 1, "0.0"),
        (0.1234, 2, "12.34"),
        ("n/a", 1, "n/a"),
    ],
)
def test_percent_never_rounds_to_a_false_extreme(value: Any, decimals: int, expected: str) -> None:
    assert format_percent(value, decimals) == expected


def test_date_filter() -> None:
    assert format_date("2026-11-19T04:34:08Z") == "19 November 2026"
    assert format_date("2026-11-19", "%d %b %Y") == "19 Nov 2026"
    assert format_date("not a date") == "not a date"


def test_safe_html_strips_scripts_and_unsafe_links() -> None:
    cleaned = str(
        clean_html(
            '<p onclick="x()">Hi<script>alert(1)</script> <a href="javascript:alert(1)">a</a>'
            ' <a href="https://example.org">b</a></p>'
        )
    )
    assert "script" not in cleaned
    assert "onclick" not in cleaned
    assert "javascript:" not in cleaned
    assert 'href="https://example.org"' in cleaned


def test_toc_pages_records_lookups_then_gives_numbers(render: Callable[..., str]) -> None:
    source = "{{ toc_pages.get('a', 'PENDING') }} {{ 'b' in toc_pages }}"
    first = PageNumbers(None, 3)
    assert render(source, pages=first) == "PENDING false"
    assert first.requested == ["a", "b"]
    second = PageNumbers({"a": 4, "b": 9}, 3)
    assert render(source, pages=second) == "4 true"


def test_mustache_templates_get_a_clear_explanation(render: Callable[..., str]) -> None:
    with pytest.raises(TemplateError) as caught:
        render("{{#findings}}<p>{{id}}</p>{{/findings}}")
    assert "Mustache or Handlebars" in (caught.value.hint or "")


def test_flagged_values_become_spans_only_in_running_text(
    page: Callable[..., RenderedPage],
) -> None:
    data, order = mark_flagged(
        {"pay": {"salary": -5000}, "team": "Green"}, ["/pay/salary", "/team"]
    )
    assert order == ["/pay/salary", "/team"]
    source = (
        "<title>{{ team }}</title><style>/* {{ team }} */</style><!-- {{ team }} -->"
        "<p class='{{ team }}'>Team {{ team }}</p><p>{{ pay.salary | number(0) }}</p>"
    )
    rendered = page(source, data, len(order))
    assert rendered.html == (
        "<title>Green</title><style>/* Green */</style><!-- Green -->"
        "<p class='Green'>Team <span id=\"reportgen-flag-0\">Green</span></p>"
        '<p><span id="reportgen-flag-1">-5,000</span></p>'
    )
    assert rendered.flag_ids == {"reportgen-flag-0": 1, "reportgen-flag-1": 0}


# Text that looks exactly like reportgen's own markers: the start mark, a tag number that
# does not exist, the middle mark, some text and the end mark.
LOOKALIKE = f"{DEFAULT_MARKS[0]}7{DEFAULT_MARKS[1]}fake{DEFAULT_MARKS[2]} and {DEFAULT_MARKS[2]}"


def test_marker_characters_in_the_data_print_as_given(page: Callable[..., RenderedPage]) -> None:
    data, order = mark_flagged({"note": LOOKALIKE, "salary": -5}, ["/salary"])
    rendered = page("<p>{{ note }}</p><p>{{ salary }}</p>", data, len(order))
    assert rendered.html == f'<p>{LOOKALIKE}</p><p><span id="reportgen-flag-0">-5</span></p>'
    assert rendered.flag_ids == {"reportgen-flag-0": 0}  # only the real flagged value

    unflagged = page("<p>{{ note }}</p>", {"note": LOOKALIKE}, 0)  # no schema: no markers at all
    assert unflagged.html == f"<p>{LOOKALIKE}</p>"
    assert unflagged.flag_ids == {}


def test_marker_characters_in_the_template_print_as_given(
    page: Callable[..., RenderedPage],
) -> None:
    data, order = mark_flagged({"salary": -5}, ["/salary"])
    rendered = page(f"<p>{LOOKALIKE}</p><p>{{{{ salary }}}}</p>", data, len(order))
    assert rendered.html == f'<p>{LOOKALIKE}</p><p><span id="reportgen-flag-0">-5</span></p>'


def test_placing_flags_keeps_anything_that_is_not_a_real_marker() -> None:
    state = FlagState(DEFAULT_MARKS, printed=1)
    assert place_flags(f"<p>{LOOKALIKE}</p>", state, 1) == (f"<p>{LOOKALIKE}</p>", {})


def test_marking_copies_only_the_paths_it_changes() -> None:
    original = {"a": {"b": 1, "c": [2, 3]}, "d": {"e": 4}}
    marked, order = mark_flagged(original, ["/a/c/1", "/missing", "/a"])
    assert order == ["/a/c/1"]  # a missing path and a whole object cannot be tagged
    assert original == {"a": {"b": 1, "c": [2, 3]}, "d": {"e": 4}}  # untouched
    assert marked["d"] is original["d"]  # untouched branches are shared, not copied
    assert marked["a"]["c"][1] == 3


def test_missing_values_print_blank_while_collecting(render: Callable[..., str]) -> None:
    with pytest.raises(TemplateError, match="does not have"):
        render("<p>{{ nope }}</p>")
    missing: list[str] = []
    out = render("<p>{{ here }}</p>\n<p>[{{ nope }}]</p>", {"here": "yes"}, missing=missing)
    assert out == "<p>yes</p>\n<p>[]</p>"
    assert missing == ['"nope" (template.html line 2)']
