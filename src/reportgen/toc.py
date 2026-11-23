"""Read back where things landed in a printed PDF, and find the headings to bookmark.

Chromium cannot number a contents page by itself: it does not support CSS target-counter().
But for every element that a link inside the document points to, it writes a named
destination into the PDF: the element's id and the page it starts on. Reading those
destinations tells reportgen the real page of every heading the contents page links to.

Chromium can also build bookmarks, but it joins words across line breaks and includes
every minor heading. reportgen builds them itself from the HTML headings instead: the
heading's text with its spacing intact (or its data-bookmark attribute), at the page the
PDF says it landed on.
"""

from __future__ import annotations

import io
import re
import urllib.parse
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser

import pikepdf

_SPACE = re.compile(r"\s+")


@dataclass
class PdfLayout:
    page_count: int
    anchors: dict[str, int] = field(default_factory=dict)  # element id -> page number from 1


@dataclass(frozen=True)
class Heading:
    level: int  # 1 for h1 ... 6 for h6
    anchor: str  # the element's id
    title: str


def read_layout(pdf: bytes) -> PdfLayout:
    with pikepdf.open(io.BytesIO(pdf)) as doc:
        index = {page.obj.objgen: number for number, page in enumerate(doc.pages, start=1)}
        layout = PdfLayout(page_count=len(doc.pages))
        root = doc.Root
        if "/Dests" in root:
            for name, destination in root.Dests.items():
                _record(layout, name, destination, index)
        if "/Names" in root and "/Dests" in root.Names:
            for name, destination in pikepdf.NameTree(root.Names.Dests).items():
                _record(layout, name, destination, index)
        return layout


def _record(
    layout: PdfLayout,
    name: str,
    destination: pikepdf.Object,
    index: dict[tuple[int, int], int],
) -> None:
    if isinstance(destination, pikepdf.Dictionary) and "/D" in destination:
        destination = destination.D
    if not isinstance(destination, pikepdf.Array) or len(destination) == 0:
        return
    page = destination[0]
    number = index.get(page.objgen) if page.is_indirect else None
    if number is not None:
        # Chromium writes each id percent encoded, as in a link: "Finding 1" as Finding%201.
        layout.anchors[urllib.parse.unquote(str(name).removeprefix("/"))] = number


def collect_headings(page_html: str, depth: int) -> list[Heading]:
    """Headings h1 to h{depth} that have an id, in document order."""
    return scan_page(page_html, depth)[0]


def scan_page(page_html: str, depth: int) -> tuple[list[Heading], Counter[str]]:
    """The headings to bookmark, and how many elements carry each id."""
    parser = _HeadingParser(depth)
    parser.feed(page_html)
    parser.close()
    return parser.headings, parser.ids


class _HeadingParser(HTMLParser):
    def __init__(self, depth: int) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = depth
        self.headings: list[Heading] = []
        self.ids: Counter[str] = Counter()
        self._open: tuple[int, str, str | None] | None = None  # level, id, data-bookmark
        self._parts: list[str] = []
        self._skip = 0  # inside <script> or <style>

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name == "id" and value:
                self.ids[value] += 1
        if tag in {"script", "style"}:
            self._skip += 1
            return
        level = int(tag[1]) if len(tag) == 2 and tag[0] == "h" and tag[1] in "123456" else 0
        if self._open is None and 1 <= level <= self.depth:
            found = dict(attrs)
            anchor = found.get("id")
            if anchor:
                self._open = (level, anchor, found.get("data-bookmark"))
                self._parts = []
        elif self._open is not None:
            self._parts.append(" ")  # a nested element starts a new word

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self._skip = max(0, self._skip - 1)
            return
        if self._open is not None and tag == f"h{self._open[0]}":
            level, anchor, explicit = self._open
            title = _SPACE.sub(" ", explicit or "".join(self._parts)).strip()
            if title:
                self.headings.append(Heading(level, anchor, title[:300]))
            self._open = None
        elif self._open is not None:
            self._parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self._open is not None and not self._skip:
            self._parts.append(data)


GENERATED_ID_PREFIX = "reportgen-heading-"


def ensure_heading_ids(page_html: str, depth: int) -> str:
    """Give every heading up to the bookmark depth an id, so its page can be found.

    Bookmarks need each heading's page, and Chromium only records pages for elements with
    an id. Headings that already have one keep it. Generated ids are numbered in document
    order, so they are identical on every print of the same template and data.
    """
    if depth <= 0:
        return page_html
    finder = _IdlessHeadings(depth)
    finder.feed(page_html)
    finder.close()
    if not finder.positions:
        return page_html
    line_starts = [0, *(m.end() for m in re.finditer("\n", page_html))]
    pieces: list[str] = []
    last = 0
    for number, (line, column, level) in enumerate(finder.positions, start=1):
        start = line_starts[line - 1] + column
        cut = start + 3  # just after "<hN"
        if page_html[start:cut].lower() != f"<h{level}":
            continue
        pieces += [page_html[last:cut], f' id="{GENERATED_ID_PREFIX}{number}"']
        last = cut
    pieces.append(page_html[last:])
    return "".join(pieces)


class _IdlessHeadings(HTMLParser):
    """Positions of heading start tags (h1 to h{depth}) that carry no id."""

    def __init__(self, depth: int) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = depth
        self.positions: list[tuple[int, int, int]] = []  # line, column, level
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._skip += 1
            return
        if self._skip or not (len(tag) == 2 and tag[0] == "h" and tag[1] in "123456"):
            return
        level = int(tag[1])
        if level <= self.depth and not any(name == "id" and value for name, value in attrs):
            line, column = self.getpos()
            self.positions.append((line, column, level))

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"}:
            self._skip = max(0, self._skip - 1)
