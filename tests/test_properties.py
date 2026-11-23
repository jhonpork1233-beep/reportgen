"""Property tests: thousands of generated inputs, and the tool never crashes on any of them."""

from __future__ import annotations

import copy
import json
import tempfile
from pathlib import Path
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from hypothesis_jsonschema import from_schema

from reportgen.bundle import builtin_root, resolve_bundle
from reportgen.errors import DataValidationError, InputError
from reportgen.jsonload import load_json_file
from reportgen.limits import Limits
from reportgen.schema import load_schema, validate_data
from reportgen.templating import PageNumbers, render_html

LIMITS = Limits()
CVE_SCHEMA = load_schema(builtin_root() / "cve-report" / "schema.json", LIMITS)
INVOICE = resolve_bundle("invoice")
INVOICE_SCHEMA = load_schema(builtin_root() / "invoice" / "schema.json", LIMITS)
SAMPLE = json.loads(
    (builtin_root() / "cve-report" / "examples" / "findings.json").read_text("utf-8")
)
SETTINGS = settings(max_examples=150, deadline=None, suppress_health_check=list(HealthCheck))

json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers(-(10**30), 10**30)
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=30),
    lambda children: (
        st.lists(children, max_size=5) | st.dictionaries(st.text(max_size=10), children, max_size=5)
    ),
    max_leaves=30,
)


def write(raw: bytes) -> Path:
    handle = tempfile.NamedTemporaryFile(suffix=".json", delete=False)  # noqa: SIM115
    with handle:
        handle.write(raw)
    return Path(handle.name)


def leaf_pointers(value: Any, pointer: str = "") -> list[str]:
    if isinstance(value, dict):
        return [p for k, v in value.items() for p in leaf_pointers(v, f"{pointer}/{k}")]
    if isinstance(value, list):
        return [p for i, v in enumerate(value) for p in leaf_pointers(v, f"{pointer}/{i}")]
    return [pointer]


POINTERS = leaf_pointers(SAMPLE)


@SETTINGS
@given(raw=st.binary(max_size=400))
def test_random_bytes_load_or_fail_cleanly(raw: bytes) -> None:
    path = write(raw)
    try:
        load_json_file(path, LIMITS)
    except InputError:
        pass
    finally:
        path.unlink()


@SETTINGS
@given(value=json_values)
def test_any_json_value_round_trips_or_is_refused_with_a_reason(value: Any) -> None:
    path = write(json.dumps(value).encode("utf-8"))
    try:
        assert load_json_file(path, LIMITS).value == value
    except InputError as exc:  # control characters or lone surrogates in generated text
        assert exc.issues
        assert all(i.message for i in exc.issues)
    finally:
        path.unlink()


@SETTINGS
@given(pointer=st.sampled_from(POINTERS), value=json_values)
def test_any_mutation_of_the_sample_is_valid_or_explained(pointer: str, value: Any) -> None:
    data = copy.deepcopy(SAMPLE)
    *parents, last = pointer.split("/")[1:]
    node: Any = data
    for part in parents:
        node = node[int(part)] if isinstance(node, list) else node[part]
    node[int(last) if isinstance(node, list) else last] = value
    path = write(json.dumps(data).encode("utf-8"))
    try:
        loaded = load_json_file(path, LIMITS)
        validate_data(loaded, CVE_SCHEMA, LIMITS, template_name="cve-report")
    except (InputError, DataValidationError) as exc:
        assert exc.issues
        assert all(i.pointer == "" or i.pointer.startswith("/") for i in exc.issues)
        assert all(i.message for i in exc.issues)
    finally:
        path.unlink()


@settings(max_examples=40, deadline=None, suppress_health_check=list(HealthCheck))
@given(invoice=from_schema(INVOICE_SCHEMA))
def test_every_valid_invoice_renders(invoice: dict[str, Any]) -> None:
    path = write(json.dumps(invoice).encode("utf-8"))
    try:
        loaded = load_json_file(path, LIMITS)
        validate_data(loaded, INVOICE_SCHEMA, LIMITS, template_name="invoice")
    except InputError:
        return  # generated text may hold control characters the loader rightly refuses
    finally:
        path.unlink()
    page = render_html(INVOICE, invoice, page_numbers=PageNumbers(None, 3), limits=LIMITS)
    assert "Total due" in page
