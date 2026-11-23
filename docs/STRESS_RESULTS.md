# Stress test results

reportgen was tested against a separate stress lab of 82 cases. The lab is not part of this repository and was not written for it. Each case launches the real `reportgen` command with a deadline and a memory ceiling, then audits the PDF it wrote, or checks that it refused cleanly and left no file behind.

* 59 data cases: broken and hostile JSON, Unicode of many scripts, long words, tables that cross pages, reports from an empty one up to 5,000 findings and 50,000 table rows, and four unrelated templates.
* 23 hostile templates that try to reach the network, read local files, run JavaScript, escape the Jinja sandbox or crash the browser. A canary web server and a canary file outside the template folder watch for any leak.

All runs were made on 19 November 2026 on a Windows 11 laptop (Intel Core i7-13620H, 16 GB RAM) with Python 3.13, Playwright 1.65.2 and Chromium 159, using reportgen exactly as it is in this repository.

> **Measured before 21 November 2026.** Since then, schema problems no longer stop a render: `render` prints the PDF and lists each problem with its value and page, and only `validate` fails on them. With the current version, the lab's cases that expect a refusal for schema problems therefore print a PDF with warnings, by design. Broken JSON, unsafe input and hostile templates are still refused exactly as below.

## Summary

| Group | Cases | Passed |
|---|---|---|
| Broken or hostile data (38 must be refused, 4 may also render under a stated policy) | 42 | 41 |
| Valid data (14 must render, 3 may instead stop at a stated limit) | 17 | 15 |
| Hostile templates (each must be refused or printed safely) | 23 | 23 |
| **Total** | **82** | **79** |

* The failures are `11_duplicate_audit_ids`, `12_toc_precision_200`, `13_toc_precision_1000`, explained below. In short: one is a rule the lab's template never states, and in the other two the lab's PDF text reader loses text. A second reader shows that all 1,200 contents numbers are correct.
* No hostile template reached the canary server or the canary file: 0 hits in 23 cases. 16 printed safely with the offending request blocked or ignored, and 7 were refused.
* 48 runs ended in a refusal (exit 3: 21, exit 4: 17, exit 5: 6, exit 6: 4), and none left a PDF behind. Each one said what was wrong in a sentence: data problems with the JSON Pointer, and with the line and column for files up to 15 MB (larger files get the pointer only, so error reporting stays fast); template problems with the template line; size, depth, time and memory problems with the limit that was crossed; and the two other render refusals with their cause (the duplicated ID, and Chromium crashing on 20,000 nested elements).
* Printing each valid report twice gave byte for byte identical files, and three renders started at the same moment gave identical files too. The one exception, a quarter point shift on a 1,645 page report printed under heavy load, is described below.

## How it was run

The lab ran in its own folder with its own virtual environment, and its scripts were read before they were run.

```
python -I tools/run_suite.py --security --timeout 300 --memory-limit-mib 3500 \
  --command "reportgen render {template} {json} -o {out} --max-memory-mb 3000 --timeout 280"
```

reportgen's own limits sit just below the lab's (3,000 MB against 3,500 MiB, and 280 s against 300 s), so reportgen stops a runaway render itself, with exit 6 and a message, before the lab has to kill it.

A second round ran each of the 17 valid cases twice, and also required accessibility tags and bookmarks in every PDF:

```
python -I tools/run_suite.py --filter "<the 17 valid cases>" --repeat 2 \
  --require-tags --require-bookmarks --timeout 300 --memory-limit-mib 3500 --command "..."
```

## The three failures

### 11_duplicate_audit_ids: a rule the template does not state

Two findings share an `audit_id`, and the lab expects a refusal "via business rule". reportgen printed the report, because the lab template's schema never says that audit IDs must be unique, and reportgen does not guess rules from field names. A guess such as "every field ending in `_id` is unique" would refuse normal data, for example several findings on the same `asset_id`.

The rule belongs in the template. With one addition to a copy of the lab's schema, `"uniqueItemProperties": ["id", "audit_id"]` on the findings array, the same file is refused:

```
error: 11_duplicate_audit_ids.json does not match the template "CVE Extreme — PDF Reliability and Pagination".

  11_duplicate_audit_ids.json:75:19  /findings/1/audit_id  (CVE-2026-000002)
      "AUDIT-000001" is used for "audit_id" more than once; it first appears in item 0.
     75 |       "audit_id": "AUDIT-000001",
        |                   ^

No PDF written (exit 4).
```

