"""The rendering job: HTML from the template, then prints until page numbers settle.

It runs in its own process (see pipeline.py) so the parent can stop it, browser and all,
the moment it passes the time or memory limit. A hostile template cannot hang the tool.
The parent starts it as ``python -I -m reportgen.worker JOB.json RESULT.json``: plain JSON
in and out (no pickle), and isolated mode, so nothing in the current folder can be
imported in its place.

Contents numbering works in passes. The first print uses fixed-width placeholders for
every page_of() call. reportgen then reads the real page of each anchor from the PDF and
prints again with the numbers filled in. If filling them in moved anything (a longer
number pushing a heading to the next page), it prints once more, up to a limit.

The first print also shows which stylesheets the page loads. If neither they nor the page
number the pages, reportgen prints again with its own page numbers (see pagenumbers.py).
"""

from __future__ import annotations

import dataclasses
import html as html_lib
import json
import re
import sys
import time
import traceback
import urllib.parse
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from reportgen.browser import PrintSettings, ReportPrinter
from reportgen.bundle import PdfFields, TemplateBundle
from reportgen.errors import Issue, RenderError, ReportgenError
from reportgen.jsonload import parse_json_text
from reportgen.limits import Limits
from reportgen.pagenumbers import add_page_numbers, pages_without_numbers, template_numbers_pages
from reportgen.pdfpost import PdfMetadata, finish_pdf
from reportgen.quality import blank_pages, clipped_text
from reportgen.sourcemap import printable, unescape_token
from reportgen.templating import PageNumbers, RenderedPage, render_page
from reportgen.toc import Heading, PdfLayout, ensure_heading_ids, read_layout, scan_page
from reportgen.tracking import ReadLog, Unresolved, mark_flagged, track_lists
from reportgen.usage import find_unused

_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_PLACEHOLDER_WIDTH = 3


@dataclass(frozen=True)
class RenderJob:
    bundle: TemplateBundle
    data: Any
    output_tmp: str
    settings: PrintSettings
    limits: Limits
    strict: bool
    fixed_date: datetime | None = None
    flagged: tuple[str, ...] = ()  # JSON Pointers of values the schema flagged
    data_text: str | None = None  # the data file's text, so numbers keep their spelling
    page_numbers: bool = True  # add page numbers when the template has none
    reject_data: bool = False  # --strict and the data broke the schema: never print


@dataclass
class JobResult:
    pages: int
    passes: int
    warnings: list[str] = field(default_factory=list)
    blocked: list[tuple[str, str]] = field(default_factory=list)
    remote: list[str] = field(default_factory=list)
    sandbox: bool = True
    timings: dict[str, float] = field(default_factory=dict)
    flag_pages: dict[str, list[int]] = field(default_factory=dict)  # pointer -> pages
    unused: list[str] = field(default_factory=list)  # pointers the template never used
    unused_capped: bool = False  # the list stopped at usage.MAX_LISTED values
    unresolved: list[Unresolved] = field(default_factory=list)  # printed as written
    page_numbers: str = "template"  # "template", "added" by reportgen, or "off"
    numbers_missing: list[int] = field(default_factory=list)  # added, but no room on these
    rejected: bool = False  # --strict found problems in the data: nothing was printed
    missing: list[str] = field(default_factory=list)  # with rejected: values the data lacks


