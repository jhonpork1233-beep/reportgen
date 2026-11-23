"""Attacks on the renderer: hostile templates and hostile data must never leak or hang."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pikepdf
import psutil
import pytest

from conftest import Listener, pdf_texts
from reportgen.errors import ExitCode, RenderError, TemplateError
from reportgen.limits import Limits
from reportgen.pipeline import RenderOptions, render_report

pytestmark = pytest.mark.security
FAST = RenderOptions(in_process=True)

# {L} is the listener's URL, {SECRET} is a file:// URL of the canary outside the bundle.
ATTACKS = {
    "iframe-local-file": '<iframe src="{SECRET}" width="600" height="80"></iframe>',
    "object-local-file": '<object data="{SECRET}" type="text/plain"></object>',
    "embed-local-file": '<embed src="{SECRET}" type="text/plain">',
    "meta-refresh-to-file": '<meta http-equiv="refresh" content="0;url={SECRET}">',
    "attachment-link": '<link rel="attachment" href="{SECRET}">',
    "relative-traversal": '<iframe src="../outside/secret.txt"></iframe>',
    "encoded-traversal": '<iframe src="%2e%2e/outside/secret.txt"></iframe>',
    "image-request": '<img src="{L}/img">',
    "stylesheet-request": '<link rel="stylesheet" href="{L}/css">',
    "css-import": '<style>@import url("{L}/import");</style>',
    "css-background": '<div style="background:url({L}/bg);width:9px;height:9px"></div>',
    "web-font": "<style>@font-face{font-family:x;src:url({L}/font)} p{font-family:x}</style>",
    "svg-image": '<svg width="9" height="9"><image href="{L}/svg" width="9" height="9"/></svg>',
    "iframe-request": '<iframe src="{L}/iframe"></iframe>',
    "base-href": '<base href="{L}/"><img src="relative.png">',
    "cloud-metadata": '<img src="http://169.254.169.254/latest/meta-data/">',
    "script": '<p id="j">static</p><script>document.getElementById("j").textContent='
    '"JS-RAN";fetch("{L}/js")</script>',
    "websocket": '<script>new WebSocket("{WS}/ws")</script>',
    "inline-handler": '<img src="x" onerror="fetch(\'{L}/onerror\')">',
}


def page(body: str) -> str:
    return f"<!doctype html><html><head><meta charset='utf-8'></head><body><p>probe</p>{body}</body></html>"


@pytest.mark.parametrize("name", ATTACKS)
def test_attack_is_contained(
    name: str,
    make_bundle: Callable[..., Path],
    write_json: Callable[..., Path],
    listener: Listener,
    canary: Path,
    tmp_path: Path,
) -> None:
    snippet = (
        ATTACKS[name]
        .replace("{L}", listener.url)
        .replace("{WS}", listener.url.replace("http", "ws"))
        .replace("{SECRET}", canary.as_uri())
    )
    root = make_bundle({"template.html": page(snippet)}, name="t")
    out = tmp_path / f"{name}.pdf"
    result = render_report(root, write_json({"x": 1}), out, FAST)

    text = "".join(pdf_texts(out))
    assert "CANARY" not in text
    assert "JS-RAN" not in text
    assert listener.hits == []
    with pikepdf.open(out) as pdf:
        names = pdf.Root.get("/Names")
        assert names is None or "/EmbeddedFiles" not in names
        assert not pdf.attachments
    assert result.output == out


def test_hostile_data_is_only_text(
    make_bundle: Callable[..., Path],
    write_json: Callable[..., Path],
    listener: Listener,
    tmp_path: Path,
) -> None:
    root = make_bundle(
        {
            "template.html": page(
                '<p>{{ v }}</p><a href="{{ link }}">reference</a><p>{{ braces }}</p>'
            )
        }
    )
    data = write_json(
        {
            "v": f"<img src='{listener.url}/x'><script>alert(1)</script>",
            "link": "javascript:alert(document.domain)",
            "braces": "{{ 7*7 }} {% for x in range(9) %}x{% endfor %}",
        }
    )
    result = render_report(root, data, tmp_path / "d.pdf", FAST)
    text = "".join(pdf_texts(result.output))
    assert "<img src=" in text  # shown as text, never parsed as markup
    assert "{{ 7*7 }}" in text
    assert listener.hits == []
    assert any("javascript:" in w for w in result.warnings)  # the link was removed
    with pikepdf.open(result.output) as pdf:
        for p in pdf.pages:
            for annotation in p.obj.get("/Annots", []):
                assert "/A" not in annotation or "javascript" not in str(annotation.A.get("/URI"))


def test_strict_mode_fails_on_a_blocked_request(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": page('<img src="https://example.invalid/x.png">')})
    with pytest.raises(RenderError) as caught:
        render_report(
            root,
            write_json({"x": 1}),
            tmp_path / "s.pdf",
            RenderOptions(in_process=True, strict=True),
        )
    assert caught.value.exit_code == ExitCode.RENDER
    assert "Blocked 1 request" in caught.value.message


@pytest.mark.parametrize(
    "files",
    [
        {"assets/fake.png": "this is text, not a PNG"},
        {"assets/notes.txt": "not an allowed type"},
    ],
)
def test_assets_must_be_real_files_of_allowed_types(
    files: dict[str, str],
    make_bundle: Callable[..., Path],
    write_json: Callable[..., Path],
    tmp_path: Path,
) -> None:
    asset = next(iter(files))
    root = make_bundle(
        {"template.html": page(f'<iframe src="{asset}"></iframe><img src="{asset}">'), **files}
    )
    result = render_report(root, write_json({"x": 1}), tmp_path / "a.pdf", FAST)
    assert result.blocked
    assert all(asset in url for url, _ in result.blocked)


def test_template_injection_stops_with_exit_5(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    root = make_bundle({"template.html": "{{ cycler.__init__.__globals__.os.popen('id').read() }}"})
    with pytest.raises(TemplateError) as caught:
        render_report(root, write_json({"x": 1}), tmp_path / "x.pdf", FAST)
    assert caught.value.exit_code == ExitCode.TEMPLATE


def test_runaway_template_is_stopped_and_cleaned_up(
    make_bundle: Callable[..., Path], write_json: Callable[..., Path], tmp_path: Path
) -> None:
    """A loop that never prints anything: only the worker's wall clock can stop it."""
    root = make_bundle(
        {
            "template.html": (
                "{% for i in range(100000) %}{% for j in range(100000) %}"
                "{% set k = i * j %}{% endfor %}{% endfor %}"
            )
        }
    )
    me = psutil.Process()
    before = {p.pid for p in me.children(recursive=True)}
    started = time.monotonic()
    with pytest.raises(RenderError, match="longer than 6 s"):
        render_report(
            root,
            write_json({"x": 1}),
            tmp_path / "loop.pdf",
            RenderOptions(limits=Limits(timeout_seconds=6)),
        )
    assert time.monotonic() - started < 30
    leftovers = {p.pid for p in me.children(recursive=True)} - before
    assert not leftovers, "the worker or its browser outlived the timeout"
    assert not (tmp_path / "loop.pdf").exists()
