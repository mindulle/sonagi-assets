import hashlib
import os
import sys
import unittest

from PIL import Image, ImageDraw

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import image_postprocess as pp  # noqa: E402


def fingerprint(image):
    """픽셀+모드+크기를 하나의 해시로 — 결정론 비교용."""
    return hashlib.sha256(f"{image.mode}:{image.size}:".encode() + image.tobytes()).hexdigest()


def gradient_image(width=320, height=180):
    """좌→우 밝기 그라디언트 RGB 이미지."""
    image = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(image)
    for x in range(width):
        shade = int(255 * x / max(1, width - 1))
        draw.line([(x, 0), (x, height)], fill=(shade, shade, shade))
    return image


def focal_image(width=400, height=300):
    """(0.5, 0.5)에 흰 사각 '피사체', 나머지는 어두운 배경."""
    image = Image.new("RGB", (width, height), (12, 12, 12))
    draw = ImageDraw.Draw(image)
    draw.rectangle([width * 0.44, height * 0.44, width * 0.56, height * 0.56], fill=(255, 255, 255))
    return image


class PaperGrainTests(unittest.TestCase):
    def test_deterministic_same_seed(self):
        image = gradient_image()
        a = pp.paper_grain(image, strength=0.08, seed=7)
        b = pp.paper_grain(image, strength=0.08, seed=7)
        self.assertEqual(fingerprint(a), fingerprint(b))

    def test_different_seed_changes_pixels(self):
        image = gradient_image()
        a = pp.paper_grain(image, strength=0.12, seed=1)
        b = pp.paper_grain(image, strength=0.12, seed=2)
        self.assertNotEqual(fingerprint(a), fingerprint(b))

    def test_zero_strength_is_identity_and_keeps_size(self):
        image = gradient_image()
        out = pp.paper_grain(image, strength=0.0)
        self.assertEqual(out.size, image.size)
        self.assertEqual(fingerprint(out), fingerprint(image.convert("RGB")))

    def test_does_not_mutate_input(self):
        image = gradient_image()
        before = fingerprint(image)
        pp.paper_grain(image, strength=0.1)
        self.assertEqual(fingerprint(image), before)

    def test_rejects_out_of_range_strength(self):
        with self.assertRaises(ValueError):
            pp.paper_grain(gradient_image(), strength=1.5)


class PaletteQuantizeTests(unittest.TestCase):
    def test_deterministic(self):
        image = gradient_image()
        a = pp.palette_quantize(image, colors=4)
        b = pp.palette_quantize(image, colors=4)
        self.assertEqual(fingerprint(a), fingerprint(b))

    def test_limits_colors_and_keeps_dimensions(self):
        image = gradient_image()
        out = pp.palette_quantize(image, colors=4)
        self.assertEqual(out.size, image.size)
        colors = out.getcolors(maxcolors=1 << 20)
        self.assertIsNotNone(colors)
        self.assertLessEqual(len(colors), 4)

    def test_rejects_invalid_color_count(self):
        with self.assertRaises(ValueError):
            pp.palette_quantize(gradient_image(), colors=1)


class ContrastScrimTests(unittest.TestCase):
    def test_deterministic(self):
        image = gradient_image()
        a = pp.contrast_scrim(image, color=(0, 0, 0), alpha=0.6, direction="bottom")
        b = pp.contrast_scrim(image, color=(0, 0, 0), alpha=0.6, direction="bottom")
        self.assertEqual(fingerprint(a), fingerprint(b))

    def test_boost_contrast_between_top_and_bottom(self):
        # 밝고 균일한 이미지에 진한 하단 스크림을 얹으면 아래가 확실히 어두워진다.
        image = Image.new("RGB", (200, 200), (200, 200, 200))
        out = pp.contrast_scrim(image, color=(0, 0, 0), alpha=0.85, direction="bottom", extent=1.0)
        top = out.crop((0, 0, 200, 20)).convert("L")
        bottom = out.crop((0, 180, 200, 200)).convert("L")
        top_mean = sum(pp._pixels(top)) / (200 * 20)
        bottom_mean = sum(pp._pixels(bottom)) / (200 * 20)
        self.assertLess(bottom_mean, top_mean)
        self.assertGreater(top_mean - bottom_mean, 60)

    def test_zero_alpha_is_identity(self):
        image = gradient_image()
        out = pp.contrast_scrim(image, alpha=0.0)
        self.assertEqual(fingerprint(out), fingerprint(image.convert("RGB")))

    def test_rejects_bad_direction(self):
        with self.assertRaises(ValueError):
            pp.contrast_scrim(gradient_image(), direction="diagonal")


class SmartCropTests(unittest.TestCase):
    def test_deterministic(self):
        image = focal_image(400, 300)
        a = pp.smart_crop(image, aspect=(1, 1), focal=(0.5, 0.5))
        b = pp.smart_crop(image, aspect=(1, 1), focal=(0.5, 0.5))
        self.assertEqual(fingerprint(a), fingerprint(b))

    def test_target_aspect_matches_request(self):
        image = focal_image(400, 300)
        out = pp.smart_crop(image, aspect=(16, 9))
        self.assertEqual(out.size, (400, 225))  # 높이를 줄여 16:9
        self.assertAlmostEqual(out.width / out.height, 16 / 9, places=2)

    def test_focal_crop_preserves_subject(self):
        image = focal_image(400, 300)
        out = pp.smart_crop(image, aspect=(1, 1), focal=(0.5, 0.5))
        # 크롭 중심이 흰 사각형을 담아야 한다.
        center = out.getpixel((out.width // 2, out.height // 2))
        self.assertGreater(sum(center) / 3, 200)

    def test_focal_offcenter_moves_window(self):
        image = focal_image(400, 300)
        left = pp.smart_crop(image, aspect=(1, 1), focal=(0.2, 0.5))
        right = pp.smart_crop(image, aspect=(1, 1), focal=(0.8, 0.5))
        self.assertNotEqual(fingerprint(left), fingerprint(right))

    def test_crop_never_exceeds_bounds(self):
        image = focal_image(400, 300)
        for focal in [(0.0, 0.0), (1.0, 1.0), (0.5, 0.0), (1.0, 0.5)]:
            out = pp.smart_crop(image, aspect=(4, 3), focal=focal)
            self.assertEqual(out.size, (400, 300))
        out = pp.smart_crop(image, aspect=(16, 9), focal=(1.0, 1.0))
        self.assertEqual(out.size, (400, 225))

    def test_saliency_crop_deterministic(self):
        image = focal_image(400, 300)
        a = pp.smart_crop(image, aspect=(4, 3), mode="saliency")
        b = pp.smart_crop(image, aspect=(4, 3), mode="saliency")
        self.assertEqual(fingerprint(a), fingerprint(b))
        self.assertEqual(a.size, (400, 300))


if __name__ == "__main__":
    unittest.main()
