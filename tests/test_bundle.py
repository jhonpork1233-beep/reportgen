"""Finding template bundles: built-ins, folders, single files, and their settings."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from reportgen.bundle import builtin_templates, resolve_bundle
from reportgen.errors import ExitCode, TemplateError

PAGE = "<!doctype html><html><body>{{ title }}</body></html>"


def test_builtin_templates_are_listed() -> None:
    assert {"cve-report", "invoice"} <= set(builtin_templates())


def test_builtin_by_name() -> None:
    bundle = resolve_bundle("cve-report")
    assert bundle.builtin
    assert bundle.entry_name == "template.html"
    assert bundle.schema_path is not None
    assert bundle.pdf.title == "/report/title"


def test_folder_with_conventional_names(make_bundle: Callable[..., Path]) -> None:
    root = make_bundle({"template.html": PAGE, "schema.json": "{}"})
    bundle = resolve_bundle(root)
    assert bundle.entry.name == "template.html"
    assert bundle.schema_path is not None
    assert bundle.name == "bundle"


def test_single_file_finds_its_own_schema(make_bundle: Callable[..., Path]) -> None:
    root = make_bundle({"letter.html": PAGE, "letter.schema.json": "{}", "other.html": PAGE})
    bundle = resolve_bundle(root / "letter.html")
    assert bundle.entry.name == "letter.html"
    assert bundle.schema_path is not None
    assert bundle.schema_path.name == "letter.schema.json"


def test_missing_schema_is_a_warning(make_bundle: Callable[..., Path]) -> None:
    bundle = resolve_bundle(make_bundle({"index.html": PAGE}))
    assert any("no schema.json" in w for w in bundle.warnings)


def test_unknown_template_lists_builtins(tmp_path: Path) -> None:
    with pytest.raises(TemplateError) as caught:
        resolve_bundle(tmp_path / "missing")
    assert caught.value.exit_code == ExitCode.TEMPLATE
    assert "cve-report" in (caught.value.hint or "")


def test_ambiguous_folder_is_refused(make_bundle: Callable[..., Path]) -> None:
    with pytest.raises(TemplateError, match="several HTML files"):
        resolve_bundle(make_bundle({"a.html": PAGE, "b.html": PAGE}))


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        ('entry = "nope.html"', "which is missing"),
        ('schema = "nope.json"', "which is missing"),
        ('engine = "mustache"', "not supported"),
        ('[pdf]\ntitle = "report.title"', "must be a JSON Pointer"),
        ("this is not toml", "not valid TOML"),
    ],
)
def test_bad_manifests(make_bundle: Callable[..., Path], manifest: str, message: str) -> None:
    root = make_bundle({"template.html": PAGE, "template.toml": manifest})
    with pytest.raises(TemplateError, match=message):
        resolve_bundle(root)


def test_unknown_manifest_settings_warn(make_bundle: Callable[..., Path]) -> None:
    root = make_bundle({"template.html": PAGE, "template.toml": 'colour = "red"'})
    assert any("unknown settings: colour" in w for w in resolve_bundle(root).warnings)


def test_broad_folders_warn() -> None:
    from reportgen.bundle import _broad_root_warning  # noqa: PLC0415

    assert _broad_root_warning(Path.home())
    assert _broad_root_warning(Path.home() / "Downloads")


def test_other_tools_setting_names_are_accepted(make_bundle: Callable[..., Path]) -> None:
    root = make_bundle(
        {
            "page.html": PAGE,
            "template.toml": 'entrypoint = "page.html"\npage_size = "Letter"\nassets = "assets"',
        }
    )
    bundle = resolve_bundle(root)
    assert bundle.entry.name == "page.html"
    assert bundle.paper == "Letter"
    assert not any("unknown settings" in w for w in bundle.warnings)