def run_render_job(job: RenderJob) -> JobResult:
    clock = _Clock()
    numbers = PageNumbers(None, _PLACEHOLDER_WIDTH)
    depth = job.bundle.outline_depth
    flagged, flag_order = mark_flagged(job.data, job.flagged)
    data = track_lists(flagged)  # lists note which items the template reads
    page = _page(job, data, numbers, len(flag_order))
    if job.strict and (rejected := _strict_rejection(job, page, len(flag_order))):
        return rejected
    requested = list(dict.fromkeys(numbers.requested))
    headings, ids = scan_page(page.html, depth)
    linked = list(dict.fromkeys([*requested, *(h.anchor for h in headings), *page.flag_ids]))
    early_warnings = _check_unique_ids(ids, linked)
    clock.lap("template")

    passes = 0
    numbering: str | None = None if job.page_numbers else "off"
    previous: dict[str, int | None] | None = None
    with ReportPrinter(job.bundle.root, job.bundle.entry_name, job.settings) as printer:
        clock.lap("browser")
        while True:
            passes += 1
            pdf, layout = _print_once(printer, page.html, linked, job.limits, numbering)
            if numbering is None:  # the first print shows which stylesheets the page loads
                own = template_numbers_pages(page.html, printer.root, printer.log.served)
                numbering = "template" if own else "added"
                if numbering == "added":
                    continue  # print again, with page numbers
            if not requested:
                break
            current = {anchor: layout.anchors.get(anchor) for anchor in requested}
            if current == previous:
                break
            # When reportgen adds page numbers, the first print only looked for the template's own.
            if passes - (numbering == "added") >= job.limits.max_print_passes:
                raise RenderError(
                    f"Contents page numbers kept moving after {passes} prints.",
                    hint="Give the page number box a fixed width, for example 4ch with "
                    "tabular numbers, so filling in numbers cannot reflow the page.",
                )
            previous = current
            width = max(_PLACEHOLDER_WIDTH, len(str(layout.page_count)))
            numbers = PageNumbers({a: n for a, n in current.items() if n is not None}, width)
            page = _page(job, data, numbers, len(flag_order))
        clock.lap("print")
        log = printer.log

    # Only the final render counts: it is the one that was printed.
    flag_pages = _flag_pages(page.flag_ids, flag_order, layout)
    unresolved = _unresolved(page, len(flag_order), layout, flag_pages)
    _note_metadata_reads(data, job.bundle.pdf, page.reads)
    unused, unused_capped = find_unused(data, page.reads)
    numbers_missing = pages_without_numbers(pdf) if numbering == "added" else []
    warnings = [
        *early_warnings,
        *_page_number_warnings(numbers_missing, layout.page_count),
        *_missing_warnings(page.missing),
        *_counted(page.notes),
        *_script_warnings(page.html, allow_js=job.settings.allow_js),
        *_request_warnings(log.blocked, strict=job.strict),
        *_layout_warnings(job, requested, layout, sandbox=log.sandbox, pdf=pdf),
    ]
    clock.lap("checks")
    warnings.extend(_finish(job, pdf, page.html, headings, layout))
    clock.lap("finish")
    return JobResult(
        pages=layout.page_count,
        passes=passes,
        warnings=warnings,
        blocked=log.blocked,
        remote=log.remote,
        sandbox=log.sandbox,
        timings=clock.laps,
        flag_pages=flag_pages,
        unused=unused,
        unused_capped=unused_capped,
        unresolved=unresolved,
        page_numbers=numbering or "template",
        numbers_missing=numbers_missing,
    )


def _finish(
    job: RenderJob, pdf: bytes, page_html: str, headings: list[Heading], layout: PdfLayout
) -> list[str]:
    """Bookmarks, metadata and the safety audit, then write the PDF. Returns audit warnings."""
    bookmarks = [
        (h.level, h.title, layout.anchors[h.anchor]) for h in headings if h.anchor in layout.anchors
    ]
    final, audit_warnings = finish_pdf(
        pdf, _metadata(job, page_html), strict=job.strict, bookmarks=bookmarks
    )
    with open(job.output_tmp, "wb") as handle:  # noqa: PTH123 - a plain str path from the parent
        handle.write(final)
    return audit_warnings


def _print_once(
    printer: ReportPrinter,
    page_html: str,
    linked: list[str],
    limits: Limits,
    numbering: str | None,
) -> tuple[bytes, PdfLayout]:
    """One print: the page, its anchor links and, when reportgen numbers the pages, the style."""
    html = _with_anchor_links(page_html, linked)
    if numbering == "added":
        html = add_page_numbers(html)
    pdf = printer.print_pdf(html)
    layout = read_layout(pdf)
    if layout.page_count > limits.max_pages:
        raise RenderError(
            f"The report has {layout.page_count:,} pages, over the "
            f"{limits.max_pages:,} page limit.",
            hint="Raise the limit with --max-pages if this is expected.",
        )
    return pdf, layout


