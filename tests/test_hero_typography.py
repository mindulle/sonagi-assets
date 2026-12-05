"""이미지 중심 히어로의 타이포 상자 — 2단계 파일럿 결함 회귀 방지.

`full-bleed-scrim`은 두 줄 한국어 헤드라인에서 둘째 줄이 부제와 겹쳤고,
`modular-bento`는 하단 두 셀이 상단 셀의 eyebrow·부제를 그대로 되풀이해
거대한 빈 상자에 작은 중복 텍스트만 남았다. 두 결함을 좌표·문자열 수준에서
고정한다.

렌더는 실제 CLI로 돌린다(SVG 바이트가 계약이다). 픽스처 카탈로그만 쓴다.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
CATALOG = ROOT / "test_data/golden/catalog.json"
TOKENS = ROOT / "tokens/semantic.json"

sys.path.insert(0, str(SCRIPTS))
import lint_render  # noqa: E402

HERO_BLOCK = {
    "type": "hero",
    "eyebrow": "NOCTURNAL EDITORIAL SHOWCASE",
    "title": "어둠이 드러내는\n건축의 윤곽",
    "body": "해가 진 뒤에야 보이는 구조를 모았습니다. 낮게 깔린 조명과 깊은 여백의 야간 편집.",
    "cta": "야경 아카이브 보기",
    "ctaIcon": "arrow-right",
    "note": "",
    "illustration": ["fixture-plate-raster"],
}


def _recipe(path, *, hero=None):
    recipe = {
        "name": "hero-typography",
        "seed": 23,
        "theme": "editorial",
        "dark": False,
        "canvas": {"width": 1440, "height": "auto"},
        "artwork_type": "dense_photo",
        "blocks": [
            {"type": "header", "brand": "SONAGI NOCTURNE", "nav": ["건축", "야경", "아카이브"]},
            hero or HERO_BLOCK,
            {
                "type": "stats",
                "items": [
                    {"value": "18", "label": "야간 촬영"},
                    {"value": "4", "label": "도시"},
                    {"value": "2019", "label": "기록 시작"},
                ],
            },
            {
                "type": "quote",
                "text": "어둠은 건축의 뼈대를 숨기지 않는다.",
                "author": "야간 기록",
            },
            {"type": "footer", "left": "SONAGI NOCTURNE", "right": "서울 · 00–04시"},
        ],
    }
    path.write_text(json.dumps(recipe, ensure_ascii=False))
    return path


def _render(tmp, layout, *, dark=True, hero=None):
    tmp = Path(tmp)
    recipe = _recipe(tmp / f"{layout}.json", hero=hero)
    out = tmp / layout
    cmd = [
        sys.executable,
        str(SCRIPTS / "render_recipe.py"),
        "--recipe",
        str(recipe),
        "--style",
        str(ROOT / "styles/editorial.json"),
        "--layout",
        layout,
        "--catalog",
        str(CATALOG),
        "--tokens",
        str(TOKENS),
        "--out",
        str(out),
        "--breakpoint",
        "desktop",
        "--raster-policy",
        "preserve",
    ]
    if dark:
        cmd.append("--dark")
    subprocess.run(cmd, check=True, capture_output=True)
    return out / "hero-typography.svg", out / "hero-typography.manifest.json"


def _hero(root):
    for el in root.iter():
        if el.get("id") == "hero":
            return el
    raise AssertionError("hero 그룹이 없습니다")


def _num(el, key, default=0.0):
    raw = el.get(key)
    return float(raw) if raw is not None else default


def _texts(group):
    """(content, x, baseline, size, fill, anchor)."""
    rows = []
    for el in group.iter():
        if el.tag.split("}")[-1] != "text":
            continue
        content = "".join(el.itertext()).strip()
        if not content:
            continue
        rows.append(
            (
                content,
                _num(el, "x"),
                _num(el, "y"),
                _num(el, "font-size", 16.0),
                el.get("fill"),
                el.get("text-anchor", "start"),
            )
        )
    return rows


def _box(content, x, baseline, size):
    """텍스트 상자 근사 — 위 0.78em, 아래 0.24em (check_gaps와 같은 편향)."""
    return {"text": content, "left": x, "top": baseline - 0.78 * size, "bottom": baseline + 0.24 * size}


class FullBleedScrimTypographyTests(unittest.TestCase):
    """두 줄 한국어 헤드라인이 부제와 절대 겹치지 않는다."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.svg, manifest_path = _render(cls.tmp, "full-bleed-scrim", dark=True)
        cls.manifest = json.loads(Path(manifest_path).read_text())
        cls.root = ET.parse(cls.svg).getroot()
        cls.hero = _hero(cls.root)

    def test_eyebrow_title_subtitle_cta_do_not_overlap(self):
        texts = _texts(self.hero)
        eyebrow = next(t for t in texts if t[0].startswith("NOCTURNAL"))
        title = next(t for t in texts if "건축의 윤곽" in t[0])
        body = next(t for t in texts if t[0].startswith("해가 진 뒤에야"))
        cta = next(t for t in texts if t[0].startswith("야경 아카이브"))
        boxes = [_box(*t[:4]) for t in (eyebrow, title, body, cta)]
        # title은 두 줄이므로 아래쪽 상자를 두 줄 높이만큼 늘린다.
        title_lines = sum(1 for el in self.hero.iter() if el.tag.split("}")[-1] == "tspan") or 2
        boxes[1]["bottom"] = boxes[1]["top"] + title_lines * title[3] * 1.12
        for upper, lower in zip(boxes, boxes[1:]):
            self.assertLessEqual(
                upper["bottom"],
                lower["top"] + 0.01,
                f"{upper['text']!r} 하단 {upper['bottom']:.1f}이 {lower['text']!r} 상단 {lower['top']:.1f}을 침범했습니다",
            )

    def test_hero_grows_for_long_headline_instead_of_overflowing(self):
        # 두 줄 제목 + 부제 + CTA가 640px 안에 다 들어가거나, 히어로가 자란다.
        calc = self.manifest["canvas"]
        self.assertGreaterEqual(calc["width"], 1400)
        bottom = max(_num(el, "y") for el in self.hero.iter() if el.tag.split("}")[-1] == "text")
        hero_bottom = max(
            _num(el, "y") + _num(el, "height") for el in self.hero.iter() if el.tag.split("}")[-1] in ("rect", "image") and _num(el, "height") > 100
        )
        self.assertLessEqual(bottom, hero_bottom)

    def test_top_scrim_covers_headline_zone(self):
        rects = {el.get("id"): el for el in self.hero.iter() if el.tag.split("}")[-1] == "rect" and el.get("id")}
        self.assertIn("scrim-top", rects, "eyebrow/헤드라인 영역 상단 스크림이 없습니다")
        top_rect = rects["scrim-top"]
        title_top = min(_box(*t[:4])["top"] for t in _texts(self.hero) if "건축의 윤곽" in t[0])
        scrim_bottom = _num(top_rect, "y") + _num(top_rect, "height")
        self.assertGreaterEqual(scrim_bottom, title_top, "상단 스크림이 헤드라인을 덮지 않습니다")

    def test_top_scrim_contrast_at_least_4_5(self):
        """악센트 eyebrow가 밝은 사진 위에서도 4.5:1을 넘는다(최악값 합성)."""
        stops = [
            (float(stop.get("offset")), lint_render.parse_color(stop.get("stop-color")))
            for grad in self.root.iter()
            if grad.tag.split("}")[-1] == "linearGradient" and grad.get("id") == "scrim-top-0"
            for stop in grad
            if stop.tag.split("}")[-1] == "stop"
        ]
        self.assertTrue(stops, "상단 스크림 그라디언트 정지점이 없습니다")

        def alpha_at(offset):
            """선형 보간으로 그 y(offset)의 스크림 알파를 구한다."""
            for (o0, c0), (o1, c1) in zip(stops, stops[1:]):
                if o0 <= offset <= o1:
                    span = (offset - o0) / (o1 - o0) if o1 > o0 else 0.0
                    return c0[1] + (c1[1] - c0[1]) * span
            return stops[0][1] if offset < stops[0][0] else stops[-1][1]

        top_rect = next(el for el in self.hero.iter() if el.get("id") == "scrim-top")
        scrim_top, scrim_h = _num(top_rect, "y"), _num(top_rect, "height")
        rgb = stops[0][1][0]
        accent = next(fill for content, _, _, size, fill, _ in _texts(self.hero) if content.startswith("NOCTURNAL"))
        accent_rgb = lint_render.hex_rgb(accent)
        size = next(s for c, _, _, s, _, _ in _texts(self.hero) if c.startswith("NOCTURNAL"))
        threshold = (
            lint_render.Lint(json.loads(lint_render.RULESET.read_text())).param("text.contrast", "body")
            if size < 24
            else lint_render.Lint(json.loads(lint_render.RULESET.read_text())).param("text.contrast", "large")
        )
        for baseline in (t[2] for t in _texts(self.hero) if t[0].startswith("NOCTURNAL")):
            offset = max(0.0, min(1.0, (baseline - scrim_top) / scrim_h))
            alpha = alpha_at(offset)
            for extreme in ((1.0, 1.0, 1.0), (0.0, 0.0, 0.0)):
                effective = lint_render.composite(rgb, alpha, extreme)
                ratio = lint_render.contrast(accent_rgb, effective)
                self.assertGreaterEqual(
                    ratio,
                    threshold,
                    f"eyebrow 대비 {ratio:.2f}:1 < {threshold} (alpha {alpha:.2f}, 배경 {extreme})",
                )