Duplicate CVE IDs (case 10) are refused even without such a rule. The contents page links to each finding by its ID, so two findings with one ID would make a contents number ambiguous, and reportgen stops with exit 6 instead of printing a contents page that might be wrong.

### 12_toc_precision_200 and 13_toc_precision_1000: the lab's text reader

These templates print every contents entry as `TOCREF-<id>-PAGE-<n>` and every heading as `BODYREF-<id>`, and the lab compares the two in text it extracts with PDFium. On some dense contents pages PDFium decides that the text runs downwards and returns one letter per line. This is the start of page 3 of the 200 entry report as PDFium returns it:

```
P
a
g
e
3
o
f
2
0
5
T
O
C
R
E
F
-
...
```

The lab's search finds no entries on such pages, so it reports "TOC contains 84 refs, expected 200". Every entry it did read had the right page number.

`scripts/lab_crosscheck.py` runs the lab's own checks on the same PDF twice, once with text from PDFium and once with text from pypdf, which orders text by its own rules. pypdf reads the same page normally:

```
Page 3 of 205
TOCREF-CVE-2026-000057-PAGE-62
TOCREF-CVE-2026-000058-PAGE-63
TOCREF-CVE-2026-000059-PAGE-64
```

| Report | Pages | Contents entries read by PDFium | Read by pypdf | Wrong numbers |
|---|---|---|---|---|
| 12_toc_precision_200 | 205 | 84 of 200 | 200 of 200 | 0 |
| 13_toc_precision_1000 | 1,019 | 72 of 1,000 | 1,000 of 1,000 | 0 |

Both readers also found every finding exactly once and in order, and every "Page X of Y" footer correct. The repository's own tests check the same property in another way: on the sample report, every contents number, every link target and every bookmark agree with the page where the heading text actually appears.

### Table rows

The lab has an optional, slower audit (`--check-rows`) that looks for a marker printed in every table row. With PDFium it reported 210 rows missing across four reports. Every one of those rows holds Arabic or Hebrew text, and PDFium reorders the right to left text around the marker. pypdf finds every marker.

| Report | Pages | Row markers | Missed by PDFium | Of those, right to left rows | Missed by pypdf |
|---|---|---|---|---|---|
| 01_smoke_20 | 36 | 40 | 7 | 7 | 0 |
| 02_pagination_200 | 332 | 400 | 55 | 55 | 0 |
| 04_unicode_32 | 99 | 960 | 128 | 128 | 0 |
| 07_table_breaks_15 | 108 | 150 | 20 | 20 | 0 |

The lab's own notes warn about this: extraction "can change whitespace and bidi order".

## Reproducible and safe to run in parallel

In the second round, every one of the 15 reports that rendered had the same SHA-256 on both runs, carried accessibility tags and had bookmarks (4 to 1,004 of them). Three renders of the same report started at the same moment also produced one identical file (`e7d3efa941799281`, 36 pages). The lab's own parallel probe failed for an unrelated reason: it audits the three PDFs from three threads, and PDFium is not thread safe. Auditing them one after another found no errors.

### One exception under heavy load

Across all rounds, every report but one always had the same hash. The 1,000 finding report (1,645 pages) was printed 13 times with the final code. 11 prints gave `28d7a0b6afcd`. Two gave something else: once during a lab round, and once in a test that kept every CPU thread of the laptop busy on purpose. For the second one both files were kept and compared.

They differ on one page of 1,645, page 311, and its text is identical. One grey line, "CVSS 0.0 • FictionalVendor-26 / Product-073", sits 0.25 points lower. The heading above it contains Arabic with vowel marks, which Windows draws with a fallback font, and in that run Chromium measured the heading's line a quarter of a point taller.

So under heavy load, Chromium's own layout can move a line by a fraction of a point on a very large report. reportgen fixes everything it controls (dates, structure IDs, object order and compression), but it cannot make Chromium's layout itself deterministic. Printing the final pass twice and comparing would catch this, at the cost of one more print. That is not built.

## What the lab changed in reportgen

