"""Render a bundle's HTML with the data, inside a hardened Jinja2 sandbox.

Templates may come from someone else, so they are treated as untrusted code:

* ImmutableSandboxedEnvironment blocks access to Python internals (the classic
  ''.__class__.__mro__ escape) and any method that modifies data.
* Autoescaping is on, so data is always text unless a template asks for safe_html.
* Powers (**) are capped, lipsum is removed, and the HTML output is capped while it
  streams. Endless loops are stopped by the worker's wall clock timeout.
* Includes and extends are confined to the bundle folder, links followed.

The PDF only shows what the data says. A calculation is worked out when both sides are
real numbers. When one is not, as in "fifty thousand" + 1000, the PDF shows the calculation
as written, fifty thousand + 1000, and a warning names the value, the template line and the
page. So * never repeats a value from the data (repeating text written in the template,
'-' * 40, is fine), + never glues two numbers written as text into one, and | int or
| float never turn text into an invented 0. A condition or a loop that the data cannot
answer stops the render with a clear error instead: either branch of an if, or skipping a
loop, would print something the data does not say.

Values print as the data file writes them (values.value_text): 1.50 as 1.50, true as true,
a list as JSON. | decimal gives the exact value of a number for money, and
| round(2, "half_up") rounds it the everyday way; nothing else changes how numbers round.

Two behaviours make templates pleasant to write:

* JSON keys win over Python method names, so a field called "items" or "values" works.
* A missing value is quiet in if, for and default, so optional sections just disappear.
  Printing one leaves a blank and a warning that names the field and the template line,
  so a misspelt field never goes unnoticed, and the report is still printed.
"""

from __future__ import annotations

import functools
import inspect
import json
import re
from collections.abc import Callable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import (
    ROUND_CEILING,
    ROUND_FLOOR,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    Decimal,
    InvalidOperation,
    localcontext,
)
from pathlib import Path
from types import TracebackType
from typing import Any, override

import jinja2
from jinja2 import ChainableUndefined, FileSystemLoader, TemplateNotFound, nodes, pass_eval_context
from jinja2.compiler import CodeGenerator, Frame
from jinja2.exceptions import SecurityError
from jinja2.filters import do_float, do_int, do_round, make_attrgetter, sync_do_join
from jinja2.idtracking import VAR_LOAD_ALIAS, VAR_LOAD_RESOLVE
from jinja2.nodes import EvalContext
from jinja2.sandbox import ImmutableSandboxedEnvironment
from markupsafe import Markup

from reportgen import __version__
from reportgen.bundle import TemplateBundle, inside
from reportgen.errors import TemplateError
from reportgen.limits import MB, Limits
from reportgen.sanitize import clean_html, removed_parts
from reportgen.sourcemap import printable
from reportgen.tracking import (
    ALL_ITEMS,
    DEFAULT_MARKS,
    FLAGS,
    READS,
    UNRESOLVED,
    AsWritten,
    FlagState,
    ReadLog,
    Unresolved,
    free_marks,
    marks_collide,
    note_name,
    note_read,
    note_whole,
    place_flags,
    pointer_of,
    printed_with_marks,
    record_unresolved,
    retag,
)
from reportgen.values import exact_decimal, json_text, value_text

MAX_EXPONENT = 1_000
MAX_REPEAT = 10_000  # characters or items one * may make from text written in the template
DECIMAL_DIGITS = 1_000  # exact decimals hold this many digits; a finite float has at most 309
RESERVED_NAMES = ("data", "page_of", "toc_pages", "reportgen")
_ARITHMETIC = frozenset({"+", "-", "*", "/", "//", "%", "**"})
_WHOLE_METHODS = frozenset({"items", "values", "keys", "get"})
# Filters that only measure or replace a value, so they do not read what is inside it.
_SIZE_ONLY = frozenset({"length", "count", "default", "d"})
# Filters that go through a list item by item, so the list records each item it reaches.
_ITEM_BY_ITEM = frozenset(
    {
        "first", "last", "random", "join", "map", "select", "reject", "selectattr",
        "rejectattr", "sort", "unique", "sum", "min", "max", "batch", "slice", "reverse",
        "list", "groupby",
    }
)  # fmt: skip
_NUMBER_HINT = (
    "No PDF was written, so nothing in it is made up. Fix the value in the data, or convert "
    "it on purpose in the template, for example with | float(0)."
)
_NUMBER_TEXT = re.compile(r"\s*[-+]?\d[\d,]*(\.\d+)?\s*")


# While render_html collects them, printing a missing value prints nothing and is noted here.
_MISSING: ContextVar[list[str] | None] = ContextVar("reportgen_missing", default=None)
# Other things worth telling the reader of the PDF, such as what safe_html removed.
_NOTES: ContextVar[list[str] | None] = ContextVar("reportgen_notes", default=None)


class StrictOnPrint(ChainableUndefined):
    """Undefined that is falsy, empty and chainable.

    Printing one is an error, except while render_html is collecting missing values: then
    it prints nothing, and the name and template line are noted for a warning. That is how
    rendering never refuses over a missing field, while lint and tests still see it.
    """

    __slots__ = ()

    def __str__(self) -> str:
        collected = _MISSING.get()
        if collected is None:
            self._fail_with_undefined_error()
        name = self._undefined_name
        what = f'"{name}"' if isinstance(name, str) else "a value"
        collected.append(f"{what}{_template_line()}")
        return ""

    __html__ = __str__


