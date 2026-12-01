# reportgen

reportgen fills an HTML report template with data from a JSON file and prints a polished PDF. One command takes a template and a data file and produces the report:

```
reportgen render cve-report findings.json -o report.pdf
```

The template decides the look. reportgen checks the data against the template's own rules, renders it in a sandbox, prints it with Chromium, numbers the contents page, adds bookmarks and metadata, audits the result and writes it. A different template needs no code changes.

![Cover, contents, summary and a finding from the sample report](docs/img/sample-pages.png)

Sample output: [samples/cve-report.pdf](samples/cve-report.pdf) and [samples/invoice.pdf](samples/invoice.pdf).

New here? [GUIDE.md](GUIDE.md) walks through setup, every command and option, writing a template, a 109 page stress test, the libraries and why each was chosen, and the problems met while building it.

## Quick start

reportgen needs Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```
uv sync
uv run playwright install --only-shell chromium
uv run reportgen render cve-report src/reportgen/templates/cve-report/examples/findings.json -o report.pdf
```

On Linux, also run `uv run playwright install-deps chromium` once. `uv run reportgen doctor` checks the setup and prints the fix for anything missing.

With your own template and data, give the HTML file and the JSON file, in either order:

```
uv run reportgen render path/to/template.html path/to/data.json -o report.pdf
uv run reportgen render path/to/template.html path/to/data.json -o report.pdf --strict
```

The first prints the PDF and lists anything wrong with the data as warnings. The second writes no PDF if the data has any problem, and lists every one (exit code 4). Keep the template in a folder of its own: it may load images, fonts and stylesheets from that folder, and a `schema.json` next to it is picked up automatically.

## What it does

* **Fills any template.** Repeating sections, such as one block per finding, and optional sections that disappear when the data has nothing for them. Each template folder carries its own schema, so switching templates needs no code change. Two built in templates share no code: a CVE report and an invoice.
* **Checks the data, and by default still prints.** Every way the data breaks the template's schema is reported at once: the file, line and column, the item it belongs to, the value, what was expected, a suggestion when a name is misspelt, and the page of the PDF where the value landed. The PDF is made anyway. A field the template prints but the data lacks is left blank with a warning, and values the template has no place for are listed in a report beside the PDF, named after the JSON file (`employeedata.json` gives `employeedata_unusedvalue.md`). Only data that cannot be read safely stops the render.
* **Rejects bad data when you ask it to.** `--strict` turns the default around: when a value breaks the schema, a value the template prints is missing, or a calculation cannot be worked out, no PDF is written, every problem is listed at once and the exit code is 4. The rejection comes before Chromium starts. The engine never decides to refuse on its own; the user chooses.
* **Prints the data as it is, and never makes up a value.** Values print as the JSON file writes them: `1.50` stays `1.50`, `true` stays `true`, and a long number keeps every digit. A calculation is worked out when both sides are real numbers. When one is not, such as `{{ salary + 1000 }}` with the salary written as "fifty thousand", the PDF shows `fifty thousand + 1000` exactly as the data gives it, and a warning names the value, the template line and the page. A value never stops the PDF; only a condition or a loop the data cannot answer does, because either branch would print something the data does not say.
* **Prints a professional report.** Cover, contents with real page numbers, running headers and "page X of Y" footers, clean page breaks, table headers repeated across pages, bookmarks, document metadata, embedded fonts and tags for screen readers.
* **Numbers the pages when the template does not.** If neither the template nor any stylesheet it loads uses `counter(page)`, reportgen prints "3 / 12" at the bottom right of every page and says so in the terminal. Chromium does the counting, so the numbers stay right whatever the layout. A page with no room at the bottom, such as a full bleed cover, is left as it is. `--no-page-numbers` turns this off.
* **Gives the same bytes for the same input.** Two renders of the same data have the same SHA-256 hash, because reportgen fixes the dates, structure IDs and object order that Chromium would otherwise vary. Dates come from `SOURCE_DATE_EPOCH` or the data; without either, the PDF carries none rather than an invented one.
* **Treats templates and data as hostile.** No network, no files outside the template folder, no JavaScript, no active content in the PDF, and hard limits on size, time and memory.
* **Warns about layout mistakes.** Text cut off at the edge of a page, empty pages, scripts that did not run, blocked requests, unknown anchors and duplicate ids are reported. `--strict` also turns blocked requests, unsafe links and unknown anchors into failures.

