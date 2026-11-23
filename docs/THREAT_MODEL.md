# Threat model

reportgen treats every template as untrusted code and every data file as untrusted input. The person running the command, and the options they pass, are trusted.

## What is protected

* Files on the machine outside the template folder.
* Everything the machine can reach on a network: cloud metadata services, internal hosts, localhost.
* The person who opens the PDF, who should never get active content.
* The machine's CPU, memory and disk, and the terminal that shows reportgen's messages.
* The integrity of the report: no wrong page numbers, no silently dropped or duplicated data.

## Entry points

| Entry point | Controlled by | Trusted |
|---|---|---|
| `template.html`, includes, stylesheets, fonts, images | template author | no |
| `schema.json`, `template.toml` | template author | no |
| The JSON data file | data author | no |
| Command line options such as `--allow-js` and `--allow-host` | operator | yes |

## Threats and defences

| Threat | Example | Defence | Tested in |
|---|---|---|---|
| Reading local files | `<iframe src="file:///etc/passwd">`, object, embed, meta refresh, `<link rel=attachment>` | The page is served from memory at `https://report.invalid/`, and Chromium refuses `file:` resources on an https page. The route handler serves only files inside the template folder. The PDF audit refuses embedded files. | `tests/test_security.py` |
| Reaching the network (SSRF) | images, stylesheets, `@import`, backgrounds, fonts, SVG images, iframes, `<base>`, `169.254.169.254` | Every request goes through one route handler that aborts anything outside the template folder. A content security policy allows only that origin. DNS resolves nothing. Redirects are never followed. | listener must see zero requests |
| Running scripts | `<script>`, `onerror=`, WebSockets | JavaScript is off unless `--allow-js` is given. Service workers are blocked. The policy has no script source. | script, inline handler and WebSocket probes |
| Template injection | `{{ ''.__class__.__mro__ }}`, the CVE-2025-27516 `attr('format')` payload | Jinja2 3.1.6 in `ImmutableSandboxedEnvironment`. Data is passed as values and never compiled. | `tests/test_templating.py` |
| Markup injection from data | `</td></tr><img src=...>` in a title | Autoescaping is always on. Rich text needs `safe_html`, which runs nh3 with a small allowlist and warns about what it removed. `css_string` escapes data placed inside CSS. An id given to `page_of()` is percent encoded and escaped in the invisible link that finds its page. | `test_hostile_data_is_only_text` |
| Dangerous links in the PDF | `javascript:` or `file:` from the data | Schemas can require `https://`. The PDF audit removes any link that is not http, https or mailto, or fails with `--strict`. | `tests/test_pdf_checks.py` |
| Active content in the PDF | JavaScript, launch actions, forms, open actions | The audit walks every object and refuses these outright. | `test_active_content_is_refused` |
| Path traversal | `../outside/secret.txt`, `%2e%2e`, symbolic links, Windows device names | Paths are resolved, links followed, and checked to stay inside the template folder, for both includes and assets. Only allowlisted extensions are served. | traversal probes |
| Files pretending to be images | a text file named `logo.png` | The first bytes must match the type: PNG, JPEG, GIF, WebP, WOFF, WOFF2, TrueType, OpenType, or UTF-8 text for CSS and SVG. SVG with entity declarations is refused. | `test_assets_must_be_real_files_of_allowed_types` |
| Exhausting resources | a 100 MB file, nesting 100,000 deep, a 5,000 digit number, a loop of ten billion steps, `'x' * 10**9`, 20,000 nested elements | Caps on input size (50 MB), nesting (64), values, string length, integer digits, HTML output (64 MB) and pages (2,000). The worker process tree is killed at the time limit (300 s) or memory limit (6,000 MB). | `test_runaway_template_is_stopped_and_cleaned_up`, stress lab |
| A PDF that says what the data does not | `"5000" * 12` prints 5000 twelve times, `"10" + "2"` prints 102, `"abc" \| int` prints 0 | A calculation is worked out only on real numbers. Otherwise the PDF shows it as written (`5000 * 12`, `50000 + 1000`, `abc`) with a warning naming the value, the template line and the page; no number is invented. A condition or a loop the data cannot answer stops the render with a clear error, because either branch would say what the data does not. | `tests/test_honest_values.py` |
| Text that imitates reportgen's own markers | private use characters U+E000 to U+E002 around a number, in the data or the template | The markers that find a flagged value's page must occur nowhere else in the output; if they do, the page is rendered again with private use characters absent from it. Marker numbers are checked, and anything that is not a complete marker stays as text. | `test_text_that_looks_like_reportgen_markers_cannot_break_the_render` |
| Overwriting someone's file | a hand written `people_unusedvalue.md` beside the PDF | reportgen replaces or removes the report only when its first line is reportgen's own mark, and writes it through a temporary file. Any other file is left alone, with a warning. | `test_a_file_reportgen_did_not_write_is_never_replaced_or_removed` |
| Crashing on text | lone surrogates, NUL, control characters | The loader refuses lone surrogates, which cannot be written as UTF-8, with their location. Control characters are printed as they are, with a warning naming where they are; Chromium prints them as nothing or a space. | `tests/test_jsonload.py` |
| Attacking the terminal | an escape sequence or a direction override inside a bad value | Every value printed in a message has control, direction and broken characters escaped. Output never crashes on a console that cannot show a character. | `test_hostile_text_cannot_break_an_old_windows_console` |
| A wrong contents page | duplicate CVE IDs make two headings share an id | `uniqueItemProperties` reports duplicates during validation. During rendering, an id that the contents or a bookmark points to and that belongs to more than one element is named in a warning. | `tests/test_schema.py`, `tests/test_render.py` |
| Hijacking the worker | a `json.py` file in the current folder | The worker runs as `python -I`, which never imports from the current folder. | design |
| Unsafe messages between processes | a crafted result file | The job and result are JSON. Nothing is unpickled. | design |
| A swapped dependency | a malicious package release | `uv.lock` pins every package with hashes. Playwright is pinned to an exact version. | `uv sync --locked` in CI |

## What remains

* **Chromium itself.** A renderer exploit could still escape the page. Chromium's OS sandbox is on whenever the system allows it. In a container running as root it is often unavailable; reportgen then warns and continues, and `--require-sandbox` makes it refuse instead. Keeping the pinned Playwright version current matters.
* **Options that widen the surface.** `--allow-js` runs template scripts (still offline) and `--allow-host` fetches assets from named https hosts. Both are off by default and meant for trusted templates.
* **Template folder contents.** Any image, font or stylesheet inside the template's folder is reachable by the template. reportgen warns when a template sits directly in a home, Downloads, Desktop or Documents folder.
* **Generous default limits.** They suit a person running reports on a laptop. A shared service should lower the time, memory and page limits.
* **Files changing during a render.** Assets are read when Chromium asks for them, so a local process could swap one mid render.
* **Fonts.** Template supplied fonts reach Chromium's font parser, which sanitizes web fonts with OTS.
* **No certification.** The output is tagged for screen readers but not validated against PDF/UA, and Chromium has not been fuzzed as part of this project.
