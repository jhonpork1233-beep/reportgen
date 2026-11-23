"""Find a template bundle: its entry page, schema, assets and settings.

A bundle is a folder, so switching templates never needs a code change:

    my-template/
      template.html     entry page (Jinja2), may include partials from the same folder
      schema.json       optional JSON Schema 2020-12 describing the data it needs
      template.toml     optional settings: name, version, entry, schema, paper, PDF metadata
      assets/           stylesheets, fonts and images the page links to with relative URLs
      examples/         sample data; examples/invalid/ holds data that must be rejected

A template can also be given as a single HTML file (its folder becomes the bundle) or as
the name of a template that ships with reportgen, such as "cve-report".
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from reportgen.errors import TemplateError

MANIFEST_NAME = "template.toml"
ENTRY_CANDIDATES = ("template.html", "template.html.j2", "index.html", "report.html")
TEMPLATE_SUFFIXES = (".html", ".htm", ".j2", ".jinja", ".jinja2")
SUPPORTED_ENGINES = ("jinja2",)
_ALIASES = {"entrypoint": "entry", "page_size": "paper"}
_KNOWN_KEYS = {
    "name",
    "version",
    "description",
    "entry",
    "schema",
    "engine",
    "paper",
    "outline_depth",
    "pdf",
}
_PDF_KEYS = ("title", "author", "subject", "keywords", "date")


@dataclass(frozen=True)
class PdfFields:
    """JSON Pointers into the data that fill the PDF's own metadata."""

    title: str | None = None
    author: str | None = None
    subject: str | None = None
    keywords: str | None = None
    date: str | None = None


@dataclass(frozen=True)
class TemplateBundle:
    name: str
    version: str
    description: str
    root: Path
    entry: Path
    schema_path: Path | None
    engine: str
    paper: str
    pdf: PdfFields
    builtin: bool
    warnings: tuple[str, ...] = field(default_factory=tuple)
    outline_depth: int = 2  # bookmark headings h1 to h{outline_depth}

    @property
    def entry_name(self) -> str:
        """The entry page's path inside the bundle, with forward slashes."""
        return self.entry.relative_to(self.root).as_posix()

    def examples(self) -> tuple[list[Path], list[Path]]:
        """Sample data shipped with the bundle: (valid files, files that must be rejected)."""
        folder = self.root / "examples"
        valid = sorted(folder.glob("*.json")) if folder.is_dir() else []
        invalid_folder = folder / "invalid"
        invalid = sorted(invalid_folder.glob("*.json")) if invalid_folder.is_dir() else []
        return valid, invalid


def builtin_root() -> Path:
    """The folder holding the templates that ship inside the package."""
    return Path(str(resources.files("reportgen") / "templates"))


def builtin_templates() -> list[str]:
    root = builtin_root()
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("_"))


def resolve_bundle(spec: str | Path) -> TemplateBundle:
    """Turn a folder, an HTML file or a built-in name into a checked TemplateBundle."""
    path = Path(spec)
    builtin = False
    if path.exists():
        path = path.resolve()
    elif str(spec) in builtin_templates():
        path = (builtin_root() / str(spec)).resolve()
        builtin = True
    else:
        known = ", ".join(builtin_templates()) or "none"
        raise TemplateError(
            f"Template not found: {spec}",
            hint=f"Give a template folder or HTML file, or a built in name ({known}).",
        )

    if path.is_file():
        root, entry_hint = path.parent, path
    else:
        root, entry_hint = path, None

    manifest = _read_manifest(root)
    warnings = list(manifest.pop("_warnings", []))
    entry = _find_entry(root, manifest, entry_hint)
    schema_path = _find_schema(root, manifest, entry)
    if schema_path is None:
        warnings.append(
            "This template has no schema.json, so the data only gets the basic safety "
            "checks. Add a schema to get precise errors for missing or wrong fields."
        )
    engine = str(manifest.get("engine", "jinja2"))
    if engine not in SUPPORTED_ENGINES:
        raise TemplateError(
            f'Template engine "{engine}" is not supported.',
            hint=f"Supported engines: {', '.join(SUPPORTED_ENGINES)}.",
        )
    warnings.extend(_broad_root_warning(root))
    pdf_table = manifest.get("pdf", {})
    pdf = PdfFields(**{k: _pointer(pdf_table.get(k), k) for k in _PDF_KEYS})
    depth = manifest.get("outline_depth", 2)
    if not isinstance(depth, int) or isinstance(depth, bool) or not 0 <= depth <= 6:
        raise TemplateError(
            f"In {MANIFEST_NAME}, outline_depth must be a whole number from 0 to 6."
        )
    return TemplateBundle(
        name=str(manifest.get("name", root.name if entry_hint is None else entry.stem)),
        version=str(manifest.get("version", "0")),
        description=str(manifest.get("description", "")),
        root=root,
        entry=entry,
        schema_path=schema_path,
        engine=engine,
        paper=str(manifest.get("paper", "A4")),
        pdf=pdf,
        builtin=builtin,
        warnings=tuple(warnings),
        outline_depth=depth,
    )


