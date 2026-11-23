"""Following the data through a render: which values the template read, and where the values
the schema flagged were printed.

Both happen while the template renders inside the sandbox:

* A read log records every value the template looks up, so the values it never read can be
  listed afterwards (usage.py). Lists record when their items are looped over or picked
  out, so counting a list (| length) does not count as reading its items.
* Values the schema flagged carry a tag. A tagged value prints between three marker
  characters; place_flags() turns each marked value into a <span id> where running text
  allows one, and Chromium records the page of every span.

The marker characters are private use characters that occur nowhere else in the output.
templating.render_page() renders once with the default markers; if the data or the
template already contains any of them, it renders again with characters absent from the
first output, which no input can then contain. Input text is never read as a marker and
never changed.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from markupsafe import Markup, escape

from reportgen.sourcemap import resolve, unescape_token
from reportgen.values import JsonFloat

FLAG_ID_PREFIX = "reportgen-flag-"
DEFAULT_MARKS = (chr(0xE000), chr(0xE001), chr(0xE002))
_PRIVATE_USE = range(0xE000, 0xF900)
_RAW_TEXT = frozenset({"style", "script", "title", "textarea"})
ALL_ITEMS = "*"  # read log key meaning every item of a list was reached


@dataclass
class ReadLog:
    """Which parts of the data the template read while it was rendered.

    Every lookup a template makes passes through the sandbox, so this is a record of the
    template's actual use of the data, not a guess from its source.
    """

    names: set[str] = field(default_factory=set)  # top level names, e.g. {{ name }}
    keys: set[tuple[int, str]] = field(default_factory=set)  # (id of a dict or list, key)
    whole: set[int] = field(default_factory=set)  # containers used as a whole


@dataclass
class FlagState:
    """The marker characters of one render, and how many flagged values it printed.

    Tags 0 to base - 1 are values the schema flagged. Tags from base on are calculations
    printed as written, numbered in the order they were met.
    """

    marks: tuple[str, str, str] = DEFAULT_MARKS
    printed: int = 0
    base: int = 0


@dataclass(frozen=True)
class Unresolved:
    """A calculation the data could not answer, printed as written instead of worked out.

    "fifty thousand" + 1000 has no true result, so the PDF shows fifty thousand + 1000 and
    this record becomes a warning with the page where that text landed.
    """

    expression: str  # the template's expression, such as salary + 1000
    output: str  # what the PDF shows, such as fifty thousand + 1000
    issue: str  # why it was not worked out, in a sentence
    fix: str  # what to do about it
    where: str | None = None  # the template file, line and code
    pointers: tuple[str, ...] = ()  # flagged data values inside it
    pages: tuple[int, ...] = ()  # pages of the PDF where the output landed
    count: int = 1  # how many times this line of the template met the same problem


READS: ContextVar[ReadLog | None] = ContextVar("reportgen_reads", default=None)
FLAGS: ContextVar[FlagState | None] = ContextVar("reportgen_flags", default=None)
# Calculations printed as written during a render; a slot is None once a later calculation
# took it over, as in (salary + 1000) * 12.
UNRESOLVED: ContextVar[list[Unresolved | None] | None] = ContextVar(
    "reportgen_unresolved", default=None
)


def note_read(obj: Any, key: Any) -> None:
    log = READS.get()
    if log is not None and isinstance(obj, dict | list):
        log.keys.add((id(obj), str(key)))


def note_whole(obj: Any) -> None:
    log = READS.get()
    if log is not None and isinstance(obj, dict | list):
        log.whole.add(id(obj))


def note_name(name: str) -> None:
    log = READS.get()
    if log is not None:
        log.names.add(name)


class TrackedList(list[Any]):
    """A list from the data that notes each item the template reaches.

    Looping, picking an item, a slice and reversing each note exactly the items they reach,
    so | first reads one item and a full loop reads them all; `in` checks the whole list.
    Asking only how long the list is, or whether it is empty, reads no item.
    """

    def __iter__(self) -> Any:
        for index, item in enumerate(list.__iter__(self)):
            note_read(self, index)
            yield item

    def __reversed__(self) -> Any:
        for index in range(len(self) - 1, -1, -1):
            note_read(self, index)
            yield list.__getitem__(self, index)

    def __contains__(self, value: object) -> bool:
        note_read(self, ALL_ITEMS)  # `in` checks the list as a whole
        return super().__contains__(value)

    def __getitem__(self, index: Any) -> Any:
        if isinstance(index, slice):
            for reached in range(*index.indices(len(self))):
                note_read(self, reached)
        elif isinstance(index, int) and not isinstance(index, bool):
            note_read(self, index if index >= 0 else len(self) + index)
        return super().__getitem__(index)


def track_lists(node: Any) -> Any:
    """A copy of the data whose lists are TrackedLists; values themselves are kept as is."""
    if isinstance(node, dict):
        return {key: track_lists(value) for key, value in node.items()}
    if isinstance(node, list):
        return TrackedList(track_lists(item) for item in node)
    return node


class FlaggedStr(str):
    rg_flag: int
    rg_pointer: str


class FlaggedInt(int):
    rg_flag: int
    rg_pointer: str


class FlaggedFloat(JsonFloat):
    rg_flag: int
    rg_pointer: str


class FlaggedDecimal(Decimal):
    rg_flag: int
    rg_pointer: str


class AsWritten(FlaggedStr):
    """The text of a calculation printed as written, tagged so its page can be found."""

    note: int  # its place in UNRESOLVED


FLAGGED = (FlaggedStr, FlaggedInt, FlaggedFloat, FlaggedDecimal)
Flagged = FlaggedStr | FlaggedInt | FlaggedFloat | FlaggedDecimal


def flag(value: str | int | float | Decimal, number: int, pointer: str) -> Flagged:
    """A copy of a text or number value that remembers it was flagged, and where it came from.

    A number keeps its spelling from the data file, so the copy prints exactly like it.
    """
    flagged: Flagged
    if isinstance(value, str):
        flagged = FlaggedStr(value)
    elif isinstance(value, int):
        flagged = FlaggedInt(value)
    elif isinstance(value, Decimal):
        flagged = FlaggedDecimal(value)
    else:
        flagged = FlaggedFloat(value, value.text if isinstance(value, JsonFloat) else None)
    flagged.rg_flag = number
    flagged.rg_pointer = pointer
    return flagged


def pointer_of(value: Any) -> str | None:
    """Where in the data a flagged value came from, or None for any other value."""
    return value.rg_pointer if isinstance(value, FLAGGED) else None


def retag(source: Any, result: Any) -> Any:
    """Keep the tag when a flagged value is turned into new text or a new number.

    upper, round, number(2) and arithmetic all produce a new value from a flagged one; the
    new value is where the flagged one shows in the PDF, so it carries the same tag. Safe
    HTML (Markup) and true or false are never tagged.
    """
    if (
        not isinstance(source, FLAGGED)
        or isinstance(result, (*FLAGGED, bool, Markup))
        or not isinstance(result, str | int | float | Decimal)
    ):
        return result
    if isinstance(source, AsWritten) and isinstance(result, str):
        return as_written(result, source.rg_flag, source.note)
    return flag(result, source.rg_flag, source.rg_pointer)


def as_written(text: str, number: int, note: int) -> AsWritten:
    tagged = AsWritten(text)
    tagged.rg_flag = number
    tagged.rg_pointer = ""
    tagged.note = note
    return tagged


def record_unresolved(note: Unresolved, *, takes_over: Sequence[AsWritten] = ()) -> str:
    """Note a calculation printed as written, and return its text tagged for its page.

    When the calculation is built from earlier ones, as in (salary + 1000) * 12, it takes
    over the first one's place, so one warning describes what the PDF really shows.
    """
    notes = UNRESOLVED.get()
    if notes is None:
        return note.output
    if takes_over:
        index = takes_over[0].note
        for earlier in takes_over[1:]:
            notes[earlier.note] = None
        notes[index] = note
    else:
        index = len(notes)
        notes.append(note)
    state = FLAGS.get()
    return as_written(note.output, state.base + index if state is not None else -1, index)


def mark_flagged(data: Any, pointers: Sequence[str]) -> tuple[Any, list[str]]:
    """Copy the data with the text and number values at these pointers tagged.

    Returns the new data and the pointers in tag order (tag n is order[n]). Only the
    containers on each path are copied. Booleans, nulls, lists and objects are not tagged.
    """
    order: list[str] = []
    for pointer in pointers:
        found, value = resolve(data, pointer)
        if not found or isinstance(value, bool) or not isinstance(value, str | int | float):
            continue
        data = _replaced(data, pointer.split("/")[1:], flag(value, len(order), pointer))
        order.append(pointer)
    return data, order


def _replaced(node: Any, tokens: list[str], value: Any) -> Any:
    if not tokens:
        return value
    token = unescape_token(tokens[0])
    if isinstance(node, dict):
        copied = dict(node)
        copied[token] = _replaced(node[token], tokens[1:], value)
        return copied
    items = list(node)
    items[int(token)] = _replaced(node[int(token)], tokens[1:], value)
    return items


def printed_with_marks(value: Any) -> Markup | None:
    """The markup for printing a flagged value between markers, or None when not marking."""
    state = FLAGS.get()
    if state is None or not isinstance(value, FLAGGED) or value.rg_flag < 0:
        return None
    state.printed += 1
    start, middle, end = state.marks
    text = escape(str(value))  # the value itself is escaped; the markers are not HTML
    return Markup(f"{start}{value.rg_flag}{middle}{text}{end}")  # noqa: S704


def marks_collide(page_html: str, state: FlagState) -> bool:
    """Do the marker characters occur in the output other than where reportgen put them?"""
    return any(page_html.count(mark) != state.printed for mark in state.marks)


def free_marks(page_html: str) -> tuple[str, str, str] | None:
    """Three private use characters that occur nowhere in this output, if there are any."""
    present = set(page_html)
    free: list[str] = []
    for code in _PRIVATE_USE:
        if chr(code) not in present:
            free.append(chr(code))
            if len(free) == 3:
                return free[0], free[1], free[2]
    return None


def place_flags(page_html: str, state: FlagState, count: int) -> tuple[str, dict[str, int]]:
    """Turn marked values into <span id> elements where running text allows one.

    Inside a tag, a comment, <style>, <title>, <script> or <textarea> the markers are
    simply removed. Returns the HTML and a map of element id to tag number. Tag numbers are
    checked against the count of flagged values, and any character that is not part of a
    complete marker is kept, so the text of the page is never changed.
    """
    start, middle, end = state.marks
    if start not in page_html:
        return page_html, {}
    tokens = re.compile(
        r"<!--|-->|</?(?:style|script|title|textarea)\b|<|>|"
        + re.escape(start)
        + "([0-9]+)"
        + re.escape(middle)
        + "|"
        + re.escape(end),
        re.IGNORECASE,
    )
    out: list[str] = []
    ids: dict[str, int] = {}
    opened: list[bool | None] = []  # per open marker: span written, no span, or not ours
    last = 0
    html = _HtmlPlace()
    for match in tokens.finditer(page_html):
        token = match.group(0)
        if token[0] not in (start, end):
            html.step(token.lower())
            continue
        out.append(page_html[last : match.start()])
        last = match.end()
        if token == end:
            state_of_open = opened.pop() if opened else None
            if state_of_open is True:
                out.append("</span>")
            elif state_of_open is None:
                out.append(token)  # not a marker reportgen wrote: keep it
            continue
        number = int(match.group(1))
        if number >= count:
            opened.append(None)
            out.append(token)
            continue
        opened.append(html.in_text)
        if html.in_text:
            element = f"{FLAG_ID_PREFIX}{len(ids)}"
            ids[element] = number
            out.append(f'<span id="{element}">')
    out.append(page_html[last:])
    return "".join(out), ids


class _HtmlPlace:
    """Where the scan is in the HTML: running text, a tag, a comment or raw text."""

    def __init__(self) -> None:
        self.in_comment = False
        self.in_tag = False
        self.raw: str | None = None  # inside <style>, <script>, <title> or <textarea>
        self.pending: str | None = None  # a raw text element whose start tag is open

    @property
    def in_text(self) -> bool:
        return not (self.in_comment or self.in_tag or self.raw)

    def step(self, piece: str) -> None:
        """Move past one piece of markup: <!--, -->, <, >, or a raw text element's tag."""
        if self.in_comment:
            self.in_comment = piece != "-->"
        elif self.raw is not None:
            if piece == "</" + self.raw:
                self.raw, self.in_tag = None, True
        elif piece == "<!--":
            self.in_comment = True
        elif piece == ">":
            self.in_tag = False
            self.raw, self.pending = self.pending, None
        elif piece.startswith("<"):
            self.in_tag = True
            self.pending = piece[1:] if piece[1:] in _RAW_TEXT else None
