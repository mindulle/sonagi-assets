"""`image.layout_match` 린트 룰 + 공간 분할 레시피 검증 (0-won ruleset).

두 가지를 고정한다.

1. `lint_render.py`의 `image.layout_match`: 선화(line_art)를 풀블리드 배경
   오버레이에 깔면 FAIL, 프레임/페디스털/분할이면 PASS. 사진은 풀블리드도 PASS.
2. `render_recipe.py`의 신규 공간 아키타입(`gallery-pedestal`·`modular-bento`·
   `asymmetric-split` 4:6)이 히어로 좌표에서 서로 다른 구조를 만든다.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import lint_render  # noqa: E402


def _scene(dir_path):
    svg = dir_path / "scene.svg"
    svg.write_text(
        """<svg xmlns="http://www.w3.org/2000/svg" width="1440" height="2000" viewBox="0 0 1440 2000">
        <rect id="background" width="1440" height="2000" fill="#fbfbfa"/>
        <g id="hero">
            <image x="0" y="0" width="1440" height="640" href="data:image/png;base64,AAAA"/>
            <text x="56" y="520" font-size="64" fill="#111111">hero</text>
        </g>
        <g id="footer"><text x="56" y="1900" font-size="12" fill="#71717a">footer</text></g>
        </svg>"""
    )
    return svg


def _manifest(dir_path, *, artwork_type, hero, spatial=None, image=None):
    manifest = {
        "theme": "editorial",
        "contract": {"schema_version": 1, "tokens_version": "x", "style_id": "s@y", "ruleset_version": "1.0.0"},
        "assets": [],
        "license_ok": True,
        "layers": ["hero", "footer"],
        "artwork_type": artwork_type,
        "layout": {"hero": hero, "spatial": spatial, "image": image},
    }
    path = dir_path / "scene.manifest.json"
    path.write_text(json.dumps(manifest))
    return path


class ImageLayoutMatchTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.svg = _scene(self.dir)

    def _lint(self, **kwargs):
        manifest = _manifest(self.dir, **kwargs)
        return lint_render.lint(self.svg, manifest, None)

    def _rule(self, result, rule="image.layout_match"):
        return next((f for f in result["findings"] if f["rule"] == rule), None)

    def test_line_art_full_bleed_fails_with_remediation(self):
        finding = self._rule(self._lint(artwork_type="line_art", hero="full-bleed-scrim", image="full_bleed"))
        self.assertIsNotNone(finding)
        self.assertEqual(finding["severity"], "fail")
        for hint in ("split-framed", "gallery-pedestal", "asymmetric-split"):
            self.assertIn(hint, finding["detail"])

    def test_line_art_full_bleed_via_spatial_key_fails(self):
        finding = self._rule(self._lint(artwork_type="line_art", hero="split", spatial="full-bleed-overlay"))
        self.assertIsNotNone(finding)

    def test_line_art_framed_passes(self):
        self.assertIsNone(self._rule(self._lint(artwork_type="line_art", hero="split-framed", image="framed")))

    def test_line_art_gallery_pedestal_passes(self):
        self.assertIsNone(self._rule(self._lint(artwork_type="line_art", hero="gallery-pedestal", spatial="pedestal", image="pedestal")))

    def test_line_art_asymmetric_split_passes(self):
        self.assertIsNone(self._rule(self._lint(artwork_type="line_art", hero="asymmetric-split", spatial="split-4-6", image="framed")))

    def test_line_art_bento_passes(self):
        self.assertIsNone(self._rule(self._lint(artwork_type="line_art", hero="modular-bento", image="grid-cell")))

    def test_dense_photo_full_bleed_passes(self):
        self.assertIsNone(self._rule(self._lint(artwork_type="dense_photo", hero="full-bleed-scrim", image="full_bleed")))

    def test_dense_photo_pedestal_passes(self):
        self.assertIsNone(self._rule(self._lint(artwork_type="dense_photo", hero="gallery-pedestal", spatial="pedestal")))

    def test_unknown_artwork_type_is_ignored(self):
        # artwork_type이 없으면 룰은 발화하지 않는다(하위 호환).
        self.assertIsNone(self._rule(self._lint(artwork_type=None, hero="full-bleed-scrim", image="full_bleed")))


# --- 공간 분할 레시피 구조 검증 -------------------------------------------


def _render_layout(tmp_path, layout, *, dark=False):
    import subprocess

    recipe = tmp_path / "recipe.json"
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "import_content.py"),
            str(ROOT / "test_data/golden/all-blocks.md"),
            "--catalog",
            str(ROOT / "test_data/golden/catalog.json"),
            "--out",
            str(recipe),
        ],
        check=True,
        capture_output=True,
    )
    out = tmp_path / layout / ("dark" if dark else "light")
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
        str(ROOT / "test_data/golden/catalog.json"),
        "--tokens",
        str(ROOT / "tokens/semantic.json"),
        "--out",
        str(out),
        "--breakpoint",
        "desktop",
    ]
    if dark:
        cmd.append("--dark")
    subprocess.run(cmd, check=True, capture_output=True)
    svg = out / "golden-all-blocks.svg"
    manifest = json.loads((out / "golden-all-blocks.manifest.json").read_text())
    return svg, manifest


def _hero_image_box(svg_path):
    root = ET.parse(svg_path).getroot()
    hero = next((el for el in root.iter() if el.get("id") == "hero"), None)
    if hero is None:
        return None
    width = float(root.get("width", 1440))
    xs, ws = [], []
    for el in hero.iter():
        tag = el.tag.split("}")[-1]
        if tag in ("image", "svg"):
            xs.append(float(el.get("x", 0)))
            ws.append(float(el.get("width", 0)))
    if not xs:
        return None
    left, right = min(xs), max(x + w for x, w in zip(xs, ws))
    return {"width_ratio": round((right - left) / width, 3), "x_ratio": round(left / width, 3)}


class SpatialRecipeTests(unittest.TestCase):
    """세 신규 레시피가 실제로 다른 히어로 구조를 만든다."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.renders = {}
        for layout in ("gallery-pedestal", "modular-bento", "asymmetric-split-4-6", "full-bleed-scrim"):
            svg, manifest = _render_layout(cls.tmp, layout)
            cls.renders[layout] = {"svg": svg, "manifest": manifest, "box": _hero_image_box(svg)}

    def test_manifest_carries_layout_metadata(self):
        for layout in ("gallery-pedestal", "modular-bento", "asymmetric-split-4-6", "full-bleed-scrim"):
            self.assertIn("layout", self.renders[layout]["manifest"])
            self.assertIn("hero", self.renders[layout]["manifest"]["layout"])

    def test_gallery_pedestal_is_framed_not_full_bleed(self):
        box = self.renders["gallery-pedestal"]["box"]
        self.assertLess(box["width_ratio"], 0.6)
        self.assertGreater(box["x_ratio"], 0.3)
        self.assertEqual(self.renders["gallery-pedestal"]["manifest"]["layout"]["hero"], "gallery-pedestal")

    def test_modular_bento_has_multiple_cells(self):
        svg = self.renders["modular-bento"]["svg"]
        root = ET.parse(svg).getroot()
        hero = next(el for el in root.iter() if el.get("id") == "hero")
        cells = [el for el in hero.iter() if (el.get("id") or "").startswith("bento-cell-")]
        self.assertGreaterEqual(len(cells), 4)
        self.assertEqual(self.renders["modular-bento"]["manifest"]["layout"]["hero"], "modular-bento")

    def test_asymmetric_split_is_off_center(self):
        box = self.renders["asymmetric-split-4-6"]["box"]
        self.assertGreater(box["x_ratio"], 0.3)
        self.assertLess(box["width_ratio"], 0.65)
        self.assertEqual(self.renders["asymmetric-split-4-6"]["manifest"]["layout"]["hero"], "asymmetric-split")

    def test_full_bleed_spans_canvas(self):
        box = self.renders["full-bleed-scrim"]["box"]
        self.assertGreaterEqual(box["width_ratio"], 0.95)
        self.assertLessEqual(box["x_ratio"], 0.02)

    def test_layouts_are_structurally_distinct(self):
        boxes = {name: data["box"] for name, data in self.renders.items()}
        # 풀블리드와 페디스털/분할은 폭에서 확실히 다르다.
        self.assertGreater(boxes["full-bleed-scrim"]["width_ratio"], boxes["gallery-pedestal"]["width_ratio"] + 0.3)
        self.assertGreater(boxes["full-bleed-scrim"]["width_ratio"], boxes["asymmetric-split-4-6"]["width_ratio"] + 0.3)

    def test_all_new_layouts_render_clean(self):
        for layout in ("gallery-pedestal", "modular-bento", "asymmetric-split-4-6"):
            svg = self.renders[layout]["svg"]
            manifest = self.renders[layout]["svg"].with_name("golden-all-blocks.manifest.json")
            result = lint_render.lint(svg, manifest, ROOT / "tokens/semantic.json")
            self.assertEqual(result["verdict"], "pass", f"{layout}: {result['findings']}")


if __name__ == "__main__":
    unittest.main()
