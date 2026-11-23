"""Download the open-licensed fonts the built-in templates use, with their licences.

    uv run python scripts/fetch_fonts.py

Fonts ship inside each template so every machine renders the same glyphs, line breaks and
page count. They are STATIC instances, one file per weight and width the design uses:
Chromium's PDF backend embeds variable fonts at non-default axis values as Type 3 glyph
drawings, which render less crisply in viewers and are not real embedded fonts. Static
instances embed as proper TrueType subsets. Only latin and latin-ext subsets are kept;
other scripts fall back to system fonts.
"""

from __future__ import annotations

import io
import re
import shutil
import urllib.request
from pathlib import Path

from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

TEMPLATES = Path("src/reportgen/templates")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/140 Safari/537.36"
SUBSETS = ("latin-ext", "latin")
BLOCK = re.compile(r"/\*\s*([\w-]+)\s*\*/\s*@font-face\s*{(.*?)}", re.DOTALL)
LICENCES = {
    "archivo": "https://raw.githubusercontent.com/google/fonts/main/ofl/archivo/OFL.txt",
    "source-serif-4": "https://raw.githubusercontent.com/google/fonts/main/ofl/sourceserif4/OFL.txt",
    "jetbrains-mono": "https://raw.githubusercontent.com/google/fonts/main/ofl/jetbrainsmono/OFL.txt",
}
# family slug -> (css2 family query, axis tuples). Archivo tuples are (width %, weight);
# Source Serif 4 tuples are (italic, optical size, weight); JetBrains Mono is (weight,).
ARCHIVO = (
    "Archivo:wdth,wght",
    [
        (70, 700),
        (70, 800),
        (80, 700),
        (80, 800),
        (100, 400),
        (100, 500),
        (100, 600),
        (100, 700),
        (100, 800),
    ],
)
SERIF = ("Source+Serif+4:ital,opsz,wght", [(0, 10, 400), (0, 10, 700), (1, 10, 400), (1, 16, 300)])
MONO = ("JetBrains+Mono:wght", [(400,), (500,), (600,), (700,), (800,)])
PLAN = {
    "cve-report": {"archivo": ARCHIVO, "source-serif-4": SERIF, "jetbrains-mono": MONO},
    "invoice": {"archivo": ARCHIVO, "jetbrains-mono": MONO},
}


def get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def instance_name(slug: str, values: tuple[int, ...]) -> str:
    return slug + "-" + "-".join(str(v) for v in values)


def axes_for(slug: str, values: tuple[int, ...]) -> dict[str, float]:
    """The variation axis values a tuple from PLAN stands for."""
    if slug == "archivo":
        return {"wdth": values[0], "wght": values[1]}
    if slug == "source-serif-4":
        return {"opsz": values[1], "wght": values[2]}
    return {"wght": values[0]}


def make_static(data: bytes, axes: dict[str, float]) -> bytes:
    """Pin every remaining variation axis, so the font embeds as TrueType, not Type 3.

    Google serves some requested instances still carrying fvar and gvar tables."""
    font = TTFont(io.BytesIO(data))
    if "fvar" not in font:
        return data
    present = {axis.axisTag for axis in font["fvar"].axes}
    pinned = {tag: value for tag, value in axes.items() if tag in present}
    for axis in font["fvar"].axes:
        pinned.setdefault(axis.axisTag, axis.defaultValue)
    static = instancer.instantiateVariableFont(font, pinned, updateFontNames=False)
    static.flavor = "woff2"
    out = io.BytesIO()
    static.save(out)
    return out.getvalue()


def fetch_instance(slug: str, query: str, values: tuple[int, ...]) -> list[tuple[str, bytes, str]]:
    """Return (file name, woff2 bytes, @font-face rule) for each kept subset."""
    url = "https://fonts.googleapis.com/css2?family={}@{}&display=block".format(
        query, ",".join(str(v) for v in values)
    )
    found = []
    for subset, body in BLOCK.findall(get(url).decode()):
        if subset not in SUBSETS:
            continue
        source = re.search(r"url\((https://[^)]+)\)", body)
        if source is None:
            continue
        name = f"{instance_name(slug, values)}-{subset}.woff2"
        data = get(source.group(1))
        if not data.startswith(b"wOF2"):
            raise SystemExit(f"{name}: not a woff2 file")
        data = make_static(data, axes_for(slug, values))
        local = body.replace(source.group(1), f"fonts/{name}").strip()
        found.append((name, data, f"/* {slug} {values} {subset} */\n@font-face {{\n  {local}\n}}"))
    return found


def main() -> None:
    cache: dict[tuple[str, tuple[int, ...]], list[tuple[str, bytes, str]]] = {}
    for template, families in PLAN.items():
        dest = TEMPLATES / template / "assets" / "fonts"
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
        rules: list[str] = []
        for slug, (query, instances) in families.items():
            for values in instances:
                key = (slug, values)
                if key not in cache:
                    cache[key] = fetch_instance(slug, query, values)
                for name, data, rule in cache[key]:
                    (dest / name).write_bytes(data)
                    rules.append(rule)
            licence = dest / slug
            licence.mkdir(exist_ok=True)
            (licence / "OFL.txt").write_bytes(get(LICENCES[slug]))
        (dest.parent / "fonts.css").write_text(
            "/* Generated by scripts/fetch_fonts.py: static instances, SIL Open Font License,"
            " see fonts/*/OFL.txt */\n\n" + "\n\n".join(rules) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        size = sum(p.stat().st_size for p in dest.glob("*.woff2"))
        print(f"{template}: {len(rules)} faces, {size / 1024:.0f} KB")


if __name__ == "__main__":
    main()