def _template_line(*, code: bool = False) -> str:
    """The template file and line being rendered right now, from Jinja's compiled frames.

    With code, the line of the template itself follows, so an error names the field as the
    template wrote it, such as {{ salary * 12 }}, even when the data has no schema.
    """
    frame = inspect.currentframe()
    try:
        while frame is not None:
            template = frame.f_globals.get("__jinja_template__")
            if template is not None:
                line = template.get_corresponding_lineno(frame.f_lineno)
                name = Path(template.filename or template.name or "template").name
                written = _source_line(template.filename, line) if code else ""
                return f" ({name} line {line}{f': {written}' if written else ''})"
            frame = frame.f_back
        return ""
    finally:
        del frame


def _here() -> str | None:
    """Where the template is being rendered right now, with its code, for an error."""
    place = _template_line(code=True)
    return place[2:-1] if place else None


def _source_line(filename: str | None, line: int) -> str:
    if not filename:
        return ""
    try:
        with Path(filename).open(encoding="utf-8-sig", errors="replace") as handle:
            for number, text in enumerate(handle, start=1):
                if number == line:
                    return printable(" ".join(text.split()), 120)
    except OSError:
        pass
    return ""


class ConfinedLoader(FileSystemLoader):
    """FileSystemLoader that also refuses files whose real path leaves the bundle."""

    def __init__(self, root: Path) -> None:
        super().__init__(str(root), encoding="utf-8", followlinks=False)
        self._root = root.resolve()

    def get_source(self, environment: jinja2.Environment, template: str) -> tuple[str, str, Any]:
        source, filename, uptodate = super().get_source(environment, template)
        if not inside(self._root, Path(filename)):
            raise TemplateNotFound(template)
        return source, filename, uptodate


class _ReportCodeGenerator(CodeGenerator):
    """Jinja's compiler, with three changes that keep the PDF honest.

    * A top level name, such as {{ salary }}, is noted where the template uses it. Jinja
      itself looks every name up once when a template starts, whichever branch of an if
      runs, so that lookup cannot tell whether the value was really used.
    * Every calculation (+ - * / // % **) passes its own template code to call_binop, so a
      calculation the data cannot answer is printed as written and named in a warning.
      '-' * 40 or '★' * rating repeats the template's own text, which invents nothing, so
      it goes to repeat_literal.
    * ~ goes to join_parts, which turns each part into text the way printing does (true, not
      Python's True) and keeps a flagged value's page tag.
    """

    @override
    def visit_Concat(self, node: nodes.Concat, frame: Frame) -> None:
        if frame.eval_ctx.volatile:
            join = "(markup_join if context.eval_ctx.volatile else str_join)"
        elif frame.eval_ctx.autoescape:
            join = "markup_join"
        else:
            join = "str_join"
        self.write(f"environment.join_parts({join}, (")
        for arg in node.nodes:
            self.visit(arg, frame)
            self.write(", ")
        self.write("))")

    @override
    def visit_Name(self, node: nodes.Name, frame: Frame) -> None:
        name = _name_from_context(node, frame)
        if name is None:
            super().visit_Name(node, frame)
            return
        self.write(f"environment.used_name({name!r}, ")
        super().visit_Name(node, frame)
        self.write(")")

    def _calculation(self, operator: str, node: nodes.BinExpr, frame: Frame) -> None:
        left, right = _node_text(node.left), _node_text(node.right)
        source = (
            f"{left} {operator} {right}",
            left,
            right,
            isinstance(node.left, nodes.Const),
            isinstance(node.right, nodes.Const),
        )
        literal = operator == "*" and (
            _written_in_template(node.left) or _written_in_template(node.right)
        )
        if literal:
            self.write("environment.repeat_literal(context, ")
        else:
            self.write(f"environment.call_binop(context, {operator!r}, ")
        self.visit(node.left, frame)
        self.write(", ")
        self.visit(node.right, frame)
        self.write(f", {source!r})")

    @override
    def visit_Add(self, node: nodes.BinExpr, frame: Frame) -> None:
        self._calculation("+", node, frame)

    @override
    def visit_Sub(self, node: nodes.BinExpr, frame: Frame) -> None:
        self._calculation("-", node, frame)

    @override
    def visit_Mul(self, node: nodes.BinExpr, frame: Frame) -> None:
        self._calculation("*", node, frame)

    @override
    def visit_Div(self, node: nodes.BinExpr, frame: Frame) -> None:
        self._calculation("/", node, frame)

    @override
    def visit_FloorDiv(self, node: nodes.BinExpr, frame: Frame) -> None:
        self._calculation("//", node, frame)

    @override
    def visit_Mod(self, node: nodes.BinExpr, frame: Frame) -> None:
        self._calculation("%", node, frame)

    @override
    def visit_Pow(self, node: nodes.BinExpr, frame: Frame) -> None:
        self._calculation("**", node, frame)


def _node_text(node: nodes.Node) -> str:
    """The template code of an expression, rebuilt from Jinja's tree: pay.salary + 1000."""
    if isinstance(node, nodes.Name):
        return node.name
    if isinstance(node, nodes.Const):
        value = node.value
        if isinstance(value, str):
            return str(json.dumps(value, ensure_ascii=False))
        if value is None or isinstance(value, bool):
            return str(value).lower()
        return str(value)
    if isinstance(node, nodes.Getattr):
        return f"{_node_text(node.node)}.{node.attr}"
    if isinstance(node, nodes.Getitem):
        arg = node.arg
        inner = json.dumps(arg.value, ensure_ascii=False) if isinstance(arg, nodes.Const) else "..."
        return f"{_node_text(node.node)}[{inner}]"
    if isinstance(node, nodes.BinExpr):
        return f"({_node_text(node.left)} {node.operator} {_node_text(node.right)})"
    if isinstance(node, nodes.Filter) and node.node is not None:
        return f"{_node_text(node.node)} | {node.name}"
    if isinstance(node, nodes.Neg):
        return f"-{_node_text(node.node)}"
    return "..."