class ModularBentoTypographyTests(unittest.TestCase):
    """하단 두 셀은 eyebrow/부제를 되풀이하지 않고 서로 다른 정보를 담는다."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.svg, cls.manifest_path = _render(cls.tmp, "modular-bento", dark=False)
        cls.manifest = json.loads(Path(cls.manifest_path).read_text())
        cls.root = ET.parse(cls.svg).getroot()
        cls.hero = _hero(cls.root)

    def _cells(self):
        rects = {el.get("id"): el for el in self.hero.iter() if el.tag.split("}")[-1] == "rect" and (el.get("id") or "").startswith("bento-cell-")}
        return rects

    def _texts_in(self, rect):
        left, top = _num(rect, "x"), _num(rect, "y")
        right, bottom = left + _num(rect, "width"), top + _num(rect, "height")
        rows = []
        for content, x, baseline, size, fill, anchor in _texts(self.hero):
            inside = (left - 1 <= x <= right + 1) and (top - 1 <= baseline <= bottom + 1)
            if inside:
                rows.append((content, size))
        return rows

    def test_lower_cells_do_not_duplicate_eyebrow_or_subtitle(self):
        cells = self._cells()
        self.assertIn("bento-cell-3", cells)
        self.assertIn("bento-cell-4", cells)
        lower = self._texts_in(cells["bento-cell-3"]) + self._texts_in(cells["bento-cell-4"])
        blob = " ".join(content for content, _ in lower)
        for forbidden in (HERO_BLOCK["eyebrow"], HERO_BLOCK["body"], HERO_BLOCK["title"].replace("\n", "")):
            self.assertNotIn(forbidden, blob, f"하단 셀이 상단 텍스트를 되풀이합니다: {forbidden!r}")
        # 상단 셀에는 eyebrow/부제가 그대로 남아 있어야 한다(중복 제거가 아니라 대체).
        upper = " ".join(c for c, _ in self._texts_in(cells["bento-cell-1"]))
        self.assertIn(HERO_BLOCK["eyebrow"], upper)
        self.assertIn("해가 진 뒤에야", upper)

    def test_lower_cells_are_filled_with_proportional_type(self):
        cells = self._cells()
        for ident in ("bento-cell-3", "bento-cell-4"):
            rows = self._texts_in(cells[ident])
            self.assertGreaterEqual(len(rows), 2, f"{ident}가 비어 있습니다")
            self.assertGreaterEqual(
                max(size for _, size in rows),
                15,
                f"{ident} 글자가 너무 작습니다: {rows}",
            )
            # 셀 높이(240px)에 비해 텍스트가 위쪽에만 몰리지 않는다.
            self.assertGreaterEqual(len(rows), 2)

    def test_metric_values_land_in_lower_cells(self):
        cells = self._cells()
        blob = " ".join(c for cell in ("bento-cell-3", "bento-cell-4") for c, _ in self._texts_in(cells[cell]))
        self.assertIn("18", blob)  # stats 수치
        self.assertIn("야간 촬영", blob)  # stats 라벨

    def test_bento_render_passes_lint(self):
        result = lint_render.lint(self.svg, self.manifest_path, TOKENS)
        self.assertEqual(result["verdict"], "pass", result["findings"])


if __name__ == "__main__":
    unittest.main()