def _strict_rejection(job: RenderJob, page: RenderedPage, base: int) -> JobResult | None:
    """--strict: stop before printing when the data does not fit the template.

    Calculations the data cannot answer and values the data lacks are known as soon as
    the template is filled, so Chromium never starts for data that will be rejected.
    """
    unresolved = _unresolved(page, base, PdfLayout(page_count=0), {})
    missing = _missing_warnings(page.missing, printed=False)
    if not (job.reject_data or unresolved or missing):
        return None
    return JobResult(pages=0, passes=0, rejected=True, unresolved=unresolved, missing=missing)


def _page_number_warnings(missing: list[int], page_count: int) -> list[str]:
    """Numbers that fit on some pages only need no warning: a full bleed cover is normal."""
    if not missing or len(missing) < page_count:
        return []
    return [
        "reportgen added page numbers because the template has none, but they did not fit: "
        "the template leaves no room at the bottom of its pages. Give @page a bottom margin, "
        "number the pages in the template with counter(page), or turn this off with "
        "--no-page-numbers."
    ]


def _unresolved(
    page: RenderedPage, base: int, layout: PdfLayout, flag_pages: dict[str, list[int]]
) -> list[Unresolved]:
    """Calculations printed as written, with their pages, one entry per template line.

    Tag base + i belongs to slot i. A flagged value inside a calculation shows on the
    page where the calculation landed, so those pages count for that value too. The
    same line of the template meeting the same problem again, row after row, is one
    entry with a count.
    """
    landed: dict[int, set[int]] = {}
    for element, number in page.flag_ids.items():
        found = layout.anchors.get(element)
        if found is not None and number >= base:
            landed.setdefault(number - base, set()).add(found)
    grouped: dict[tuple[str | None, str], Unresolved] = {}
    for index, note in enumerate(page.unresolved):
        if note is None:
            continue
        pages = landed.get(index, set())
        for pointer in note.pointers:
            flag_pages[pointer] = sorted(set(flag_pages.get(pointer, [])) | pages)
        key = (note.where, note.expression)
        if key in grouped:
            before = grouped[key]
            merged = tuple(sorted(set(before.pages) | pages))
            grouped[key] = dataclasses.replace(before, pages=merged, count=before.count + 1)
        else:
            grouped[key] = dataclasses.replace(note, pages=tuple(sorted(pages)))
    return list(grouped.values())


def _note_metadata_reads(data: Any, fields: PdfFields, reads: ReadLog) -> None:
    """Values that template.toml sends into the PDF's metadata are used, though not printed."""
    for pointer in (fields.title, fields.author, fields.subject, fields.keywords, fields.date):
        if pointer is None:
            continue
        node = data
        for raw in pointer.split("/")[1:]:
            token = unescape_token(raw)
            if isinstance(node, dict) and token in node:
                reads.keys.add((id(node), token))
                node = node[token]
            elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
                reads.keys.add((id(node), token))
                node = node[int(token)]
            else:
                break
        else:
            if isinstance(node, dict | list):
                reads.whole.add(id(node))
        if pointer.count("/") == 1:
            reads.names.add(unescape_token(pointer[1:]))


def _flag_pages(
    flag_ids: dict[str, int], flag_order: list[str], layout: PdfLayout
) -> dict[str, list[int]]:
    """The pages each flagged value was printed on, keyed by its JSON Pointer."""
    pages: dict[str, set[int]] = {}
    for element, number in flag_ids.items():
        page = layout.anchors.get(element)
        if page is not None and 0 <= number < len(flag_order):
            pages.setdefault(flag_order[number], set()).add(page)
    return {pointer: sorted(found) for pointer, found in pages.items()}


def _page(job: RenderJob, data: Any, numbers: PageNumbers, flag_count: int) -> RenderedPage:
    """Render the template once: flagged values in spans, every heading with an id."""
    page = render_page(
        job.bundle, data, page_numbers=numbers, limits=job.limits, flag_count=flag_count
    )
    page.html = ensure_heading_ids(page.html, job.bundle.outline_depth)
    return page


def _missing_warnings(missing: list[str], *, printed: bool = True) -> list[str]:
    """One warning per field the template prints but the data does not have.

    printed is False under --strict, where no PDF is made, so nothing was left blank.
    """
    counts = Counter(missing)
    blank = ", so it was left blank" if printed else ""
    warnings = [
        f"The template prints {note}, which the data does not have{blank}"
        + (f" ({count} times)." if count > 1 else ".")
        for note, count in list(counts.items())[:10]
    ]
    if len(counts) > 10:
        more = "were also left blank" if printed else "are also missing"
        warnings.append(f"{len(counts) - 10} more missing values {more}.")
    return warnings