def _name_from_context(node: nodes.Name, frame: Frame) -> str | None:
    """The data or global name a loaded Name comes from, or None for the template's own."""
    if node.ctx != "load":
        return None
    symbols = frame.symbols
    ref = symbols.find_ref(node.name)
    load = symbols.find_load(ref) if ref is not None else None
    for _hop in range(100):  # an alias points to the same name in an enclosing scope
        if load is None or load[0] != VAR_LOAD_ALIAS:
            break
        load = symbols.find_load(load[1])
    if load is not None and load[0] == VAR_LOAD_RESOLVE:
        return str(load[1])
    return None


def _written_in_template(node: nodes.Node) -> bool:
    """Is this text, or a list of constants, written out in the template source?"""
    if isinstance(node, nodes.Const):
        return isinstance(node.value, str)
    if isinstance(node, nodes.List | nodes.Tuple):
        return all(isinstance(item, nodes.Const) for item in node.items)
    return False


class ReportEnvironment(ImmutableSandboxedEnvironment):
    """The sandbox reportgen renders every template in."""

    intercepted_binops = _ARITHMETIC
    code_generator_class = _ReportCodeGenerator

    def used_name(self, name: str, value: Any) -> Any:
        """Called by the compiled template each time it uses a top level name."""
        note_name(name)
        return value

    def join_parts(self, join: Callable[[Any], str], parts: tuple[Any, ...]) -> Any:
        """~ : every part becomes text by the same rule as printing.

        The result keeps the page tag of a flagged value only when exactly one flagged
        value is inside it, because then that value's text is in the result unchanged.
        """
        result = join(tuple(p if hasattr(p, "__html__") else value_text(p) for p in parts))
        flagged = {pointer_of(p): p for p in parts if pointer_of(p) is not None}
        return retag(next(iter(flagged.values())), result) if len(flagged) == 1 else result

    def repeat_literal(
        self, context: Any, left: Any, right: Any, source: _Source | None = None
    ) -> Any:
        """* where one side is text or a list written in the template, such as '-' * 40."""
        for sequence, count in ((left, right), (right, left)):
            if isinstance(sequence, str | list | tuple) and isinstance(count, int):
                if len(sequence) * count > MAX_REPEAT:
                    raise SecurityError(
                        f"repeating {len(sequence):,} characters or items {count:,} times "
                        f"makes more than {MAX_REPEAT:,}"
                    )
                break
        try:
            return super().call_binop(context, "*", left, right)
        except (TypeError, ArithmeticError):
            return _as_written("*", left, right, source, _why_not("*", left, right, source))

    def getattr(self, obj: Any, attribute: str) -> Any:
        if isinstance(obj, dict):
            try:
                value = obj[attribute]
            except (KeyError, TypeError):
                if attribute in _WHOLE_METHODS:  # .items(), .values() and the like
                    note_whole(obj)
            else:
                note_read(obj, attribute)
                return value
        return super().getattr(obj, attribute)

    def getitem(self, obj: Any, argument: Any) -> Any:
        note_read(obj, argument)
        return super().getitem(obj, argument)

    def call_binop(
        self, context: Any, operator: str, left: Any, right: Any, source: _Source | None = None
    ) -> Any:
        """A calculation: worked out when it can be, printed as written when it cannot."""
        if operator == "**" and isinstance(right, int | float) and abs(right) > MAX_EXPONENT:
            raise SecurityError(f"exponent {right} is larger than {MAX_EXPONENT}")
        if operator == "+":
            for side in (left, right):
                if isinstance(side, list):  # joining lists reaches every item of both
                    note_read(side, ALL_ITEMS)
        reason = _cannot_work_out(operator, left, right, source)
        if reason is None:
            a, b = _same_kind_of_number(left, right)
            try:
                result = super().call_binop(context, operator, a, b)
            except ZeroDivisionError:
                reason = (
                    "The divisor is 0, and a number cannot be divided by zero.",
                    "Check for zero in the template first, for example "
                    "{% if count %} ... {% endif %}.",
                )
            except (TypeError, ArithmeticError):
                reason = _why_not(operator, left, right, source)
            else:
                if len({pointer_of(left), pointer_of(right)} - {None, ""}) > 1:
                    return result  # two flagged values went in: the result belongs to neither
                return retag(left if pointer_of(left) else right, result)
        return _as_written(operator, left, right, source, reason)


# The template code of a calculation, its two sides, and whether each side is a constant
# written in the template: ("salary + 1000", "salary", "1000", False, True).
_Source = tuple[str, str, str, bool, bool]
_Reason = tuple[str, str]  # why it was not worked out, and what to do about it
_TEXT_FIX = (
    "If you meant a number, write it in the JSON without quotes, such as 50000, or convert "
    "it on purpose in the template with | int or | float."
)
_KEEP_EARLIER: _Reason = ("", "")  # a calculation built on one already printed as written


