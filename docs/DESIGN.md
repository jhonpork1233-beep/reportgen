# Design notes

Each decision below records the context, the choice, the evidence behind it and what it costs. Numbers come from measurements on a Windows 11 laptop (Python 3.13, Playwright 1.65.2 with Chromium 159) unless a source is named.

## 1. Chromium through Playwright prints the PDF

**Context.** The brief says the PDF must match the provided template's look. Templates are written and previewed in a browser, so the printing engine should be a browser.

**Choice.** Headless Chromium driven by Playwright 1.65.2. WeasyPrint 70.0 was the serious alternative and was measured against it on the same synthetic CVE report.

| Engine | Findings | Pages | Time | Peak memory | Contents numbers wrong |
|---|---|---|---|---|---|
| Chromium, two prints | 200 | 158 | 4.1 s | 972 MB | 0 |
| WeasyPrint | 200 | 160 | 18.6 s | 429 MB | 0 |
| Chromium, two prints | 1,000 | 793 | 17.5 s | 3,058 MB | 0 |
| WeasyPrint | 1,000 | 803 | 90.0 s | 1,766 MB | 0 |

**Costs.** Chromium uses more memory, about 3 MB for each extra page, so the tool has a page cap and a memory cap. It cannot compute contents page numbers in CSS (see 2). It runs JavaScript unless told not to, which the security design handles (see 8). WeasyPrint also needs Pango, which is awkward on Windows, and printed every contents number as 0 when the number sat inside a flex row in our tests.

## 2. Contents page numbers come from printing more than once

**Context.** Chromium does not support CSS `target-counter()`, the standard way to print "see page 12". It has been an open Chromium bug since 2017.

**Choice.** Print, read where everything landed, fill in the numbers, print again.

1. The template calls `page_of("some-id")` or reads `toc_pages["some-id"]`. On the first print these give placeholders of fixed width.
2. For every element a link points to, Chromium writes a named destination into the PDF: the element's id and its page. reportgen reads those with pikepdf. Invisible links are added for any id the template asked about, so this works even without a contents link.
3. The template is rendered again with real numbers and printed again.
4. If filling in numbers moved anything, it prints once more, up to four prints, then fails with advice.

**Evidence.** On the sample report every contents number, every link target and every bookmark agree with the page where the heading text actually appears. A test checks all three for every finding. In the stress lab's precision tests, all 200 and all 1,000 printed numbers matched the real page of their heading ([STRESS_RESULTS.md](STRESS_RESULTS.md) explains why the lab's own reader counted fewer).

**Guard.** If two elements share an id that the contents or a bookmark points to, its page number points to the first of them, which may not be the one meant. reportgen still prints and names those ids in a warning. Duplicate ids that nothing points to get a plainer warning. Templates written for a `toc_pages` mapping (`toc_pages.get(id, "...")`) get the same numbers through a read only mapping, so both styles work.

**Costs.** Rendering takes two prints instead of one. Paged.js could do it in one, but only by running JavaScript, which the hardened setup turns off.

## 3. reportgen writes the bookmarks itself

**Context.** Chromium can generate bookmarks, but in tests it joined words across line breaks ("PAN-OSCommand"), glued section numbers to titles and added every minor heading.

**Choice.** Read the headings from the rendered HTML, up to a configurable depth (h1 and h2 by default), and write the outline with pikepdf at the pages the PDF reports. Chromium only records the page of an element with an id, so headings without one get a generated id (`reportgen-heading-1`, `-2` and so on, in document order, the same on every print). A provided template therefore gets bookmarks even if its author never added ids. A template can name a bookmark with `data-bookmark`. Bookmarks no longer depend on accessibility tagging, so `--untagged` keeps them.

## 4. Python's own json module, with hooks, reads the data

**Context.** Three parsers were tested on hostile input.

| Input | Python json | orjson 3.13 | msgspec 0.22 |
|---|---|---|---|
| Nesting 100,000 deep | RecursionError | refused | RecursionError |
| Duplicate key | keeps the last silently | keeps the last silently | keeps the last silently |
| NaN, Infinity, 1e400 | accepted | refused | refused |
| 25 digit integer | exact | rounded to a float silently | not tested |
| Lone surrogate | accepted, then UTF-8 output crashes | refused | refused |

