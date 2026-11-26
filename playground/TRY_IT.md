# Try reportgen yourself

Small templates and data files that show every behaviour of reportgen, one command at a time. Everything here runs in Command Prompt (cmd) from the project folder.

## Setup, once

```
cd C:\Users\HP\reportgen
uv sync
uv run reportgen doctor
mkdir out\play
```

`doctor` checks Python, Playwright and Chromium and prints the fix for anything missing. `mkdir` makes a folder for the PDFs; if it says the folder already exists, that is fine.

Useful in every case:

* `start out\play\NAME.pdf` opens a PDF.
* `type out\play\DATA_unusedvalue.md` prints the unused values report. It is named after the JSON file: `extra-fields.json` gives `extra-fields_unusedvalue.md`.
* `echo %errorlevel%` right after a command shows its exit code: 0 means a PDF was written.

## What is in this folder

| Folder | What it is |
|---|---|
| `01-employee` | A two page employee record (profile, projects, pay) with a schema, and nine data files in `data\` |
| `02-plain-html` | A finished looking page with sample values and no placeholders |
| `03-mustache` | A template written with Mustache sections instead of Jinja2 |
| `04-locked-down` | A template that tries to load files from the internet and your disk, and run a script |
| `05-stress` | 109 pages using every feature at once. It is not in `run_all.cmd`; section 7 of [GUIDE.md](../GUIDE.md) explains how to run it and what you should see |

## The cases

### 1. Clean data

```
uv run reportgen render playground\01-employee playground\01-employee\data\good.json -o out\play\good.pdf
```

Every step is ticked and the result is `✓ Result: PDF written.` Open it: the contents list has real page numbers, the footer says "Page 1 of 2".

### 2. A value that breaks a rule (salary is -5000)

```
uv run reportgen render playground\01-employee playground\01-employee\data\negative-salary.json -o out\play\negative-salary.pdf
```

The PDF is made anyway, and you get:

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

Open the PDF: page 2 shows INR -5,000, exactly as the data says.

### 3. Fields the template prints but the JSON does not have

```
uv run reportgen render playground\01-employee playground\01-employee\data\missing-fields.json -o out\play\missing-fields.pdf
```

`role` and `city` are missing. Their places are left blank, and each warning names the template line:

```
WARNINGS (2)
────────────────────────────────────────────────────────────────────────
1. A value is missing
   Issue        The template prints "role" (template.html line 35), which the data does not have,
                so it was left blank.
────────────────────────────────────────────────────────────────────────
2. A value is missing
   Issue        The template prints "city" (template.html line 44), which the data does not have,
                so it was left blank.
────────────────────────────────────────────────────────────────────────
```

### 4. Fields the JSON has but the template never uses

```
uv run reportgen render playground\01-employee playground\01-employee\data\extra-fields.json -o out\play\extra-fields.pdf
type out\play\extra-fields_unusedvalue.md
```

The JSON has `age`, `hobby` and `address`, which the template has no place for. The PDF is made, and `extra-fields_unusedvalue.md` beside it lists them with their line in the JSON and their value.

### 5. A typo in a key (`salry` instead of `salary`)

```
uv run reportgen render playground\01-employee playground\01-employee\data\typo-in-key.json -o out\play\typo-in-key.pdf
type out\play\typo-in-key_unusedvalue.md
```

Three things together point at the typo: the schema says `salary` is missing, the template's salary is left blank, and the unused report lists `salry`.

### 6. Several wrong values at once

```
uv run reportgen render playground\01-employee playground\01-employee\data\wrong-values.json -o out\play\wrong-values.pdf
```

A team that is not allowed, a date in the wrong form, negative hours and a salary written as text. All four are listed, each with its line in the JSON and its page in the PDF, and the PDF shows them as given.

### 7. Optional sections

```
uv run reportgen render playground\01-employee playground\01-employee\data\no-awards-no-bonus.json -o out\play\no-awards.pdf
```

`awards` is an empty list and `bonus` is missing. The Awards heading disappears and the bonus line says "none this year", because the template asks for that. No warnings: the template handles both on purpose.

### 8. A long table

```
uv run reportgen render playground\01-employee playground\01-employee\data\many-projects.json -o out\play\many-projects.pdf
```

60 projects. The table runs over three pages with its header repeated on each, and the contents list now says Pay is on page 4.

### 9. Broken JSON

```
uv run reportgen render playground\01-employee playground\01-employee\data\broken.json -o out\play\broken.pdf
echo %errorlevel%
```

The one case where no PDF is possible, because there is no data to read. Exit code 3, and the message says how to fix it:

```
  broken.json:4:18  (document root)
      There is a comma after the last item.
      JSON has no trailing commas. Remove it.
