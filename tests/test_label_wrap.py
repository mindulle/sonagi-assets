"""라벨 재료 텍스트 줄바꿈 — 한국어 어절 중간 절단 회귀 방지.

2단계 파일럿에서 70×100mm 라벨의 `"유기농 민들레 잎 100% (국산)"`이
`"유기농 민들 / 레 잎 100% / (국산)"`로 글자 단위로 잘렸다. 라벨 렌더러는
공백(어절) 경계에서 먼저 접고, 공백 없는 단일 어절이 줄 폭을 넘을 때만
글자 단위로 자른다.
"""

from __future__ import annotations

import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import render_label  # noqa: E402

INGREDIENTS = "유기농 민들레 잎 100% (국산)"
SPEC = {
    "brand": "SONAGI",
    "product": "민들레차 — 들판의 하루",
    "net": "50g · 10 티백",
    "ingredients": INGREDIENTS,
    "origin": "MADE IN KOREA",
    "size_mm": [70, 100],
    "barcode": "8801234567890",
    "type_family": "Archivo, sans-serif",
    "colors": {"ink": "#161616", "paper": "#fbf9f5", "accent": "#b4551f", "calm": "#1f4536"},
}


def _ingredient_lines(svg: str) -> list[str]:
    """재료 텍스트 노드만 뽑는다 — font-size 8 · fill-opacity 0.6 · 좌측 정렬."""
    rows = []
    for match in re.finditer(r"<text\b([^>]*)>(.*?)</text>", svg, re.DOTALL):
        attrs, body = match.group(1), match.group(2)
        if 'font-size="8"' in attrs and 'fill-opacity="0.6"' in attrs and "text-anchor" not in attrs:
            rows.append(body)
    return rows


class LabelWrapTests(unittest.TestCase):
    def test_korean_copy_breaks_at_word_boundaries(self):
        W = SPEC["size_mm"][0] * render_label.MM
        pad = 6 * render_label.MM
        text_w = min(W - 2 * pad, 9 * 8)
        lines = render_label.wrap_text(INGREDIENTS, 8, text_w)
        self.assertEqual(" ".join(lines), INGREDIENTS)
        joined = "\n".join(lines)
        self.assertNotIn("민들\n", joined, f"어절 중간에서 잘렸습니다: {lines}")
        self.assertNotIn("\n레", joined, f"어절 중간에서 잘렸습니다: {lines}")
        for line in lines:
            self.assertFalse(
                line.startswith("레") and "민들" not in line,
                f"단어가 쪼개졌습니다: {lines}",
            )
        # 목표 분해: "유기농 민들레 잎" / "100% (국산)"
        self.assertEqual(lines, ["유기농 민들레 잎", "100% (국산)"])

    def test_falls_back_to_character_split_for_long_token(self):
        # 공백 없는 단일 어절이 줄보다 길 때만 글자 단위로 자른다.
        result = render_label.wrap_text("가나다라마바사", 10, 10)
        self.assertGreater(len(result), 1)
        self.assertEqual("".join(result), "가나다라마바사")

    def test_rendered_label_has_no_mid_word_split(self):
        svg, _manifest = render_label.build(SPEC)
        lines = _ingredient_lines(svg)
        self.assertGreaterEqual(len(lines), 1)
        blob = "\n".join(lines)
        self.assertIn("유기농 민들레 잎", blob)
        self.assertIn("100% (국산)", blob)
        # 잘린 단어("민들"만 남은 줄)가 없어야 한다.
        for line in lines:
            self.assertNotEqual(line.strip(), "유기농 민들", f"어절 중간에서 잘렸습니다: {lines}")
            self.assertFalse(line.strip().startswith("레 "), f"단어가 쪼개졌습니다: {lines}")

    def test_label_still_passes_print_contract(self):
        import subprocess

        tmp = Path(tempfile.mkdtemp())
        spec_path = tmp / "label.json"
        import json

        spec_path.write_text(json.dumps(SPEC, ensure_ascii=False))
        out = tmp / "pkg"
        run = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts/render_label.py"),
                "--spec",
                str(spec_path),
                "--out",
                str(out),
                "--name",
                "dandelion-tea-label",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        check = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts/export_print.py"),
                "--src",
                str(out / "dandelion-tea-label.svg"),
                "--trim",
                "70x100",
                "--check",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)


if __name__ == "__main__":
    unittest.main()
