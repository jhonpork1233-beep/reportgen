"""Page numbers for templates that have none.

A template numbers its pages with CSS: counter(page) in an @page margin box, which
Chromium fills in while it prints. When neither the template nor any stylesheet it loads
uses counter(page), reportgen adds a small style of its own that prints "3 / 12" at the
bottom right of every page. The style goes before the template's own styles, so any page
settings the template has still win. --no-page-numbers turns this off.

Chromium does the counting, so the numbers are right however the report breaks, and they
stay right while contents numbers are filled in. After printing, reportgen reads the foot
of each page to check the numbers really fit: a page with no bottom margin, such as a
full bleed cover, has no room for one.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

import pypdfium2 as pdfium

from reportgen.bundle import inside

STYLE = (
    "<style data-reportgen-page-numbers>"
    "@page { margin-bottom: 14mm; "
    '@bottom-right { content: counter(page) " / " counter(pages); '
    "font: 8pt Arial, Helvetica, sans-serif; color: #555555; } }"
    "</style>"
)
_COUNTER = re.compile(r"counter\(\s*pages?\s*\)", re.IGNORECASE)
_HEAD = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
_HTML = re.compile(r"<html\b[^>]*>", re.IGNORECASE)
_DOCTYPE = re.compile(r"<!doctype\b[^>]*>", re.IGNORECASE)
_FOOT_MM = 40  # the band at the foot of each page searched for the number
_POINTS_PER_MM = 72 / 25.4
_SAME_LINE_POINTS = 2.0  # "/" reaches a little below the digits on the same line


def template_numbers_pages(page_html: str, root: Path, stylesheets: Iterable[str]) -> bool:
    """Does the template number its own pages, in the page or a stylesheet it loaded?

    stylesheets are the paths, inside the template folder, that Chromium asked for while
    printing, so a stylesheet pulled in by @import counts too.
    """
    if _COUNTER.search(page_html):
        return True
    for relative in dict.fromkeys(stylesheets):
        path = root / relative
        if path.suffix.lower() != ".css" or not inside(root, path):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if _COUNTER.search(text):
            return True
    return False


def add_page_numbers(page_html: str) -> str:
    """Put reportgen's page number style first in the head, before the template's styles."""
    for pattern in (_HEAD, _HTML, _DOCTYPE):
        found = pattern.search(page_html)
        if found:
            return page_html[: found.end()] + STYLE + page_html[found.end() :]
    return STYLE + page_html


def pages_without_numbers(pdf: bytes) -> list[int]:
    """Pages (from 1) that do not show "page / total" at the foot: no room for the number."""
    document = pdfium.PdfDocument(pdf)
    try:
        total = len(document)
        return [
            n + 1 for n in range(total) if _lowest_right_line(document, n) != f"{n + 1}/{total}"
        ]
    finally:
        document.close()


def _lowest_right_line(document: pdfium.PdfDocument, index: int) -> str:
    """The lowest line of text on the right half of a page, near its foot, without spaces.

    The added number sits in the bottom margin, below every line of the body, so it is that
    line. Only that line is read: PDF text readers split text in odd places, even inside a
    number ("1 / 10" can come back as 1, /, 1 and 0), so reading more would mix in the body.
    """
    page = document[index]
    text_page = page.get_textpage()
    try:
        width, _height = (float(size) for size in page.get_size())
        boxes = [text_page.get_rect(i) for i in range(text_page.count_rects())]
        right = [b for b in boxes if b[0] >= width / 2 and b[1] <= _FOOT_MM * _POINTS_PER_MM]
        if not right:
            return ""
        lowest = min(b[1] for b in right)
        line = [b for b in right if b[1] <= lowest + _SAME_LINE_POINTS]
        text = text_page.get_text_bounded(
            left=min(b[0] for b in line),
            bottom=lowest,
            right=max(b[2] for b in line),
            top=max(b[3] for b in line),
        )
    finally:
        text_page.close()
        page.close()
    return "".join(text.split())
