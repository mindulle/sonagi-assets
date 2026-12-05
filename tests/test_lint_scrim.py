import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import lint_render  # noqa: E402

# full-bleed-scrim 히어로의 최소 골격: 이미지 위에 스크림 그라디언트를 깔고
# 그 위에 텍스트를 둔다. 대비는 이미지가 아니라 스크림 면으로 재야 한다.
SCENE = """<svg xmlns="http://www.w3.org/2000/svg" width="1440" height="900" viewBox="0 0 1440 900">
    <defs><linearGradient id="scrim-grad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stop-color="rgba(0,0,0,0.0)"/>
        <stop offset="1" stop-color="rgba(10,10,10,0.94)"/>
    </linearGradient></defs>
    <rect id="background" width="1440" height="900" fill="#fbfbfa"/>
    <g id="hero">
        <image x="0" y="0" width="1440" height="640" href="data:image/png;base64,AAAA"/>
        <rect id="scrim" x="0" y="0" width="1440" height="640" fill="url(#scrim-grad)"/>
        <text x="56" y="520" font-size="64" fill="#f7f7f7">풀블리드 제목</text>
        <text x="56" y="600" font-size="18" fill="#d0d0d0">본문 카피입니다.</text>
    </g>
    <g id="footer"><text x="56" y="880" font-size="12" fill="#71717a">footer</text></g>
</svg>
"""


class ScrimContrastTests(unittest.TestCase):
    def _lint(self, svg_text):
        tmp = Path(tempfile.mkdtemp())
        svg = tmp / "scene.svg"
        svg.write_text(svg_text)
        manifest = tmp / "scene.manifest.json"
        manifest.write_text(
            '{"theme": "editorial", "contract": {"schema_version": 1, "tokens_version": "x", '
            '"style_id": "s@y", "ruleset_version": "1.0.0"}, "assets": [], "license_ok": true, "layers": []}'
        )
        return lint_render.lint(svg, manifest, None)

    def test_light_text_on_dark_scrim_passes(self):
        result = self._lint(SCENE)
        contrast_findings = [f for f in result["findings"] if f["rule"] == "text.contrast"]
        self.assertEqual(contrast_findings, [])

    def test_light_text_on_light_scrim_fails(self):
        # 스크림이 밝은데 글자도 밝으면 대비가 안 난다. 이미지가 어둡다 해도
        # 실효 면(스크림)이 밝으므로 실패해야 한다 — 이미지로 대비를 재지 않는다.
        light_scrim = SCENE.replace('stop-color="rgba(10,10,10,0.94)"', 'stop-color="rgba(250,250,250,0.96)"')
        result = self._lint(light_scrim)
        rules = {f["rule"] for f in result["findings"]}
        self.assertIn("text.contrast", rules)

    def test_scrim_gradient_is_parsed_to_effective_fill(self):
        root = ET.fromstring(SCENE)
        stops = lint_render.gradient_stops(root)
        self.assertIn("scrim-grad", stops)
        rgb, alpha = stops["scrim-grad"]
        self.assertGreater(alpha, 0.9)  # 가장 진한 정지점을 고른다


if __name__ == "__main__":
    unittest.main()
