"""Asset sniffing, the PDF audit, reproducible output and the blank-page check."""

from __future__ import annotations

import io
from datetime import UTC, datetime

import pikepdf
import pytest

from reportgen.browser import content_matches
from reportgen.errors import RenderError
from reportgen.pdfpost import PdfMetadata, finish_pdf
from reportgen.quality import blank_pages, clipped_text

META = PdfMetadata(
    title="T", author="A", subject="S", keywords="k", created=datetime(2026, 1, 2, tzinfo=UTC)
)


def make_pdf(*, uri: str | None = None, open_action: bool = False, pages: int = 1) -> bytes:
    pdf = pikepdf.new()
    for _ in range(pages):
        pdf.add_blank_page(page_size=(595, 842))
    if uri is not None:
        link = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name.Annot,
                Subtype=pikepdf.Name.Link,
                Rect=[10, 10, 50, 50],
                A=pikepdf.Dictionary(S=pikepdf.Name.URI, URI=pikepdf.String(uri)),
            )
        )
        pdf.pages[0].obj.Annots = pdf.make_indirect(pikepdf.Array([link]))
    if open_action:
        pdf.Root.OpenAction = pikepdf.Dictionary(
            S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert(1)")
        )
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


@pytest.mark.parametrize(
    ("suffix", "body", "ok"),
    [
        (".png", b"\x89PNG\r\n\x1a\n...", True),
        (".png", b"not really a png", False),
        (".jpg", b"\xff\xd8\xff\xe0...", True),
        (".woff2", b"wOF2....", True),
        (".svg", b"<svg xmlns='http://www.w3.org/2000/svg'/>", True),
        (".svg", b"<?xml version='1.0'?><!DOCTYPE x [<!ENTITY a 'b'>]><svg/>", False),
        (".css", b"body { color: red }", True),
        (".css", b"body\x00{}", False),
        (".webp", b"RIFF\x00\x00\x00\x00WEBPVP8 ", True),
        (".txt", b"plain text", False),
    ],
)
def test_assets_must_be_what_they_claim(suffix: str, body: bytes, ok: bool) -> None:
    assert content_matches(suffix, body) is ok


def test_unsafe_links_are_removed_with_a_warning() -> None:
    finished, warnings = finish_pdf(make_pdf(uri="javascript:alert(1)"), META, strict=False)
    assert "javascript:alert(1)" in warnings[0]
    with pikepdf.open(io.BytesIO(finished)) as pdf:
        assert "/A" not in pdf.pages[0].obj.Annots[0]


def test_unsafe_links_fail_in_strict_mode() -> None:
    with pytest.raises(RenderError, match="unsafe link"):
        finish_pdf(make_pdf(uri="file:///C:/Windows/win.ini"), META, strict=True)


def test_safe_links_stay() -> None:
    finished, warnings = finish_pdf(make_pdf(uri="https://example.org/x"), META, strict=True)
    assert warnings == []
    with pikepdf.open(io.BytesIO(finished)) as pdf:
        annotation = pdf.pages[0].obj.Annots[0]
        assert str(annotation.A.URI) == "https://example.org/x"


def test_active_content_is_refused() -> None:
    with pytest.raises(RenderError, match="never allows"):
        finish_pdf(make_pdf(open_action=True), META, strict=False)


def test_finishing_is_deterministic_and_sets_metadata() -> None:
    first, _ = finish_pdf(make_pdf(pages=2), META, strict=False)
    second, _ = finish_pdf(make_pdf(pages=2), META, strict=False)
    assert first == second
    with pikepdf.open(io.BytesIO(first)) as pdf:
        assert str(pdf.docinfo["/Title"]) == "T"
        assert str(pdf.docinfo["/CreationDate"]) == "D:20260102000000Z"
        assert "/ID" in pdf.trailer


def test_blank_pages_are_found() -> None:
    assert blank_pages(make_pdf(pages=3)) == [1, 2, 3]


def page_with(content: bytes, *, image: bool = False) -> bytes:
    """One A4 page drawn with a raw content stream, Helvetica as F1 and a tiny image as Im1."""
    return pages_with(content, image=image)


def pages_with(*contents: bytes, image: bool = False) -> bytes:
    """A4 pages, one per raw content stream, Helvetica as F1 and a tiny image as Im1."""
    pdf = pikepdf.new()
    helvetica = pikepdf.Dictionary(
        Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica
    )
    for content in contents:
        pdf.add_blank_page(page_size=(595, 842))
        resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=helvetica))
        if image:
            pixels = pikepdf.Stream(pdf, b"\x20\x40\x60" * 4)
            pixels.Type, pixels.Subtype = pikepdf.Name.XObject, pikepdf.Name.Image
            pixels.Width, pixels.Height, pixels.BitsPerComponent = 2, 2, 8
            pixels.ColorSpace = pikepdf.Name.DeviceRGB
            resources.XObject = pikepdf.Dictionary(Im1=pixels)
        pdf.pages[-1].obj.Resources = resources
        pdf.pages[-1].obj.Contents = pdf.make_stream(content)
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


@pytest.mark.parametrize(
    ("content", "image", "empty"),
    [
        pytest.param(b"BT /F1 9 Tf 500 20 Td (Page 2 of 9) Tj ET", False, True, id="footer-only"),
        # The stress lab's case: the last 82 points of a cover's background spill onto page 2
        # below the top margin, then a forced break moves everything else to page 3.
        pytest.param(b"0.1 0.2 0.3 rg 34 720 528 82 re f", False, True, id="spilled-cover"),
        pytest.param(b"0 g 40 400 515 3 re f", False, True, id="only-a-rule"),
        pytest.param(b"0.1 0.2 0.3 rg 40 100 515 600 re f", False, False, id="mostly-drawing"),
        pytest.param(b"BT /F1 12 Tf 100 400 Td (Findings) Tj ET", False, False, id="body-text"),
        # A line near the top that no other page repeats is content, not a running header.
        pytest.param(b"BT /F1 12 Tf 100 800 Td (Asha) Tj ET", False, False, id="line-at-top"),
        pytest.param(b"q 90 0 0 60 200 400 cm /Im1 Do Q", True, False, id="small-image"),
    ],
)
def test_nearly_empty_pages(content: bytes, image: bool, empty: bool) -> None:
    assert blank_pages(page_with(content, image=image)) == ([1] if empty else [])


def test_a_page_with_only_a_running_header_is_empty() -> None:
    header = b"BT /F1 9 Tf 40 800 Td (Quarterly report) Tj ET "
    body = b"BT /F1 12 Tf 100 400 Td (Findings) Tj ET"
    assert blank_pages(pages_with(header + body, header)) == [2]
    # The same line on one page only is content: nothing repeats it.
    assert blank_pages(pages_with(body, b"BT /F1 9 Tf 40 800 Td (Signed by Asha) Tj ET")) == []


def test_text_cut_off_at_an_edge_of_the_page_is_found() -> None:
    long_line = b"BT /F1 12 Tf 480 400 Td (" + b"A" * 30 + b") Tj ET"
    found = clipped_text(page_with(long_line))
    assert [(page, edge) for page, edge, _text in found] == [(1, "right")]
    assert found[0][2].startswith("AAAA")
    below = b"BT /F1 12 Tf 100 -4 Td (Footnote) Tj ET"
    assert [(p, e) for p, e, _t in clipped_text(page_with(below))] == [(1, "bottom")]
    assert clipped_text(page_with(b"BT /F1 12 Tf 100 400 Td (fits) Tj ET")) == []
