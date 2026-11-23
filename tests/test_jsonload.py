"""The safe loader: every hostile input becomes exit 3 with a precise message, never a crash."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from reportgen.errors import ExitCode, InputError
from reportgen.jsonload import load_json_file
from reportgen.limits import Limits


def load(path: Path, **overrides: int) -> object:
    return load_json_file(path, Limits(**overrides)).value  # type: ignore[arg-type]


def everything(error: InputError) -> str:
    """The message, hint and every issue, as one string to search."""
    parts = [error.message, error.hint or ""]
    parts += [f"{i.pointer} {i.message} {i.line}:{i.column}" for i in error.issues]
    return " | ".join(parts)


def test_valid_json_loads(write_json: Callable[..., Path]) -> None:
    assert load(write_json(b'{"a": [1, 2.5, "x", null, true]}')) == {"a": [1, 2.5, "x", None, True]}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param(b"[" * 100_000 + b"]" * 100_000, "nested too deeply", id="nesting-100k"),
        pytest.param(b"[" * 70 + b"]" * 70, "Nested deeper than 64", id="nesting-70"),
        pytest.param(b'{"cvss": NaN}', "NaN is not allowed", id="nan"),
        pytest.param(b'{"cvss": -Infinity}', "-Infinity is not allowed", id="infinity"),
        pytest.param(b'{"x": 1e400}', "too large", id="float-overflow"),
        pytest.param(b'{"n": ' + b"9" * 80 + b"}", "80 digits, more than the fixed", id="huge-int"),
        pytest.param(b'{"t": "a\\ud800b"}', "unpaired UTF-16 surrogate", id="lone-surrogate"),
        pytest.param(b'{"a": "\xff"}', "not valid UTF-8", id="invalid-utf8"),
        pytest.param(b"   \n ", "is empty", id="empty"),
        pytest.param(b'{"a": 1,}', "not valid JSON", id="trailing-comma"),
    ],
)
def test_hostile_input_is_rejected(
    write_json: Callable[..., Path], raw: bytes, expected: str
) -> None:
    with pytest.raises(InputError) as caught:
        load(write_json(raw))
    assert caught.value.exit_code == ExitCode.INPUT
    assert expected in everything(caught.value)


def test_duplicate_key_points_at_the_second_key(write_json: Callable[..., Path]) -> None:
    raw = b'{\n  "findings": [\n    {"id": "CVE-1",\n     "id": "CVE-2"}\n  ]\n}'
    with pytest.raises(InputError) as caught:
        load(write_json(raw))
    issue = caught.value.issues[0]
    assert issue.message == 'The key "id" appears twice in the same object.'
    assert "Keep one of them" in (issue.hint or "")
    assert issue.pointer == "/findings/0/id"
    assert (issue.line, issue.column) == (4, 6)


@pytest.mark.parametrize(
    ("raw", "message", "hint"),
    [
        pytest.param(b'{"a": 1,}', "comma after the last item", "Remove it", id="trailing-comma"),
        pytest.param(b"[1, 2,]", "comma after the last item", "Remove it", id="trailing-array"),
        pytest.param(b'{/* x */"a": 1}', "does not allow comments", "Remove the", id="comment"),
        pytest.param(b'{"a": 1}\n{"b": 2}', "More text follows", "exactly one", id="two-docs"),
        pytest.param(b'{"a": "abc', "never closed", "cut off", id="unterminated"),
        pytest.param(b'{"a": ', "ends where a value should be", "cut off", id="truncated"),
        pytest.param(b'{"a": undefined}', "undefined is not a JSON value", "null", id="undefined"),
        pytest.param(b'{"a": True}', "True is not a JSON value", "lower case", id="python-true"),
        pytest.param(b"{'a': 1}", "need double quotes", "single quotes", id="single-quotes"),
        pytest.param(b"{a: 1}", "a needs double quotes", 'Write "a"', id="bare-name"),
        pytest.param(b'{"a": 000123}', "000123 starts with a zero", "Write 123", id="zeros"),
        pytest.param(b'{"a": "x\\qy"}', '"\\q" is not an escape', "backslash", id="escape"),
        pytest.param(b'{"a": "x\ny"}', "a line break typed directly", "\\n", id="raw-newline"),
        pytest.param(b'{"a": 1 "b": 2}', "a comma or a closing", "missing comma", id="no-comma"),
    ],
)
def test_syntax_errors_say_what_is_wrong_and_how_to_fix_it(
    write_json: Callable[..., Path], raw: bytes, message: str, hint: str
) -> None:
    with pytest.raises(InputError) as caught:
        load(write_json(raw))
    issue = caught.value.issues[0]
    assert message in issue.message
    assert hint in (issue.hint or "")
    assert issue.line is not None


def test_syntax_error_has_line_and_column(write_json: Callable[..., Path]) -> None:
    with pytest.raises(InputError) as caught:
        load(write_json(b'{"a": 1,\n "b": }'))
    issue = caught.value.issues[0]
    assert (issue.line, issue.column) == (2, 7)


def test_issue_names_the_enclosing_item(write_json: Callable[..., Path]) -> None:
    raw = b'{"findings": [{"id": "CVE-2024-1", "title": "bad \\ud800"}]}'
    with pytest.raises(InputError) as caught:
        load(write_json(raw))
    assert caught.value.issues[0].label == "CVE-2024-1"


def test_limits_are_enforced(write_json: Callable[..., Path]) -> None:
    path = write_json({"a": "x" * 50, "b": list(range(30))})
    for overrides, expected in (
        ({"max_input_bytes": 20}, "over the"),
        ({"max_string_chars": 10}, "50 characters long"),
        ({"max_nodes": 10}, "more than 10 values"),
    ):
        with pytest.raises(InputError) as caught:
            load(path, **overrides)
        assert expected in everything(caught.value)


def test_missing_file_and_folder(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="not found"):
        load(tmp_path / "nope.json")
    with pytest.raises(InputError, match="is a folder"):
        load(tmp_path)


def test_byte_order_mark_is_accepted(write_json: Callable[..., Path]) -> None:
    assert load(write_json(b"\xef\xbb\xbf" + b'{"a": 1}')) == {"a": 1}


def test_utf16_from_powershell_is_converted_with_a_warning(
    write_json: Callable[..., Path],
) -> None:
    loaded = load_json_file(write_json('{"a": "hé"}'.encode("utf-16")), Limits())
    assert loaded.value == {"a": "hé"}
    assert "UTF-16" in loaded.warnings[0]


def test_direction_controls_load_with_a_warning(write_json: Callable[..., Path]) -> None:
    loaded = load_json_file(write_json(b'{"t": "abc\\u202edef"}'), Limits())
    assert loaded.value == {"t": "abc" + chr(0x202E) + "def"}
    assert "/t" in loaded.warnings[0]


def test_large_integers_stay_exact(write_json: Callable[..., Path]) -> None:
    """orjson would round this to a float; the stdlib parser keeps it exact."""
    assert load(write_json(b'{"n": 1234567890123456789012345}')) == {"n": 1234567890123456789012345}


def test_control_characters_are_printed_with_a_warning(write_json: Callable[..., Path]) -> None:
    raw = b'{"t": "a\\u0007b", "w": "it\\u0092s", "\\u0001k": 1}'
    loaded = load_json_file(write_json(raw), Limits())
    assert loaded.value["t"] == "a\x07b"  # kept as it is
    warning = next(w for w in loaded.warnings if "Control characters" in w)
    assert "/t (U+0007)" in warning
    assert "(in the key)" in warning
    assert 'U+0092 was probably meant to be "\u2019"' in warning


def test_a_fixed_limit_says_it_is_fixed(write_json: Callable[..., Path]) -> None:
    with pytest.raises(InputError) as caught:
        load_json_file(write_json([1, 2, 3, 4]), Limits(max_nodes=3))
    assert caught.value.hint == "This limit is fixed. Split the data into smaller files."
