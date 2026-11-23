"""Heading discovery for bookmarks, and generated ids for headings that have none."""

from __future__ import annotations

from reportgen.toc import GENERATED_ID_PREFIX, collect_headings, ensure_heading_ids, scan_page


def test_headings_keep_their_spacing_and_bookmark_names() -> None:
    page = (
        '<h1 id="s">01<span>Executive</span> summary</h1>'
        '<h2 id="c1" data-bookmark="C1 CVE-2024-3400 Title">Title</h2>'
        "<script>var h1 = '<h1 id=\"fake\">x</h1>';</script>"
    )
    found = collect_headings(page, 2)
    assert [(h.level, h.anchor, h.title) for h in found] == [
        (1, "s", "01 Executive summary"),
        (2, "c1", "C1 CVE-2024-3400 Title"),
    ]


def test_ids_are_counted_for_duplicate_detection() -> None:
    _, ids = scan_page('<p id="a"></p><p id="a"></p><p id="b"></p>', 2)
    assert ids["a"] == 2
    assert ids["b"] == 1


def test_headings_without_ids_get_stable_ones() -> None:
    page = '<h1 class="x">Alpha</h1>\n<h2 id="keep">Beta</h2>\n<H2>Gamma</H2><h3>Deep</h3>'
    once = ensure_heading_ids(page, 2)
    assert once == ensure_heading_ids(page, 2)  # same ids on every print
    assert f'<h1 id="{GENERATED_ID_PREFIX}1" class="x">' in once
    assert '<h2 id="keep">' in once
    assert f'<H2 id="{GENERATED_ID_PREFIX}2">' in once
    assert "<h3>Deep</h3>" in once  # deeper than the bookmark depth
    assert ensure_heading_ids(page, 0) == page