```

### 10. Plain HTML with sample values

```
uv run reportgen render playground\02-plain-html playground\01-employee\data\good.json -o out\play\plain.pdf
type out\play\good_unusedvalue.md
```

The page has no placeholders, so it prints as it is and the JSON is not used. The unused report, `good_unusedvalue.md` because the data file is `good.json`, lists all 10 values, which is how you notice. To use this page, replace its sample values with placeholders such as `{{ name }}`.

### 11. A Mustache template

```
uv run reportgen render playground\03-mustache playground\01-employee\data\good.json -o out\play\mustache.pdf
echo %errorlevel%
```

Exit code 5. The hint explains how to rewrite `{{#projects}} ... {{/projects}}` as `{% for project in projects %} ... {% endfor %}`.

### 12. A template that misbehaves

```
uv run reportgen render playground\04-locked-down playground\01-employee\data\good.json -o out\play\locked.pdf
uv run reportgen render playground\04-locked-down playground\01-employee\data\good.json -o out\play\locked-strict.pdf --strict
```

The first prints the page, lists the two blocked web requests, and says the script did not run, because anything it would have added to the page is missing. The local file never loads. The second adds `--strict`, which turns blocked requests into a failure: exit code 6, no PDF.

## The other commands

```
uv run reportgen validate playground\01-employee playground\01-employee\data\negative-salary.json
uv run reportgen lint playground\01-employee
uv run reportgen templates
uv run reportgen render playground\01-employee playground\01-employee\data\negative-salary.json -o out\play\machine.pdf --json
```

* `validate` only checks the data, never makes a PDF, and exits with 4 when the data breaks the schema. Use it when you want a yes or no.
* `render ... --strict` rejects bad data instead of printing it. Add `--strict` to case 2 or case 6: no PDF, every problem listed, exit code 4. With `good.json` it prints as usual.
* `lint` checks a template: its schema, its syntax and the names it reads.
* `templates` lists the built in templates.
* `--json` prints the same result as one JSON object, for other programs.

## Run everything at once

```
playground\run_all.cmd
```

## The built in templates and the tests

```
uv run reportgen render cve-report src\reportgen\templates\cve-report\examples\findings.json -o out\play\cve.pdf
uv run reportgen render invoice src\reportgen\templates\invoice\examples\invoice.json -o out\play\invoice.pdf
uv run pytest
```

## Good to know

* The unused report lists exactly the values the template never read. Printing `name` never makes an equal `secret` count as used. A value read only to decide something, as in `{% if active %}`, counts as read; `{{ tags | length }}` reads none of the items in `tags`.
* A value that breaks a rule gets its page when it is printed as text, also after a filter, a calculation with plain numbers, or `~`, such as `salary | round`, `salary * 12` or `"INR " ~ salary`. Otherwise the warning says "not printed" when the template never read the value, and "page unknown" when reportgen could not follow it to a page.
* Numbers print as the JSON file writes them: `1.50` stays `1.50`. `true` prints as `true`.
* A control character in the JSON, such as one left over from copying text, no longer stops the render. It prints as nothing or a space, and a warning says where it is.
* Text that runs off the edge of the page, such as a very long link, is reported with its page, because the cut part is not in the PDF.
* If you already have a file called, say, `extra-fields_unusedvalue.md` that reportgen did not write, it is left alone and reportgen warns instead of replacing it.
* A template with no page numbers gets them. Case 10's plain page has none, so the terminal shows `✓ Numbers    page numbers added at the bottom right, because the template has none`, and the PDF says "1 / 1" at the foot. Add `--no-page-numbers` to leave them out.
* A calculation the data cannot answer is printed as written. Put `{{ salary * 12 }}` in the employee template and run `wrong-values.json` (where the salary is "fifty thousand"): the PDF shows `fifty thousand * 12`, and a warning names the value, the template line and the page. A condition such as `{% if salary > 100000 %}` with that salary stops instead, because neither branch would be true to the data.