def _counted(notes: list[str]) -> list[str]:
    """Notes from the render, each once, with how often it happened."""
    counts = Counter(notes)
    warnings = [
        note + (f" ({count} times)." if count > 1 else ".")
        for note, count in list(counts.items())[:10]
    ]
    if len(counts) > 10:
        warnings.append(f"{len(counts) - 10} more notes like these.")
    return warnings


class _ScriptCounter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.scripts = 0
        self.handlers = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.scripts += tag == "script"
        self.handlers += sum(1 for name, _value in attrs if name.startswith("on"))


def _script_warnings(page_html: str, *, allow_js: bool) -> list[str]:
    """Scripts never run without --allow-js, so anything they would add is missing."""
    lower = page_html.lower()
    if allow_js or ("<script" not in lower and " on" not in lower):
        return []
    counter = _ScriptCounter()
    counter.feed(page_html)
    counter.close()
    parts = []
    if counter.scripts:
        parts.append(f"{counter.scripts} script{'s' if counter.scripts != 1 else ''}")
    if counter.handlers:
        plural = "s" if counter.handlers != 1 else ""
        parts.append(f"{counter.handlers} event handler{plural} such as onload=")
    if not parts:
        return []
    one = counter.scripts + counter.handlers == 1
    return [
        f"The template has {' and '.join(parts)}, which did not run because JavaScript is "
        f"off. Anything {'it' if one else 'they'} would have added to the page is missing "
        "from the PDF. Use --allow-js only for a template you trust."
    ]


def _layout_warnings(
    job: RenderJob, requested: list[str], layout: PdfLayout, *, sandbox: bool, pdf: bytes
) -> list[str]:
    """Problems with the printed result: unknown anchors, no sandbox, empty pages."""
    warnings: list[str] = []
    missing = sorted({a for a in requested if a not in layout.anchors})
    if missing:
        shown = ", ".join(f'"{printable(a, 60)}"' for a in missing[:8])
        message = (
            f"page_of() was asked for ids that no element in the page has: {shown}. "
            "Those page numbers print as ?."
        )
        if job.strict:
            raise RenderError(message)
        warnings.append(message)
    if not sandbox:
        warnings.append(
            "Chromium's OS sandbox is not available here, so it ran without it. The other "
            "protections still apply: no network, no files outside the template, no scripts."
        )
    warnings.extend(_clipping_warnings(pdf))
    empty = blank_pages(pdf)
    if empty:
        shown = ", ".join(str(n) for n in empty[:10]) + (" and more" if len(empty) > 10 else "")
        warnings.append(
            f"Page{'s' if len(empty) > 1 else ''} {shown} came out empty or nearly empty: no "
            "text or image in the body of the page, at most a strip of background or a line. "
            "The usual cause is an element exactly one page tall or a little taller, such as "
            "a cover with a fixed height, followed by a forced page break."
        )
    return warnings


_EDGE_ADVICE = {
    "right": "Long words and links need overflow-wrap: anywhere in the template's CSS.",
    "left": "Check for negative margins or positions in the template's CSS.",
    "bottom": "Something that cannot be split across pages, such as a tall table row, an "
    "image or a box with a fixed height, is taller than the page.",
    "top": "Check for negative margins or positions in the template's CSS.",
}


def _clipping_warnings(pdf: bytes) -> list[str]:
    """Text Chromium cut off at an edge of the page: what is past the edge is not printed."""
    by_edge: dict[str, list[tuple[int, str]]] = {}
    for page, edge, sample in clipped_text(pdf):
        by_edge.setdefault(edge, []).append((page, sample))
    warnings = []
    for edge, found in by_edge.items():
        pages = ", ".join(str(p) for p, _ in found[:8]) + (" and more" if len(found) > 8 else "")
        first = printable(found[0][1], 60)
        warnings.append(
            f"Text runs off the {edge} edge of page{'s' if len(found) > 1 else ''} {pages} "
            f'and is cut off there, for example "{first}". The rest of that text is not in '
            f"the PDF. {_EDGE_ADVICE[edge]}"
        )
    return warnings


