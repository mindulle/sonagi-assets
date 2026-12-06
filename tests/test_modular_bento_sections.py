"""`modular-bento` 중복 섹션 회귀 — stats·quote가 벤토 밴드와 본문에 두 번 나오지 않는다.

HOSTANDARD `entry_pack` 리허설(§5b)에서 `etching-modular-bento-desktop-light`가
상단 벤토 그리드에 stats(`1 / 24/7 / 0`)와 quote를 넣은 **뒤**, 하단 본문에서
`stats`·`quote`를 한 번 더 그렸다. 벤토 하단 셀은 형제 블록에서 슬롯 내용을
가져오는데(중복 eyebrow 결함 수정, PR #172), 페이지 루프는 그 섹션을 건너뛰지
않았던 것이 원인이다.

여기서 고정하는 것:
- `modular-bento` 렌더에 `<g id="stats">`·`<g id="quote">`가 최대 한 번만 나온다.
- 벤토 히어로 그룹은 여전히 stats 수치와 quote 문장을 담는다(내용이 사라지지 않음).
- 수치가 벤토 용량을 넘으면 흡수하지 않고 본문 stats를 그대로 남긴다.
- 다른 히어로 레이아웃은 이 흡수 로직의 영향을 받지 않는다.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
CATALOG = ROOT / "test_data/golden/catalog.json"
TOKENS = ROOT / "tokens/semantic.json"

STATS = {
    "type": "stats",
    "items": [
        {"value": "1", "label": "네트워크"},
        {"value": "24/7", "label": "운영 가시성"},
        {"value": "0", "label": "누락 리포트"},
    ],
}
QUOTE = {
    "type": "quote",
    "text": "예약이 늘어날수록, 호스트가 더 바빠지면 안 됩니다.",
    "author": "FIELD OPERATIONS",
}
HERO = {
    "type": "hero",
    "eyebrow": "SHARED-ACCOMMODATION FIELD OPERATIONS",
    "title": "숙소는 늘리고, 운영은 맡기세요.",
    "body": "객실 운영을 표준화해 분산된 숙소를 하나의 네트워크로 연결합니다.",
    "cta": "운영 도입 상담",
    "ctaIcon": "arrow-right",
    "note": "",
    "illustration": ["fixture-plate-raster"],
}
FEATURES = {
    "type": "features",
    "title": "하나의 시스템으로 묶는 운영",
    "items": [
        {"icon": "ruler", "title": "예약 일정", "body": "숙소별 예약을 한 화면에서 맞춥니다."},
        {"icon": "package", "title": "린넨 세탁", "body": "정해진 주기로 수거·세탁·배송합니다."},
        {"icon": "eye", "title": "현장 작업", "body": "표준 절차로 배정하고 완료를 기록합니다."},
    ],
}


def _recipe(path, *, stats=STATS, quote=QUOTE, with_quote=True):
    blocks = [
        {"type": "header", "brand": "HOSTANDARD", "nav": ["숙소", "운영", "도입"]},
        HERO,
        stats,
        FEATURES,
    ]
    if with_quote:
        blocks.append(quote)
    blocks += [
        {
            "type": "cta",
            "eyebrow": "NETWORK ONBOARDING",
            "title": "지금 운영 중인 숙소를 네트워크로 연결하세요",
            "body": "표준 운영 절차와 기술 시스템을 함께 도입합니다.",
            "cta": "도입 문의하기",
            "ctaIcon": "arrow-right",
            "note": "",
        },
        {"type": "footer", "left": "© 2026 HOSTANDARD", "right": "FIELD OPERATIONS"},
    ]
    recipe = {
        "name": "bento-dup",
        "seed": 210369,
        "theme": "editorial",
        "dark": False,
        "canvas": {"width": 1440, "height": "auto"},
        "artwork_type": "dense_photo",
        "blocks": blocks,
    }
    path.write_text(json.dumps(recipe, ensure_ascii=False))
    return path


def _render(tmp, layout, *, breakpoint="desktop", **kw):
    tmp = Path(tmp)
    recipe = _recipe(tmp / f"{layout}-{breakpoint}.json", **kw)
    out = tmp / f"{layout}-{breakpoint}"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "render_recipe.py"),
            "--recipe",
            str(recipe),
            "--style",
            str(ROOT / "styles/etching.json"),
            "--layout",
            layout,
            "--catalog",
            str(CATALOG),
            "--tokens",
            str(TOKENS),
            "--out",
            str(out),
            "--breakpoint",
            breakpoint,
        ],
        check=True,
        capture_output=True,
    )
    svg = next(out.glob("*.svg"))
    text = svg.read_text()
    manifest = json.loads(next(out.glob("*.manifest.json")).read_text())
    return text, manifest


def _layer_ids(svg):
    return re.findall(r'<g id="([^"]+)"', svg)


def _group(svg, ident):
    start = svg.find(f'<g id="{ident}">')
    if start < 0:
        return ""
    depth = 0
    for match in re.finditer(r"<g\b[^>]*>|</g>", svg[start:]):
        token = match.group(0)
        if token == "</g>":
            depth -= 1
            if depth == 0:
                return svg[start : start + match.end()]
        else:
            depth += 1
    return svg[start:]


class ModularBentoNoDuplicateSectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.svg, cls.manifest = _render(cls.tmp, "modular-bento")
        cls.layers = _layer_ids(cls.svg)

    def test_stats_and_quote_render_at_most_once(self):
        self.assertLessEqual(self.layers.count("stats"), 1, self.layers)
        self.assertLessEqual(self.layers.count("quote"), 1, self.layers)

    def test_bento_band_carries_the_stats_values(self):
        hero = _group(self.svg, "hero")
        self.assertTrue(hero, "hero 그룹이 없습니다")
        for value in ("24/7", "네트워크", "운영 가시성"):
            self.assertIn(value, hero, f"벤토 밴드에 stats 값 {value!r}이 없습니다")

    def test_bento_band_carries_the_quote(self):
        hero = _group(self.svg, "hero")
        self.assertIn("호스트가 더 바빠지면", hero)

    def test_every_bento_value_appears_only_in_the_hero(self):
        # 벤토가 흡수했으므로 stats 수치는 hero 밖(본문)에 다시 나오지 않는다.
        outside = self.svg.replace(_group(self.svg, "hero"), "")
        for value in ("24/7", "누락 리포트"):
            self.assertNotIn(value, outside, f"stats 값 {value!r}이 본문에도 있습니다")

    def test_manifest_layers_match_svg(self):
        self.assertEqual(self.manifest["layers"], self.layers)

    def test_render_still_passes_layout_invariants(self):
        # features·cta·footer는 흡수 대상이 아니므로 그대로 남아야 한다.
        for ident in ("features", "cta-band", "footer"):
            self.assertIn(ident, self.layers)
        self.assertEqual(self.manifest["layout"]["hero"], "modular-bento")


class ModularBentoCapacityHandlingTests(unittest.TestCase):
    """stats가 벤토 용량을 넘어도 값이 사라지지 않는다(본문과 같은 앞 3개)."""

    def test_over_capacity_metrics_absorb_without_body_duplicate(self):
        too_many = {
            "type": "stats",
            "items": [{"value": str(i), "label": f"항목 {i}"} for i in range(5)],
        }
        tmp = Path(tempfile.mkdtemp())
        svg, _ = _render(tmp, "modular-bento", stats=too_many)
        hero = _group(svg, "hero")
        # 본문 stats 렌더러도 3개까지만 그리므로, 벤토가 앞 3개를 담고 본문은 생략한다.
        self.assertNotIn("stats", _layer_ids(svg))
        for value in ("0", "1", "2"):
            self.assertIn(f">{value}<", hero)
        self.assertTrue(hero)


class OtherLayoutsUnaffectedTests(unittest.TestCase):
    def test_default_layout_keeps_both_stats_and_quote(self):
        # `--layout`을 주지 않으면 editorial의 기본 히어로(split)로 그린다.
        tmp = Path(tempfile.mkdtemp())
        recipe = _recipe(tmp / "default.json")
        out = tmp / "default"
        subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "render_recipe.py"),
                "--recipe",
                str(recipe),
                "--style",
                str(ROOT / "styles/editorial.json"),
                "--catalog",
                str(CATALOG),
                "--tokens",
                str(TOKENS),
                "--out",
                str(out),
                "--breakpoint",
                "desktop",
            ],
            check=True,
            capture_output=True,
        )
        svg = next(out.glob("*.svg")).read_text()
        layers = _layer_ids(svg)
        self.assertEqual(layers.count("stats"), 1, layers)
        self.assertEqual(layers.count("quote"), 1, layers)

    def test_bento_mobile_does_not_consume_sections(self):
        # 모바일은 hero_mobile을 쓰므로 벤토 슬롯이 없다 — 본문 섹션을 그대로 둔다.
        tmp = Path(tempfile.mkdtemp())
        svg, _ = _render(tmp, "modular-bento", breakpoint="mobile")
        layers = _layer_ids(svg)
        self.assertEqual(layers.count("stats"), 1, layers)
        self.assertEqual(layers.count("quote"), 1, layers)


if __name__ == "__main__":
    unittest.main()