def inside(root: Path, candidate: Path) -> bool:
    """True when candidate, after following links, is root or something inside it."""
    try:
        return candidate.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _read_manifest(root: Path) -> dict[str, Any]:
    path = root / MANIFEST_NAME
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise TemplateError(f"{MANIFEST_NAME} is not valid TOML: {exc}") from None
    for alias, key in _ALIASES.items():  # other tools' names for the same settings
        if alias in data and key not in data:
            data[key] = data.pop(alias)
    unknown = sorted(set(data) - _KNOWN_KEYS - set(_ALIASES) - {"assets"})
    if unknown:
        data["_warnings"] = [f"{MANIFEST_NAME} has unknown settings: {', '.join(unknown)}."]
    if "pdf" in data and not isinstance(data["pdf"], dict):
        raise TemplateError(f"In {MANIFEST_NAME}, [pdf] must be a table.")
    return data


def _find_entry(root: Path, manifest: dict[str, Any], entry_hint: Path | None) -> Path:
    if entry_hint is not None:
        entry = entry_hint
    elif "entry" in manifest:
        entry = root / str(manifest["entry"])
        if not entry.is_file():
            raise TemplateError(
                f"{MANIFEST_NAME} names entry {manifest['entry']}, which is missing."
            )
    else:
        found = [root / name for name in ENTRY_CANDIDATES if (root / name).is_file()]
        if not found:
            pages = [p for p in root.iterdir() if p.is_file() and p.suffix in TEMPLATE_SUFFIXES]
            if len(pages) == 1:
                found = pages
            elif not pages:
                raise TemplateError(f"No HTML template found in {root}.")
            else:
                names = ", ".join(sorted(p.name for p in pages))
                raise TemplateError(
                    f"{root} holds several HTML files ({names}) and none is template.html.",
                    hint=f'Name the entry page in {MANIFEST_NAME} with entry = "...".',
                )
        entry = found[0]
    if not inside(root, entry):
        raise TemplateError(f"The entry page {entry} lies outside its template folder.")
    return entry.resolve()


def _find_schema(root: Path, manifest: dict[str, Any], entry: Path) -> Path | None:
    if "schema" in manifest:
        schema = root / str(manifest["schema"])
        if not schema.is_file():
            raise TemplateError(
                f"{MANIFEST_NAME} names schema {manifest['schema']}, which is missing."
            )
    else:
        candidates = [
            entry.with_name(entry.name.split(".")[0] + ".schema.json"),
            root / "schema.json",
        ]
        found = next((c for c in candidates if c.is_file()), None)
        if found is None:
            return None
        schema = found
    if not inside(root, schema):
        raise TemplateError(f"The schema {schema} lies outside its template folder.")
    return schema.resolve()


def _pointer(value: Any, key: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not (value == "" or value.startswith("/")):
        raise TemplateError(
            f'In {MANIFEST_NAME}, pdf.{key} must be a JSON Pointer such as "/report/title".'
        )
    return value


def _broad_root_warning(root: Path) -> list[str]:
    home = Path.home().resolve()
    broad = {home, *(home / n for n in ("Downloads", "Desktop", "Documents"))}
    if root.resolve() in broad or root.resolve().parent == root.resolve():
        return [
            f"The template sits directly in {root}. Images, fonts and stylesheets anywhere in "
            "that folder are reachable by the template. Give the template its own folder."
        ]
    return []
