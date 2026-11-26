# Live demo, about five minutes

Run these from the repository root. Each step says what to point out.

## 1. One command, one report

```
uv run reportgen render cve-report src/reportgen/templates/cve-report/examples/findings.json -o out/report.pdf
```

Open `out/report.pdf`. Point out the cover, the contents with page numbers, the bookmarks panel, the "page X of Y" footers, and one finding: severity, CVSS and EPSS meters, the KEV stamp, the verdict with its evidence, the affected versions table, remediation steps and references. The data is real: it came from NVD, the CISA KEV catalog and FIRST EPSS through `scripts/build_sample.py`.

## 2. A different template, same code

```
uv run reportgen render invoice src/reportgen/templates/invoice/examples/invoice.json -o out/invoice.pdf
```

Nothing in the tool knows about CVEs or invoices. Each template folder carries its own HTML, schema and settings.

## 3. Bad data is explained, and the report is still printed

```
uv run reportgen render playground\01-employee playground\01-employee\data\negative-salary.json -o out\neg.pdf
uv run reportgen render playground\01-employee playground\01-employee\data\extra-fields.json -o out\extra.pdf
```

Point out that the PDF is made, the warning gives the value, what was expected, the line in the JSON and the page in the PDF (page 2), and that `out\extra-fields_unusedvalue.md` lists the values the template had no place for. Then run the first command again with `--strict` at the end: no PDF, exit code 4, and the same problem listed, in about two seconds because Chromium never starts. That is the brief's "reject bad input", as a choice the user makes rather than a default. `uv run reportgen validate` gives the same answer without trying to print, and `--json` shows it for machines. `playground/TRY_IT.md` has ten more cases.

## 4. Hostile templates are contained

```
uv run pytest tests/test_security.py -q
```

25 attacks: local files through iframes and attachments, requests to a listener through images, stylesheets, fonts, SVG and the cloud metadata address, scripts, WebSockets, template injection, and a loop of ten billion steps that is stopped by the time limit with no process left behind. The listener must see zero requests and the secret file's text must never reach the PDF.

## 5. Same input, same bytes

```
uv run reportgen render cve-report src/reportgen/templates/cve-report/examples/findings.json -o out/a.pdf --json
uv run reportgen render cve-report src/reportgen/templates/cve-report/examples/findings.json -o out/b.pdf --json
```

The `sha256` values match. Chromium stamps the time and drifting internal ids into PDFs; reportgen normalises both.

## 6. Questions worth being ready for

* **Why Chromium and not WeasyPrint?** Same engine the template was designed in, about five times faster at 1,000 findings, both got every page number right. The table is in DESIGN.md, section 1.
* **The brief says reject bad input. Why does render print anyway?** An engine cannot know what the user meant, so by default it prints the data as given and warns, with the page of each problem. `--strict` rejects instead: no PDF, every problem listed, exit 4. The user chooses; the engine never refuses on its own. DESIGN.md, section 5.
* **How do contents numbers work without target-counter?** Print once with placeholders, read each heading's page from the PDF's named destinations, print again with the numbers. DESIGN.md, section 2.
* **What if the provided template uses another placeholder syntax?** A second engine fits behind `engine` in `template.toml`; the renderer is the only part that changes.
* **What stops a template from reading files or calling the network?** It is served from memory on a fake https origin, every request goes through an allowlist, the content security policy blocks the rest, JavaScript and DNS are off, and the PDF is audited. THREAT_MODEL.md has the full list.
* **What happens with a huge file?** Over 50 MB it is refused before reading. Deep nesting, huge numbers and long strings are refused with their position. Rendering stops at 2,000 pages, 300 seconds or 6,000 MB, all adjustable.