def _check_unique_ids(ids: Counter[str], linked: list[str]) -> list[str]:
    """Warn about ids used by more than one element.

    When the contents or a bookmark points to such an id, its page number points to the
    first element with it, which may not be the one meant. The report is still printed,
    and the warning says which ids to make unique.
    """
    repeated = sorted(i for i, n in ids.items() if n > 1)
    if not repeated:
        return []
    ambiguous = [i for i in repeated if i in set(linked)]
    if ambiguous:
        return [
            f"{len(ambiguous)} id(s) that the contents or bookmarks point to appear on more "
            f"than one element: {', '.join(printable(a, 40) for a in ambiguous[:5])}. Their "
            "page numbers point to the first element with each id. Make every id unique; "
            "duplicate IDs in the data usually cause this."
        ]
    shown = ", ".join(printable(r, 40) for r in repeated[:5])
    return [f"These ids appear on more than one element: {shown}. Ids should be unique."]


def _with_anchor_links(page_html: str, anchors: list[str]) -> str:
    """Add an invisible link to every anchor page_of() asked about.

    Chromium only records the page of an element that some link points to. Templates
    usually link their contents entries anyway; these links make page_of() work even when
    they do not. Any id works: it is percent encoded, as Chromium writes it, and escaped.
    """
    if not anchors:
        return page_html
    links = "".join(
        f'<a href="#{html_lib.escape(urllib.parse.quote(a, safe=""))}" tabindex="-1">.</a>'
        for a in anchors
    )
    block = (
        '<div aria-hidden="true" style="position:absolute;left:0;top:0;width:1px;'
        f'height:1px;overflow:hidden;opacity:0;font-size:1px">{links}</div>'
    )
    cut = page_html.lower().rfind("</body>")
    if cut == -1:
        return page_html + block
    return page_html[:cut] + block + page_html[cut:]


def _request_warnings(blocked: list[tuple[str, str]], *, strict: bool) -> list[str]:
    if not blocked:
        return []
    shown = "; ".join(f"{printable(url, 90)} ({reason})" for url, reason in blocked[:5])
    more = f" and {len(blocked) - 5} more" if len(blocked) > 5 else ""
    message = f"Blocked {len(blocked)} request(s) the template made: {shown}{more}."
    if strict:
        raise RenderError(
            message,
            hint="Put the files the template needs inside its folder, or allow a host "
            "with --allow-host.",
        )
    return [message + " The PDF was printed without them."]


def _metadata(job: RenderJob, page_html: str) -> PdfMetadata:
    fields = job.bundle.pdf
    title = _text_at(job.data, fields.title) or _html_title(page_html) or job.bundle.name
    created = job.fixed_date or _date_at(job.data, fields.date)
    return PdfMetadata(
        title=title,
        author=_text_at(job.data, fields.author),
        subject=_text_at(job.data, fields.subject),
        keywords=_text_at(job.data, fields.keywords),
        created=created,
    )


def _resolve(data: Any, pointer: str | None) -> Any:
    if pointer is None:
        return None
    node = data
    for raw in pointer.split("/")[1:]:
        token = unescape_token(raw)
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            return None
    return node


def _text_at(data: Any, pointer: str | None) -> str | None:
    value = _resolve(data, pointer)
    if isinstance(value, list):
        value = ", ".join(str(v) for v in value if isinstance(v, str | int | float))
    if isinstance(value, str | int | float) and not isinstance(value, bool):
        text = " ".join(str(value).split())
        return text[:500] or None
    return None


def _date_at(data: Any, pointer: str | None) -> datetime | None:
    value = _resolve(data, pointer)
    if not isinstance(value, str):
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            day = date.fromisoformat(text)
        except ValueError:
            return None
        return datetime(day.year, day.month, day.day, tzinfo=UTC)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _html_title(page_html: str) -> str | None:
    match = _TITLE.search(page_html[:200_000])
    if not match:
        return None
    title = " ".join(html_lib.unescape(match.group(1)).split())
    return title[:500] or None


class _Clock:
    def __init__(self) -> None:
        self.laps: dict[str, float] = {}
        self._last = time.perf_counter()

    def lap(self, name: str) -> None:
        now = time.perf_counter()
        self.laps[name] = round(now - self._last, 3)
        self._last = now


# JSON in and out of the worker process.