**Choice.** Python's `json` module, because it is the only one with hooks for every case: `object_pairs_hook` refuses duplicate keys, `parse_constant` refuses NaN and Infinity, `parse_float` and `parse_int` refuse numbers out of range, and a RecursionError becomes a clean "nested too deeply". A second walk over the parsed tree, without recursion, refuses lone surrogates, oversized strings and nesting deeper than 64, which cannot be printed or read. Control characters are printed as they are, with a warning naming where they are: Chromium prints NUL, BEL or ESC as nothing and a vertical tab, form feed or DEL as a space, so the warning says so. U+0080 to U+009F usually come from text converted from Windows-1252 the wrong way, and the warning names the character that was meant, for example a curly apostrophe for U+0092. An earlier version refused the whole file for one such character.

**Numbers keep their spelling.** `parse_float` keeps the text of every decimal number beside its value (`values.JsonFloat`), so `1.50` prints as `1.50`, `1e3` as `1e3`, and a number with more digits than a binary float holds prints every digit. Calculations use the value; a calculated result is a new number and prints as calculated. The worker process reads the data file's text with the same rules, because passing the parsed value between processes as JSON would lose the spelling.

**Messages.** Python's parser says what it expected, such as "Expecting value" or "Extra data", which tells a person little. reportgen looks at the text where the parser stopped and says what is wrong and how to fix it: a trailing comma, a comment, a second document, a string never closed, a file cut off, `undefined`, Python's `True`, single quotes, a number with leading zeros, a bad escape or a line break typed inside a string. The line, column and caret come from the parser, so they are exact.

**Costs.** It is slower than orjson. A 50 MB cap keeps that bounded, and correctness matters more here than speed.

## 5. Every template carries its own JSON Schema

**Context.** "Switching to a different template should need no code changes." The rules for valid data belong to the template, not the tool.

**Choice.** A template is a folder: `template.html`, an optional `schema.json` (Draft 2020-12), an optional `template.toml` and its assets. Validation reports every problem at once, sorted by position, each with the JSON Pointer, the line and column, the name of the enclosing item and a "did you mean" hint for misspelt names. Two extensions make errors better:

* `errorMessage` (the ajv-errors convention) lets a schema author write the sentence people see.
* `uniqueItemProperties` (the ajv-keywords convention) declares fields that must not repeat, such as finding IDs. Plain JSON Schema cannot express that.

When a value fails its pattern only because some characters merely look plain, such as full width digits in `CVE-２０２６-０００００１`, the hint names the character (U+FF12, FULLWIDTH DIGIT TWO) and shows the plain form that would match. It uses Unicode compatibility normalisation (NFKC), so it covers full width forms, ligatures and the like. Letters from another script that only resemble Latin ones, such as Cyrillic С, still fail with the ordinary message.

Line and column numbers come from a small scanner that maps every pointer to its position. It only runs when there is an error to report.

**Schema problems are warnings, never refusals.** The first version refused any data that broke the schema. That protects nothing: one wrong salary cost the whole report, and the person running the tool wanted the PDF. A converting engine should print what it was given and say plainly what looks wrong. So by default `render` prints, and every schema problem comes back with its value, what was expected, its line in the data file and the page of the PDF where the value landed. `validate` still fails on them, for anyone who wants a yes or no. Only data that cannot be read safely stops the render: broken JSON, a file over the size limit, nesting past the depth limit, broken characters.

**Finding the page.** Before the template runs, each flagged value is tagged. A tagged value prints between three private use characters; where that is running text, they become a `<span id>`, and inside an attribute, a comment, `<style>` or `<title>` they are dropped, so no markup can break. Chromium records the page of every id that a link points to, exactly as for contents entries, so an invisible link to each span gives its page. Every filter and every calculation passes the tag on to its result, so `salary | round`, `team | upper` and `salary * 12` are found too.

The marker characters must occur nowhere else. The page is rendered with the default ones, and if the output holds more of them than reportgen printed, because the data or the template already contained them, it is rendered again with private use characters absent from that first output. Marker numbers are checked against the number of tags, and anything that is not a complete marker stays as text. Calculations printed as written get the same kind of tag, so their pages are found too; the markers are always removed again, so they never change the page.

