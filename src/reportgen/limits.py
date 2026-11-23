"""Hard limits that keep hostile or accidental input from exhausting the machine.

The defaults comfortably fit a real report: the 1,000-finding benchmark printed 793 pages
in under 20 seconds. The data file size, page count, time and memory limits can be raised
from the command line (--max-input-mb, --max-pages, --timeout, --max-memory-mb). The
others are fixed, and their messages say so.
"""

from __future__ import annotations

from dataclasses import dataclass

MB = 1024 * 1024


@dataclass(frozen=True)
class Limits:
    max_input_bytes: int = 50 * MB  # data file size, checked before reading
    max_depth: int = 64  # nesting of objects and arrays
    max_nodes: int = 2_000_000  # values in the whole document
    max_string_chars: int = 1_000_000  # one string value
    max_int_digits: int = 64  # one integer literal
    max_html_chars: int = 64 * MB  # rendered HTML handed to the browser
    max_asset_bytes: int = 25 * MB  # one image, font or stylesheet
    max_pages: int = 2_000  # pages in the finished PDF
    timeout_seconds: float = 300.0  # wall clock for template rendering plus printing
    max_memory_mb: int = 6_000  # whole renderer process tree, browser included
    max_errors_shown: int = 50  # validation problems listed before "and N more"
    max_print_passes: int = 4  # renders allowed while contents page numbers settle
    source_map_max_bytes: int = 15 * MB  # above this, errors show paths without line numbers
