#!/usr/bin/env python3
"""이미지 중심 히어로 + 사진 다크 보호 스모크.

§11 신규 히어로(`full-bleed-scrim`·`editorial-overlap`·`split-framed`)와
`center`(도판 포함)를 라이트·다크로 렌더하고, `lint_render.py`로 PASS를 확인한다.
다크는 `origin:generated` 사진 카탈로그(`catalog-photo.json`)를 써서 사진이
RGB 반전되지 않음도 함께 본다(색 보존 = 평균 밝기가 뒤집히지 않음).

사용::

    python3 scripts/smoke_image_hero.py            # 렌더 + 린트 + 사진 보존 확인
    python3 scripts/smoke_image_hero.py --json     # 기계 판독
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
FIXTURE = ROOT / "test_data/golden/all-blocks.md"
CATALOG = ROOT / "test_data/golden/catalog.json"
PHOTO_CATALOG = ROOT / "test_data/golden/catalog-photo.json"
TOKENS = ROOT / "tokens/semantic.json"
WORK = ROOT / "out/smoke-image"

sys.path.insert(0, str(SCRIPTS))

LAYOUTS = ("center-cards", "full-bleed-scrim", "editorial-overlap", "split-framed")
THEMES = (("light", []), ("dark", ["--dark"]))

SVG_NS = "http://www.w3.org/2000/svg"
DATA_URI = "data:image/jpeg;base64,"


def run(cmd):
    done = subprocess.run([sys.executable, *map(str, cmd)], capture_output=True, text=True)
    if done.returncode != 0:
        sys.stderr.write(done.stdout)
        sys.stderr.write(done.stderr)
        raise SystemExit(f"실패: {' '.join(map(str, cmd))}")
    return done


def build_recipe():
    recipe = WORK / "recipe.json"
    WORK.mkdir(parents=True, exist_ok=True)
    run([SCRIPTS / "import_content.py", FIXTURE, "--catalog", CATALOG, "--out", recipe])
    return recipe


def average_luma(svg_text):
    """SVG에 박힌 첫 래스터의 평균 밝기 — 사진 반전 여부 판별용."""
    marker = svg_text.find(DATA_URI)
    if marker < 0:
        return None
    raw = svg_text[marker + len(DATA_URI) :]
    raw = raw[: raw.find('"')]
    import base64

    from PIL import Image

    image = Image.open(BytesIO(base64.b64decode(raw))).convert("L")
    getter = getattr(image, "get_flattened_data", None)
    pixels = list(getter()) if getter is not None else list(image.getdata())
    return sum(pixels) / len(pixels)


def main():
    ap = argparse.ArgumentParser(description="이미지 중심 히어로 스모크")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    from lint_render import lint  # noqa: E402

    recipe = build_recipe()
    rows = []
    failures = []
    for layout in LAYOUTS:
        for theme, flag in THEMES:
            out_dir = WORK / f"{layout}-{theme}"
            catalog = PHOTO_CATALOG if theme == "dark" else CATALOG
            run(
                [
                    SCRIPTS / "render_recipe.py",
                    "--recipe",
                    recipe,
                    "--style",
                    ROOT / "styles/editorial.json",
                    "--layout",
                    layout,
                    "--catalog",
                    catalog,
                    "--tokens",
                    TOKENS,
                    "--out",
                    out_dir,
                    "--breakpoint",
                    "desktop",
                    *flag,
                ]
            )
            svg = out_dir / "golden-all-blocks.svg"
            manifest = out_dir / "golden-all-blocks.manifest.json"
            verdict = lint(svg, manifest, TOKENS)
            row = {"layout": layout, "theme": theme, "verdict": verdict["verdict"]}
            if verdict["verdict"] != "pass":
                failures.append(f"{layout}/{theme}: {verdict['verdict']}")
            rows.append(row)

    # 사진 다크 보호: 같은 사진을 다크로 렌더한 평균 밝기가 라이트와 같아야 한다.
    light_luma = average_luma((WORK / "center-cards-light" / "golden-all-blocks.svg").read_text())
    dark_luma = average_luma((WORK / "center-cards-dark" / "golden-all-blocks.svg").read_text())
    preserve_ok = light_luma is not None and dark_luma is not None and abs(light_luma - dark_luma) < 6.0
    if not preserve_ok:
        failures.append(f"photo preserve: light={light_luma:.1f} dark={dark_luma:.1f}")

    if args.json:
        print(
            json.dumps(
                {"renders": rows, "photo": {"light_luma": light_luma, "dark_luma": dark_luma, "preserved": preserve_ok}}, indent=4, ensure_ascii=False
            )
        )
    else:
        for row in rows:
            print(f"  {row['layout']:20s} {row['theme']:5s} {row['verdict']}")
        print(f"  photo dark preserve: light {light_luma:.1f} → dark {dark_luma:.1f} ({'OK' if preserve_ok else 'FAIL'})")

    if failures:
        for failure in failures:
            print(f"✗ {failure}")
        return 1
    print(f"\n스모크 {len(rows)}렌더 PASS · 사진 다크 보존 OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