def _cannot_work_out(
    operator: str, left: Any, right: Any, source: _Source | None
) -> _Reason | None:
    """Why this calculation must not be worked out, or None when it can be."""
    if isinstance(left, AsWritten) or isinstance(right, AsWritten):
        return _KEEP_EARLIER
    for index, side in enumerate((left, right)):
        if isinstance(side, jinja2.Undefined):
            name = _side_name(side, source, index)
            return (
                f"{name} is not in the data.",
                f"Add {name} to the data, or give it a value on purpose in the template, "
                f"for example {name} | default(0).",
            )
        if isinstance(side, bool):
            return (
                f"{value_text(side)} is true or false, not a number.",
                "Give it a number in the JSON, or decide in the template what it should count as.",
            )
    if operator == "*":
        for sequence, count, index in ((left, right, 0), (right, left, 1)):
            literal = source is not None and source[3 + index]
            if isinstance(sequence, str | list | tuple) and isinstance(count, int) and not literal:
                what = "text" if isinstance(sequence, str) else "a list"
                return (
                    f"{json_text(sequence)} is {what}, so * would repeat it {count} times "
                    "instead of multiplying.",
                    _TEXT_FIX,
                )
    if (
        operator == "+"
        and isinstance(left, str)
        and isinstance(right, str)
        and _NUMBER_TEXT.fullmatch(left)
        and _NUMBER_TEXT.fullmatch(right)
        and not (source is not None and source[3] and source[4])
    ):
        return (
            f"{json_text(left)} and {json_text(right)} are numbers written as text, so + would "
            f'glue them into "{printable(left + right, 40)}". They were neither glued nor added.',
            _TEXT_FIX,
        )
    return None


def _why_not(operator: str, left: Any, right: Any, source: _Source | None) -> _Reason:
    """The reason Python could not work out a calculation, in words."""
    for index, side in enumerate((left, right)):
        if side is None:
            name = _side_name(side, source, index)
            return (
                f"{name} is null, so it has no number to calculate with.",
                "Give it a number in the JSON, or handle the null on purpose in the template "
                "with {% if %}.",
            )
        if isinstance(side, bool) or not isinstance(side, int | float | Decimal):
            return (
                f"{printable(json_text(side), 60)} is {_kind(side)}, not a number.",
                _TEXT_FIX,
            )
    return (
        f"{printable(json_text(left), 40)} and {printable(json_text(right), 40)} cannot be "
        f"combined with {operator}; the result would be too large to show.",
        "Check the values in the data.",
    )


def _side_name(side: Any, source: _Source | None, index: int) -> str:
    if source is not None:
        return source[1] if index == 0 else source[2]
    if isinstance(side, jinja2.Undefined) and isinstance(side._undefined_name, str):
        return side._undefined_name
    return "a value"


def _same_kind_of_number(left: Any, right: Any) -> tuple[Any, Any]:
    """An exact decimal and an ordinary number are worked out exactly, as two decimals."""
    numbers = all(
        isinstance(v, int | float | Decimal) and not isinstance(v, bool) for v in (left, right)
    )
    if numbers and isinstance(left, Decimal) != isinstance(right, Decimal):
        return exact_decimal(left), exact_decimal(right)
    return left, right


def _operand_text(value: Any, source: _Source | None, index: int) -> str:
    """One side of a calculation as the PDF shows it: the value as the data writes it."""
    if isinstance(value, AsWritten):
        return f"({value})"
    if isinstance(value, jinja2.Undefined):
        return _side_name(value, source, index)
    if value is None:
        return "null"
    if isinstance(value, str):
        return str(value)
    return value_text(value)


def _as_written(
    operator: str, left: Any, right: Any, source: _Source | None, reason: _Reason
) -> str:
    """Print the calculation with its values as written, and note it for a warning."""
    output = f"{_operand_text(left, source, 0)} {operator} {_operand_text(right, source, 1)}"
    earlier = [v for v in (left, right) if isinstance(v, AsWritten)]
    notes = UNRESOLVED.get()
    issue, fix = reason
    pointers: list[str] = []
    for side in (left, right):
        if isinstance(side, AsWritten) and notes is not None:
            before = notes[side.note]
            if before is not None:
                pointers += before.pointers
                if reason is _KEEP_EARLIER and not issue:
                    issue, fix = before.issue, before.fix
        elif pointer_of(side):
            pointers.append(str(pointer_of(side)))
    if not issue:
        issue, fix = _why_not(operator, left, right, source)
    note = Unresolved(
        expression=source[0] if source is not None else output,
        output=output,
        issue=issue,
        fix=fix,
        where=_here(),
        pointers=tuple(dict.fromkeys(pointers)),
    )
    return record_unresolved(note, takes_over=earlier)


def _filter_as_written(value: Any, name: str) -> str:
    """| int, | float, | decimal or | round on a value that is not a number."""
    if isinstance(value, jinja2.Undefined):
        missing = value._undefined_name if isinstance(value._undefined_name, str) else "a value"
        shown, expression = missing, f"{missing} | {name}"
        issue = f"{missing} is not in the data."
        fix = f"Add {missing} to the data, or give it a value on purpose, for example | {name}(0)."
    else:
        shown = _operand_text(value, None, 0)
        expression = f"{printable(json_text(value), 60)} | {name}"
        issue = f"{printable(json_text(value), 60)} is {_kind(value)}, not a number."
        if value is None:
            issue = "The value is null, not a number."
        fix = (
            "If you meant a number, write it in the JSON without quotes, or give a fallback on "
            f"purpose, for example | {name}(0)."
        )
    pointer = pointer_of(value)
    note = Unresolved(
        expression=expression,
        output=shown,
        issue=issue,
        fix=fix,
        where=_here(),
        pointers=(pointer,) if pointer else (),
    )
    return record_unresolved(note)


def _describe(value: Any) -> str:
    """A value as people see it: its value, its type in plain words and where it came from."""
    if isinstance(value, jinja2.Undefined):
        return "a missing value"
    where = pointer_of(value)
    return f"{printable(json_text(value), 40)} ({_kind(value)}{f', from {where}' if where else ''})"


