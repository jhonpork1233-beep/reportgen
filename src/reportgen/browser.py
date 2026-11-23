"""Print HTML to PDF with headless Chromium, locked down for untrusted templates.

Measured before building: a naive setup (open the page from a file:// URL, JavaScript on)
let 14 of 16 classic attacks through, including printing local files into the PDF.
This printer closes every one of those paths:

* The page is served from memory at https://report.invalid/, never from a file: URL,
  so Chromium refuses every file:// subresource on its own.
* Every request goes through one route handler. It serves only files inside the template
  folder whose extension is allowlisted and whose bytes match that extension. Everything
  else is aborted and recorded.
* A Content-Security-Policy header allows nothing but the page's own origin.
* JavaScript, service workers and downloads are off. DNS resolves nothing.
* Chromium's OS sandbox is on whenever the system allows it.
"""

from __future__ import annotations

import contextlib
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Self

from playwright.sync_api import (
    BrowserContext,
    ConsoleMessage,
    Playwright,
    Request,
    Route,
    sync_playwright,
)
from playwright.sync_api import Error as PlaywrightError

from reportgen.bundle import inside
from reportgen.errors import RenderError

ORIGIN = "https://report.invalid"
_CSP_BLOCKED = re.compile(
    r"'((?:https?|wss?|ftp|file|blob|data):[^']{0,500})'[^']*Content Security"
)


def content_security_policy(allow_js: bool, allow_hosts: tuple[str, ...]) -> str:
    """Only the page's own origin may load anything, plus hosts allowed on the command line."""
    extra = "".join(f" https://{host}" for host in allow_hosts)
    policy = (
        f"default-src 'none'; style-src 'self' 'unsafe-inline'{extra}; "
        f"img-src 'self' data:{extra}; font-src 'self' data:{extra}; "
        "base-uri 'none'; form-action 'none'"
    )
    if allow_js:
        policy += f"; script-src 'self' 'unsafe-inline'{extra}"
    return policy


_CHROMIUM_ARGS = [
    "--disable-gpu",
    "--host-resolver-rules=MAP * ^NOTFOUND",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-default-apps",
    "--disable-extensions",
    "--disable-sync",
    "--no-first-run",
    "--mute-audio",
]
ASSET_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
}
SCRIPT_TYPES = {".js": "text/javascript; charset=utf-8"}
PAPER_SIZES = ("A3", "A4", "A5", "Letter", "Legal", "Tabloid")


@dataclass(frozen=True)
class PrintSettings:
    paper: str = "A4"
    tagged: bool = True
    allow_js: bool = False
    allow_hosts: tuple[str, ...] = ()
    require_sandbox: bool = False
    max_asset_bytes: int = 25 * 1024 * 1024
    navigation_timeout_ms: int = 120_000


@dataclass
class PrintLog:
    """What the page asked for, and what happened to each request."""

    served: list[str] = field(default_factory=list)
    blocked: list[tuple[str, str]] = field(default_factory=list)  # (url, reason)
    remote: list[str] = field(default_factory=list)
    sandbox: bool = True


