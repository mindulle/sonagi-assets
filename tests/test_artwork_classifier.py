"""이미지 소재 분류기(artwork_type) — 선화 vs 사진 (결정론).

합성 픽스처로 분류 정확도를 고정한다. 같은 입력이면 같은 답이 나와야 하므로
두 번 돌려 동일성도 함께 검증한다.
"""

from __future__ import annotations

import math
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import artwork_classifier as ac  # noqa: E402


def make_line_art(path: Path, w: int = 900, h: int = 700) -> Path:
    """흰 바탕 + 검은 선/원 — 전형적인 선화."""
    im = Image.new("RGB", (w, h), (250, 249, 244))
    d = ImageDraw.Draw(im)
    for i in range(50):
        d.line([(i * 17, 30), (400 + i * 5, h - 40)], fill=(20, 18, 14), width=2)
    for i in range(30):
        d.ellipse([(80 + i * 22, 80), (170 + i * 22, 190)], outline=(30, 30, 30), width=2)
    im.save(path)
    return path


def make_etching(path: Path, w: int = 900, h: int = 700) -> Path:
    """모노 해칭이 촘촘한 에칭 — 중간 톤이 많아도 색이 없어 선화."""
    im = Image.new("RGB", (w, h), (244, 240, 230))
    d = ImageDraw.Draw(im)
    rnd = random.Random(3)
    for _ in range(320):
        x = rnd.randrange(w)
        y = rnd.randrange(h)
        d.line([(x, y), (x + rnd.randrange(-40, 40), y + rnd.randrange(20, 80))], fill=(30, 28, 24), width=1)
    im.save(path)
    return path


def make_dense_photo(path: Path, w: int = 900, h: int = 700) -> Path:
    """연속 색조의 하늘/구조물 — 전형적인 사진."""
    im = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(im)
    for y in range(h):
        t = y / h
        d.line([(0, y), (w, y)], fill=(int(40 + 180 * t), int(90 + 60 * math.sin(t * 3)), int(160 - 100 * t)))
    d.ellipse([160, 120, 620, 560], fill=(190, 120, 80))
    d.rectangle([620, 240, 860, h - 30], fill=(60, 110, 90))
    im = im.filter(ImageFilter.GaussianBlur(2))
    rnd = random.Random(7)
    px = im.load()
    for _ in range(20000):
        x, y = rnd.randrange(w), rnd.randrange(h)
        r, g, b = px[x, y]
        k = rnd.randrange(-6, 7)
        px[x, y] = (max(0, min(255, r + k)), max(0, min(255, g + k)), max(0, min(255, b + k)))
    im.save(path)
    return path


def make_mono_photo(path: Path) -> Path:
    """흑백 사진 — 색은 없지만 연속 톤이 지배적이므로 dense_photo여야 한다."""
    tmp = path.with_suffix(".color.png")
    make_dense_photo(tmp)
    Image.open(tmp).convert("L").convert("RGB").save(path)
    tmp.unlink(missing_ok=True)
    return path


def make_lowkey_photo(path: Path, w: int = 900, h: int = 700) -> Path:
    """로우키(저조도) 합성 사진 — 어두운 연속 그라데이션 + 부드러운 광원.

    어두운 화면이 지배적이라 mid_ratio가 낮고, 색도 거의 없어 기존
    color/tone 압력만으로는 놓치던 케이스. 넓은 톤 분포와 선화 획 부재가
    dark_photo 압력을 만들어 dense_photo로 잡혀야 한다.
    """
    im = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(im)
    for y in range(h):
        v = int(8 + 70 * (y / h))
        d.line([(0, y), (w, y)], fill=(v, max(0, v - 2), max(0, v - 4)))
    glow = Image.new("L", (w, h), 0)
    gd = ImageDraw.Draw(glow)
    gd.ellipse([w * 0.55, h * 0.15, w * 0.95, h * 0.75], fill=200)
    glow = glow.filter(ImageFilter.GaussianBlur(80))
    warm = Image.new("RGB", (w, h), (220, 190, 150))
    im = Image.composite(warm, im, glow).filter(ImageFilter.GaussianBlur(1.5))
    rnd = random.Random(11)
    px = im.load()
    for _ in range(40000):
        x, y = rnd.randrange(w), rnd.randrange(h)
        r, g, b = px[x, y]
        k = rnd.randrange(-8, 9)
        px[x, y] = (
            max(0, min(255, r + k)),
            max(0, min(255, g + k)),
            max(0, min(255, b + k)),
        )
    im.save(path)
    return path


def make_inverted_line_art(path: Path, w: int = 900, h: int = 700) -> Path:
    """어두운 바탕 + 밝은 선 — 반전 선화. 획 구조가 남아 선화여야 한다."""
    im = Image.new("RGB", (w, h), (15, 15, 15))
    d = ImageDraw.Draw(im)
    for i in range(60):
        d.line([(i * 15, 30), (400 + i * 6, h - 40)], fill=(235, 235, 230), width=2)
    for i in range(30):
        d.ellipse([(70 + i * 24, 80), (160 + i * 24, 200)], outline=(240, 240, 240), width=2)
    im.save(path)
    return path


