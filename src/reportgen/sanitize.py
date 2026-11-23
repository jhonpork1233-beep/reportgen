"""Clean HTML that arrives inside data fields.

Templates print data with autoescaping, so markup in data shows up as text. When a field
is meant to carry formatting, the template opts in with the safe_html filter, and the
value passes through nh3 (a Rust HTML sanitizer) with a small allowlist. Links may only
use https or mailto, because a javascript: or file: link would survive into the PDF.
"""

from __future__ import annotations

import re

import nh3
from markupsafe import Markup

_TAG = re.compile(r"<\s*([A-Za-z][A-Za-z0-9-]*)")
_LINK = re.compile(r"""\b(?:href|src)\s*=\s*["']?\s*([A-Za-z][A-Za-z0-9+.-]*):""", re.IGNORECASE)

ALLOWED_TAGS = {
    "a",
    "abbr",
    "b",
    "blockquote",
    "br",
    "code",
    "em",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "i",
    "kbd",
    "li",
    "mark",
    "ol",
    "p",
    "pre",
    "s",
    "small",
    "span",
    "strong",
    "sub",
    "sup",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "u",
    "ul",
}
ALLOWED_ATTRIBUTES = {
    "*": {"lang", "dir"},
    "a": {"href", "title"},
    "abbr": {"title"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan", "scope"},
}
ALLOWED_URL_SCHEMES = {"https", "mailto"}


def clean_html(value: object) -> Markup:
    """Return sanitized HTML that is safe to place in the report as markup."""
    if value is None:
        return Markup("")
    cleaned = nh3.clean(
        str(value),
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        url_schemes=ALLOWED_URL_SCHEMES,
        link_rel="noopener noreferrer",
        strip_comments=True,
    )
    return Markup(cleaned)  # noqa: S704 - this is the output of the sanitizer above


def removed_parts(raw: str) -> list[str]:
    """What clean_html takes out of this markup, in words: <script>, an http: link.

    It is a quick scan for the warning, not the sanitizer itself: tags that are not on the
    allowlist, and links whose scheme is not allowed.
    """
    tags = sorted({t.lower() for t in _TAG.findall(raw)} - ALLOWED_TAGS)
    schemes = sorted({s.lower() for s in _LINK.findall(raw)} - ALLOWED_URL_SCHEMES)
    removed = [f"<{tag}>" for tag in tags[:4]]
    removed += [f"a link starting {scheme}:" for scheme in schemes[:2]]
    return removed
