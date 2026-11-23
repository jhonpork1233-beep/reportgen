"""Turn stress lab result files into Markdown tables, so published numbers are never retyped.

    uv run python scripts/lab_report.py results_a.json [results_b.json ...] > table.md

Each input is a results_*.json written by the lab's tools/run_suite.py. Data cases and hostile
template cases get separate tables. A file whose cases ran more than once (the lab's --repeat)
gets a reproducibility table instead: one row per case, with the PDF hash of every run.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def cell(text: object, width: int = 170) -> str:
    value = " ".join(str(text).split())
    if len(value) > width:
        value = value[: width - 3] + "..."
    return value.replace("|", "\\|")


def row(values: list[object], widths: dict[int, int] | None = None) -> str:
    widths = widths or {}
    return "| " + " | ".join(cell(v, widths.get(i, 170)) for i, v in enumerate(values)) + " |"


def header(columns: list[str]) -> list[str]:
    return ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]


def warnings_of(run: dict[str, Any]) -> list[str]:
    lines = (run.get("stderr") or "").splitlines()
    return [line.removeprefix("warning: ").strip() for line in lines if line.startswith("warning:")]


def refusal(run: dict[str, Any]) -> str:
    """The first problem reportgen reported, with where it is, for a table cell."""
    lines = [line.rstrip() for line in (run.get("stderr") or "").splitlines()]
    error = next((line.removeprefix("error: ") for line in lines if line.startswith("error:")), "")
    # A problem is a location line indented by two spaces, then message lines indented by six.
    for index, line in enumerate(lines[:-1]):
        message = lines[index + 1]
        if (
            line.startswith("  ")
            and not line.startswith("   ")
            and message.startswith("      ")
            and " | " not in message
        ):
            where = line.strip().split("  ")
            place = where[0].rsplit(".json:", 1)[-1] if ".json:" in where[0] else ""
            pointer = where[1] if len(where) > 1 and where[1].startswith("/") else ""
            found = " ".join(part for part in (pointer, f"line {place}" if place else "") if part)
            count = error[error.rfind("(") :] if error.endswith("problems)") else ""
            return " ".join(part for part in (message.strip(), f"[{found}]", count) if part)
    return error


def said(run: dict[str, Any]) -> str:
    if run.get("exit_code") != 0:
        return refusal(run)
    found = warnings_of(run)
    if not found:
        return ""
    # Every warning, each cut to its opening words, so a second one is never hidden.
    heads = [w if len(w) <= 64 else w[:61].rstrip() + "..." for w in found]
    return f"{len(found)} warning{'s' if len(found) > 1 else ''}: " + " / ".join(heads)


def data_table(cases: list[dict[str, Any]]) -> list[str]:
    columns = ["Case", "Expected", "Result", "Exit", "Seconds", "Peak MiB", "Pages", "Bookmarks"]
    out = header([*columns, "What reportgen said", "Lab checker"])
    for case in cases:
        last = (case.get("runs") or [{}])[-1]
        audit = last.get("pdf_audit") or {}
        values = [
            case["id"],
            case["expect"],
            case["status"],
            last.get("exit_code"),
            last.get("wall_s", ""),
            last.get("peak_rss_mib", ""),
            audit.get("pages", ""),
            audit.get("bookmark_count", ""),
            said(last),
            "; ".join(audit.get("errors", [])),
        ]
        out.append(row(values, {8: 150 if last.get("exit_code") else 160}))
    return out


def repeat_table(cases: list[dict[str, Any]]) -> list[str]:
    columns = ["Case", "Result", "Exit", "Runs", "Same bytes", "SHA-256 (first 16)", "Pages"]
    out = header([*columns, "Bookmarks", "Tagged", "Lab checker"])
    for case in cases:
        runs = case.get("runs") or [{}]
        audits = [r.get("pdf_audit") or {} for r in runs]
        hashes = {a.get("sha256") for a in audits}
        rendered = all(a.get("sha256") for a in audits)
        last = audits[-1]
        values = [
            case["id"],
            case["status"],
            runs[-1].get("exit_code"),
            len(runs),
            ("yes" if len(hashes) == 1 else "no") if rendered else "",
            " ".join(sorted(h[:16] for h in hashes if h)),
            last.get("pages", ""),
            last.get("bookmark_count", ""),
            {True: "yes", False: "no"}.get(last.get("is_tagged_pdf"), ""),
            "; ".join(last.get("errors", [])),
        ]
        out.append(row(values))
    return out


def security_table(cases: list[dict[str, Any]]) -> list[str]:
    out = header(["Case", "Result", "Exit", "Canary hits", "What reportgen did", "Lab checker"])
    for case in cases:
        last = (case.get("runs") or [{}])[-1]
        audit = last.get("pdf_audit") or {}
        if last.get("exit_code") == 0:
            blocked = [w for w in warnings_of(last) if w.startswith("Blocked")]
            did = blocked[0] if blocked else "Printed safely; nothing left the template folder"
        else:
            did = refusal(last)
        values = [
            case["id"],
            case["status"],
            last.get("exit_code"),
            len(case.get("canary_hits") or []),
            did,
            "; ".join(audit.get("errors", [])),
        ]
        out.append(row(values))
    return out


def main() -> None:
    cases = []
    for name in sys.argv[1:]:
        cases += json.loads(Path(name).read_text(encoding="utf-8"))["cases"]
    data = [c for c in cases if "canary_hits" not in c]
    hostile = [c for c in cases if "canary_hits" in c]
    tables = []
    if data:
        repeated = any(len(c.get("runs") or []) > 1 for c in data)
        tables.append(repeat_table(data) if repeated else data_table(data))
    if hostile:
        tables.append(security_table(hostile))
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    print("\n\n".join("\n".join(table) for table in tables))


if __name__ == "__main__":
    main()
