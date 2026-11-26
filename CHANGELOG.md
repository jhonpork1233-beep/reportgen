# Changelog

## Unreleased (2026-11-21)

### Added: `--strict` rejects bad data

* `render --strict` writes no PDF when the data breaks the schema, lacks a value the template prints, or cannot answer a calculation such as `fifty thousand + 100`. Every problem is listed at once in the same blocks as the warnings, and the exit code is 4, the same as `validate`.
* The rejection comes before Chromium starts: schema problems are known before the template runs, and the other two as soon as it is filled. Rejected data answers in about two seconds.
* Unused values, layout notes and invisible control characters stay warnings under `--strict`, because the data is not wrong in those cases. Without `--strict` nothing changes: the PDF is printed and every problem is a warning.
* `--json` reports the rejected calculations as `calculations_as_written` and the missing values as `missing_values`.
* 317 tests.

### Added: page numbers for templates that have none

* A template without page numbers gets them. When neither the template nor any stylesheet it loads uses `counter(page)`, reportgen prints "3 / 12" at the bottom right of every page and says so in the terminal. The brief asks for page numbers on every report, and this way they come even from a template that leaves them out.
* Chromium counts the pages, so the numbers are right however the report breaks, also while contents numbers are filled in. Finding out costs one extra print, only for a template without numbers.
* The template's own page settings still win. A page with no room at the bottom, such as a full bleed cover, keeps no number, and the terminal names it; no room on any page is a warning.
* `--no-page-numbers` turns it off, for a template that leaves page numbers out on purpose. `--json` reports `page_numbers` as `template`, `added` or `off`.
* 309 tests.

### Fixed

* Text that looked like reportgen's internal page markers, in the data or the template, could crash the render. The markers are now chosen so they occur nowhere else in the output, marker numbers are checked, and such text prints unchanged.
* `DATA_unusedvalue.md` could overwrite or delete a file of the same name that reportgen did not write. A report now starts with reportgen's mark, only a marked file is replaced or removed, and it is written through a temporary file.
* A value the template never read was left out of the unused report when an equal value was printed elsewhere, such as `secret` equal to `name`. The report no longer searches the PDF's text; it lists exactly the values the template never read.
* Arithmetic on text printed values the data does not hold: `"5000" * 12` repeated the text, `"10" + "2"` printed 102, and `| int` or `| float` turned text into 0. These now stop the render with exit 5, naming the value, the operation and the template line. `| int(0)`, `~` and repeating the template's own text such as `'-' * 40` still work. A loop over a value that is not a list says so in plain words.
* A flagged value printed through a filter or a calculation, such as `round`, `upper` or `* 12`, lost its page. Every filter and calculation now passes the page tag on, and a flagged value without a page says why: "not printed" or "page unknown".
* A value read only in the first print of a report with contents numbers counted as used. Only the final print counts now, and a top level name counts only where the template really uses it, not in a branch that never ran.
* `| length` on a list counted every item as read. Lists now note each item they hand out.
* `reportgen lint` warned about names the template sets itself, such as `code` in the CVE template.

### Changed: a value never stops the PDF

* A calculation the data cannot answer no longer stops the render. The PDF shows it as written, with the values as the data gives them: `fifty thousand + 1000`, `50000 + 1000` (never glued into 500001000), `5000 * 12` (never repeated), `10 / 0`, `abc` for `| int` on text, and `salary + 1000` when salary is missing. A warning, "Calculation printed as written", gives the expression, the printed text, the reason, the template line, the page (or "page unknown") and how often. Real numbers are worked out as before; an exact decimal and an ordinary number are now worked out exactly.
* Text written in the template still joins with `+`, and so does data text with template text (`first + " " + last`); only two numbers written as text from the data are kept apart.
* A condition or a loop the data cannot answer stops with a clearer error: "The template compares text with a number", "The template loops over a number". Loops over lists, objects and text keep working.
* A template line printed in a message no longer shows a byte order mark from files saved by Notepad.
* `company-example/`: a people and plan report made of only an HTML file and a JSON file, laid out so sections follow on instead of leaving nearly empty pages.
* 300 tests.

### Changed: what the terminal shows

* The output is a structured report instead of compiler style lines: one line per step (data, schema, template, PDF) marked ✓, ⚠, ✗ or ·, the full path of the PDF and of the unused list, every warning as a numbered block with labelled rows (Field, Value, Expected, Issue, In the PDF, In the data), the unused values, and one result line. A console that cannot show the marks gets plain ASCII ones.
* Errors have the same shape: the step that stopped, then Problem, Where and Fix. The template line of an error is now its own field, so it gets its own row.
* The template and the data can be given in either order, and the template can be its folder or its HTML file.
* `DATA_unusedvalue.md` lists every unused value with its line and the item it belongs to, after a summary per field, and shows what objects and lists contain.
* `playground/05-stress`: a 109 page report that uses every feature, and `GUIDE.md`.

### Fixed in a second review: the data is printed as it is

