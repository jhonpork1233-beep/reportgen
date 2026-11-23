"""Validation: every problem at once, in plain words, at the right line."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from reportgen.bundle import builtin_root
from reportgen.errors import DataValidationError, ExitCode, TemplateError
from reportgen.jsonload import load_json_file
from reportgen.limits import Limits
from reportgen.schema import check_data, load_schema, validate_data

SCHEMA = load_schema(builtin_root() / "cve-report" / "schema.json", Limits())


def check(data: Any, write_json: Callable[..., Path], **limits: int) -> None:
    path = write_json(json.dumps(data, indent=2))
    loaded = load_json_file(path, Limits())
    validate_data(loaded, SCHEMA, Limits(**limits), template_name="cve-report")  # type: ignore[arg-type]


def problems(data: Any, write_json: Callable[..., Path]) -> DataValidationError:
    with pytest.raises(DataValidationError) as caught:
        check(data, write_json)
    assert caught.value.exit_code == ExitCode.SCHEMA
    return caught.value


def test_sample_data_is_valid(cve_data: dict[str, Any], write_json: Callable[..., Path]) -> None:
    check(cve_data, write_json)


def test_misspelled_key_gets_did_you_mean(
    cve_data: dict[str, Any], write_json: Callable[..., Path]
) -> None:
    data = copy.deepcopy(cve_data)
    data["findngs"] = data.pop("findings")
    error = problems(data, write_json)
    unknown = next(i for i in error.issues if i.pointer == "/findngs")
    assert unknown.message == 'Unknown property "findngs".'
    assert unknown.hint == 'Did you mean "findings"?'
    assert unknown.line is not None
    assert any("findings" in i.message for i in error.issues)  # and the missing one


def test_custom_messages_from_the_schema(
    cve_data: dict[str, Any], write_json: Callable[..., Path]
) -> None:
    data = copy.deepcopy(cve_data)
    data["findings"][0]["id"] = "CVE-2024-1"
    data["findings"][0]["references"][0]["url"] = "javascript:alert(1)"
    data["findings"][1]["cvss"]["score"] = 5.0  # but severity says Critical
    error = problems(data, write_json)
    messages = {i.pointer: i.message for i in error.issues}
    assert messages["/findings/0/id"] == "Must be a CVE ID such as CVE-2024-3400."
    assert "https://" in messages["/findings/0/references/0/url"]
    assert messages["/findings/1/cvss/score"].startswith("A Critical finding needs")


def test_lookalike_characters_are_named(
    cve_data: dict[str, Any], write_json: Callable[..., Path]
) -> None:
    fullwidth = "".join(chr(0xFF10 + int(d)) for d in "2024")  # looks like 2024
    data = copy.deepcopy(cve_data)
    data["findings"][0]["id"] = f"CVE-{fullwidth}-3400"
    error = problems(data, write_json)
    issue = next(i for i in error.issues if i.pointer == "/findings/0/id")
    assert issue.message == "Must be a CVE ID such as CVE-2024-3400."
    assert "U+FF12 (FULLWIDTH DIGIT TWO)" in (issue.hint or "")
    assert '"CVE-2024-3400", which matches' in (issue.hint or "")


def test_enum_case_mistake_is_explained(
    cve_data: dict[str, Any], write_json: Callable[..., Path]
) -> None:
    data = copy.deepcopy(cve_data)
    data["findings"][2]["severity"] = "critical"
    error = problems(data, write_json)
    issue = next(i for i in error.issues if i.pointer == "/findings/2/severity")
    assert issue.hint == 'Did you mean "Critical"? Names are case sensitive.'
    assert issue.label == data["findings"][2]["id"]


def test_missing_required_property(
    cve_data: dict[str, Any], write_json: Callable[..., Path]
) -> None:
    data = copy.deepcopy(cve_data)
    del data["findings"][3]["remediation"]
    error = problems(data, write_json)
    assert any(i.message == 'Missing required property "remediation".' for i in error.issues)


def test_errors_are_sorted_by_position_and_capped(
    cve_data: dict[str, Any], write_json: Callable[..., Path]
) -> None:
    data = copy.deepcopy(cve_data)
    for finding in data["findings"]:
        finding["id"] = "nope"
        finding["severity"] = "Severe"
    with pytest.raises(DataValidationError) as caught:
        check(data, write_json, max_errors_shown=10)
    error = caught.value
    assert len(error.issues) == 10
    assert error.total_issues >= 2 * len(data["findings"])
    lines = [i.line or 0 for i in error.issues]
    assert lines == sorted(lines)


def test_format_is_checked(cve_data: dict[str, Any], write_json: Callable[..., Path]) -> None:
    data = copy.deepcopy(cve_data)
    data["report"]["generated_at"] = "yesterday"
    error = problems(data, write_json)
    assert any("is not a valid date-time" in i.message for i in error.issues)


def test_invalid_schema_is_a_template_error(write_json: Callable[..., Path]) -> None:
    with pytest.raises(TemplateError, match="not a valid JSON Schema"):
        load_schema(write_json({"type": "objectt"}, "schema.json"), Limits())


def test_remote_references_are_never_fetched(write_json: Callable[..., Path]) -> None:
    schema = load_schema(
        write_json({"$ref": "https://example.invalid/schema.json"}, "schema.json"), Limits()
    )
    loaded = load_json_file(write_json({"a": 1}), Limits())
    with pytest.raises(TemplateError) as caught:
        validate_data(loaded, schema, Limits(), template_name="t")
    assert "https://example.invalid/schema.json" in caught.value.message
    assert "never fetches remote schemas" in (caught.value.hint or "")


def test_unique_item_properties_refuses_duplicate_ids(
    cve_data: dict[str, Any], write_json: Callable[..., Path]
) -> None:
    data = copy.deepcopy(cve_data)
    data["findings"][5]["id"] = data["findings"][1]["id"]
    error = problems(data, write_json)
    issue = next(i for i in error.issues if i.pointer == "/findings/5/id")
    assert "more than once" in issue.message
    assert "item 1" in issue.message
    assert issue.line is not None


def test_check_data_lists_problems_with_value_and_expectation(
    cve_data: dict[str, Any], write_json: Callable[..., Path]
) -> None:
    data = copy.deepcopy(cve_data)
    data["findings"][0]["cvss"]["score"] = 11.5
    data["findngs"] = data.pop("findings")[:1]
    loaded = load_json_file(write_json(json.dumps(data, indent=2)), Limits())
    check = check_data(loaded, SCHEMA, Limits())  # never raises; rendering decides
    by_pointer = {i.pointer: i for i in check.issues}
    assert check.total == len(check.issues) >= 2
    missing = by_pointer[""]
    assert (missing.value, missing.expected) == (None, 'a "findings" property')
    unknown = by_pointer["/findngs"]
    assert unknown.value is None  # the problem is the name, not a value
    assert unknown.expected == "only the properties the schema defines"