## Commands

| Command | Does |
|---|---|
| `reportgen render TEMPLATE DATA -o OUT` | Print a report |
| `reportgen validate TEMPLATE DATA` | Check data against the template's schema, without printing |
| `reportgen lint TEMPLATE` | Check a template: schema, syntax, names it reads, risky HTML, examples |
| `reportgen templates` | List the built in templates |
| `reportgen doctor` | Check that this machine can render |

`TEMPLATE` is a template folder, a single HTML file, or a built in name (`cve-report`, `invoice`).

Useful options for `render`:

| Option | Default | Effect |
|---|---|---|
| `--json` | off | Print one JSON object on stdout instead of text |
| `--strict` | off | No PDF when the data breaks the schema, lacks a printed value or cannot answer a calculation (exit 4); also fail on blocked requests, unsafe links, unknown anchors |
| `--paper` | A4 | Paper size when the template's CSS does not set one |
| `--untagged` | off | Skip accessibility tags (smaller and faster; bookmarks stay) |
| `--max-pages` | 2000 | Largest PDF allowed |
| `--timeout` | 300 | Seconds before rendering is stopped |
| `--max-memory-mb` | 6000 | Memory cap for the renderer and its browser |
| `--max-input-mb` | 50 | Largest data file accepted |
| `--allow-host HOST` | none | Allow https assets from this host, for trusted templates |
| `--allow-js` | off | Let a trusted template run JavaScript, still offline |
| `--no-page-numbers` | off | Do not add page numbers to a template that has none |

Exit codes:

| Code | Meaning |
|---|---|
| 0 | PDF written |
| 1 | Bug in reportgen |
| 2 | Wrong command line |
| 3 | Data file unreadable, not strict JSON, unsafe, or over a limit |
| 4 | Data rejected: it does not match the schema (`validate`), or it has any problem under `render --strict` |
| 5 | Template missing, broken or unsafe |
| 6 | Rendering failed, was blocked, or passed the time, memory or page limit |
| 7 | The PDF could not be written |

The output is a short report: each step with a mark, the PDF's path, every warning as a block, and one result line. When a value breaks the schema, the PDF is still made and the report says where:

```
  ✓ Data       negative-salary.json: valid JSON, 23 values
  ⚠ Schema     1 value does not match schema.json
  ✓ Template   template.html filled
  ✓ PDF        2 pages, 59 KB, 2.1 s

    Output       C:\Users\HP\reportgen\out\play\negative-salary.pdf

WARNINGS (1)
────────────────────────────────────────────────────────────────────────
1. A value does not match the schema
   Field        /salary
   Value        -5000
   Expected     0 or more
   Issue        -5000 is out of range. It must be at least 0.
   In the PDF   page 2
   In the data  negative-salary.json, line 27, column 13
                27 |   "salary": -5000,
                   |             ^
────────────────────────────────────────────────────────────────────────

⚠ Result: PDF written with 1 warning.
```

An error has the same shape: the step that stopped, then the problem, where it is and how to fix it, then `Result: No PDF written`. `reportgen validate` lists the same problems and exits with 4, for when a plain yes or no is wanted, and `render --strict` writes the PDF only when the data has no problem at all. The template and the data can be given in either order, and the template can be its folder or its HTML file.

## Try it yourself

[playground/TRY_IT.md](playground/TRY_IT.md) walks through twelve small cases in Command Prompt: clean data, a value that breaks a rule, missing fields, unused fields, a key typo, several wrong values, optional sections, a long table, broken JSON, plain HTML, a Mustache template and a template that misbehaves. `playground\run_all.cmd` runs them all.

