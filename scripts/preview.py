"""Render PDF pages to PNG images and a contact sheet, for reviews and README screenshots.

uv run python scripts/preview.py out/report.pdf --pages 1-4,6 --scale 1.2 --out docs/img
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image


def parse_pages(spec: str, count: int) -> list[int]:
    if spec == "all":
        return list(range(count))
    pages: list[int] = []
    for part in spec.split(","):
        if "-" in part:
            start, end = part.split("-")
            pages.extend(range(int(start) - 1, min(int(end), count)))
        else:
            pages.append(int(part) - 1)
    return [p for p in pages if 0 <= p < count]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--pages", default="1-4")
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--out", type=Path, default=Path("out/preview"))
    parser.add_argument("--sheet-columns", type=int, default=4)
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    document = pdfium.PdfDocument(str(args.pdf))
    images: list[Image.Image] = []
    for index in parse_pages(args.pages, len(document)):
        image = document[index].render(scale=args.scale).to_pil().convert("RGB")
        image.save(args.out / f"page-{index + 1:03d}.png")
        images.append(image)
    if images:
        columns = min(args.sheet_columns, len(images))
        rows = (len(images) + columns - 1) // columns
        width, height = images[0].size
        gap = 16
        sheet = Image.new(
            "RGB", (columns * (width + gap) + gap, rows * (height + gap) + gap), "#c9ced6"
        )
        for n, image in enumerate(images):
            x = gap + (n % columns) * (width + gap)
            y = gap + (n // columns) * (height + gap)
            sheet.paste(image, (x, y))
        sheet.save(args.out / "sheet.png")
        print(f"{len(images)} pages -> {args.out}")


if __name__ == "__main__":
    main()