def _kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, Decimal):
        return "an exact decimal"
    if isinstance(value, int | float):
        return "a number"
    if isinstance(value, str):
        return "text"
    if isinstance(value, list | tuple):
        return "a list"
    if isinstance(value, dict):
        return "an object"
    return type(value).__name__


_NOT_GIVEN: Any = object()


def strict_int(value: Any, default: Any = _NOT_GIVEN, base: int = 10) -> Any:
    """| int, except that a value which is not a whole number is printed as written.

    Jinja's own | int prints 0 for text such as "fifty thousand", a value the data does not
    contain, so reportgen prints the text itself and warns. A fallback given on purpose,
    | int(0), is still honoured.
    """
    if not isinstance(value, jinja2.Undefined):
        result = do_int(value, default=_NOT_GIVEN, base=base)
        if result is not _NOT_GIVEN:
            return result
    if default is not _NOT_GIVEN:
        return default
    return _filter_as_written(value, "int")


def strict_float(value: Any, default: Any = _NOT_GIVEN) -> Any:
    """| float, except that a value which is not a number is printed as written (see int)."""
    if not isinstance(value, jinja2.Undefined):
        result = do_float(value, default=_NOT_GIVEN)
        if result is not _NOT_GIVEN:
            return result
    if default is not _NOT_GIVEN:
        return default
    return _filter_as_written(value, "float")


def to_decimal(value: Any, default: Any = _NOT_GIVEN) -> Any:
    """| decimal: the exact value of a number, for sums that must come out exact, like money.

    A number from the data file is taken as written, so 0.1 is exactly 0.1 and 10.25 * 0.18
    is exactly 1.845. Text that is a number, such as "10.50", is converted too. Anything
    else is printed as written, with a warning, unless a fallback is given on purpose,
    | decimal(0).
    """
    number = None if isinstance(value, jinja2.Undefined) else exact_decimal(value)
    if number is not None:
        return number
    if default is not _NOT_GIVEN:
        fallback = exact_decimal(default)
        return default if fallback is None else fallback
    return _filter_as_written(value, "decimal")


_ROUNDING = {
    "half_up": ROUND_HALF_UP,
    "common": ROUND_HALF_EVEN,
    "ceil": ROUND_CEILING,
    "floor": ROUND_FLOOR,
}


def round_number(value: Any, precision: int = 0, method: str = "common") -> Any:
    """| round, plus method="half_up", which rounds halves up the everyday way (0.125 to 0.13).

    "half_up" works on the exact value of the number, so 2.675 from the data file rounds to
    2.68. An exact decimal stays exact with every method. Ordinary numbers with the other
    methods round exactly as Jinja's own | round does, so no template's output changes.
    """
    if method not in _ROUNDING:
        raise TemplateError(
            f'| round has no method "{printable(str(method), 30)}"{_template_line()}.',
            hint='Use "common", "ceil", "floor" or "half_up".',
        )
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        return _filter_as_written(value, "round")
    if method != "half_up" and not isinstance(value, Decimal):
        return do_round(value, precision, method)  # type: ignore[arg-type]
    number = exact_decimal(value)
    if number is None:  # not finite; JSON cannot hold such a number, so this is a safeguard
        return _filter_as_written(value, "round")
    try:
        rounded = number.quantize(Decimal(1).scaleb(-int(precision)), rounding=_ROUNDING[method])
    except InvalidOperation:
        raise TemplateError(
            f"The template rounds {_describe(value)} to {precision} places, more than an "
            "exact decimal can hold.",
            where=_here(),
        ) from None
    return rounded if isinstance(value, Decimal) else float(rounded)


def text_string(value: Any) -> Any:
    """| string: the text of a value by the same rule as printing (true, not True)."""
    if isinstance(value, jinja2.Undefined):
        return str(value)
    return value if hasattr(value, "__html__") else value_text(value)


@pass_eval_context
def text_join(
    eval_ctx: EvalContext, value: Any, d: str = "", attribute: str | int | None = None
) -> str:
    """| join, with each item turned into text by the same rule as printing."""
    if attribute is not None:
        value = map(make_attrgetter(eval_ctx.environment, attribute), value)
    items = [item if hasattr(item, "__html__") else value_text(item) for item in value]
    return sync_do_join(eval_ctx, items, d)


def safe_html(value: Any) -> Markup:
    """| safe_html: sanitized markup, with a note when the sanitizer removed something."""
    cleaned = clean_html(value)
    notes = _NOTES.get()
    if notes is not None and value is not None:
        removed = removed_parts(str(value))
        if removed:
            notes.append(f"safe_html removed {', '.join(removed)} from a value{_template_line()}")
    return cleaned


