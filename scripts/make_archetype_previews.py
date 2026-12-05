#!/usr/bin/env python3
"""Render the spatial-archetype preview contact sheets for the audit report.

A single tall SVG page per archetype: the golden fixture rendered with each
spatial-split recipe, so the four flagship structures can be compared side by
side. Uses cairosvg (available in this environment) and falls back gracefully.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
OUT = Path("/tmp/opencode/assets-archetype-previews")
WORK = Path("/tmp/opencode/preview-work")

LAYOUTS = (
    ("full-bleed-scrim", "① full-bleed"),
    ("asymmetric-split-4-6", "② asymmetric 4:6"),
    ("gallery-pedestal", "③ gallery pedestal"),
    ("modular-bento", "④ modular bento"),
)


def render_svg(layout: str) -> Path:
    out = WORK / layout
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "render_recipe.py"),
            "--recipe",
            str(WORK / "recipe.json"),
            "--style",
            str(ROOT / "styles/editorial.json"),
            "--layout",
            layout,
            "--catalog",
            str(ROOT / "test_data/golden/catalog.json"),
            "--tokens",
            str(ROOT / "tokens/semantic.json"),
            "--out",
            str(out),
            "--breakpoint",
            "desktop",
        ],
        check=True,
        capture_output=True,
    )
    return out / "golden-all-blocks.svg"


def svg_to_png(svg: Path, png: Path, width: int = 640) -> bool:
    try:
        import cairosvg

        cairosvg.svg2png(url=str(svg), write_to=str(png), output_width=width)
        return True
    except Exception as exc:  # pragma: no cover
        print(f"cairosvg 실패: {exc}", file=sys.stderr)
        return False


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    if not (WORK / "recipe.json").is_file():
        subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "import_content.py"),
                str(ROOT / "test_data/golden/all-blocks.md"),
                "--catalog",
                str(ROOT / "test_data/golden/catalog.json"),
                "--out",
                str(WORK / "recipe.json"),
            ],
            check=True,
            capture_output=True,
        )
    rows = []
    for layout, label in LAYOUTS:
        svg = render_svg(layout)
        png = OUT / f"{layout}.png"
        ok = svg_to_png(svg, png)
        rows.append((label, layout, ok, png))
    for label, layout, ok, png in rows:
        print(f"{label:22s} {layout:24s} {'OK' if ok else 'SKIP'} {png if ok else ''}")
    # contact sheet: stitch the four PNGs vertically with Pillow.
    try:
        from PIL import Image

        images = [Image.open(png) for _, _, ok, png in rows if ok]
        if not images:
            return 1
        gap = 24
        width = max(im.width for im in images)
        total_h = sum(im.height for im in images) + gap * (len(images) - 1)
        sheet = Image.new("RGB", (width, total_h), (245, 245, 245))
        y = 0
        for im in images:
            sheet.paste(im, ((width - im.width) // 2, y))
            y += im.height + gap
        sheet.save(OUT / "contact-sheet.png")
        print("contact sheet:", OUT / "contact-sheet.png", sheet.size)
    except Exception as exc:  # pragma: no cover
        print(f"contact sheet 실패: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