## Writing a template

A template is a folder:

```
my-template/
  template.html     the page, written in Jinja2
  schema.json       optional JSON Schema (Draft 2020-12) for the data
  template.toml     optional settings
  assets/           stylesheets, fonts and images, linked with relative URLs
  examples/         sample data; examples/invalid/ holds data that `validate` must report as
                    not matching the schema (render still prints it, with warnings)
```

`template.toml` settings, all optional:

```toml
name = "my-template"
version = "1.0.0"
entry = "template.html"   # entrypoint is accepted too
schema = "schema.json"
paper = "A4"              # page_size is accepted too
outline_depth = 2         # bookmark headings h1 to h2

[pdf]                     # JSON Pointers into the data
title = "/report/title"
author = "/report/author"
date = "/report/generated_at"
```

Inside the template, every top level key of the data is a variable, and `data` holds the whole document.

| Need | Write |
|---|---|
| A repeating section | `{% for f in findings %} ... {% endfor %}` |
| An optional section | `{% if report.summary %} ... {% endif %}` |
| A default | `{{ f.fixed_in \| default("not stated") }}` |
| A contents page number | `{{ page_of(f.id) }}` or `{{ toc_pages.get(f.id, "...") }}` |
| A bookmark name | `<h2 id="..." data-bookmark="Short name">` |
| Page X of Y | CSS: `@page { @bottom-right { content: "Page " counter(page) " of " counter(pages); } }` |
| Data inside CSS | `content: {{ report.title \| css_string }};` |
| Rich text from data | `{{ f.notes \| safe_html }}` (sanitized) |
| Formatting | `date("%d %b %Y")`, `number(2)`, `percent(1)` |
| A number shown in full, never rounded | `number(2, exact=true)`: 19.99, 5.00, 1.239 |
| Exact money sums | `(qty \| decimal) * (price \| decimal)` |
| Everyday rounding, halves up | `x \| round(2, "half_up")` |

Things to know:

* **Contents numbers.** Give each target element an `id` and call `page_of(id)` where the number goes. reportgen prints, reads where each id landed, and prints again with the numbers filled in. Give the number a fixed width, for example `min-width: 4ch` with tabular figures, so filling it in cannot reflow the page.
* **Bookmarks.** Headings h1 and h2 become bookmarks, nested by level. Headings without an `id` get a generated one, so any template gets bookmarks.
* **A missing value** is quiet in `if`, `for` and `default`. Printing one leaves a blank and a warning that names the field and the template line, so a misspelt field never goes unnoticed.
* **Unused values.** After each render, values in the data that the template never read are listed beside the PDF in `DATA_unusedvalue.md`, named after the data file (`employeedata.json` gives `employeedata_unusedvalue.md`). The file starts with a summary, one line per field (every finding's `notes` is one line), then lists every value with its line and the item it belongs to. A value read only to decide something, as in `{% if active %}`, counts as read; counting a list with `| length` does not read its items. reportgen only replaces or removes a report it wrote itself, so a file of yours with that name is left alone.
* **Calculations print as written when they cannot be worked out.** `{{ salary * 12 }}` with `"salary": "5000"` prints `5000 * 12`, never 5000 repeated twelve times; data `"50000"` + `"1000"` prints `50000 + 1000`, never 500001000; `| int` on text prints the text, never an invented 0; `10 / 0` prints `10 / 0`. Each comes with a warning and its page. Real numbers are worked out, text written in the template still joins (`first + " " + last`), and repeating the template's own text, `'-' * 40`, is fine. A condition such as `{% if salary > 100000 %}` with text, or a loop over a number, stops with a clear error instead.
* **Values print as written.** `{{ x }}` prints a number with its spelling from the file (`1.50`, `1e3`), true and false as `true` and `false`, null as nothing, and a list or object as JSON. The same rule applies to `~`, `| string` and `| join`. A calculated number is new, so it prints as calculated; format it with `number()`.
* **Money.** Ordinary numbers are binary floats, so 0.1 + 0.2 is 0.30000000000000004 and a value exactly on a half can round down. For sums that must come out exact, use `| decimal` on both sides; mixing an exact decimal with an ordinary number stops with a message. `round` and `number()` round the way Jinja always has; ask for everyday rounding by name with `round(2, "half_up")`. The invoice template rounds each line to cents, adds the printed lines, works out tax once on the subtotal after the discount, and so every printed column adds up. It assumes two decimal places, so a currency without cents needs a template change.
* **Comparisons follow the data's types.** `"10" > "9"` is false, because both are text, and sorting text puts "10" before "9". reportgen does not guess that text means a number; convert on purpose with `| float` to compare numbers. When the schema says the field is a number, the warning already tells you it is text.
* **Names that clash.** In a template, `data` is the whole document and `page_of`, `toc_pages` and `reportgen` are helpers. A top level key in the data with one of those names gets a warning and is reached as `data["data"]`.
* **Line breaks in the data.** HTML joins spaces and line breaks into one space. Add `white-space: pre-line` to an element to keep the line breaks in its text, as the built in templates do for descriptions and notes.
* **Long words and links.** Chromium cuts off text that runs past the edge of the page, and the cut part is not in the PDF. reportgen warns with the page. `overflow-wrap: anywhere` in the CSS lets long words break.
* **Scripts.** JavaScript is off unless `--allow-js` is given, so a script that would fill in part of the page does not run. reportgen warns when the page has scripts or event handlers.
* **Fonts.** Put font files in the template folder and declare them with `@font-face`. Use static fonts: Chromium embeds variable fonts at non default settings as Type 3 drawings.
* **Assets.** Only CSS, PNG, JPEG, GIF, WebP, SVG, WOFF, WOFF2, TTF and OTF files inside the template folder are served, and only when their bytes match their type. Everything else is blocked.
* **Uniqueness.** `"uniqueItemProperties": ["id"]` on an array in the schema refuses duplicate values.
* **Messages.** `"errorMessage": "Must be a CVE ID such as CVE-2024-3400."` on a schema node sets the sentence people see.

Run `reportgen lint my-template` while writing a template.

## How it works

```mermaid
flowchart LR
  A[Find the template folder] --> B[Read the JSON safely]
  B --> C[Validate against schema.json]
  C --> D[Render HTML in the Jinja sandbox]
  D --> S{"--strict and the data has a problem?"}
  S -- yes --> X["List every problem, no PDF, exit 4"]
  S -- no --> E[Print with locked down Chromium]
  E --> F{Contents numbers settled?}
  F -- no --> D
  F -- yes --> G[Check the layout]
  G --> H[Finish with pikepdf: bookmarks, metadata, fixed dates, audit]
  H --> I[Write the PDF atomically]
```

Steps D to H run in a separate worker process that the main process stops at the time or memory limit, browser included. When the template has no page numbers, the first print also adds them (see "Numbers the pages" above). The reasoning behind each choice, with measurements, is in [docs/DESIGN.md](docs/DESIGN.md).

## Security

Templates are treated as untrusted code and data as untrusted input. The page is served from memory at `https://report.invalid/`, one route handler serves only allowlisted files from inside the template folder, a content security policy allows nothing else, JavaScript and DNS are off, Chromium's OS sandbox is on where available, Jinja2 runs in its immutable sandbox, and the finished PDF is audited for active content and unsafe links. [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) lists every threat, its defence, the test that covers it and what remains.

## Tests

```
uv run pytest            # 317 tests, about 4 minutes
uv run pytest -m "not render and not security" --ignore=tests/test_properties.py   # 223 unit tests, about 8 seconds
uv run ruff check src tests scripts
uv run mypy
```

The suite covers the loader against hostile JSON, validation messages and positions, the template sandbox, end to end renders checked page by page (every contents number is compared with the page where its heading really landed, three independent ways), 25 attacks against the renderer with a canary file and a request listener, the command line as a real process, and property based tests that generate thousands of random inputs.

## Stress test

reportgen was also run against a separate stress lab of 82 cases that it was not written for: broken and hostile JSON, reports of up to 5,000 findings and 50,000 table rows, four unrelated templates, and 23 hostile templates watched by a canary server and a canary file. 79 cases passed. No hostile template reached the canary, no refusal left a partial PDF, and every valid report printed twice gave identical bytes. Of the three failures, one is a uniqueness rule the lab's template never states, and two come from the lab's own PDF text reader, which loses text on dense pages; a second reader confirms that all 1,200 contents numbers are correct. [docs/STRESS_RESULTS.md](docs/STRESS_RESULTS.md) has every case, the evidence, and what the lab changed in reportgen.

## Docker

```
docker build -t reportgen .
docker run --rm --init --ipc=host -v "$PWD:/work" reportgen render cve-report data.json -o report.pdf
```

The image is based on Playwright's official image for the same version. It has not been built on this Windows machine, which has no Docker. The GitHub Actions workflow in `.github/workflows/ci.yml` runs lint, type checks and the full test suite on Linux, Windows and macOS with Python 3.12 and 3.13, on every push, and renders the two samples.

## Project layout

```
src/reportgen/
  cli.py          the commands and their options
  console.py      what the terminal shows: steps, warnings, problems, the result line
  pipeline.py     the whole render; the worker process and its limits; --strict rejection
  worker.py       template rendering and printing passes
  pagenumbers.py  page numbers for templates that have none
  jsonload.py     the safe JSON loader
  sourcemap.py    JSON Pointer to line and column
  schema.py       validation and plain language messages
  bundle.py       finding templates and their settings
  templating.py   the Jinja2 sandbox, page_of, toc_pages and filters
  browser.py      the locked down Chromium printer
  toc.py          reading pages back from the PDF; headings for bookmarks
  pdfpost.py      audit, metadata, bookmarks, reproducible output
  quality.py      empty pages and text cut off at the page edge
  values.py       values printed as the data file writes them; exact decimals
  tracking.py     which values the template read, and the page of each flagged value
  usage.py        values the template never used, and their report
  lint.py, doctor.py, sanitize.py, errors.py, limits.py
  templates/      cve-report and invoice
scripts/          sample data builder, font fetcher, page previews, stress lab tables
tests/            the test suite
playground/       small cases to try by hand, with TRY_IT.md
docs/             design notes, threat model, stress test results
```

## Limits and next steps

* The provided template is not in this repository yet. If it uses Jinja2 placeholders it runs unchanged. If it uses Mustache or Handlebars sections, reportgen says so and how to convert them; a second engine fits behind `engine` in `template.toml`. If it is plain HTML with sample values, it becomes a template by replacing those values with placeholders.
* The sample from Project 1's JSON is not here yet, because that JSON has not been shared. `samples/cve-report.pdf` stands in for it: it is made from real CVE data (NVD, the CISA KEV catalog and FIRST EPSS, gathered by `scripts/build_sample.py`) in the shape Project 1 describes, and the `cve-report` template is ready for that JSON once its field names are known.
* A template without a cover or a contents page gets neither: those come from the template. Page numbers are the exception, added when the template has none.
* Output is tagged for screen readers but not validated against PDF/UA, and PDF/A is not produced.
* The Docker image has not been built here, because this machine has no Docker.
* Reports above 2,000 pages are refused by default. Memory grows by 1 to 3 MB per page, depending on the template, so very large reports need a higher `--max-memory-mb` on purpose.
* Chromium's layout is not perfectly deterministic. On a 1,645 page report printed while every CPU thread was busy, one line on one page came out 0.25 points lower, so the hash changed ([details](docs/STRESS_RESULTS.md#one-exception-under-heavy-load)). Normal sized reports were identical in every run.