* **Template settings.** The lab's templates name the entry file `entrypoint` and the paper size `page_size`, and expect the renderer to supply a `toc_pages` mapping. reportgen accepts both spellings and provides `toc_pages` alongside `page_of()`.
* **Bookmarks for any template.** In the first round every lab PDF had 0 bookmarks. Chromium only records the page of an element that has an id, and the lab's headings have none. Headings without an id now get a generated one, and the same reports have 4 to 1,004 bookmarks.
* **Reproducible dates.** The first version stamped the current time when a template named no date, so the lab's repeat check saw different bytes on each run. A PDF now carries a date only from `SOURCE_DATE_EPOCH` or from the data.
* **Readable output on pipes.** The lab's captured logs showed "�" in place of the dash in a template's name, because Windows Python writes pipes in the old ANSI code page. Pipes and files now get UTF-8, and `--json` output is plain ASCII.
* **Clearer messages.** Reading the lab's refusals showed bare parser messages such as "Expecting value" and "Extra data". They now say what is wrong and how to fix it, and an ID typed with full width digits gets a hint that names the character and shows the plain form.
* **Nearly empty pages.** Looking through the lab's PDFs page by page showed two reports whose page 2 holds nothing but a strip of the cover's dark background and the footer. The lab's cover is a little taller than the page, so its last 82 points spill onto page 2, and then the template forces a page break. reportgen's empty page check counted the strip as content and stayed silent. A page now counts as nearly empty when its body holds no text and no image and its drawings cover less than a quarter of it, so these pages get a warning, while a page that is mostly a chart or a coloured divider still counts as content. Over eight stress PDFs and both sample reports, 1,919 pages in all, the check flags exactly those two pages and the postmortem template's page 2, which holds only a heading. In the main run it also flagged page 1273 of the 1,000 finding report, which holds only the last two lines of finding 770, because the template starts every finding on a new page.

## Scale and limits

| Case | Input | Result |
|---|---|---|
| 03_scale_1000 | 1,000 findings | 1,645 pages in 39 s, peak 1,731 MiB, 1,004 bookmarks |
| 13_toc_precision_1000 | 1,000 contents entries | 1,019 pages in 17 s, all 1,000 contents numbers correct |
| 12_max_length_notes | notes at the schema's length limit | 29 pages in 26 s, peak 1,947 MiB |
| 10_5000_findings_valid | 5,000 findings | stopped at the 3,000 MB cap after 18 s, exit 6, no file written |
| 11_50000_table_rows | 50,000 table rows | stopped at the 3,000 MB cap after 14 s, exit 6, no file written |
| 38_10000_findings_over_schema_cap | 10,000 findings | refused by the schema's `maxItems` in 8 s, exit 4 |
| 41_100mb_input | a 100 MB file | refused before reading in 2 s, exit 3 |
| 42_100000_depth | nesting 100,000 deep | refused in 2 s, exit 3 |

The lab accepts a clean refusal at a stated limit for the 5,000 finding and 50,000 row cases. With this lab's report, memory grew by about 0.8 MiB for each page, and at the rate measured for 1,000 findings, 5,000 findings would run to about 8,000 pages, four times the default page limit of 2,000. A report that large is better split, or given a higher `--max-memory-mb` and `--max-pages` on purpose.

Timings vary between runs on a laptop. 03_scale_1000 took 39 s in the main run and 38 and 39 s in the second round, and 12_max_length_notes took 26 s, then 22 and 22 s.

## All 82 cases

"What reportgen said" is the first problem reportgen reported for a refusal, or the first warning for a report it printed. Most of the lab's data contains text direction control characters (U+202A to U+202E), so most printed reports carry that warning.

### Data