A flagged value joined to text with `~`, as in `"INR " ~ salary`, keeps its tag, because its text is inside the result unchanged. A result made from two flagged values, such as `salary * exchange_rate`, belongs to neither, so neither claims its page. A value with no page says only what is known: "not printed" when the template never read it, and "page unknown (reportgen could not follow this value to a page)" otherwise, for example when it was used only in `{% if bonus < 0 %}`, inside an attribute, or together with another flagged value.

**Unused values.** The sandbox records every lookup the template makes, and "unused" means exactly that the template never read the value. There is no search of the PDF's text: an earlier version checked unread values against it and called a value used when an equal value was printed elsewhere, so `secret` was hidden whenever it matched `name`. Three details keep the record exact:

* A top level name is noted where the compiled template uses it. Jinja looks every name up once when a template starts, whichever branch runs, so that lookup alone would count `{% if false %}{{ x }}{% endif %}` as reading `x`.
* A list notes each item it hands out: a loop reaches every item, `| first` one, a slice its part, and `| length` or `{% if tags %}` none.
* Only the final print counts. When the contents need a second print, the reads of the first one, made before the page numbers were known, are thrown away.

Values that `template.toml` sends into the PDF's metadata, such as the keywords, count as used. The report lists at most 10,000 values, and says "at least" when it stops there.

What remains goes into a report beside the PDF named after the data file, so `employeedata.json` gives `employeedata_unusedvalue.md`, grouped where only the list position differs. Its first line is a mark that reportgen wrote it. reportgen replaces or removes a report only when it carries that mark, writes it through a temporary file, and leaves any other file of that name alone with a warning.

**The PDF never says what the data does not.** Python lets text do arithmetic in ways that print wrong numbers without an error: `"5000" * 12` repeats the text twelve times, `"10" + "2"` gives 102, and Jinja's `| int` turns "fifty thousand" into 0. In a long report nobody would notice. So a calculation is worked out only when both sides are real numbers. When one is not, the PDF shows the calculation with the values exactly as the data writes them, `5000 * 12`, `50000 + 1000` or `fifty thousand + 1000`, and a warning gives the template's expression, the printed text, the reason, the template line and the page, grouped when one line meets it on many rows. A missing field shows as its own name, `salary + 1000`, so the reader can see what is missing. The code generator hands every calculation its own source text, so the expression is exact, and an uncalculated part used again is wrapped in brackets, `(fifty thousand + 1000) * 12`. Text written in the template still joins with `+`; two numbers written as text from the data are never glued. A conversion asked for on purpose, `| int(0)` or `| float(0)`, is honoured, an exact decimal and an ordinary number are worked out exactly, and repeating the template's own text, `'-' * 40`, invents nothing and is allowed up to 10,000 characters.

**Decisions the data cannot answer stop.** A condition such as `{% if salary > 100000 %}` with `"salary": "unknown"` cannot be printed as written: treating it as false would print the `else` branch, a claim the data never made. A loop over a number would have to be skipped, leaving content out. Both stop the render with a clear error naming the comparison or the loop and the template line. An earlier version stopped for calculations too; a reviewer's distinction between values, which can always be shown, and decisions, which cannot, settled the rule.

Comparisons are left alone on purpose. `"10" > "9"` is false because both values are text, and a comparison or sort only chooses among the data's own values, so nothing is invented. Reading digits as a number would be a guess: "682001" may be an identifier. A template that means numbers converts them with `| float`, and a schema that says number already warns about text.

**Rejection is the user's choice: `--strict`.** The brief asks to reject bad or incomplete input. The default above does not, on purpose, because an engine cannot know what the user meant. But refusing is a legitimate wish, so it is offered as a choice instead of a default. With `--strict`, `render` writes no PDF when the data breaks the schema, lacks a value the template prints, or cannot answer a calculation, and it lists every one of those problems at once with exit code 4, the same code as `validate`. Schema problems are known before the template runs. The other two are known the moment the template is filled, which happens before Chromium starts, so rejected data never reaches the browser and the answer takes about two seconds. Values the template never used, layout notes and invisible control characters stay warnings even then: the data is not wrong in those cases. So the brief's rule and the engine's rule both hold: the default never refuses over a value, and a user who wants rejection gets it with one option.