def _tracked_filter(name: str, func: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a filter so the read log and the page tags follow the data through it."""
    first = 1 if getattr(func, "jinja_pass_arg", None) is not None else 0

    @functools.wraps(func)
    def tracked(*args: Any, **kwargs: Any) -> Any:
        value = args[first] if len(args) > first else None
        if name not in _SIZE_ONLY and (
            isinstance(value, dict) or (isinstance(value, list) and name not in _ITEM_BY_ITEM)
        ):
            note_whole(value)  # tojson, string and the like read everything inside
        result = func(*args, **kwargs)
        return result if name in _SIZE_ONLY else retag(value, result)

    return tracked


class PageNumbers:
    """The page_of() function templates call to print the page an anchor lands on.

    On the first print every page number is a placeholder of fixed width. After printing,
    reportgen reads the real pages from the PDF and renders again with the numbers filled.
    Any id works, in any language and with spaces or quotes; one that no element has
    prints ? with a warning. The id never reaches the page itself, only the number does.
    """

    def __init__(self, pages: Mapping[str, int] | None, width: int) -> None:
        self.pages = pages
        self.width = width
        self.requested: list[str] = []
        self.missing: list[str] = []

    def __call__(self, anchor: Any) -> str:
        name = value_text(anchor)
        self.requested.append(name)
        if self.pages is None:
            return "0" * self.width
        number = self.pages.get(name)
        if number is None:
            self.missing.append(name)
            return "?"
        return str(number)


class PageMap(Mapping[str, int]):
    """toc_pages: the same page numbers as a read-only mapping, for templates written that way.

    On the first print it is empty, so toc_pages.get(id, "PENDING") prints the default;
    every key looked up is recorded, so reportgen knows which anchors to measure.
    """

    def __init__(self, numbers: PageNumbers) -> None:
        self._numbers = numbers

    def _note(self, key: Any) -> str:
        name = value_text(key)
        self._numbers.requested.append(name)
        return name

    def __getitem__(self, key: Any) -> int:
        name = self._note(key)
        pages = self._numbers.pages
        if pages is None or name not in pages:
            raise KeyError(key)
        return pages[name]

    def __contains__(self, key: object) -> bool:
        name = self._note(key)
        pages = self._numbers.pages
        return pages is not None and name in pages

    def __iter__(self) -> Iterator[str]:
        return iter(self._numbers.pages or {})

    def __len__(self) -> int:
        return len(self._numbers.pages or {})


def build_environment(bundle: TemplateBundle) -> ReportEnvironment:
    env = ReportEnvironment(
        loader=ConfinedLoader(bundle.root),
        autoescape=True,
        undefined=StrictOnPrint,
        finalize=_finalize,
        trim_blocks=True,
        lstrip_blocks=True,
        auto_reload=False,
    )
    env.globals.pop("lipsum", None)
    env.globals["reportgen"] = {"name": "reportgen", "version": __version__}
    env.filters["int"] = strict_int
    env.filters["float"] = strict_float
    env.filters["decimal"] = to_decimal
    env.filters["round"] = round_number
    env.filters["string"] = text_string
    env.filters["join"] = text_join
    env.filters["safe_html"] = safe_html
    env.filters["date"] = format_date
    env.filters["number"] = format_number
    env.filters["percent"] = format_percent
    env.filters["css_string"] = css_string
    env.filters = {name: _tracked_filter(name, func) for name, func in env.filters.items()}
    return env


@dataclass
class RenderedPage:
    """One render of the template, ready to print."""

    html: str
    flag_ids: dict[str, int]  # span id -> tag number of the flagged value inside it
    missing: list[str]  # notes about printed values the data does not have
    reads: ReadLog
    notes: list[str] = field(default_factory=list)  # other notices, e.g. from safe_html
    # Calculations printed as written; tag number base + i is slot i (None: taken over).
    unresolved: list[Unresolved | None] = field(default_factory=list)


def render_page(
    bundle: TemplateBundle,
    data: Any,
    *,
    page_numbers: PageNumbers,
    limits: Limits,
    flag_count: int,
) -> RenderedPage:
    """Render the page, putting each flagged value and each calculation printed as written
    in a <span id>, so its page can be found.

    The markers around them must occur nowhere else in the output. The first render uses
    the default markers; if the data or the template already contains any of them, the
    output holds more markers than reportgen printed, and the page is rendered again with
    private use characters that are absent from that first output. Nothing in the data or
    the template changes between the two, so the second cannot contain them. The markers
    are always removed again, so the page itself is never changed by them.
    """
    marks: tuple[str, str, str] | None = DEFAULT_MARKS
    for _attempt in range(3):
        state = FlagState(marks, base=flag_count) if marks is not None else None
        missing: list[str] = []
        notes: list[str] = []
        unresolved: list[Unresolved | None] = []
        reads = ReadLog()
        html = render_html(
            bundle,
            data,
            page_numbers=page_numbers,
            limits=limits,
            missing=missing,
            reads=reads,
            flags=state,
            notes=notes,
            unresolved=unresolved,
        )
        if state is None:
            return RenderedPage(html, {}, missing, reads, notes, unresolved)
        if not marks_collide(html, state):
            placed, ids = place_flags(html, state, flag_count + len(unresolved))
            return RenderedPage(placed, ids, missing, reads, notes, unresolved)
        fresh = free_marks(html)
        marks = None if fresh is None or fresh == marks else fresh
    missing, notes, unresolved, reads = [], [], [], ReadLog()
    html = render_html(
        bundle,
        data,
        page_numbers=page_numbers,
        limits=limits,
        missing=missing,
        reads=reads,
        notes=notes,
        unresolved=unresolved,
    )
    return RenderedPage(html, {}, missing, reads, notes, unresolved)


def render_html(
    bundle: TemplateBundle,
    data: Any,
    *,
    page_numbers: PageNumbers,
    limits: Limits,
    missing: list[str] | None = None,
    reads: ReadLog | None = None,
    flags: FlagState | None = None,
    notes: list[str] | None = None,
    unresolved: list[Unresolved | None] | None = None,
) -> str:
    """Render the entry page to an HTML string, or raise TemplateError saying where it failed.

    With a missing list, printing a value the data does not have prints nothing and adds
    a note to the list instead of failing. With a read log, every lookup the template makes
    is recorded in it. With a flag state, flagged values print between its markers. With a
    notes list, other things worth a warning are added to it, such as what safe_html removed.
    With an unresolved list, each calculation printed as written is recorded in it.
    """
    tokens = (_MISSING.set(missing), READS.set(reads), FLAGS.set(flags), _NOTES.set(notes))
    unresolved_token = UNRESOLVED.set(unresolved)
    try:
        # Room for every digit of any finite number a data file can hold, so exact decimals
        # never round on their own. Normal numbers cost nothing extra: it is only a maximum.
        with localcontext(prec=DECIMAL_DIGITS):
            return _render(bundle, data, page_numbers, limits)
    finally:
        UNRESOLVED.reset(unresolved_token)
        _NOTES.reset(tokens[3])
        FLAGS.reset(tokens[2])
        READS.reset(tokens[1])
        _MISSING.reset(tokens[0])


def _render(bundle: TemplateBundle, data: Any, page_numbers: PageNumbers, limits: Limits) -> str:
    env = build_environment(bundle)
    env.globals["page_of"] = page_numbers
    env.globals["toc_pages"] = PageMap(page_numbers)
    try:
        template = env.get_template(bundle.entry_name)
    except jinja2.TemplateSyntaxError as exc:
        raise TemplateError(
            f"The template has a syntax error: {exc.message}.",
            hint=_syntax_hint(exc.source),
            where=f"{Path(exc.filename or bundle.entry_name).name} line {exc.lineno}",
        ) from None
    except TemplateNotFound as exc:
        raise TemplateError(f"The template {exc.name} was not found inside the bundle.") from None

    chunks: list[str] = []
    size = 0
    try:
        for chunk in template.generate(_context(data)):
            size += len(chunk)
            if size > limits.max_html_chars:
                raise TemplateError(
                    f"The template produced more than {limits.max_html_chars // MB} MB of HTML.",
                    hint="A loop in the template may be running away.",
                )
            chunks.append(chunk)
    except TemplateError:
        raise
    except SecurityError as exc:
        raise TemplateError(
            f"The template tried something the sandbox forbids: {exc}.",
            where=_where(exc.__traceback__, bundle),
        ) from None
    except jinja2.UndefinedError as exc:
        raise TemplateError(
            "The template needs a value the data does not have to decide what to print: "
            f"{_plain_types(exc.message or '')}.",
            hint="No PDF was written, because guessing would print something the data does "
            "not say. Add the value to the data, or give it one on purpose with | default.",
            where=_where(exc.__traceback__, bundle),
        ) from None
    except TemplateNotFound as exc:
        raise TemplateError(
            f"The template includes {exc.name}, which is not inside the bundle.",
            where=_where(exc.__traceback__, bundle),
        ) from None
    except (TypeError, ValueError) as exc:
        message, hint = _decision_error(str(exc))
        raise TemplateError(message, hint=hint, where=_where(exc.__traceback__, bundle)) from None
    except (jinja2.TemplateError, ArithmeticError, RecursionError) as exc:
        detail = _plain_types(str(exc))
        raise TemplateError(
            f"The template failed while rendering: {type(exc).__name__}: {detail}.",
            where=_where(exc.__traceback__, bundle),
        ) from None
    return "".join(chunks)


_TYPE_WORDS = {
    "FlaggedStr": "text",
    "FlaggedInt": "a number",
    "FlaggedFloat": "a number",
    "TrackedList": "a list",
    "StrictOnPrint": "a missing value",
    "str": "text",
    "int": "a number",
    "float": "a number",
    "NoneType": "null",
    "list": "a list",
    "tuple": "a list",
    "dict": "an object",
    "bool": "true or false",
}


_COMPARED = re.compile(r"'(\S+)' not supported between instances of '(\w+)' and '(\w+)'")
_LOOPED = re.compile(r"'(\w+)' object is not iterable")


def _decision_error(detail: str) -> tuple[str, str]:
    """A condition or a loop the data cannot answer, in words, with what to do."""
    compared = _COMPARED.search(detail)
    if compared:
        a = _TYPE_WORDS.get(compared.group(2), compared.group(2))
        b = _TYPE_WORDS.get(compared.group(3), compared.group(3))
        return (
            f"The template compares {a} with {b} using {compared.group(1)}, which cannot be "
            "decided, so it cannot choose what to print.",
            "No PDF was written, because either branch would say something the data does "
            "not. Write numbers in the JSON without quotes, or convert on purpose in the "
            "template with | int or | float.",
        )
    looped = _LOOPED.search(detail)
    if looped:
        kind = _TYPE_WORDS.get(looped.group(1), looped.group(1))
        return (
            f"The template loops over {kind}, which is not a list or an object, so the "
            "section cannot be repeated.",
            "No PDF was written, because skipping the section would leave out content "
            "without saying so. Give the data a list here, or check the template's loop.",
        )
    return (
        f"The template cannot use a value as written: {_plain_types(detail)}.",
        _NUMBER_HINT,
    )


def _plain_types(message: str) -> str:
    """Python's error text with type names in plain words, and never reportgen's own names."""
    message = re.sub(r"'(\w+)' object is not iterable", _not_a_list, message)
    message = message.replace("instances of ", "")
    return re.sub(r"'(\w+)'", lambda m: _TYPE_WORDS.get(m.group(1), m.group(0)), message)


def _not_a_list(match: re.Match[str]) -> str:
    kind = _TYPE_WORDS.get(match.group(1), match.group(1))
    return f"{kind} cannot be looped over; the template expects a list here"


def check_syntax(bundle: TemplateBundle) -> set[str]:
    """Parse the entry page and return the top-level names it reads from the data.

    Names the template defines itself, with {% set %}, a loop or a macro, are not data.
    """
    env = build_environment(bundle)
    try:
        source, _, _ = env.loader.get_source(env, bundle.entry_name)  # type: ignore[union-attr]
        parsed = env.parse(source, bundle.entry_name)
    except jinja2.TemplateSyntaxError as exc:
        raise TemplateError(
            f"{bundle.entry_name} line {exc.lineno}: {exc.message}", hint=_syntax_hint(source)
        ) from None
    from jinja2 import meta  # noqa: PLC0415 - only lint needs it

    own = {n.name for n in parsed.find_all(nodes.Name) if n.ctx in {"store", "param"}}
    reads = set(meta.find_undeclared_variables(parsed))
    return reads - own - set(RESERVED_NAMES) - set(env.globals)


_MUSTACHE_TAG = re.compile(r"{{\s*[#^/>]\s*[A-Za-z_]")


def _syntax_hint(source: str | None) -> str | None:
    """Recognise templates written for another engine and say so plainly."""
    if source and _MUSTACHE_TAG.search(source):
        return (
            "This template uses Mustache or Handlebars sections such as {{#items}} and "
            "{{/items}}. reportgen renders Jinja2: write {% for item in items %} ... "
            "{% endfor %} and {% if x %} ... {% endif %} instead."
        )
    return None


def format_date(value: Any, fmt: str = "%d %B %Y") -> str:
    """Format an ISO date or date-time string; anything else is printed unchanged."""
    if isinstance(value, datetime | date):
        return value.strftime(fmt)
    text = value_text(value)
    for parse in (datetime.fromisoformat, date.fromisoformat):
        try:
            return parse(text.replace("Z", "+00:00")).strftime(fmt)
        except ValueError:
            continue
    return text


def format_number(value: Any, decimals: int = 1, exact: bool = False) -> str:
    """Print a number with a fixed count of decimals; anything else is printed unchanged.

    With exact=true the number is never rounded: it gets at least that many decimals, and
    more when the value has more, so | number(2, exact=true) prints 19.99, 5.00 and 1.239.
    """
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        return value_text(value)
    places = max(0, min(int(decimals), 10))
    if exact:
        number = exact_decimal(value)
        if number is not None:
            own = max(0, -int(number.normalize().as_tuple().exponent))
            return f"{number:,.{max(places, own)}f}"
    return f"{value:,.{places}f}"


def format_percent(value: Any, decimals: int = 1) -> str:
    """Print a fraction from 0 to 1 as a percentage without lying through rounding.

    0.99999 printed with one decimal would say 100.0, a certainty the data does not claim,
    so it prints >99.9 instead. Likewise a tiny positive value prints <0.1, not 0.0.
    """
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        return value_text(value)
    places = max(0, min(int(decimals), 6))
    step = 10.0**-places
    text = f"{value * 100:.{places}f}"
    if value < 1 and float(text) >= 100:
        return f">{100 - step:.{places}f}"
    if value > 0 and float(text) <= 0:
        return f"<{step:.{places}f}"
    return text


_CSS_PLAIN = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 .,:;!?()-_+")


def css_string(value: Any) -> Markup:
    """Quote a value as a CSS string literal, for running headers in a <style> block.

    HTML escaping does not apply inside <style>, so every character outside a small
    plain set becomes a CSS hex escape. Data can never close the string or the element.
    Each escape ends with a space, because CSS swallows one whitespace character after a
    hex escape; without it, "A / B" would print as "A /B". The whole text is kept.
    """
    text = value_text(value)
    escaped = "".join(c if c in _CSS_PLAIN else f"\\{ord(c):06X} " for c in text)
    return Markup(f'"{escaped}"')  # noqa: S704 - every risky character is escaped above


def _finalize(value: Any) -> Any:
    """What {{ value }} prints: the value as the data file writes it."""
    if value is None:
        return ""
    if isinstance(value, dict | list):  # printed whole, so everything inside it is used
        note_whole(value)
        return value_text(value)
    if isinstance(value, bool | tuple):
        return value_text(value)
    marked = printed_with_marks(value)
    return value if marked is None else marked


def reserved_key_warnings(data: Any) -> list[str]:
    """Top level keys of the data that clash with names templates already use.

    data means the whole document, and page_of, toc_pages and reportgen are helpers, so a
    key with one of those names cannot also be a variable. It is still there, under data.
    """
    if not isinstance(data, dict):
        return []
    meaning = {
        "data": "the whole document",
        "page_of": "reportgen's page number function",
        "toc_pages": "reportgen's contents page numbers",
        "reportgen": "reportgen's name and version",
    }
    return [
        f'The data has a top level key "{key}", but in templates {key} means {meaning[key]}, '
        f'so {{{{ {key} }}}} is not your value. Write data["{key}"] to reach it.'
        for key in RESERVED_NAMES
        if key in data
    ]


def _context(data: Any) -> dict[str, Any]:
    context: dict[str, Any] = {}
    if isinstance(data, dict):
        context.update({k: v for k, v in data.items() if k not in RESERVED_NAMES})
    context["data"] = data
    return context


def _where(traceback: TracebackType | None, bundle: TemplateBundle) -> str:
    """The template file, line and code a rendering error came from."""
    found: str | None = None
    for frame, line in _frames(traceback):
        filename = frame.f_code.co_filename
        if filename.endswith((".html", ".htm", ".j2", ".jinja", ".jinja2")):
            code = _source_line(filename, line)
            found = f"{Path(filename).name} line {line}{f': {code}' if code else ''}"
    return found or bundle.entry_name


def _frames(traceback: TracebackType | None) -> Iterator[tuple[Any, int]]:
    while traceback is not None:
        yield traceback.tb_frame, traceback.tb_lineno
        traceback = traceback.tb_next
