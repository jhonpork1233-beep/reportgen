"""Second opinion on a stress lab PDF: the lab's marker checks, run with two text readers.

The lab's audit (tools/run_suite.py) reads every page with PDFium and searches the text for
marker strings that the lab's templates print: TOCREF and BODYREF for contents numbers, AUDIT
for records, ROW-END and similar for table rows, and "Page X of Y" footers. When PDFium returns
a page's text out of order, a marker that is printed correctly is reported as missing. This
script runs the same searches on the text from PDFium and from pypdf, which orders text by its
own rules, and reports both side by side.

    uv run python scripts/lab_crosscheck.py report.pdf data.json

It prints one JSON object and exits with 1 when pypdf finds a fault too.
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
from pypdf import PdfReader

TOC_REF = re.compile(r"TOCREF-(CVE-[0-9]{4}-[0-9]{6})-PAGE-(PENDING|[0-9]+)")
BODY_REF = re.compile(r"BODYREF-(CVE-[0-9]{4}-[0-9]{6})")
RECORD = re.compile(r"AUDIT-[0-9]{6}")
ROW_END = re.compile(r"(?:CELL-END-[0-9]{5}|ROW-END-[0-9]{6}-[0-9]{5}|END-ROW-[0-9]{4})")
FOOTER = re.compile(r"Page\s+(\d+)\s+(?:of|/)\s+(\d+)", re.IGNORECASE)


def pdfium_texts(path: Path) -> list[str]:
    """Page texts read exactly the way the lab reads them."""
    document = pdfium.PdfDocument(path)
    texts = []
    try:
        for index in range(len(document)):
            page = document.get_page(index)
            try:
                texts.append(page.get_textpage().get_text_range())
            finally:
                page.close()
    finally:
        document.close()
    return texts


def pypdf_texts(path: Path) -> list[str]:
    return [page.extract_text() or "" for page in PdfReader(path).pages]


def row_marker(row_id: str) -> str:
    """The marker the lab expects a table row to print (the rule in tools/run_suite.py)."""
    if row_id.startswith("ROW-"):
        return "CELL-END-" + row_id.rsplit("-", maxsplit=1)[-1]
    if row_id.startswith("R-CVE"):
        return "END-ROW-" + row_id.rsplit("-", maxsplit=1)[-1]
    return "ROW-END-" + row_id.replace("R-", "")


def right_to_left(text: str) -> bool:
    return any(unicodedata.bidirectional(char) in {"R", "AL"} for char in text)


def check(texts: list[str], findings: list[dict[str, Any]]) -> dict[str, Any]:
    """Apply the lab's rules to one reader's page texts."""
    toc: dict[str, str] = {}
    body: dict[str, int] = {}
    records: list[str] = []
    rows: Counter[str] = Counter()
    bad_footers = 0
    for number, text in enumerate(texts, start=1):
        for ref, shown in TOC_REF.findall(text):
            toc.setdefault(ref, shown)
        for ref in BODY_REF.findall(text):
            body.setdefault(ref, number)
        records.extend(RECORD.findall(text))
        rows.update(ROW_END.findall(text))
        for shown, total in FOOTER.findall(text):
            if (int(shown), int(total)) != (number, len(texts)):
                bad_footers += 1

    expected_records = [f"AUDIT-{i:06d}" for i in range(1, len(findings) + 1)]
    expected_rows = {
        row_marker(str(row["row_id"])) for f in findings for row in f.get("appendix_rows", [])
    }
    missing_rows = sorted(expected_rows - set(rows))
    result: dict[str, Any] = {
        "records_missing": len(set(expected_records) - set(records)),
        "records_in_order": records == expected_records,
        "rows_expected": len(expected_rows),
        "rows_missing": len(missing_rows),
        "rows_missing_list": missing_rows,
        "footers_wrong": bad_footers,
    }
    if toc or body:
        wrong = [
            ref for ref, shown in toc.items() if shown == "PENDING" or body.get(ref) != int(shown)
        ]
        result |= {
            "toc_expected": len(findings),
            "toc_found": len(toc),
            "toc_headings_found": len(body),
            "toc_wrong": len(wrong),
            "toc_wrong_first": wrong[:5],
        }
    return result


def faults(result: dict[str, Any]) -> list[str]:
    found = []
    if result["records_missing"]:
        found.append(f"{result['records_missing']} record markers missing")
    if not result["records_in_order"]:
        found.append("records out of order")
    if result["rows_missing"]:
        found.append(f"{result['rows_missing']} table row markers missing")
    if result["footers_wrong"]:
        found.append(f"{result['footers_wrong']} wrong page footers")
    if "toc_found" in result:
        if result["toc_found"] != result["toc_expected"]:
            found.append(f"{result['toc_found']} of {result['toc_expected']} contents entries read")
        if result["toc_headings_found"] != result["toc_expected"]:
            found.append(f"{result['toc_headings_found']} headings read")
        if result["toc_wrong"]:
            found.append(f"{result['toc_wrong']} contents numbers wrong")
    return found


def main() -> None:
    pdf, data_file = Path(sys.argv[1]), Path(sys.argv[2])
    findings = json.loads(data_file.read_text(encoding="utf-8")).get("findings", [])
    by_pdfium = check(pdfium_texts(pdf), findings)
    by_pypdf = check(pypdf_texts(pdf), findings)

    rtl_markers = {
        row_marker(str(row["row_id"]))
        for f in findings
        for row in f.get("appendix_rows", [])
        if right_to_left(str(row.get("value", "")))
    }
    only_pdfium_missed = set(by_pdfium["rows_missing_list"]) - set(by_pypdf["rows_missing_list"])
    report = {
        "pdf": pdf.name,
        "data": data_file.name,
        "pages": len(PdfReader(pdf).pages),
        "pdfium": {k: v for k, v in by_pdfium.items() if k != "rows_missing_list"},
        "pypdf": {k: v for k, v in by_pypdf.items() if k != "rows_missing_list"},
        "rows_only_pdfium_missed": len(only_pdfium_missed),
        "of_those_right_to_left": len(only_pdfium_missed & rtl_markers),
        "pdfium_faults": faults(by_pdfium),
        "pypdf_faults": faults(by_pypdf),
    }
    print(json.dumps(report, indent=1, ensure_ascii=False))
    sys.exit(1 if report["pypdf_faults"] else 0)


if __name__ == "__main__":
    main()