**Exact money.** Binary floats make 0.1 + 0.2 print 0.30000000000000004, and 10.25 × 0.18 = 1.845 is stored as 1.84499..., so it rounds to 1.84. `| decimal` gives a number's exact value, taken from its spelling in the file, and `round(2, "half_up")` rounds it the everyday way. Both are asked for by name; `round` and `number()` keep Jinja's behaviour, so no existing template's output changes. Mixing an exact decimal with an ordinary number stops with a message instead of mixing silently. Exact decimals hold up to 1,000 digits, more than any finite number a data file can hold, so they never round on their own. The invoice template's policy: each line is quantity × price rounded half up to cents, the subtotal is the sum of the printed lines, tax is worked out once on the subtotal after the discount and rounded, and the total is that plus tax.

## 6. Templates run in a hardened Jinja2 sandbox

**Choice.** Jinja2 3.1.6 (which fixes CVE-2024-56201, CVE-2024-56326 and CVE-2025-27516) in `ImmutableSandboxedEnvironment`, with autoescaping on and these additions:

* JSON keys win over Python method names, so a field called `items` works.
* A missing value is quiet in `if`, `for` and `default`, so optional sections disappear. Printing one leaves a blank and a warning naming the field and the template line, so a misspelt field is noticed without losing the report.
* `null` prints as nothing, true and false as `true` and `false`, a list or object as JSON, and numbers with their spelling from the file. `~`, `| string` and `| join` follow the same rule.
* `page_of()` takes any id, in any language and with spaces or quotes. Chromium records ids percent encoded, as in a link, and reportgen decodes them. Only the page number reaches the page, never the id.
* Arithmetic runs on real numbers only (see the end of section 5).
* Repeating the template's own text and powers are capped, `lipsum` is removed, the HTML output is capped while it streams, and includes are confined to the template folder after following links.

**Evidence.** The classic `''.__class__.__mro__` escape and the CVE-2025-27516 payload both stop with exit 5 in tests. Plain Jinja ran the first one.

## 7. Rendering runs in a separate process that can be stopped

**Context.** A template loop that never prints anything cannot be interrupted from inside Python.

**Choice.** The main process validates the data, then starts `python -I -m reportgen.worker job.json result.json`. It watches the worker's whole process tree, browser included, and kills it at the time limit (300 s by default) or memory limit (6,000 MB by default). Job and result travel as JSON files, never pickle. Isolated mode means a file such as `json.py` in the current folder cannot be imported in place of the standard library.

**Evidence.** A test template with ten billion loop iterations stops at the 6 second limit it was given, leaves no process behind and leaves no output file. An earlier version used `multiprocessing`; on Windows that re-imports the caller's script, and an unguarded script hung. The subprocess design removed that failure.

## 8. Security comes from allowlists, not filters

**Context.** Before building, 16 classic attacks were fired at a tutorial style setup (page opened from a `file://` address, JavaScript on). 14 got through, including printing local files into the PDF. Gotenberg, a well known hardened PDF service, published 39 security advisories in 2026, most of them ways around its URL filtering.

**Choice.** Nothing is filtered, because nothing is reachable by default. See [THREAT_MODEL.md](THREAT_MODEL.md) for the full list. In short: the page is served from memory at `https://report.invalid/`; one route handler serves only allowlisted file types from inside the template folder, after checking their bytes; a content security policy allows only that origin; JavaScript, service workers and downloads are off; DNS resolves nothing; Chromium's OS sandbox is on where the system allows it; and the finished PDF is audited for active content and unsafe links.

## 9. The same input gives the same bytes

**Context.** Chromium stamps the print time into the PDF, and its accessibility tags carry internal node numbers that drift between runs.

**Choice.** pikepdf replaces the dates with one taken from `SOURCE_DATE_EPOCH` or from the data (the `[pdf] date` pointer in `template.toml`). When neither exists, the PDF carries no dates at all rather than an invented one. It renumbers tag IDs in document order and remaps the table header references that use them, then derives the file ID from the content. Two renders of the same input produce the same SHA-256 hash, which tests check for a template with a date and one without.

**How this was found.** The first version fell back to the current time, so our own templates (which name a date) were reproducible but the stress lab's templates (which do not) were not. The lab's repeat check caught it.

