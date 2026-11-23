"""Which values in the data the template never read, and a short report listing them.

While the template renders, every lookup it makes is recorded (tracking.ReadLog): each
field it reads, each list item it loops over or picks out, and each object or list it
hands whole to a filter such as tojson. A value the template never read cannot be in the
PDF. Those values go into DATA_unusedvalue.md next to the PDF, named after the data file,
so data the template has no place for never disappears without a word.

"Unused" means exactly that: never read. A value the template read only to decide
something, such as {% if active %}, was read, so it is not listed.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from reportgen.sourcemap import escape_token, label_for, printable, resolve
from reportgen.tracking import ALL_ITEMS, ReadLog
from reportgen.values import json_text

MAX_LISTED = 10_000  # values listed at most, so a huge unused branch stays a short report
REPORT_MARK = "<!-- reportgen: values the template did not use -->"  # first line of a report
_INDEX = re.compile(r"/\d+(?=/|$)")


@dataclass(frozen=True)
class UnusedValue:
    """One value the template never read."""

    pointer: str  # /findings/3/notes
    line: int | None  # where it sits in the data file
    item: str | None  # the name of the item it belongs to, such as a finding's id
    value: str  # the value as JSON, shortened when long


@dataclass(frozen=True)
class UnusedGroup:
    """Unused values sharing one place in the data, e.g. every finding's "notes"."""

    pattern: str  # /findings/*/notes; the same as first when there is one value
    count: int
    first: str  # JSON Pointer of the first value
    line: int | None  # where the first value sits in the data file
    example: str  # the first value, shortened
    values: tuple[UnusedValue, ...] = ()  # every value in the group, in data order


def find_unused(data: Any, log: ReadLog) -> tuple[list[str], bool]:
    """JSON Pointers of the values the template never read, highest level first.

    An object or list the template never reached is listed once, not item by item. Inside
    a list the template reached, each item counts only if it was looped over or picked out,
    so counting a list with | length does not count as reading its items. The list stops at
    MAX_LISTED values; the second result says whether it stopped there.
    """
    found: list[str] = []
    if id(data) in log.whole:
        return found, False
    if isinstance(data, dict):
        for key, value in data.items():
            pointer = "/" + escape_token(key)
            if key in log.names or (id(data), key) in log.keys:
                _walk(value, pointer, log, found)
            else:
                found.append(pointer)
    elif isinstance(data, list):  # a data file whose top level is a list
        if "data" in log.names:
            _walk(data, "", log, found)
        elif data:
            found.append("")
    return found[:MAX_LISTED], len(found) > MAX_LISTED


def _walk(node: Any, pointer: str, log: ReadLog, found: list[str]) -> None:
    if id(node) in log.whole or len(found) > MAX_LISTED:
        return
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{pointer}/{escape_token(key)}"
            if (id(node), key) in log.keys:
                _walk(value, child, log, found)
            else:
                found.append(child)
    elif isinstance(node, list):
        every = (id(node), ALL_ITEMS) in log.keys
        reached = [every or (id(node), str(i)) in log.keys for i in range(len(node))]
        if node and not any(reached):
            found.append(pointer)  # the list itself was looked up, but no item was read
            return
        for index, item in enumerate(node):
            child = f"{pointer}/{index}"
            if not reached[index]:
                found.append(child)
            elif isinstance(item, dict | list):
                _walk(item, child, log, found)


def group_unused(
    data: Any, pointers: list[str], locate: Callable[[str], int | None]
) -> list[UnusedGroup]:
    """Group pointers that differ only in list positions: /findings/0/x and /findings/1/x."""
    groups: dict[str, list[str]] = {}
    for pointer in pointers:
        groups.setdefault(_INDEX.sub("/*", pointer), []).append(pointer)
    out = []
    for pattern, members in groups.items():
        values = tuple(
            UnusedValue(
                pointer,
                locate(pointer),
                label_for(data, pointer),
                _preview(resolve(data, pointer)[1]),
            )
            for pointer in members
        )
        first = values[0]
        out.append(
            UnusedGroup(pattern, len(members), first.pointer, first.line, first.value, values)
        )
    return out


def unused_markdown(
    groups: list[UnusedGroup],
    *,
    pdf_name: str,
    data_name: str,
    template: str,
    capped: bool = False,
) -> str:
    """The DATA_unusedvalue.md report: a summary, then every value with its line.

    Its first line marks it as written by reportgen, so reportgen only ever replaces or
    deletes its own report.
    """
    total = sum(g.count for g in groups)
    count = f"{total:,} value{'s' if total != 1 else ''}"
    if capped:
        count = f"at least {total:,} values"
    lines = [
        REPORT_MARK,
        "",
        "# Values the template did not use",
        "",
        f'`{pdf_name}` was made from `{data_name}` with the template "{template}". '
        f"The template never read {count} in `{data_name}`, so "
        f"{'they are' if total != 1 or capped else 'it is'} not in the PDF.",
        "",
        "## Summary",
        "",
        "| Field | Values | First at line |",
        "|---|---|---|",
    ]
    for group in groups:
        field = _cell(group.pattern or "(whole document)")
        lines.append(f"| `{field}` | {group.count:,} | {group.line or ''} |")
    lines += ["", "## Every value", ""]
    for group in groups:
        field = _cell(group.pattern or "(whole document)")
        heading = f"### `{field}`"
        if group.count > 1:
            heading += f" ({group.count:,} values)"
        lines += [heading, "", "| Where in the data | Item | Line | Value |", "|---|---|---|---|"]
        for value in group.values:
            where = _cell(value.pointer or "(whole document)")
            item = _cell(value.item or "")
            lines.append(f"| `{where}` | {item} | {value.line or ''} | `{_cell(value.value)}` |")
        lines.append("")
    if capped:
        lines += [f"The list stops after {MAX_LISTED:,} values; there are more.", ""]
    lines += [
        "How this was decided: reportgen recorded every value the template read while it "
        "filled the page. A value the template read only to decide something, such as "
        "`{% if active %}`, was read, so it is not listed here.",
        "",
    ]
    return "\n".join(lines)


def _preview(value: Any) -> str:
    """The value as JSON, shortened when long, so objects and lists show what is in them."""
    return printable(json_text(value), 120)


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|").replace("`", "'")
