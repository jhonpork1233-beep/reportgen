"""Checks on the printed PDF that catch template layout bugs before a reader does.

Empty pages. A blank page is the classic print bug: an element exactly one page tall, or
a margin that spills a few millimetres past the page, followed by a forced page break.
Chromium prints the empty page silently; reportgen warns with the page number instead.

Running headers and footers sit in bands at the top and bottom of the page, so text there
does not make a page count as filled, but only when it is a running header: the same text
(digits aside, so "Page 3 of 9" matches "Page 4 of 9") at the same height on another page,
or a page number alone. Text in a band that no other page repeats is content, so a one
page report whose only line sits near the top is not called empty. Chromium does not mark
running headers in the PDF, so this is a rule of thumb, not a certainty. A page also
counts as filled by an image, or by drawings that cover a good share of it; a strip of a
cover's background that spilled over, a table's bottom border or a rule are leftovers,
not content.

Clipped text. Chromium cuts off whatever runs past the edge of the page, such as a long
word or link with nowhere to break: the letters past the edge are not in the PDF at all.
The letter that straddles the edge is kept, so a text line that crosses the page's edge
is the sign. A cut that falls exactly between two letters leaves no sign, and text hidden
inside a box with overflow: hidden never reaches the PDF, so neither can be detected.
"""

from __future__ import annotations

import re

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

TOP_BAND = 0.10  # fraction of the page height kept for running headers
BOTTOM_BAND = 0.08  # and for footers
_VISUAL_TYPES = (
    pdfium_c.FPDF_PAGEOBJ_IMAGE,
    pdfium_c.FPDF_PAGEOBJ_PATH,
    pdfium_c.FPDF_PAGEOBJ_SHADING,
)
_MIN_SIZE = 1.5  # points; smaller marks are hairlines or dust, not content
_LEFTOVER_SHARE = 0.25  # drawings covering less of the body than this are leftovers
_EDGE_TOLERANCE = 0.5  # points a text line may reach past the page before it counts as cut
_DIGITS = re.compile(r"\d+")
# A page number alone, digits already replaced: "Page # of #", "# / #", "- # -", "#".
_PAGE_NUMBER = re.compile(r"(?i)\W*(page\s*)?#(\s*(of|/)\s*#)?\W*")

BandLine = tuple[str, str, int]  # band, text with digits replaced, height in 2 point steps


def blank_pages(pdf: bytes) -> list[int]:
    """Page numbers (from 1) with nothing in the body region: empty or nearly empty pages."""
    document = pdfium.PdfDocument(pdf)
    try:
        empty = [index for index in range(len(document)) if _page_body_is_empty(document, index)]
        if not empty:
            return []
        lines = [_band_lines(document, index) for index in range(len(document))]
    finally:
        document.close()
    blank = []
    for index in empty:
        elsewhere = set().union(*(lines[i] for i in range(len(lines)) if i != index))
        own = {line for line in lines[index] if not _PAGE_NUMBER.fullmatch(line[1])}
        if own <= elsewhere:  # nothing but running headers, footers and page numbers
            blank.append(index + 1)
    return blank


def clipped_text(pdf: bytes) -> list[tuple[int, str, str]]:
    """(page from 1, edge, the text) for each page edge that text is cut off at."""
    document = pdfium.PdfDocument(pdf)
    found: list[tuple[int, str, str]] = []
    try:
        for index in range(len(document)):
            page = document[index]
            width, height = (float(size) for size in page.get_size())
            text_page = page.get_textpage()
            try:
                edges: dict[str, str] = {}
                for rect in range(text_page.count_rects()):
                    left, bottom, right, top = text_page.get_rect(rect)
                    for edge, crossed in (
                        ("right", right > width + _EDGE_TOLERANCE),
                        ("left", left < -_EDGE_TOLERANCE),
                        ("bottom", bottom < -_EDGE_TOLERANCE),
                        ("top", top > height + _EDGE_TOLERANCE),
                    ):
                        if crossed and edge not in edges:
                            text = text_page.get_text_bounded(left, bottom, right, top)
                            edges[edge] = " ".join(text.split())
                found.extend((index + 1, edge, text) for edge, text in edges.items())
            finally:
                text_page.close()
                page.close()
    finally:
        document.close()
    return found


def _page_body_is_empty(document: pdfium.PdfDocument, index: int) -> bool:
    page = document[index]
    try:
        return _body_is_empty(page)
    finally:
        page.close()


def _band_lines(document: pdfium.PdfDocument, index: int) -> set[BandLine]:
    """The text lines in the header and footer bands of a page."""
    page = document[index]
    _width, height = (float(size) for size in page.get_size())
    bottom_limit, top_limit = height * BOTTOM_BAND, height * (1 - TOP_BAND)
    text_page = page.get_textpage()
    lines: set[BandLine] = set()
    try:
        for rect in range(text_page.count_rects()):
            left, bottom, right, top = text_page.get_rect(rect)
            if bottom >= top_limit:
                band = "top"
            elif top <= bottom_limit:
                band = "bottom"
            else:
                continue
            text = " ".join(text_page.get_text_bounded(left, bottom, right, top).split())
            if text:
                lines.add((band, _DIGITS.sub("#", text), round(bottom / 2)))
    finally:
        text_page.close()
        page.close()
    return lines


def _body_is_empty(page: pdfium.PdfPage) -> bool:
    width, height = (float(size) for size in page.get_size())
    bottom, top = height * BOTTOM_BAND, height * (1 - TOP_BAND)
    text_page = page.get_textpage()
    try:
        if text_page.get_text_bounded(left=0, bottom=bottom, right=width, top=top).strip():
            return False
    finally:
        text_page.close()
    drawn = 0.0
    for obj in page.get_objects(filter=_VISUAL_TYPES, max_depth=3):
        left, low, right, high = obj.get_bounds()
        tall = min(high, top) - max(low, bottom)
        wide = min(right, width) - max(left, 0.0)
        if tall <= _MIN_SIZE or wide <= _MIN_SIZE:
            continue
        if obj.type == pdfium_c.FPDF_PAGEOBJ_IMAGE:
            return False
        drawn += tall * wide
    return drawn < _LEFTOVER_SHARE * width * (top - bottom)
