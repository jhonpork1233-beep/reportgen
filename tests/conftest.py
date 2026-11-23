"""Shared fixtures: template bundles on disk, PDF readers, and an attack listener."""

from __future__ import annotations

import http.server
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
import pytest

from reportgen.bundle import builtin_root

CVE_EXAMPLE = builtin_root() / "cve-report" / "examples" / "findings.json"
INVOICE_EXAMPLE = builtin_root() / "invoice" / "examples" / "invoice.json"


@pytest.fixture
def cve_data() -> dict[str, Any]:
    return json.loads(CVE_EXAMPLE.read_text(encoding="utf-8"))


@pytest.fixture
def write_json(tmp_path: Path) -> Callable[..., Path]:
    """Write a value (or raw bytes) to a file and return its path."""

    def write(value: Any, name: str = "data.json") -> Path:
        path = tmp_path / name
        if isinstance(value, bytes):
            path.write_bytes(value)
        elif isinstance(value, str):
            path.write_text(value, encoding="utf-8")
        else:
            path.write_text(json.dumps(value), encoding="utf-8")
        return path

    return write


@pytest.fixture
def make_bundle(tmp_path: Path) -> Callable[..., Path]:
    """Create a template bundle folder from a dict of relative paths to contents."""

    def make(files: dict[str, str | bytes], name: str = "bundle") -> Path:
        root = tmp_path / name
        for relative, content in files.items():
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                target.write_bytes(content)
            else:
                target.write_text(content, encoding="utf-8")
        return root

    return make


def pdf_texts(path: Path) -> list[str]:
    """The text of every page, in order."""
    document = pdfium.PdfDocument(str(path))
    try:
        texts = []
        for index in range(len(document)):
            page = document[index].get_textpage()
            texts.append(page.get_text_range())
            page.close()
        return texts
    finally:
        document.close()


@dataclass
class Listener:
    """A local HTTP server that records every request: proof of any network leak."""

    url: str
    hits: list[str] = field(default_factory=list)


@pytest.fixture
def listener() -> Iterator[Listener]:
    hits: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"LISTENER-BODY")

        def log_message(self, *args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Listener(url=f"http://127.0.0.1:{server.server_address[1]}", hits=hits)
    finally:
        server.shutdown()


@pytest.fixture
def canary(tmp_path: Path) -> Path:
    """A secret file outside every bundle. Its text must never reach a PDF."""
    secret = tmp_path / "outside" / "secret.txt"
    secret.parent.mkdir()
    secret.write_text("CANARY-7f3a91-SECRET\n", encoding="utf-8")
    return secret