**Limit.** The layout itself comes from Chromium, and it is not perfectly deterministic. In 13 prints of a 1,645 page report, two came out different. In the one that was kept and compared, a single line on one page sat 0.25 points lower, under a heading set in a fallback font, while every CPU thread was busy. Normal sized reports were identical in every run, including three printed at the same moment. Printing the final pass twice and comparing would catch it; that is not built.

## 10. Fonts ship as static instances

**Context.** The first version bundled variable fonts. Chromium's PDF backend embedded every non default width and weight as a Type 3 font, which is a set of drawings rather than a real font: less crisp on screen and not a proper embedded font.

**Choice.** `scripts/fetch_fonts.py` downloads one static instance per weight and width the design uses and pins any axes Google leaves variable with fontTools. The sample PDF went from 107 Type 3 fonts and 906 KB to only TrueType fonts and 433 KB. All fonts are under the SIL Open Font License.

## 11. A command line with documented exit codes

**Choice.** Click 8.5.1 rather than Typer, which vendored Click in May 2026 and changed its parameter handling in November. What people see is a short structured report (`console.py`): a line per step (data, schema, template, PDF) marked ✓, ⚠, ✗ or ·, then every warning as a numbered block with labelled rows (Field, Value, Expected, Issue, In the PDF, In the data), the unused values, and one result line. An error has the same shape, with Problem, Where and Fix rows; the template line of an error travels as its own `where` field, so it is shown on its own row instead of inside a sentence. A successful report goes to stdout and an error to stderr. A console that cannot show the marks gets plain ASCII ones. `--json` prints exactly one object for success and failure alike. The template and the data may be given in either order: the JSON file is the data.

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

Python's `os.EX_*` constants do not exist on Windows, so the codes are defined in `errors.py`.

Text output needed two fixes that only show up on Windows. Printing an emoji to an old console code page crashes Python, so characters a stream cannot encode are written as escapes instead. And when output goes to a pipe, Windows Python writes the old ANSI code page, so a program reading it as UTF-8 saw "�" in place of the dash in a template's name. The stress lab caught that in its captured logs. Pipes and files now get UTF-8, a terminal keeps its own encoding, and an explicit `PYTHONIOENCODING` is respected. `--json` output is plain ASCII, with other characters written as JSON escapes, so a reader decodes it correctly whatever encoding it assumes.

## 12. Page numbers come from the template, or from reportgen

**Context.** The brief asks for page numbers on every report. A template numbers its pages with CSS, `counter(page)` in an `@page` margin box, and Chromium fills it in while printing. A provided template may not do that.

**Choice.** After the first print, reportgen looks for `counter(page)` in the page and in every stylesheet Chromium loaded for it, so a stylesheet pulled in by `@import` counts too. When there is none, it prints again with a small style of its own placed first in the head: "3 / 12" at the bottom right, in an `@page` margin box. Placed first, it loses to any page setting the template has, such as its margins. Chromium does the counting, so the numbers stay right when contents numbers are filled in. Afterwards reportgen reads the lowest line on the right of each page to check the number is there. Only that line is read, because PDF text readers can split "1 / 10" into separate lines.

**Guard.** A page with no bottom margin, such as a cover printed edge to edge, has no room for a number and keeps none; the terminal names it. If no page has room, that is a warning. `--no-page-numbers` turns the feature off for a template that leaves numbers out on purpose: adding them is reportgen's default, never the only choice.

**Costs.** One extra print, only for a template without numbers. A stylesheet from an allowed remote host is not read, so a template that numbers its pages only there gets a second set.

## 13. Things deliberately left out

* **PDF/A and PDF/UA certification.** Chromium cannot produce PDF/A. The output is tagged, but it has not been checked with veraPDF.
* **A second template engine.** The renderer is built around Jinja2. A template written with Mustache or Handlebars sections (`{{#items}}`) is recognised and the error explains how to convert it; a real second engine fits behind `engine` in `template.toml`. A plain HTML sample with no placeholders becomes a template by replacing its sample values with placeholders, which is a template change, not a code change.
* **WeasyPrint as a fallback backend.** It was measured and would work behind the same interface, but it adds a native dependency for little gain.