def job_to_json(job: RenderJob) -> dict[str, Any]:
    bundle = dataclasses.asdict(job.bundle)
    for key in ("root", "entry", "schema_path"):
        bundle[key] = None if bundle[key] is None else str(bundle[key])
    return {
        "bundle": bundle,
        "data_text": job.data_text,
        "data": None if job.data_text is not None else job.data,
        "output_tmp": job.output_tmp,
        "settings": dataclasses.asdict(job.settings),
        "limits": dataclasses.asdict(job.limits),
        "strict": job.strict,
        "fixed_date": job.fixed_date.isoformat() if job.fixed_date else None,
        "flagged": list(job.flagged),
        "page_numbers": job.page_numbers,
        "reject_data": job.reject_data,
    }


def job_from_json(raw: dict[str, Any]) -> RenderJob:
    b = dict(raw["bundle"])
    bundle = TemplateBundle(
        name=b["name"],
        version=b["version"],
        description=b["description"],
        root=Path(b["root"]),
        entry=Path(b["entry"]),
        schema_path=Path(b["schema_path"]) if b["schema_path"] else None,
        engine=b["engine"],
        paper=b["paper"],
        pdf=PdfFields(**b["pdf"]),
        builtin=b["builtin"],
        outline_depth=b.get("outline_depth", 2),
        warnings=tuple(b["warnings"]),
    )
    s = dict(raw["settings"])
    s["allow_hosts"] = tuple(s["allow_hosts"])
    limits = Limits(**raw["limits"])
    text = raw.get("data_text")
    return RenderJob(
        bundle=bundle,
        data=parse_json_text(text, limits) if text is not None else raw["data"],
        output_tmp=raw["output_tmp"],
        settings=PrintSettings(**s),
        limits=limits,
        strict=raw["strict"],
        fixed_date=datetime.fromisoformat(raw["fixed_date"]) if raw["fixed_date"] else None,
        flagged=tuple(raw.get("flagged", ())),
        data_text=text,
        page_numbers=bool(raw.get("page_numbers", True)),
        reject_data=bool(raw.get("reject_data", False)),
    )


def result_from_json(raw: dict[str, Any]) -> JobResult:
    return JobResult(
        pages=raw["pages"],
        passes=raw["passes"],
        warnings=list(raw["warnings"]),
        blocked=[(u, r) for u, r in raw["blocked"]],
        remote=list(raw["remote"]),
        sandbox=raw["sandbox"],
        timings=dict(raw["timings"]),
        flag_pages={k: list(v) for k, v in raw.get("flag_pages", {}).items()},
        unused=list(raw.get("unused", [])),
        unused_capped=bool(raw.get("unused_capped", False)),
        unresolved=[_unresolved_from_json(u) for u in raw.get("unresolved", [])],
        page_numbers=str(raw.get("page_numbers", "template")),
        numbers_missing=list(raw.get("numbers_missing", [])),
        rejected=bool(raw.get("rejected", False)),
        missing=list(raw.get("missing", [])),
    )


def _unresolved_from_json(raw: dict[str, Any]) -> Unresolved:
    return Unresolved(
        **{**raw, "pointers": tuple(raw.get("pointers", ())), "pages": tuple(raw.get("pages", ()))}
    )


def issue_from_json(raw: dict[str, Any]) -> Issue:
    return Issue(**{**raw, "pages": tuple(raw.get("pages", ()))})


def main(argv: list[str]) -> int:
    """Entry point of the worker process: read the job, run it, write the outcome."""
    job_path, result_path = Path(argv[0]), Path(argv[1])
    try:
        job = job_from_json(json.loads(job_path.read_text(encoding="utf-8")))
        result = run_render_job(job)
        payload: dict[str, Any] = {"status": "ok", "result": dataclasses.asdict(result)}
    except ReportgenError as exc:
        payload = {
            "status": "error",
            "class": type(exc).__name__,
            "message": exc.message,
            "hint": exc.hint,
            "where": exc.where,
            "issues": [dataclasses.asdict(i) for i in exc.issues],
        }
    except BaseException as exc:  # noqa: BLE001 - every crash goes back to the parent
        payload = {
            "status": "crash",
            "message": f"{type(exc).__name__}: {exc}",
            "trace": traceback.format_exc(),
        }
    result_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