* Numbers printed in Python's form: `1.50` as `1.5`, `1e3` as `1000.0`, and long numbers lost digits. Every decimal number now keeps its spelling from the data file, also through the worker process.
* `true`, lists and objects printed as `True`, `['go', 'rust']` and `{'k': 'v'}`. They now print as JSON, and `~`, `| string` and `| join` follow the same rule; `"x" ~ none` no longer prints `xNone`.
* Text that ran past the edge of a page was cut off silently. It is now reported with the page and the edge.
* `css_string` cut text at 300 characters. It keeps the whole text.
* A top level key named `data`, `page_of`, `toc_pages` or `reportgen` was hidden, and the warning blamed the data. A warning now explains the clash and how to reach the value, `data["data"]`.
* Scripts that did not run because JavaScript is off were silent. They are now reported. `--allow-js` gained a test.
* The CVE template filled in facts the data never gave: TLP:CLEAR when no TLP was given, "Prepared by reportgen", "No" for a missing KEV listing, "has not been published yet" for missing affected products, the None code for an unknown severity, and the row number for rank 0. It now prints only what the data says, and long titles wrap instead of being cut with "…".
* The CVE template could not print a report with no findings. It prints one, and its schema no longer asks for at least one finding.
* The invoice's money did not always add up, because it used binary floats and rounded each column separately. New `| decimal` and `round(2, "half_up")` make exact sums with everyday rounding, asked for by name, and the invoice uses them; `number(2, exact=true)` shows a number in full without rounding. `round` and `number()` are unchanged for every other template.
* One control character in the data refused the whole file. It is now printed as it is, with a warning naming where it is.
* `page_of()` stopped the render for an id with a space or a letter outside A to Z. Any id works now.
* A flagged value joined to text with `~` lost its page, and a result made from two flagged values claimed the page of one. The first now keeps its page, the second claims none, and "page unknown" no longer gives a reason it does not know.
* When a render stopped with exit 5, the schema problems found before it were not shown. They are now listed after the error, and in `--json`.
* The empty page warning fired on a page whose only text sat near the top. Text near the top or bottom now counts as a running header only when another page repeats it, or when it is a page number alone.
* A hint offered to raise the limit on the number of values, which cannot be raised. Messages now say which limits are fixed.
* The unused report stopped at 10,000 values without saying so. It now says "at least".
* Values sent into the PDF's metadata by `template.toml`, such as the keywords, were listed as unused.
* `safe_html` removed tags and links without a word. It now says what it removed, with the template line.
* 286 tests.

## 1.0.0 (2026-11-19)

First release.

### Added

* `reportgen render`, `validate`, `lint`, `templates` and `doctor` commands, documented exit codes, and a `--json` mode that prints one object for success and failure alike.
* Template bundles: a folder with `template.html`, an optional `schema.json` and `template.toml`, and its assets. A single HTML file or a built in name works too. `entrypoint` and `page_size` are accepted as aliases for `entry` and `paper`.
* Two built in templates with no shared code: `cve-report` (cover, contents, executive summary, one dossier per CVE, appendix) and `invoice`.
* A safe JSON loader: size cap before reading, strict UTF-8 (UTF-8 and UTF-16 byte order marks handled), and refusal of duplicate keys, NaN, Infinity, out of range numbers, deep nesting, lone surrogates and control characters, each with its line and column. Syntax errors say what is wrong and how to fix it (trailing comma, comment, second document, cut off file, leading zeros, bad escape and so on) instead of repeating the parser's "Expecting value".
* Schema validation that reports every problem at once in plain sentences, with JSON Pointers, line and column, the enclosing item's name and "did you mean" hints. Schema problems never stop `render`: the PDF is always made, and each warning carries the value, what was expected and the page of the PDF where the value was printed. `validate` still fails on them. A value that fails its pattern only because of lookalike characters, such as full width digits, gets a hint naming the character and the plain form. Supports `errorMessage` and `uniqueItemProperties`.
* Contents page numbers through `page_of()` and `toc_pages`, filled in by printing until the numbers settle.
* Bookmarks built from the headings (headings without an id get a generated one, so any template gets bookmarks), PDF metadata from the data, tagged output for screen readers and byte for byte reproducible output. Dates come from `SOURCE_DATE_EPOCH` or the data; without either, the PDF carries none.
* Defence in depth for hostile templates and data: in memory origin, request allowlist, content security policy, JavaScript off, DNS blocked, OS sandbox, PDF audit, and a worker process stopped at time and memory limits.
* Warnings for blocked requests (including ones the content security policy stops inside Chromium), empty or nearly empty pages (including a page that holds only a strip of background spilled from the page before), unknown anchors, duplicate ids, missing schemas and broad template folders. `--strict` turns blocked requests, unsafe links and unknown anchors into failures.
* A warning when an id that the contents or a bookmark points to belongs to more than one element, naming the ids to make unique.
* A field the template prints but the data lacks is left blank, with a warning naming the field and the template line.
* `DATA_unusedvalue.md` beside the PDF, named after the data file (`employeedata.json` gives `employeedata_unusedvalue.md`), listing values in the data that the template never used, with their line in the data file. Repeats are grouped.
* `playground/`: twelve small cases to try by hand in Command Prompt, with `TRY_IT.md` and `run_all.cmd`.
* A clear exit 5 with conversion advice when a template uses Mustache or Handlebars sections such as `{{#items}}`.
* UTF-8 output on pipes and files, and plain ASCII `--json` output, so programs reading reportgen's output on Windows see names and messages correctly.
* `scripts/lab_report.py`, which turns stress lab results into the tables in [docs/STRESS_RESULTS.md](docs/STRESS_RESULTS.md), and `scripts/lab_crosscheck.py`, which rechecks a lab PDF with a second text reader.
* 195 tests: unit, end to end, security, command line and property based.
