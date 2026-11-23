"""Finish the printed PDF with pikepdf: audit it, fill its metadata, make it reproducible.

Audit: the finished PDF must not contain anything that acts on its own when opened
(JavaScript, launch actions, forms, embedded files, automatic actions). Links may only use
http, https or mailto. HTML escaping does not stop a javascript: or file: address from
the data becoming a clickable PDF link, so this is the last line of defence.

Reproducible: Chromium stamps the print time into the PDF. reportgen replaces it with a
fixed date and derives the file ID from the content, so the same input gives the same
bytes and two renders can be compared by hash.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import UTC, datetime

import pikepdf

from reportgen import __version__
from reportgen.errors import RenderError
from reportgen.sourcemap import printable

SAFE_LINK_SCHEMES = ("http", "https", "mailto")
_FORBIDDEN_KEYS = {
    "/JavaScript": "JavaScript",
    "/JS": "JavaScript",
    "/Launch": "a launch action",
    "/GoToR": "a link into another file",
    "/GoToE": "a link into an embedded file",
    "/SubmitForm": "a form submission",
    "/ImportData": "a data import action",
    "/RichMedia": "embedded media",
    "/EmbeddedFiles": "embedded files",
    "/EmbeddedFile": "an embedded file",
    "/AcroForm": "a form",
    "/XFA": "an XFA form",
    "/OpenAction": "an action that runs when the file opens",
    "/AA": "actions that run automatically",
}
_FORBIDDEN_ACTIONS = {
    "/JavaScript",
    "/Launch",
    "/GoToR",
    "/GoToE",
    "/SubmitForm",
    "/ImportData",
    "/RichMediaExecute",
    "/Rendition",
    "/Sound",
    "/Movie",
}


@dataclass(frozen=True)
class PdfMetadata:
    title: str
    author: str | None
    subject: str | None
    keywords: str | None
    created: datetime | None  # None: no date is known, so none is written


Bookmark = tuple[int, str, int]  # heading level, title, page number from 1


def finish_pdf(
    pdf: bytes,
    meta: PdfMetadata,
    *,
    strict: bool,
    bookmarks: list[Bookmark] | None = None,
) -> tuple[bytes, list[str]]:
    """Return the finished PDF bytes and any warnings from the audit."""
    with pikepdf.open(io.BytesIO(pdf)) as doc:
        warnings = audit(doc, strict=strict)
        _stable_structure_ids(doc)
        _write_metadata(doc, meta)
        if bookmarks:
            _write_bookmarks(doc, bookmarks)
            doc.Root.PageMode = pikepdf.Name.UseOutlines
        doc.Root.ViewerPreferences = pikepdf.Dictionary(DisplayDocTitle=True)
        out = io.BytesIO()
        doc.save(
            out,
            deterministic_id=True,
            object_stream_mode=pikepdf.ObjectStreamMode.generate,
            compress_streams=True,
        )
    return out.getvalue(), warnings


def audit(doc: pikepdf.Pdf, *, strict: bool) -> list[str]:
    """Remove unsafe links (or fail in strict mode) and refuse active content."""
    warnings: list[str] = []
    for number, page in enumerate(doc.pages, start=1):
        for annotation in page.obj.get("/Annots", pikepdf.Array()):
            action = annotation.get("/A")
            if not isinstance(action, pikepdf.Dictionary) or action.get("/S") != "/URI":
                continue
            uri = str(action.get("/URI", ""))
            scheme = uri.split(":", 1)[0].lower() if ":" in uri else ""
            if scheme in SAFE_LINK_SCHEMES:
                continue
            if strict:
                raise RenderError(
                    f"The PDF would contain an unsafe link on page {number}: {printable(uri)}",
                    hint="Only http, https and mailto links are allowed.",
                )
            del annotation["/A"]
            warnings.append(f"Removed an unsafe link on page {number}: {printable(uri)}")

    for obj in doc.objects:
        dictionary = obj.stream_dict if isinstance(obj, pikepdf.Stream) else obj
        if not isinstance(dictionary, pikepdf.Dictionary):
            continue
        for key, what in _FORBIDDEN_KEYS.items():
            if key in dictionary:
                raise RenderError(f"The PDF would contain {what}, which reportgen never allows.")
        if dictionary.get("/S") in _FORBIDDEN_ACTIONS:
            raise RenderError(f"The PDF would contain a {dictionary.get('/S')} action.")
    return warnings


def _stable_structure_ids(doc: pikepdf.Pdf) -> None:
    """Renumber the tagged-PDF element IDs in document order.

    Chromium names them after internal DOM node numbers ("node00000488"), which drift
    between runs, so identical input would give different bytes. Table cells point at
    their header cells by these IDs (/Headers), so every reference is remapped too.
    """
    tree = doc.Root.get("/StructTreeRoot")
    if not isinstance(tree, pikepdf.Dictionary):
        return
    elements = _elements_with_ids(tree)
    if not elements:
        return
    mapping = {str(e.ID): f"e{n:06d}" for n, e in enumerate(elements, start=1)}
    for element in elements:
        element.ID = pikepdf.String(mapping[str(element.ID)])
    for obj in doc.objects:
        attributes = obj.get("/A") if isinstance(obj, pikepdf.Dictionary) else None
        group = attributes if isinstance(attributes, pikepdf.Array) else [attributes]
        for entry in group:
            if isinstance(entry, pikepdf.Dictionary) and "/Headers" in entry:
                entry.Headers = pikepdf.Array(
                    [pikepdf.String(mapping.get(str(h), str(h))) for h in entry.Headers]
                )
    id_tree = pikepdf.NameTree.new(doc)
    for element in elements:
        id_tree[str(element.ID)] = element
    tree.IDTree = id_tree.obj


def _elements_with_ids(tree: pikepdf.Dictionary) -> list[pikepdf.Dictionary]:
    """Structure elements that carry an /ID, depth first in document order."""
    found: list[pikepdf.Dictionary] = []
    stack = [tree.get("/K")]
    seen: set[tuple[int, int]] = set()
    while stack:
        node = stack.pop()
        if isinstance(node, pikepdf.Array):
            stack.extend(reversed(list(node)))
        elif isinstance(node, pikepdf.Dictionary):
            key = node.objgen if node.is_indirect else (0, id(node))
            if key in seen:
                continue
            seen.add(key)
            if "/ID" in node:
                found.append(node)
            if "/K" in node:
                stack.append(node.K)
    return found


def _write_bookmarks(doc: pikepdf.Pdf, bookmarks: list[Bookmark]) -> None:
    """Replace any outline with one built from the headings, nested by heading level."""
    with doc.open_outline() as outline:
        outline.root.clear()
        stack: list[tuple[int, list[pikepdf.OutlineItem]]] = [(0, outline.root)]
        for level, title, page in bookmarks:
            if not 1 <= page <= len(doc.pages):
                continue
            item = pikepdf.OutlineItem(title, page - 1)
            while len(stack) > 1 and stack[-1][0] >= level:
                stack.pop()
            stack[-1][1].append(item)
            stack.append((level, item.children))


def _write_metadata(doc: pikepdf.Pdf, meta: PdfMetadata) -> None:
    """Fill title, author and the rest. Dates appear only when they are known.

    Chromium stamps the print time. reportgen replaces it with SOURCE_DATE_EPOCH or a date
    from the data, and when neither exists it leaves the dates out rather than invent
    one, so the same input still gives the same bytes.
    """
    tool = f"reportgen {__version__}"
    stamp = meta.created.astimezone(UTC).replace(microsecond=0) if meta.created else None
    with doc.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as xmp:
        xmp["dc:title"] = meta.title
        if meta.author:
            xmp["dc:creator"] = [meta.author]
        if meta.subject:
            xmp["dc:description"] = meta.subject
        if meta.keywords:
            xmp["pdf:Keywords"] = meta.keywords
        xmp["xmp:CreatorTool"] = tool
        xmp["pdf:Producer"] = f"{tool} with Chromium and pikepdf"
        if stamp is not None:
            xmp["xmp:CreateDate"] = stamp.isoformat()
            xmp["xmp:ModifyDate"] = stamp.isoformat()
            xmp["xmp:MetadataDate"] = stamp.isoformat()
    info = doc.docinfo
    info["/Title"] = pikepdf.String(meta.title)
    if meta.author:
        info["/Author"] = pikepdf.String(meta.author)
    if meta.subject:
        info["/Subject"] = pikepdf.String(meta.subject)
    if meta.keywords:
        info["/Keywords"] = pikepdf.String(meta.keywords)
    info["/Creator"] = pikepdf.String(tool)
    info["/Producer"] = pikepdf.String(f"{tool} with Chromium and pikepdf")
    for key in ("/CreationDate", "/ModDate"):
        if stamp is not None:
            info[key] = pikepdf.String(stamp.strftime("D:%Y%m%d%H%M%SZ"))
        elif key in info:
            del info[key]