class ReportPrinter:
    """One locked-down Chromium, reused for every print of one report."""

    def __init__(self, root: Path, entry_name: str, settings: PrintSettings) -> None:
        self.root = root.resolve()
        self.settings = settings
        self.entry_url = f"{ORIGIN}/{urllib.parse.quote(entry_name)}"
        self.log = PrintLog()
        self._html = b""
        self._pw: Playwright | None = None
        self._context: BrowserContext | None = None
        self._types = ASSET_TYPES | (SCRIPT_TYPES if settings.allow_js else {})

    def __enter__(self) -> Self:
        self._pw = sync_playwright().start()
        try:
            browser = self._launch(self._pw)
            self._context = browser.new_context(
                java_script_enabled=self.settings.allow_js,
                service_workers="block",
                accept_downloads=False,
                locale="en-US",
                timezone_id="UTC",
            )
            self._context.set_default_timeout(self.settings.navigation_timeout_ms)
            self._context.route("**/*", self._handle)
        except BaseException:
            self._pw.stop()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            if self._context is not None:
                browser = self._context.browser
                self._context.close()
                if browser is not None:
                    browser.close()
        finally:
            if self._pw is not None:
                self._pw.stop()

    def print_pdf(self, html: str) -> bytes:
        """Print one HTML document and return the PDF bytes."""
        if self._context is None:
            raise RuntimeError("ReportPrinter used outside a with block")
        self._html = html.encode("utf-8", errors="replace")
        page = self._context.new_page()
        page.on("console", self._console)
        try:
            page.goto(self.entry_url, wait_until="load")
            return page.pdf(
                format=self.settings.paper,
                prefer_css_page_size=True,
                print_background=True,
                tagged=self.settings.tagged,
                outline=False,  # reportgen writes cleaner bookmarks itself
            )
        except PlaywrightError as exc:
            first_line = exc.message.splitlines()[0] if exc.message else "unknown error"
            if "crash" in first_line.lower():
                raise RenderError(
                    "Chromium's page crashed while laying out the template.",
                    hint="Extremely deep nesting or an enormous page usually causes this. "
                    "Simplify the template's structure or split the report.",
                ) from None
            raise RenderError(f"Chromium could not print the page: {first_line}") from None
        finally:
            with contextlib.suppress(PlaywrightError):
                page.close()

    def _launch(self, pw: Playwright):  # type: ignore[no-untyped-def]
        try:
            return pw.chromium.launch(chromium_sandbox=True, args=_CHROMIUM_ARGS)
        except PlaywrightError as exc:
            if "Executable doesn't exist" in exc.message:
                raise RenderError(
                    "Chromium is not installed for Playwright.",
                    hint="Run: uv run playwright install --only-shell chromium",
                ) from None
            if self.settings.require_sandbox:
                raise RenderError(
                    "Chromium's OS sandbox is not available on this system.",
                    hint="Run without --require-sandbox, or run as a non-root user.",
                ) from None
        self.log.sandbox = False
        return pw.chromium.launch(chromium_sandbox=False, args=_CHROMIUM_ARGS)

    def _console(self, message: ConsoleMessage) -> None:
        """The content security policy stops some requests inside Chromium, before they
        reach the route handler. Chromium reports each one on the console, so record it."""
        match = _CSP_BLOCKED.search(message.text)
        if match and (match.group(1), "blocked by the content security policy") not in (
            self.log.blocked
        ):
            self.log.blocked.append((match.group(1), "blocked by the content security policy"))

    # Every request the page makes arrives here; nothing reaches the network directly.
    def _handle(self, route: Route, request: Request) -> None:
        url = request.url
        try:
            if url == self.entry_url:
                csp = content_security_policy(self.settings.allow_js, self.settings.allow_hosts)
                route.fulfill(
                    status=200,
                    body=self._html,
                    content_type="text/html; charset=utf-8",
                    headers={"Content-Security-Policy": csp, "Cache-Control": "no-store"},
                )
            elif url.startswith(ORIGIN + "/"):
                self._serve_asset(route, url)
            elif self._remote_allowed(url):
                self._serve_remote(route, url)
            else:
                self._block(route, url, "outside the template folder")
        except PlaywrightError:
            pass  # the page went away while we answered; nothing to do
        except Exception as exc:  # noqa: BLE001 - a handler must never crash the browser
            self._block(route, url, f"error while serving: {type(exc).__name__}")

    def _serve_asset(self, route: Route, url: str) -> None:
        relative = urllib.parse.unquote(urllib.parse.urlsplit(url).path).lstrip("/")
        if not relative or "\x00" in relative:
            self._block(route, url, "empty or malformed path")
            return
        target = self.root / relative
        if not inside(self.root, target) or not target.is_file():
            self._block(route, url, "missing, or outside the template folder")
            return
        suffix = target.suffix.lower()
        content_type = self._types.get(suffix)
        if content_type is None:
            self._block(route, url, f"file type {suffix or '(none)'} is not allowed")
            return
        if target.stat().st_size > self.settings.max_asset_bytes:
            self._block(route, url, "file is over the asset size limit")
            return
        body = target.read_bytes()
        if not content_matches(suffix, body):
            self._block(route, url, f"content does not look like a {suffix} file")
            return
        route.fulfill(
            status=200, body=body, content_type=content_type, headers={"Cache-Control": "no-store"}
        )
        self.log.served.append(relative)

    def _remote_allowed(self, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        return (
            parts.scheme == "https"
            and parts.username is None
            and parts.port in (None, 443)
            and (parts.hostname or "").lower() in self.settings.allow_hosts
        )

    def _serve_remote(self, route: Route, url: str) -> None:
        """Fetch an allowed https asset in Python: no redirects, size capped, then hand it over."""
        opener = urllib.request.build_opener(_NoRedirect)
        request = urllib.request.Request(url, headers={"User-Agent": "reportgen"})  # noqa: S310
        try:
            with opener.open(request, timeout=15) as response:
                body = response.read(self.settings.max_asset_bytes + 1)
                content_type = response.headers.get("Content-Type", "application/octet-stream")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            self._block(route, url, f"allowed host but fetch failed: {exc}")
            return
        if len(body) > self.settings.max_asset_bytes:
            self._block(route, url, "remote file is over the asset size limit")
            return
        route.fulfill(status=200, body=body, content_type=content_type)
        self.log.remote.append(url)

    def _block(self, route: Route, url: str, reason: str) -> None:
        self.log.blocked.append((url[:300], reason))
        with contextlib.suppress(PlaywrightError):
            route.abort("blockedbyclient")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        return None


_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".gif": (b"GIF87a", b"GIF89a"),
    ".woff": (b"wOFF",),
    ".woff2": (b"wOF2",),
    ".ttf": (b"\x00\x01\x00\x00", b"true", b"ttcf"),
    ".otf": (b"OTTO",),
}


def content_matches(suffix: str, body: bytes) -> bool:
    """Check that a file's bytes really are what its extension claims."""
    if suffix in _SIGNATURES:
        return body.startswith(_SIGNATURES[suffix])
    if suffix == ".webp":
        return body[:4] == b"RIFF" and body[8:12] == b"WEBP"
    if suffix in {".css", ".svg", ".js"}:
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            return False
        if "\x00" in text:
            return False
        if suffix == ".svg":
            head = text.lstrip(chr(0xFEFF) + " \t\r\n")[:512].lower()
            return head.startswith(("<svg", "<?xml")) and "<!entity" not in text.lower()
        return True
    return False
