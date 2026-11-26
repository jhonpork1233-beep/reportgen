# reportgen guide

How to use reportgen from the command line, how to write a template, how to run the big stress test, which libraries it is built on and why, and every real problem we hit while building it, with how and why we solved it.

1. [What reportgen is](#1-what-reportgen-is)
2. [Set it up once](#2-set-it-up-once)
3. [Your first PDF](#3-your-first-pdf)
4. [The commands](#4-the-commands)
5. [Make your own template](#5-make-your-own-template)
6. [Do I need a schema?](#6-do-i-need-a-schema)
7. [The stress test: 109 pages](#7-the-stress-test-109-pages)
8. [The libraries and why we chose them](#8-the-libraries-and-why-we-chose-them)
9. [Problems we hit and how we solved them](#9-problems-we-hit-and-how-we-solved-them)
10. [What it does not do](#10-what-it-does-not-do)

## 1. What reportgen is

reportgen is an engine. You give it an HTML template with Jinja placeholders and a JSON file. If the file is valid JSON, reportgen takes every value as it is, puts it into the placeholders through Jinja, and prints a PDF with Chromium. It does not judge the values. When it cannot do something with a value, it says so plainly instead of guessing.

```
data.json -> read safely -> check against schema.json (optional, warnings only)
          -> fill template.html with Jinja -> print with Chromium -> PDF
                                                                   + warnings
                                                                   + DATA_unusedvalue.md
```

A run ends in one of four ways:

| Result | When | Exit code |
|---|---|---|
| PDF written | Almost always. Schema problems, missing fields, unused values, odd characters and layout problems all come back as warnings next to a finished PDF. | 0 |
| Stopped before printing | The data cannot be read: not valid JSON, not UTF-8, too big, nested too deep, or a broken character that cannot be written out. | 3 |
| Rejected, only with `--strict` | You asked for bad data to be rejected, and it has a problem: a value breaks the schema, a value the template prints is missing, or a calculation cannot be worked out. Every problem is listed and no PDF is written. | 4 |
| Stopped while filling the template | The template is broken, or it asks the data to decide something it cannot: a condition such as `{% if salary > 100000 %}` with the salary written as text, or a loop over a number. The message names the value and the template line. A calculation never stops the render unless you use `--strict`: one the data cannot answer is printed as written, with a warning. | 5 |

Values print as the data file writes them: `1.50` stays `1.50`, `true` stays `true`, a list prints as JSON, and markup inside a value is shown as text, never run.

## 2. Set it up once

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). Open Command Prompt and run:

```
cd C:\Users\HP\reportgen
uv sync
uv run playwright install --only-shell chromium
uv run reportgen doctor
```

| Command | What it does |
|---|---|
| `uv sync` | Creates the project's own Python environment in `.venv` and installs the exact library versions in `uv.lock`. |
| `uv run playwright install --only-shell chromium` | Downloads the headless Chromium that prints the PDFs. Needed once per machine. |
| `uv run reportgen doctor` | Checks that everything is in place and prints the fix for anything missing. |

Every command in this guide starts with `uv run`, which runs reportgen inside that environment. Run them from the `reportgen` folder: `uv run` finds the project from the folder you are in, and the paths in the examples start there too.

If you see this, you are in the wrong folder:

```
error: Failed to spawn: `reportgen`
  Caused by: program not found
```

Run `cd C:\Users\HP\reportgen` and try again.

## 3. Your first PDF

```
uv run reportgen render invoice src\reportgen\templates\invoice\examples\invoice.json -o out\invoice.pdf
```

| Part | Meaning |
|---|---|
| `render` | The command: make a PDF. |
| `invoice` | The template. Here a built in one; it can also be a folder or one HTML file. |
| `src\...\invoice.json` | The data file. |
| `-o out\invoice.pdf` | Where to write the PDF. The folder is created if needed. |

You should see:

```
  ✓ Data       invoice.json: valid JSON, 59 values
  ✓ Schema     invoice.json matches schema.json
  ✓ Template   template.html filled
  ✓ PDF        1 page, 41 KB, 1.9 s

    Output       C:\Users\HP\reportgen\out\invoice.pdf

✓ Result: PDF written.
```

`Output` is the full path of the PDF, so you always know where it went. Each line above it is one step of the engine: read the data, check it against the template's schema, fill the template, print the PDF. ✓ means the step went well, ⚠ that it went through with warnings (listed below the steps), ✗ that it stopped there, and · that there was nothing to do. A console that cannot show these marks gets `+`, `!`, `x` and `-` instead.

Open `out\invoice.pdf`. The CVE report works the same way:

```
uv run reportgen render cve-report src\reportgen\templates\cve-report\examples\findings.json -o out\cve.pdf
```

### Your own HTML file and JSON file, in one command

When all you have is an HTML file and a JSON file, such as the ones FireCompass sends:

1. Make a folder for them inside reportgen, for example `C:\Users\HP\reportgen\firecompass`.
2. Put the two files in it, plus any CSS, fonts or images the HTML links to.
3. Run:

```
cd C:\Users\HP\reportgen\firecompass
uv run reportgen render report.html data.json
```

Use the real file names; the order does not matter. The PDF is written next to them, named after the JSON: `data.json` gives `data.pdf`. Add `-o name.pdf` only if you want another name. `uv run` finds reportgen from any folder inside it, so the command works from there.

## 4. The commands

reportgen has five commands. `uv run reportgen --help` lists them, and `uv run reportgen render --help` shows the options of one.

### render: make the PDF

```
uv run reportgen render TEMPLATE DATA [-o OUTPUT.pdf] [options]
```

`TEMPLATE` can be any of these:

| Form | Example |
|---|---|
| A built in template | `cve-report`, `invoice` (`uv run reportgen templates` lists them) |
| A template folder | `playground\01-employee` (holds `template.html`, and optionally `schema.json`, `template.toml`, assets) |
| One HTML file | `C:\reports\simple.html` |

`DATA` is the JSON file. Without `-o`, the PDF gets the data file's name with `.pdf`, in the current folder. The two may come in either order: reportgen knows the JSON file is the data.

#### Pointing at the HTML file and the JSON file

You can always name the two files directly. For the stress test:

```
uv run reportgen render playground\05-stress\template.html playground\05-stress\data\stress.json -o out\stress\stress.pdf
```

or the other way round:

```
uv run reportgen render playground\05-stress\data\stress.json playground\05-stress\template.html -o out\stress\stress.pdf
```

| Part | Path |
|---|---|
| The HTML file (the template) | `playground\05-stress\template.html` |
| The JSON file (the data) | `playground\05-stress\data\stress.json` |
| The PDF that comes out | `out\stress\stress.pdf` |
| The list of unused values, written next to the PDF | `out\stress\stress_unusedvalue.md` |

When you name the HTML file, its folder is still the template folder: `schema.json`, `template.toml`, the `parts` it imports and its fonts or images are picked up from there, so the result is the same as naming the folder. A template is the design with blanks in it, written as HTML with `{{ placeholders }}`; the JSON is what goes in the blanks.

Besides the PDF, render writes `DATA_unusedvalue.md` next to it when the template never read some values of the data, named after the JSON file: `employeedata.json` gives `employeedata_unusedvalue.md`.

If the template does not number its pages, reportgen does. It looks for `counter(page)` in the template and in every stylesheet the template loads. When there is none, it adds a small style of its own that prints "3 / 12" at the bottom right of every page, and the terminal shows a line for it:

```
  ✓ Numbers    page numbers added at the bottom right, because the template has none
```

The template's own page settings still win, because reportgen's style comes first. A page with no room at the bottom, such as a cover printed edge to edge, is left without a number, and the line says which page. If no page has room, you get a warning instead. Use `--no-page-numbers` when a template leaves out page numbers on purpose.

| Option | Default | Use it when |
|---|---|---|
| `-o, --output PATH` | data name + `.pdf` | You want the PDF somewhere else. |
| `--paper a3\|a4\|a5\|letter\|legal\|tabloid` | A4 | The template's CSS does not set a page size. |
| `--untagged` | off | You want a smaller, faster PDF without accessibility tags. Bookmarks stay. |
| `--strict` | off | Bad data should be rejected instead of printed: no PDF when a value breaks the schema, a value the template prints is missing, or a calculation cannot be worked out; every problem is listed and the exit code is 4. Blocked requests, unsafe links and unknown contents ids also fail the run. |
| `--allow-js` | off | A template you trust needs JavaScript. Still no network. |
| `--allow-host HOST` | none | A template loads fonts or images from a named https host, such as `fonts.gstatic.com`. Repeat it for more hosts. |
| `--require-sandbox` | off | You want the run to fail rather than run Chromium without its OS sandbox (matters on servers). |
| `--no-page-numbers` | off | The template has no page numbers on purpose. Without this option reportgen adds "3 / 12" at the bottom right of each page when the template has none. |
| `--max-input-mb N` | 50 | The data file is bigger than 50 MB. |
| `--max-pages N` | 2000 | The report is longer than 2,000 pages. |
| `--timeout SECONDS` | 300 | A huge report needs more than five minutes. |
| `--max-memory-mb N` | 6000 | A huge report needs more memory. |
| `--json` | off | A program reads the result: one JSON object on stdout, success or failure. |
| `-q, --quiet` | off | Only errors should print. |
| `--debug` | off | You want internal details when something fails. |

Examples:

```
uv run reportgen render playground\01-employee playground\01-employee\data\good.json -o out\good.pdf
uv run reportgen render cve-report findings.json -o out\cve.pdf --paper letter
uv run reportgen render invoice invoice.json --json
uv run reportgen render big-template big.json -o out\big.pdf --max-pages 5000 --max-memory-mb 10000 --timeout 900
```

### validate: check data without printing

```
uv run reportgen validate TEMPLATE DATA
```

Checks the data against the template's schema and lists every problem with its file, line, column, value and what was expected. Nothing is printed. Exit 0 when the data matches, exit 4 when it does not, for anyone who wants a yes or no answer without making a PDF. `render --strict` does the same check and more, and makes the PDF only when the data is clean.

### render --strict: reject instead of print

By default reportgen never refuses over a value: it prints the data as given and warns. That is the right default for an engine, because it cannot know what the user meant. Some people do want a hard stop, so `--strict` lets the user choose it:

```
uv run reportgen render playground\01-employee playground\01-employee\data\negative-salary.json -o out\neg.pdf --strict
```

With `--strict`, no PDF is written when the data has any of these problems, and every one is listed at once:

| Problem | Example | Found |
|---|---|---|
| A value breaks the schema | salary is -5000, the schema says 0 or more | before the template is filled |
| A value the template prints is missing | the JSON has no `role` | while the template is filled |
| A calculation the data cannot answer | `{{ salary + 100 }}` with salary "fifty thousand" | while the template is filled |

Chromium never starts for data that is rejected, so the answer comes in about two seconds. The steps end with `✗ Strict     2 problems in the data, so no PDF`, then a PROBLEMS section with one block per problem, then `✗ Result: No PDF written (exit 4).` Values the template never used, layout notes and invisible control characters stay warnings, because the data is not wrong in those cases. Without `--strict`, nothing changes.

### lint: check a template while you write it

```
uv run reportgen lint TEMPLATE
```

Checks that the schema is a valid JSON Schema, that the template's Jinja syntax is correct, names the template reads that the schema does not know, risky HTML (scripts, frames, links to other sites, `file:` links), and that the template's `examples` folder behaves: files in `examples/` must match the schema, files in `examples/invalid/` must not.

### templates: list the built in templates

```
uv run reportgen templates
```

### doctor: check the machine

```
uv run reportgen doctor
```

Checks the Python version, Playwright and Chromium, prints one real sample report to prove the whole chain works, and checks that the current folder is writable. Anything missing comes with its fix.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | PDF written (warnings may still be listed) |
| 1 | A bug in reportgen |
| 2 | Wrong command line |
| 3 | The data file cannot be read: not valid JSON, not UTF-8, unsafe, or over a limit |
| 4 | The data was rejected: `validate` found schema problems, or `render --strict` found any problem in the data |
| 5 | The template is missing or broken, or asks for a value the data cannot give |
| 6 | Rendering failed, was blocked under `--strict`, or passed the time, memory or page limit |
| 7 | The PDF could not be written, for example because it is open in a viewer |

In Command Prompt, `echo %errorlevel%` right after a command shows its exit code.

### How to read a warning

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

| Row | Meaning |
|---|---|
| `Field` | Where the value sits in the data, as a JSON Pointer: `/projects/1/hours` is the hours of the second project. The name of the item it belongs to follows in brackets when there is one, such as `(INC-2026-017)`. |
| `Value` | The value exactly as the JSON file writes it. |
| `Expected` | What the schema wanted. |
| `Issue` | What is wrong, in a sentence. |
| `Hint` | A suggestion, such as "Did you mean "findings"?" for a misspelt key. |
| `In the PDF` | Where the reader will see it. Other answers: `not printed (the template does not use this value)`, or `page unknown (reportgen could not follow this value to a page)` when it was used only in a condition, an attribute or a calculation with another flagged value. |
| `In the data` | The file, line and column, then that line of the JSON with a caret under the value. |

Every other kind of warning is a block with a title and one `Issue` row that says what happened:

| Title | Meaning |
|---|---|
| Calculation printed as written | A calculation the data could not answer, such as text plus a number. The block shows the template's `Expression`, the `PDF output`, the reason, the template line, the page and how often it happened. |
| A value is missing | The template prints a field the data lacks. It was left blank. The Template step shows ⚠ and how many were left blank. |
| Invisible characters in the data | Control characters were found. They were kept and print as nothing or a space. |
| Text cut off at the page edge | A long word or link has nowhere to break. The cut part is not in the PDF. |
| Scripts did not run | JavaScript is off, so whatever the script adds is missing. |
| Requests blocked | The template asked for files from the internet or outside its folder. |
| Empty page | Usually a cover exactly one page tall followed by a page break. |
| Contents entry points nowhere | `page_of()` was asked for an id no element has. It prints `?`. |
| An id is used twice | Two elements share an id, so a contents number may point to the wrong one. |
| A key clashes with a template name | A top level key is named `data`, `page_of`, `toc_pages` or `reportgen`. Reach it with `data["data"]`. |
| Markup removed by safe_html | The rich text sanitizer took something out. |

A template without a schema is not a warning: the Schema step shows `·` and says only the basic checks ran. See section 6.

### How to read an error

When the engine cannot go on, the step that stopped gets ✗, and an ERROR block says what, where and how to fix it. Errors go to stderr; the PDF is not written. A value never causes this; a decision the data cannot answer does, as in this template with `"salary": "unknown"`:

```
  ✓ Data       data.json: valid JSON, 7 values
  · Schema     none: the template has no schema.json, so only basic checks ran
  ✗ Template   stopped

ERROR
────────────────────────────────────────────────────────────────────────
   Problem      The template compares text with a number using >, which cannot be decided, so it
                cannot choose what to print.
   Where        compare.html line 1: {% if salary > 100000 %}<p>High salary</p>{% else
                %}<p>Standard salary</p>{% endif %}
   Fix          No PDF was written, because either branch would say something the data does not.
                Write numbers in the JSON without quotes, or convert on purpose in the template
                with | int or | float.
────────────────────────────────────────────────────────────────────────

✗ Result: No PDF written (exit 5).
```

Printing either "High salary" or "Standard salary" would claim something the data never said, so the engine stops instead. A loop over something that is not a list or an object (a number, true or false, null) stops the same way, because skipping the section would leave content out without a word.

`Problem` is what went wrong, `Where` the template file, line and the code on that line, and `Fix` what to do. Any schema problems found before the stop are listed after it, because they are often the reason. Broken JSON looks the same, with `✗ Data` and the line of the JSON file with a caret.

### The unused values

The terminal lists them in short, one line per field:

```
UNUSED VALUES (65)
────────────────────────────────────────────────────────────────────────
   The template never read these values in stress.json, so they are not in the PDF.
   /incidents/*/internal_ticket  64 values, first at line 2503: "JIRA-6728"
   /debug_dump                   1 value, line 11544: {"exported_by": "siem-export 4.2", "rows": 12873}
   Every value, one by one, is in C:\Users\HP\reportgen\out\stress\stress_unusedvalue.md
────────────────────────────────────────────────────────────────────────
```

`/incidents/*/internal_ticket` means the `internal_ticket` field of every incident: the `*` stands for "each item of the list". The file `X_unusedvalue.md` next to the PDF then lists every single value: a summary table first, then for each field a table with every value, the item it belongs to (such as INC-2026-001), its line in the JSON and the value itself, objects included.

"Unused" means the template never looked the value up. A value read only to decide something, such as `{% if active %}`, counts as read. reportgen only replaces or deletes a report it wrote itself, so a file of yours with that name is never touched.

### --json, for programs

```
uv run reportgen render invoice invoice.json -o out\inv.pdf --json
```

prints exactly one JSON object with `ok`, `exit_code`, `output`, `pages`, `sha256`, `data_warnings`, `unused_values`, `warnings` and more, and nothing else. A failure prints the same shape with `ok: false`, the error, where it is and its hint.

## 5. Make your own template

The smallest template is one HTML file. Make a folder `my-report` with `template.html`:

```html
<h1>{{ name }}</h1>
<p>Age: {{ age }}</p>
{% for p in projects %}
  <p>{{ p.title }}: {{ p.hours }} hours</p>
{% endfor %}
{% if notes %}<p>Notes: {{ notes }}</p>{% endif %}
```

and `data.json`:

```json
{
  "name": "Adwaith",
  "age": 19,
  "projects": [
    {"title": "reportgen", "hours": 40},
    {"title": "glassbrain", "hours": 25.5}
  ]
}
```

Then:

```
uv run reportgen render my-report data.json -o out\mine.pdf
```

`notes` is missing, so that paragraph simply does not appear: `if` is quiet about missing values. If the template printed `{{ notes }}` directly, it would be left blank with a warning naming the line.

A full template folder can hold more:

```
my-report/
  template.html     the page, written with Jinja placeholders
  schema.json       optional: rules for the data (section 6)
  template.toml     optional: settings
  assets/           optional: CSS, fonts and images, linked with relative paths
  examples/         optional: sample data that lint checks
```

`template.toml`, every setting optional:

```toml
name = "my-report"
entry = "template.html"
schema = "schema.json"
paper = "A4"
outline_depth = 2          # headings h1 to h2 become bookmarks

[pdf]                      # where the PDF's own metadata comes from in the data
title = "/report/title"
author = "/report/author"
date = "/report/generated_at"
```

### Placeholder cheat sheet

Every top level key of the JSON is a variable, and `data` is the whole document.

| Need | Write |
|---|---|
| A value | `{{ name }}`, `{{ report.title }}`, `{{ items[0].id }}` |
| A key with odd characters | `{{ data["first-name"] }}` |
| A repeating section | `{% for f in findings %} ... {% endfor %}` |
| An optional section | `{% if report.summary %} ... {% endif %}` |
| A fallback for a missing value | `{{ f.fixed_in \| default("not stated") }}` |
| A number with fixed decimals | `{{ price \| number(2) }}` gives `1,234.50` |
| A number in full, never rounded | `{{ price \| number(2, exact=true) }}` gives `19.99`, `5.00`, `1.239` |
| A fraction as a percent | `{{ 0.874 \| percent(1) }}` gives `87.4` (`0.99999` gives `>99.9`, never a false `100.0`) |
| A date | `{{ when \| date("%d %b %Y") }}` gives `21 Nov 2026` |
| Exact money sums | `{{ (qty \| decimal) * (price \| decimal) }}` |
| Everyday rounding, halves up | `{{ total \| round(2, "half_up") }}` |
| Join text | `{{ "INR " ~ amount }}` or `{{ tags \| join(", ") }}` |
| A contents page number | `{{ page_of(f.id) }}` next to an element with `id="{{ f.id }}"` |
| A bookmark name | `<h2 data-bookmark="Short name">` |
| Data inside CSS | `content: {{ report.title \| css_string }};` |
| Rich text from data | `{{ notes \| safe_html }}` |
| Count a list | `{{ findings \| length }}` |

### When a calculation cannot be worked out

A calculation is worked out when both sides are real numbers. When one is not, the PDF shows the calculation with the values exactly as the data gives them, never a number nobody wrote, and a warning gives the page. The render never stops for this.

| Template | Data | The PDF shows |
|---|---|---|
| `{{ salary + 1000 }}` | `50000` | `51000` (worked out) |
| `{{ salary + 1000 }}` | `"fifty thousand"` | `fifty thousand + 1000` |
| `{{ salary + 1000 }}` | `"50000"` | `50000 + 1000` |
| `{{ a + b }}` | `"50000"` and `"1000"` | `50000 + 1000`, never glued into `500001000` |
| `{{ salary * 12 }}` | `"5000"` | `5000 * 12`, never 5000 repeated twelve times |
| `{{ total / count }}` | `10` and `0` | `10 / 0` |
| `{{ salary \| int }}` | `"abc"` | `abc`, never an invented `0` |
| `{{ salary + 1000 }}` | no `salary` at all | `salary + 1000`, so you can see which value is missing |
| `{{ (salary + 1000) * 12 }}` | `"x"` | `(x + 1000) * 12` |

Text written in the template still joins as Jinja always did: `{{ first + " " + last }}` gives `Ada Lovelace`. Only two numbers written as text that come from the data are kept apart. A conversion asked for on purpose, `| int(0)`, is honoured.

The warning looks like this:

```
1. Calculation printed as written
   Expression   salary + 1000
   PDF output   fifty thousand + 1000
   Issue        "fifty thousand" is text, not a number.
   Where        report.html line 1: <p>A {{ salary + 1000 }}</p>
   In the PDF   page 1
   Fix          If you meant a number, write it in the JSON without quotes, such as 50000, or
                convert it on purpose in the template with | int or | float.
```

When the same template line meets the same problem on many rows, it is one warning with a `How often` row. The page is given only when reportgen can trace it; otherwise it says `page unknown`.

### What still stops on purpose

A value never stops the PDF. A decision the data cannot answer does, because printing either answer would say something the data does not:

| Template | Data | Why it stops |
|---|---|---|
| `{% if salary > 100000 %}` | `"unknown"` | Text cannot be compared with a number, so neither "High" nor "Standard" can honestly be printed. |
| `{% for x in count %}` | `"count": 5` | A number cannot be looped over; skipping the section would leave content out without a word. |

Loops over lists, objects and text all work. `"10" > "9"` between two pieces of text is false, because both are text; use `| float` to compare numbers written as text. A broken template, a security block and the size, time or page limits also stop, with a clear error. And when the user asks for it with `--strict`, any problem in the data stops the PDF too (see render --strict above).

## 6. Do I need a schema?

No. A schema is optional, and reportgen works without one. `playground\02-plain-html` and `playground\04-locked-down` have none.

A schema belongs to a template, not to a data file. You write it once, next to the template, and every JSON file you ever render with that template is checked against it automatically. A new data file needs nothing new.

A schema never stops the PDF. If the data breaks it, the PDF is still made, and each odd value comes back as a warning with its line in the JSON and its page in the PDF. It is a helper for the reader of the warnings, not a gate.

What a schema adds:

* Warnings for wrong values, such as a negative salary, a misspelt severity or an invalid date, with the page where each one printed.
* "Did you mean" hints for misspelt keys.
* `reportgen validate`, a yes or no check without printing.

So when FireCompass tests with their own data:

* **Same template, new data:** just render it. If the template has a schema, their data is checked against it automatically.
* **Their own template:** render it straight away; no schema is needed. If you want the extra warnings, write a `schema.json` from their sample JSON once.

## 7. The stress test: 109 pages

`playground\05-stress` is one big report that uses every feature of reportgen at once: a fictional company's annual security operations report.

| File | What it is |
|---|---|
| `template.html` | The page: about 400 lines of HTML, CSS and Jinja |
| `parts\ui.html` | Macros (a severity badge, a bar, a yes or no flag), loaded with `{% import %}` |
| `parts\legend.html` | A partial page, pulled in with `{% include %}` |
| `schema.json` | Rules for the data |
| `template.toml` | Settings, including the PDF metadata pointers |
| `data\stress.json` | 368 KB of data |

What the report contains:

| Section | Size | What it exercises |
|---|---|---|
| Cover | 1 page | Full bleed background, Malayalam text, a first page without headers |
| Contents | 3 pages | 82 entries filled in by `page_of()`, ids with spaces, wrapping titles |
| Executive summary | 2 pages | Numbers as written (`99.950`, `3.50`), `percent` (`>99.9`, `<0.01`), `selectattr`, `sort`, an `include`, macros, bars sized from data |
| Monthly operations | 12 pages | 288 events in 12 tables, `sum(attribute=...)`, slicing text |
| Incident dossiers | 71 pages | 64 incidents, each on its own page, a few running to two pages; timelines, tables, exact money, line breaks kept, `safe_html`, right to left Arabic and six other scripts |
| Cost summary | 3 pages | `groupby` by quarter, exact decimals, subtotals that add up |
| Asset inventory | 15 pages | One 360 row table across pages, with its header repeated on each page |
| Glossary | 1 page | Seven scripts in one list |
| Values exactly as written | 1 to 2 pages | `1.50`, `1e3`, `0.000001`, a 21 digit pi, a 20 digit integer, `true`, `false`, `null`, a `<script>` shown as text, emoji, a 200 letter word, `tojson` |

The page counts are from a run on this laptop: 109 pages in all.

### Run it

```
uv run reportgen render playground\05-stress playground\05-stress\data\stress.json -o out\stress\stress.pdf
```

It needs two or three prints to settle the contents page numbers, so it takes longer than the small cases: about 14 seconds on this laptop.

### What you should see

The data has a few problems planted on purpose, so the run shows each kind of warning. This is the real output (the line excerpts of warnings 2 and 3 are left out here to save space). A flagged value can list several pages: the cost of INC-2026-033 prints on its dossier page and again in the cost summary, because the totals there are made from it.

```
  ✓ Data       stress.json: valid JSON, 9,773 values
  ⚠ Schema     3 values do not match schema.json
  ⚠ Template   template.html filled; 1 printed value left blank
  ✓ PDF        109 pages, 1.4 MB, 14.1 s

    Output       C:\Users\HP\reportgen\out\stress\stress.pdf
    Unused list  C:\Users\HP\reportgen\out\stress\stress_unusedvalue.md

WARNINGS (6)
────────────────────────────────────────────────────────────────────────
1. A value does not match the schema
   Field        /incidents/16/severity  (INC-2026-017)
   Value        "Severe"
   Expected     one of "Critical", "High", "Medium", "Low"
   Issue        "Severe" is not allowed. Use one of: "Critical", "High", "Medium", "Low".
   In the PDF   pages 37 and 90
   In the data  stress.json, line 3746, column 19
                3746 |       "severity": "Severe",
                     |                   ^
────────────────────────────────────────────────────────────────────────
2. A value does not match the schema
   Field        /incidents/32/cost/0/amount  (INC-2026-033)
   Value        -250.0
   Expected     0 or more
   Issue        -250.0 is out of range. It must be at least 0.
   In the PDF   pages 55, 91 and 92
   In the data  stress.json, line 5210, column 21
────────────────────────────────────────────────────────────────────────
3. A value does not match the schema
   Field        /inventory/100/last_patched
   Value        "31-02-2026"
   Expected     a valid date
   Issue        "31-02-2026" is not a valid date.
   In the PDF   page 97
   In the data  stress.json, line 8900, column 23
────────────────────────────────────────────────────────────────────────
4. Invisible characters in the data
   Issue        Control characters, which have no visible form, were found at
                /incidents/7/timeline/0/action (U+0007). The PDF shows nothing or a space where
                they are.
────────────────────────────────────────────────────────────────────────
5. A value is missing
   Issue        The template prints "owner" (template.html line 274), which the data does not have,
                so it was left blank.
────────────────────────────────────────────────────────────────────────
6. Markup removed by safe_html
   Issue        safe_html removed <iframe> from a value (template.html line 316).
────────────────────────────────────────────────────────────────────────

UNUSED VALUES (65)
────────────────────────────────────────────────────────────────────────
   The template never read these values in stress.json, so they are not in the PDF.
   /incidents/*/internal_ticket  64 values, first at line 2503: "JIRA-6728"
   /debug_dump                   1 value, line 11544: {"exported_by": "siem-export 4.2", "rows":
                                 12873}
   Every value, one by one, is in C:\Users\HP\reportgen\out\stress\stress_unusedvalue.md
────────────────────────────────────────────────────────────────────────

⚠ Result: PDF written with 6 warnings. 65 values were not used.
```

The 65 unused values are the 64 `internal_ticket` fields and the `debug_dump` object, which the template never prints.

### What to check in the PDF

* The contents numbers match the pages, and clicking an entry jumps there.
* The bookmarks panel lists every part, month and incident.
* Every page but the cover has the title and `TLP:AMBER` at the top, and `Page X of Y` at the bottom.
* Long tables repeat their header row on each page.
* Malayalam on the cover and in the glossary, Hindi, Arabic (right to left), Chinese, Japanese, Russian and Greek all show.
* INC-2026-001's title shows `<script>alert("x")</script>` as plain text.
* INC-2026-003's very long title wraps everywhere, and the 64 letter fingerprints wrap inside their cells. Nothing is cut off.
* INC-2026-004's description keeps its three lines.
* INC-2026-017 shows the badge "Severe", INC-2026-033 shows a cost line of `-250.00`, and INC-2026-042 has an empty owner, matching the warnings.
* In the cost summary, each quarter's subtotal is the sum of the rows above it, and the grand total is the sum of the quarters.
* The last page shows `1.50`, `1e3`, `0.000001` and `true` exactly as written, and `[]` for null.

### More to try with the same files

```
uv run reportgen validate playground\05-stress playground\05-stress\data\stress.json
uv run reportgen lint playground\05-stress
uv run reportgen render playground\05-stress playground\05-stress\data\stress.json -o out\stress\stress.pdf --json
certutil -hashfile out\stress\stress.pdf SHA256
```

`validate` lists the same three problems and exits with 4. Render it twice and compare the `certutil` hashes: the same input gives the same bytes. To make it bigger, copy more incidents or assets inside `stress.json`; past 2,000 pages, add `--max-pages`.

## 8. The libraries and why we chose them

### What runs when you make a PDF

| Library | What it does in reportgen | Why this one |
|---|---|---|
| **Playwright** 1.65.2 with **Chromium** | Prints the HTML to PDF. | Templates are written and checked in a browser, so a browser should print them. Measured against WeasyPrint on the same 200 finding report: 4.1 s against 18.6 s, and WeasyPrint needs Pango, which is awkward on Windows, and printed every contents number as 0 inside a flex row. Playwright pins an exact Chromium build, so every machine prints the same way. |
| **Jinja2** 3.1.6 | Fills the placeholders. | The standard template language in Python, with a sandbox for untrusted templates. Version 3.1.6 fixes three published sandbox escapes. |
| **jsonschema** (with format checks) | Checks data against a template's `schema.json`. | The reference implementation of JSON Schema 2020-12. It reports every problem at once and lets us add `uniqueItemProperties` and our own messages. |
| **pikepdf** | Reads where each element landed, writes bookmarks and metadata, fixes dates and ids so output is reproducible, and audits the PDF for active content and unsafe links. | It edits a PDF's structure safely, built on the qpdf library. |
| **pypdfium2** | Reads text and drawings to find empty pages and text cut off at the edge. | Google's PDFium, the engine inside Chrome's PDF viewer, so it sees text the way a reader does. |
| **nh3** | Cleans rich text in `safe_html`. | A fast sanitizer with an allowlist, written in Rust; the old Python favourite, bleach, is deprecated. |
| **Click** 8.5 | The command line: commands, options, help. | Stable and widely used. Typer, the alternative, vendored Click in May 2026 and changed its parameter handling in November. |
| **psutil** | Watches the worker process and its browser, and stops them at the time or memory limit. | Measures the memory of a whole process tree, browser included, the same way on Windows and Linux. |

From Python's standard library: `json` (with hooks, see problem 4 below), `decimal` (exact money), `subprocess` (the worker process), `html.parser` (headings, ids and scripts in the page), `tomllib` (`template.toml`) and `contextvars` (the per render records).

### What we use to build and test it

| Tool | Why |
|---|---|
| **uv** | Installs exact versions from `uv.lock`, so every machine gets the same libraries. |
| **pytest** and **pytest-timeout** | 317 tests; a test that hangs is stopped. |
| **Hypothesis** and **hypothesis-jsonschema** | Generate thousands of random valid invoices and data files from the schema. They found a real bug: exact decimals broke on a discount of 1e26. |
| **pypdf** | A second, independent PDF reader, to check contents numbers and bookmarks three ways. |
| **fontTools** | Turned variable fonts into static ones (problem 13). |
| **ruff** and **mypy** | Lint and strict type checks. mypy caught a real bug while building (problem 33). |

### Tried and rejected

| Choice | Why not |
|---|---|
| WeasyPrint | Four to five times slower, Pango on Windows, wrong contents numbers in our test. |
| orjson, msgspec | Faster JSON readers, but neither can refuse duplicate keys or keep a number's spelling. |
| Paged.js | Would number the contents in one print, but only with JavaScript, which reportgen keeps off. |
| Python's multiprocessing | Hung on Windows (problem 11). |

## 9. Problems we hit and how we solved them

Each problem below really happened while building or testing reportgen.

### Printing

1. **Chromium cannot print "see page 12".** CSS `target-counter()` has been an open Chromium bug since 2017. *What we did:* print once with placeholders, read the page of every element from the PDF's named destinations, fill in the numbers and print again, up to four times. *Why:* it gives correct numbers without JavaScript; tests check all of them three ways.
2. **Chromium's own bookmarks were wrong.** It joined words across line breaks ("PAN-OSCommand") and listed every minor heading. *What we did:* reportgen builds bookmarks itself from the h1 and h2 headings. *Why:* the titles come out as written.
3. **Templates without heading ids got no bookmarks.** The stress lab's PDFs had 0 bookmarks, because Chromium only records the page of an element with an id. *What we did:* headings without an id get a generated one. *Why:* any template gets bookmarks; the same reports then had 4 to 1,004.
4. **Python's JSON reader accepts dangerous input.** It takes NaN, Infinity, duplicate keys and broken characters, and crashes on deep nesting. *What we did:* hooks refuse each of these with a line and column, and a second pass checks every value. *Why:* these values cannot be printed or read reliably, and a clear refusal beats a crash or a silent guess.
5. **The JSON reader's messages say little.** "Expecting value" does not tell a person what to fix. *What we did:* reportgen looks at the text where reading stopped and names the real problem: a trailing comma, a comment, single quotes, a file cut off. *Why:* the person can fix it in one go.
6. **IDs typed with full width digits look right but fail.** `CVE-２０２６-０００００１` fails its pattern. *What we did:* the hint names the odd character and shows the plain form. *Why:* nobody can see the difference by eye.

### Safety

7. **A plain setup let 14 of 16 attacks through,** including printing local files into the PDF. *What we did:* the page is served from memory at `https://report.invalid/`; one handler serves only allowed file types from the template folder after checking their bytes; a content security policy allows nothing else; JavaScript, DNS and downloads are off; the finished PDF is audited. *Why:* nothing is reachable by default, so there is nothing to filter.
8. **Templates can escape plain Jinja.** The classic `''.__class__.__mro__` trick ran in plain Jinja. *What we did:* Jinja's immutable sandbox, version 3.1.6. *Why:* a template from someone else is code.
9. **Rich text from data can carry scripts.** *What we did:* `safe_html` cleans it with nh3 and now says what it removed. *Why:* the reader should know when something was taken out.
10. **A template can loop forever.** *What we did:* rendering runs in a separate worker process that is killed at the time or memory limit, browser included. *Why:* a hung report should end with a message, not a frozen machine.
11. **Python's multiprocessing hung on Windows.** It re-imports the caller's script, and an unguarded script hung. *What we did:* a plain subprocess running `python -I -m reportgen.worker`, with the job passed as JSON. *Why:* it works the same on every system, and `-I` stops a stray `json.py` in the current folder from being imported.

### Same input, same bytes

12. **Every PDF came out different.** Chromium stamps the print time and numbers its accessibility tags from internal counters. The first version also fell back to the current time, which the stress lab's repeat check caught. *What we did:* dates come only from `SOURCE_DATE_EPOCH` or the data, otherwise none; tags are renumbered in order. *Why:* two runs can be compared by hash. One limit remains: under heavy CPU load, one line in a 1,645 page report moved 0.25 points.
13. **Fonts embedded as drawings.** Variable fonts came out as 107 Type 3 fonts, which are drawings rather than real fonts. *What we did:* ship one static font file per weight, made with fontTools. *Why:* real fonts, sharper text, and the sample shrank from 906 KB to 433 KB.

### Windows output

14. **An emoji crashed the program** on an old console code page. *What we did:* characters a console cannot show are written as escapes. *Why:* a warning should never crash.
15. **Piped output showed "�".** Windows Python writes pipes in the old ANSI code page. *What we did:* pipes and files get UTF-8, and `--json` output is plain ASCII. *Why:* programs reading reportgen's output see the right characters.

### Schema checks

16. **The first version refused any data that broke the schema.** One wrong salary cost the whole report. *What we did:* schema problems became warnings, each with its value, what was expected, its line and its page in the PDF; only `validate` fails on them. *Why:* your principle: the engine makes the PDF and says what looks wrong.
17. **Finding the page of a value.** *What we did:* flagged values are wrapped in invisible marker characters, turned into `<span id>` elements, and their pages read back like contents entries. *Why:* "check page 2" is far more useful than "check somewhere".
18. **Text that looked like those markers crashed the render.** *What we did:* the markers are chosen to occur nowhere else in the page, and the page is rendered again with fresh ones if they do. *Why:* any text in the data must print safely.

### The unused values report

19. **An equal value elsewhere hid an unused one.** With `name` and `secret` both "Ada", `secret` was not listed, because the first version searched the PDF's text. *What we did:* every lookup the template makes is recorded, and "unused" means never looked up. *Why:* a text search can never tell two equal values apart.
20. **Jinja looks up every name when a template starts,** even inside an `if` that never runs, so those values looked used. *What we did:* reportgen's own code generator notes each name where it is really used. *Why:* the record must match what the template did.
21. **`| length` counted every item as read,** and reads from the first print counted too. *What we did:* lists record each item they hand out, and only the final print counts. *Why:* counting a list does not show its items.
22. **The report could overwrite your own file** of the same name. *What we did:* reportgen marks its reports and only replaces or deletes a marked one, writing through a temporary file. *Why:* a tool must never destroy work it did not create.
23. **Values sent to the PDF's metadata were listed as unused.** *What we did:* they count as used. *Why:* they are in the PDF.

### Never printing a value nobody gave

24. **Python lets text do arithmetic.** `"5000" * 12` repeats the text, `"10" + "2"` gives 102, and `| int` turns "fifty thousand" into 0. In a long report nobody would notice. *What we did:* first, each of these stopped the render with a clear error. Later we settled on a better rule: a value never stops the PDF. A calculation the data cannot answer is printed as written, `5000 * 12` or `fifty thousand + 1000`, with a warning and its page, so nothing is invented and nothing is hidden. Only a condition or a loop the data cannot answer still stops, because either branch of an if, or skipping a loop, would print something the data does not say. Text written in the template still joins, and repeating the template's own text, `'-' * 40`, is allowed. *Why:* a wrong number in a PDF is worse than no PDF, and a PDF that shows the data as it is beats both.
25. **Numbers lost their spelling.** `1.50` printed as `1.5`, `1e3` as `1000.0`, and long numbers lost digits. *What we did:* each number keeps its text from the file, and the worker process reads the file again itself, so nothing is lost between processes. *Why:* the PDF should show the data as it is.
26. **true and lists printed in Python's form,** `True` and `['go', 'rust']`. *What we did:* they print as JSON. *Why:* that is how the data file writes them.
27. **Text cut off at the page edge, silently.** A 260 letter value had only 103 letters in the PDF. *What we did:* after printing, reportgen looks for text that crosses the page edge and warns with the page. *Why:* missing data must not go unnoticed.
28. **One invisible control character refused the whole file.** *What we did:* it is printed as it is, with a warning saying where it is. *Why:* one stray character should not cost the report.
29. **`page_of()` refused ids with spaces or non Latin letters.** *What we did:* any id works; Chromium stores ids percent encoded, and reportgen decodes them. *Why:* ids come from data, and data can be anything.

### Our own templates

30. **The CVE template made up facts.** With no TLP it printed "TLP:CLEAR", which means anyone may share the report; with no author, "Prepared by reportgen"; with no KEV data, "No". *What we did:* it prints only what the data says. *Why:* a security report must not claim a sharing level nobody chose.
31. **A CVE report with zero findings could not print** (division by zero). *What we did:* it prints "No findings in this report." *Why:* zero findings is a real result.
32. **The invoice's money did not add up.** Binary floats store 1.845 as 1.84499..., so it rounded down, and rounding each column separately left rows that did not sum to the total. *What we did:* `| decimal` for exact values and `round(2, "half_up")` for everyday rounding, asked for by name; each line is rounded, the subtotal adds the printed lines, tax is worked out once. A reviewer pointed out that changing how every template rounds would be risky, so only templates that ask for it get it. *Why:* every printed column must add up.

### Bugs caught while building

33. **mypy caught a name clash.** Our `~` handler was named `concat`, a name Jinja already uses for its own work; it would have broken every render. Renamed.
34. **A test caught a crash in the page tags.** A tuple was combined with a type in a way Python does not allow, so any flagged value through a filter crashed. Fixed the same hour.
35. **A random test found exact decimals too small.** They held 28 digits; a discount of 1e26 needs more. They now hold 1,000, more than any number a JSON file can carry.
36. **The empty page check fired on a page with content.** A one page report whose only line sat near the top was called empty, because the top band is ignored for running headers. *What we did:* text near the top or bottom is ignored only when another page repeats it, or when it is just a page number.
37. **Page numbers that were there, but could not be found.** reportgen checks that the page numbers it adds really fit, by reading the text at the foot of each page. The first check said every number was missing, though the pages clearly showed them. PDFium, the PDF text reader, had returned "1 / 10" as four lines: 1, /, 1 and 0, and "Section A" as two. *What we did:* read only the lowest line on the right half of the page, where the number sits below all the body text, and remove the line breaks before comparing. The tests check the same pages with pypdf, a second reader, so the check does not mark its own homework.

### Decided on purpose

38. **Comparing numbers written as text.** `"10" > "9"` is false, because both are text. We considered stopping the render when that happens, but a reviewer pointed out that digits are often identifiers, like "682001", and reportgen cannot know what the user meant. *Decision:* comparisons follow the data's types; a template converts with `| float` when it means numbers.
39. **Missing glyphs.** A character no installed font can draw prints as an empty box. reportgen could detect it, but it is beyond the scope of this project, so it is noted here instead.

### The stress lab

reportgen was run against an outside stress lab of 82 cases it was not written for. 79 passed. The three failures: one rule the lab's schema never states (duplicate audit ids), and two where the lab's own PDF text reader lost text on dense pages; a second reader confirmed all 1,200 contents numbers were right. Full details are in [docs/STRESS_RESULTS.md](docs/STRESS_RESULTS.md).

## 10. What it does not do

* **One template language.** Templates are Jinja. A Mustache or Handlebars template (`{{#items}}`) is recognised, and the error explains how to convert it.
* **No PDF/A or PDF/UA certificate.** The PDF is tagged for screen readers but not certified.
* **Very large reports need bigger limits.** Past 2,000 pages or 6,000 MB, raise `--max-pages` and `--max-memory-mb` on purpose.
* **Fonts come from the template or the machine.** A character no font covers prints as an empty box.
* **Exact money is opt in.** Ordinary numbers are binary floats; templates that add up money use `| decimal`.

More detail: [README.md](README.md) for an overview, [docs/DESIGN.md](docs/DESIGN.md) for each decision with its measurements, [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) for security, and [playground/TRY_IT.md](playground/TRY_IT.md) for twelve small cases to try by hand.
