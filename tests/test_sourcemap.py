"""Mapping JSON Pointers back to lines and columns, and printing untrusted text safely."""

from __future__ import annotations

from reportgen.sourcemap import label_for, pointer_from_path, printable, scan

TEXT = '{\n  "a": [10, {"b/c": "x", "d~e": null}],\n  "é": 1.5\n}'


def test_values_and_keys_are_located() -> None:
    smap = scan(TEXT)
    assert smap.locate("") == (1, 1)
    assert smap.locate("/a") == (2, 8)
    assert smap.locate("/a/0") == (2, 9)
    assert smap.locate("/a/1/b~1c") == (2, 21)
    assert smap.locate("/a/1/d~0e", prefer_key=True) == (2, 26)
    assert smap.locate("/a/1/d~0e") == (2, 33)
    assert smap.locate("/é") == (3, 8)


def test_columns_count_characters_not_bytes() -> None:
    smap = scan('{"中文": "☃", "k": 1}')
    assert smap.locate("/k") == (1, 18)


def test_scan_reports_problems_it_meets() -> None:
    smap = scan('{"x": NaN, "y": 1e999, "z": {"q": 1, "q": 2}}')
    assert [p for p, _, _ in smap.non_standard_numbers] == ["/x", "/y"]
    assert smap.duplicate_keys[0][0] == "/z/q"


def test_pointer_escaping_round_trips() -> None:
    assert pointer_from_path(["a/b", "c~d", 3]) == "/a~1b/c~0d/3"


def test_printable_escapes_control_and_direction_characters() -> None:
    hostile = "ok\x1b[2J" + chr(0x202E) + "gnp.exe"
    shown = printable(hostile)
    assert "\x1b" not in shown
    assert chr(0x202E) not in shown
    assert "\\u001b" in shown
    assert "\\u202e" in shown


def test_label_is_the_enclosing_items_id() -> None:
    data = {"findings": [{"id": "CVE-2024-1", "affected": [{"product": "x"}]}]}
    assert label_for(data, "/findings/0/affected/0/product") == "CVE-2024-1"
    assert label_for(data, "") is None