def make_dense_mono_etching(path: Path, w: int = 900, h: int = 700) -> Path:
    """촘촘한 모노 해칭 — 중간 톤이 지배적이어도 획 구조라 선화여야 한다."""
    im = Image.new("RGB", (w, h), (235, 232, 222))
    d = ImageDraw.Draw(im)
    rnd = random.Random(13)
    for _ in range(9000):
        x, y = rnd.randrange(w), rnd.randrange(h)
        d.line([(x, y), (x + rnd.randrange(-18, 18), y + rnd.randrange(8, 35))], fill=(70, 68, 60), width=2)
    im.save(path)
    return path


class ArtworkClassifierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.line = make_line_art(cls.tmp / "line.png")
        cls.etching = make_etching(cls.tmp / "etching.png")
        cls.photo = make_dense_photo(cls.tmp / "photo.png")
        cls.mono_photo = make_mono_photo(cls.tmp / "mono_photo.png")
        cls.lowkey = make_lowkey_photo(cls.tmp / "lowkey.png")
        cls.inverted = make_inverted_line_art(cls.tmp / "inverted.png")
        cls.dense_etching = make_dense_mono_etching(cls.tmp / "dense_etching.png")

    def test_line_art_variants_classified_as_line_art(self):
        self.assertEqual(ac.classify_artwork_type(self.line), ac.LINE_ART)
        self.assertEqual(ac.classify_artwork_type(self.etching), ac.LINE_ART)

    def test_dense_photo_dimensions_classified_as_dense_photo(self):
        self.assertEqual(ac.classify_artwork_type(self.photo), ac.DENSE_PHOTO)
        self.assertEqual(ac.classify_artwork_type(self.mono_photo), ac.DENSE_PHOTO)

    def test_lowkey_continuous_tone_photo_classified_as_dense_photo(self):
        # 어두운 연속 색조(저조도) 사진 — mid_ratio만으로는 놓치던 케이스.
        detail = ac.classify_artwork_type_detail(self.lowkey)
        self.assertEqual(detail["artwork_type"], ac.DENSE_PHOTO)
        self.assertGreater(detail["signals"]["dark_photo_pressure"], 0.0)
        # 연속 색조이므로 선화 획 잔차는 거의 없어야 한다.
        self.assertLess(detail["metrics"]["stroke_residual"], 0.05)

    def test_dark_structured_artwork_stays_line_art(self):
        # 반전 선화·촘촘한 모노 해칭은 어둡거나 중간 톤이 많아도 획 구조가
        # 남으므로 선화로 남아야 한다(저조도 사진 압력에 눌리지 않음).
        self.assertEqual(ac.classify_artwork_type(self.inverted), ac.LINE_ART)
        self.assertEqual(ac.classify_artwork_type(self.dense_etching), ac.LINE_ART)
        for path in (self.inverted, self.dense_etching):
            detail = ac.classify_artwork_type_detail(path)
            self.assertEqual(detail["signals"]["dark_photo_pressure"], 0.0)

    def test_deterministic(self):
        first = ac.classify_artwork_type_detail(self.photo)
        second = ac.classify_artwork_type_detail(self.photo)
        self.assertEqual(first["artwork_type"], second["artwork_type"])
        self.assertEqual(first["dense_score"], second["dense_score"])

    def test_detail_scores_are_bounded_and_monotone(self):
        line = ac.classify_artwork_type_detail(self.line)
        photo = ac.classify_artwork_type_detail(self.photo)
        for detail in (line, photo):
            self.assertGreaterEqual(detail["dense_score"], 0.0)
            self.assertLessEqual(detail["dense_score"], 1.0)
            self.assertAlmostEqual(detail["dense_score"] + detail["line_score"], 1.0, places=4)
        self.assertLess(line["dense_score"], photo["dense_score"])

    def test_override_validation(self):
        self.assertIn("line_art", ac.VALID_TYPES)
        self.assertIn("dense_photo", ac.VALID_TYPES)

    def test_metrics_have_expected_keys(self):
        metrics = ac.image_material_metrics(self.photo)
        for key in ("mid_ratio", "chroma_mean", "ground_share", "stdev", "unique_colors", "stroke_residual", "tone_spread"):
            self.assertIn(key, metrics)

    def test_golden_plate_raster_stays_line_art(self):
        # 골든 선화 도판은 저조도 사진 압력 도입 후에도 선화로 남아야 한다.
        plate = Path(__file__).resolve().parent.parent / "test_data/golden/illustrations/plate-raster.jpg"
        if not plate.is_file():
            self.skipTest(f"골든 도판이 없습니다: {plate}")
        self.assertEqual(ac.classify_artwork_type(plate), ac.LINE_ART)


if __name__ == "__main__":
    unittest.main()