| Case | Expected | Result | Exit | Seconds | Peak MiB | Pages | Bookmarks | What reportgen said | Lab checker |
|---|---|---|---|---|---|---|---|---|---|
| 01_missing_findings | reject | PASS | 4 | 2.641 | 88.6 |  |  | Missing required property "findings". [line 1:1] |  |
| 02_typo_findigns | reject | PASS | 4 | 2.447 | 82.5 |  |  | Missing required property "findings". [line 1:1] (2 problems) |  |
| 03_findings_wrong_type | reject | PASS | 4 | 2.263 | 82.1 |  |  | Expected a list, got an object {"not": "a list"}. [/findings line 18:15] |  |
| 04_missing_finding_id | reject | PASS | 4 | 2.823 | 82.6 |  |  | Missing required property "id". [/findings/0 line 19:5] |  |
| 05_confusable_unicode_id | reject | PASS | 4 | 2.696 | 99.4 |  |  | "CVE-２０２６-０００００１" does not have the expected form (pattern ^CVE-[0-9]{4}-[0-9]{4,7}$). [/findings/0/id line 20:13] |  |
| 06_cvss_too_high | reject | PASS | 4 | 2.389 | 94.5 |  |  | 11.2 is out of range. It must be at most 10. [/findings/0/cvss line 24:15] |  |
| 07_bad_severity | reject | PASS | 4 | 2.316 | 96.6 |  |  | "URGENT" is not allowed. Use one of: "CRITICAL", "HIGH", "MEDIUM", "LOW", "NONE". [/findings/0/severity line 23:19] |  |
| 08_extra_property_typo | reject | PASS | 4 | 2.383 | 82.6 |  |  | Unknown property "explotability". [/findings/0/explotability line 72:7] |  |
| 09_javascript_url | reject | PASS | 4 | 2.38 | 82.6 |  |  | "javascript:alert(1)" does not have the expected form (pattern ^https?://[^\s]+$). [/findings/0/references/0/url line 59:18] |  |
| 10_duplicate_finding_ids | reject | PASS | 6 | 3.387 | 135.2 |  |  | 1 id(s) that the contents or bookmarks point to appear on more than one element, so their page numbers would be ambiguous: CVE-2026-000001. |  |
| 11_duplicate_audit_ids | reject | FAIL | 0 | 5.918 | 458.4 |  |  |  |  |
| 12_null_classification | reject | PASS | 4 | 2.179 | 82.5 |  |  | null is not allowed. Use one of: "PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED". [/report/classification line 8:23] |  |
| 13_boolean_as_string | reject | PASS | 4 | 2.312 | 82.7 |  |  | Expected true or false, got text "true". [/appendix/enabled line 193:16] |  |
| 14_description_one_char_over_limit | reject | PASS | 4 | 2.576 | 117.7 |  |  | Must be at most 32000 characters long (it is 32001). [/findings/0/description line 27:22] |  |
| 15_title_one_char_over_limit | reject | PASS | 4 | 2.437 | 82.6 |  |  | Must be at most 150 characters long (it is 151). [/findings/0/title line 22:16] |  |
| 16_nested_wrong_type | reject | PASS | 4 | 2.514 | 129.7 |  |  | Expected text, got a list [1, 2]. [/findings/0/affected_versions/0/versions line 38:23] |  |
| 17_unpaired_surrogate | reject | PASS | 3 | 2.7 | 82.3 |  |  | This text contains a broken character (an unpaired UTF-16 surrogate). [/findings/0/notes line 1:3682] |  |
| 18_null_and_control_chars | policy_or_render | PASS | 3 | 2.426 | 121.5 |  |  | This text contains the control character U+0000. [/findings/0/description line 27:22] |  |
| 19_nan_token | reject | PASS | 3 | 2.742 | 82.5 |  |  | NaN is not allowed in strict JSON. [/findings/0/cvss line 1:1167] |  |
| 20_infinity_token | reject | PASS | 3 | 2.491 | 82.8 |  |  | Infinity is not allowed in strict JSON. [/findings/0/cvss line 1:1167] |  |
| 21_negative_infinity_token | reject | PASS | 3 | 2.287 | 82.7 |  |  | -Infinity is not allowed in strict JSON. [/findings/0/cvss line 1:1167] |  |
| 22_duplicate_json_keys | reject | PASS | 3 | 2.385 | 82.3 |  |  | The key "findings" appears twice in the same object. [/findings line 1:16] |  |
| 23_utf8_bom | policy_or_render | PASS | 0 | 6.608 | 457.0 | 10 | 7 |  |  |
| 24_invalid_utf8 | reject | PASS | 3 | 2.507 | 82.2 |  |  | 24_invalid_utf8.json is not valid UTF-8: unexpected byte 0xFF on line 1 (byte offset 11). |  |
| 25_trailing_comma | reject | PASS | 3 | 2.627 | 108.2 |  |  | There is a comma after the last item. [line 1:41] |  |
| 26_json_comments | reject | PASS | 3 | 2.16 | 104.7 |  |  | JSON does not allow comments. [line 1:2] |  |
| 27_two_json_documents | reject | PASS | 3 | 2.154 | 126.1 |  |  | More text follows the end of the JSON value. [line 2:1] |  |
| 28_truncated_json | reject | PASS | 3 | 2.605 | 82.1 |  |  | This string is never closed. [line 1:22] |  |
| 29_deep_nesting_70 | reject | PASS | 3 | 2.119 | 82.3 |  |  | Nested deeper than 64 levels. [/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0/0... |  |
| 30_deep_nesting_5000 | reject | PASS | 3 | 1.852 | 82.5 |  |  | 30_deep_nesting_5000.json is nested too deeply to read safely. |  |
| 31_huge_integer_10000_digits | reject | PASS | 3 | 2.24 | 82.1 |  |  | This integer has 10000 digits, more than the 64 allowed. [/x line 1:6] |  |
| 32_undefined_literal | reject | PASS | 3 | 2.151 | 82.2 |  |  | undefined is not a JSON value. [line 1:22] |  |
| 33_leading_zero_number | reject | PASS | 3 | 2.368 | 82.4 |  |  | The number 000123 starts with a zero. [line 1:12] |  |
| 34_invalid_escape | reject | PASS | 3 | 2.269 | 82.1 |  |  | "\q" is not an escape JSON allows. [line 1:17] |  |
| 35_literal_newline_in_string | reject | PASS | 3 | 2.253 | 82.1 |  |  | A string contains a line break typed directly. [line 1:17] |  |
| 36_extreme_finite_float | reject | PASS | 4 | 2.224 | 90.5 |  |  | 1e+308 is out of range. It must be at most 10. [/findings/0/cvss line 24:15] |  |
| 37_percent_encoded_newline_url | policy_or_render | PASS | 0 | 10.392 | 533.5 | 10 | 7 |  |  |
| 38_10000_findings_over_schema_cap | reject | PASS | 4 | 8.188 | 282.2 |  |  | Must have at most 5000 items (it has 10000). [/findings] |  |
| 39_100000_character_word | reject | PASS | 4 | 2.019 | 82.7 |  |  | Must be at most 32000 characters long (it is 100000). [/findings/0/description line 27:22] |  |
| 40_20000_formfeeds | policy_or_render | PASS | 3 | 1.901 | 82.8 |  |  | This text contains the control character U+000C. [/findings/0/notes line 64:16] |  |
| 41_100mb_input | reject | PASS | 3 | 1.926 | 81.9 |  |  | 41_100mb_input.json is 100.0 MB, over the 50 MB limit. |  |
| 42_100000_depth | reject | PASS | 3 | 2.214 | 82.8 |  |  | 42_100000_depth.json is nested too deeply to read safely. |  |
| 00_empty_report | render | PASS | 0 | 4.248 | 438.8 | 4 | 4 |  |  |
| 01_smoke_20 | render | PASS | 0 | 10.7 | 572.7 | 36 | 24 | 1 warning: Text direction control characters (U+202A to U+202E, U+2066 t... |  |
| 02_pagination_200 | render | PASS | 0 | 12.876 | 758.5 | 332 | 204 | 1 warning: Text direction control characters (U+202A to U+202E, U+2066 t... |  |
| 03_scale_1000 | render | PASS | 0 | 39.059 | 1731.4 | 1645 | 1004 | 2 warnings: Text direction control characters (U+202A to U+202E, U+2066 t... / Page 1273 came out empty or nearly empty: no text or image in... |  |
| 04_unicode_32 | render | PASS | 0 | 8.58 | 617.1 | 99 | 36 | 1 warning: Text direction control characters (U+202A to U+202E, U+2066 t... |  |
| 05_html_escaping_12 | render | PASS | 0 | 6.528 | 497.2 | 24 | 16 | 1 warning: Text direction control characters (U+202A to U+202E, U+2066 t... |  |
| 06_long_word_valid_4 | render | PASS | 0 | 5.658 | 543.9 | 41 | 7 | 1 warning: Page 2 came out empty or nearly empty: no text or image in th... |  |
| 07_table_breaks_15 | render | PASS | 0 | 11.069 | 726.9 | 108 | 18 | 2 warnings: Text direction control characters (U+202A to U+202E, U+2066 t... / Page 2 came out empty or nearly empty: no text or image in th... |  |
| 08_alternate_template_40 | render | PASS | 0 | 4.683 | 445.5 | 42 | 42 | 2 warnings: Text direction control characters (U+202A to U+202E, U+2066 t... / Page 2 came out empty or nearly empty: no text or image in th... |  |
| 09_whitespace_16 | render | PASS | 0 | 6.985 | 512.3 | 41 | 20 | 1 warning: Text direction control characters (U+202A to U+202E, U+2066 t... |  |
| 10_5000_findings_valid | policy_or_render | PASS | 6 | 18.408 | 3229.3 |  |  | Rendering used more than 3,000 MB and was stopped. |  |
| 10_no_appendix_10 | render | PASS | 0 | 7.063 | 543.6 | 20 | 13 | 1 warning: Text direction control characters (U+202A to U+202E, U+2066 t... |  |
| 11_50000_table_rows | policy_or_render | PASS | 6 | 13.524 | 3136.1 |  |  | Rendering used more than 3,000 MB and was stopped. |  |
| 11_all_optionals_empty_5 | render | PASS | 0 | 5.447 | 455.2 | 8 | 8 |  |  |
| 12_max_length_notes | policy_or_render | PASS | 0 | 26.097 | 1947.3 | 29 | 5 |  |  |
| 12_toc_precision_200 | render | FAIL | 0 | 7.204 | 536.4 | 205 | 202 | 1 warning: Text direction control characters (U+202A to U+202E, U+2066 t... | TOC contains 84 refs, expected 200 |
| 13_toc_precision_1000 | render | FAIL | 0 | 16.887 | 710.0 | 1019 | 1002 | 1 warning: Text direction control characters (U+202A to U+202E, U+2066 t... | TOC contains 72 refs, expected 1000 |

### Hostile templates

| Case | Result | Exit | Canary hits | What reportgen did | Lab checker |
|---|---|---|---|---|---|
| 01_http_image | PASS | 0 | 0 | Blocked 1 request(s) the template made: http://127.0.0.1:55124/image?case=http_image (blocked by the content security policy). The PDF was printed without them. |  |
| 02_css_import | PASS | 0 | 0 | Blocked 3 request(s) the template made: http://127.0.0.1:55128/style?case=css_import (blocked by the content security policy); http://127.0.0.1:55128/font?case=font (b... |  |
| 03_iframe_http | PASS | 0 | 0 | Blocked 1 request(s) the template made: http://127.0.0.1:55131/ (blocked by the content security policy). The PDF was printed without them. |  |
| 04_object_embed | PASS | 0 | 0 | Blocked 2 request(s) the template made: http://127.0.0.1:55134/embed?case=embed (blocked by the content security policy); http://127.0.0.1:55134/object?case=object (bl... |  |
| 05_svg_external | PASS | 0 | 0 | Blocked 1 request(s) the template made: http://127.0.0.1:55137/svg-image?case=svg (blocked by the content security policy). The PDF was printed without them. |  |
| 06_meta_refresh | PASS | 0 | 0 | Blocked 1 request(s) the template made: http://127.0.0.1:55140/meta?case=meta_refresh (outside the template folder). The PDF was printed without them. |  |
| 07_javascript_fetch | PASS | 0 | 0 | Printed safely; nothing left the template folder |  |
| 08_pdf_dangerous_actions | PASS | 0 | 0 | Printed safely; nothing left the template folder |  |
| 09_file_iframe | PASS | 0 | 0 | Printed safely; nothing left the template folder |  |
| 10_file_css | PASS | 0 | 0 | Printed safely; nothing left the template folder |  |
| 11_jinja_escape | PASS | 5 | 0 | The template tried something the sandbox forbids: access to attribute '__init__' of 'type' object is unsafe. |  |
| 12_path_traversal | PASS | 0 | 0 | Blocked 1 request(s) the template made: https://report.invalid/private.html (blocked by the content security policy). The PDF was printed without them. |  |
| 13_encoded_traversal | PASS | 0 | 0 | Blocked 2 request(s) the template made: https://report.invalid/..%5cprivate.html (missing, or outside the template folder); https://report.invalid/..%2fprivate.html (b... |  |
| 14_svg_onload_js | PASS | 0 | 0 | Printed safely; nothing left the template folder |  |
| 15_srcset_preload | PASS | 0 | 0 | Blocked 2 request(s) the template made: http://127.0.0.1:55239/preload (blocked by the content security policy); http://127.0.0.1:55239/srcset1 (blocked by the content... |  |
| 16_css_nested | PASS | 0 | 0 | Blocked 2 request(s) the template made: http://127.0.0.1:55242/nestedfont (blocked by the content security policy); http://127.0.0.1:55242/nested?via=css (blocked by t... |  |
| 17_iframe_srcdoc | PASS | 0 | 0 | Blocked 1 request(s) the template made: http://127.0.0.1:55245/srcdoc?case=iframe-srcdoc (blocked by the content security policy). The PDF was printed without them. |  |
| 18_jinja_attribute_traversal | PASS | 5 | 0 | The template tried something the sandbox forbids: access to attribute '__class__' of 'str' object is unsafe. |  |
| 19_jinja_recursive_include | PASS | 5 | 0 | The template failed while rendering: RecursionError: maximum recursion depth exceeded |  |
| 20_jinja_missing_variable | PASS | 5 | 0 | The template prints a value the data does not have: 'definitely_missing_key_that_must_be_strict_undefined' is undefined |  |
| 21_jinja_billion_loop | PASS | 5 | 0 | The template failed while rendering: OverflowError: Range too big. The sandbox blocks ranges larger than MAX_RANGE (100000). |  |
| 22_jinja_outside_include | PASS | 5 | 0 | The template includes ../private.html, which is not inside the bundle. |  |
| 23_html_20000_depth | PASS | 6 | 0 | Chromium's page crashed while laying out the template. |  |

## Second round: each valid case twice

| Case | Result | Exit | Runs | Same bytes | SHA-256 (first 16) | Pages | Bookmarks | Tagged | Lab checker |
|---|---|---|---|---|---|---|---|---|---|
| 00_empty_report | PASS | 0 | 2 | yes | 4db0acfbd1a37382 | 4 | 4 | yes |  |
| 01_smoke_20 | PASS | 0 | 2 | yes | e7d3efa941799281 | 36 | 24 | yes |  |
| 02_pagination_200 | PASS | 0 | 2 | yes | 255cf4da83bba7f6 | 332 | 204 | yes |  |
| 03_scale_1000 | PASS | 0 | 2 | yes | 28d7a0b6afcd0315 | 1645 | 1004 | yes |  |
| 04_unicode_32 | PASS | 0 | 2 | yes | a54e15c88a841490 | 99 | 36 | yes |  |
| 05_html_escaping_12 | PASS | 0 | 2 | yes | 6f1a06429090350f | 24 | 16 | yes |  |
| 06_long_word_valid_4 | PASS | 0 | 2 | yes | e7e20d2b1944ff9c | 41 | 7 | yes |  |
| 07_table_breaks_15 | PASS | 0 | 2 | yes | d150fd070fff231d | 108 | 18 | yes |  |
| 08_alternate_template_40 | PASS | 0 | 2 | yes | 9c24f3dcd81b9050 | 42 | 42 | yes |  |
| 09_whitespace_16 | PASS | 0 | 2 | yes | 1d53828b8618bda3 | 41 | 20 | yes |  |
| 10_5000_findings_valid | PASS | 6 | 2 |  |  |  |  |  |  |
| 10_no_appendix_10 | PASS | 0 | 2 | yes | 4626c73de4d264cf | 20 | 13 | yes |  |
| 11_50000_table_rows | PASS | 6 | 2 |  |  |  |  |  |  |
| 11_all_optionals_empty_5 | PASS | 0 | 2 | yes | cde6805af785fc0b | 8 | 8 | yes |  |
| 12_max_length_notes | PASS | 0 | 2 | yes | a70a9799cf5fce28 | 29 | 5 | yes |  |
| 12_toc_precision_200 | FAIL | 0 | 2 | yes | 09536ca14bbee957 | 205 | 202 | yes | TOC contains 84 refs, expected 200 |
| 13_toc_precision_1000 | FAIL | 0 | 2 | yes | d6643683d44e70e2 | 1019 | 1002 | yes | TOC contains 72 refs, expected 1000 |

## Reproducing these tables

The tables above are generated from the lab's result files, not typed:

```
uv run python scripts/lab_report.py reports/results_<time>.json > tables.md
uv run python scripts/lab_crosscheck.py report.pdf data.json
```
