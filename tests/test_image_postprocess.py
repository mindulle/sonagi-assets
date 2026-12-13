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

    def test_no_square_tile_seams(self):
        """이전 64px 타일 확대 방식은 13×8px 사각 블록 이음매를 만들었다.

        평탄한 회색 바탕에 그레인을 얹은 뒤 잔차(밝기 - 128)의 가로·세로
        자기상관을 재서, 짧은 지연에서도 주기 상관이 솟지 않는지 확인한다.
        이전 방식은 lag 2에서 이미 ≈0.9의 상관을 보였다.
        """
        width, height = 240, 160
        flat = Image.new("RGB", (width, height), (128, 128, 128))
        out = pp.paper_grain(flat, strength=0.12, seed=7).convert("L")
        px = pp._pixels(out)

        def correlation(lag, axis):
            n = 0
            sum_a = sum_b = sum_ab = sum_aa = sum_bb = 0
            if axis == "x":
                coords = ((y * width + x, y * width + x + lag) for y in range(height) for x in range(width - lag))
            else:
                coords = ((y * width + x, (y + lag) * width + x) for y in range(height - lag) for x in range(width))
            for i, j in coords:
                a = px[i] - 128
                b = px[j] - 128
                n += 1
                sum_a += a
                sum_b += b
                sum_ab += a * b
                sum_aa += a * a
                sum_bb += b * b
            mean_a = sum_a / n
            mean_b = sum_b / n
            cov = sum_ab / n - mean_a * mean_b
            var_a = sum_aa / n - mean_a * mean_a
            var_b = sum_bb / n - mean_b * mean_b
            if var_a <= 0 or var_b <= 0:
                return 0.0
            return cov / (var_a**0.5 * var_b**0.5)

        # 이전 타일 방식은 13×8px 블록 때문에 짧은 지연에서 상관이 ≈0.9였다.
        for lag in (2, 4, 8, 13, 16, 32):
            self.assertLess(
                abs(correlation(lag, "x")),
                0.4,
                f"가로 lag={lag} 자기상관이 너무 큽니다(타일 이음매 의심)",
            )
        for lag in (2, 4, 8, 13, 16, 32):
            self.assertLess(
                abs(correlation(lag, "y")),
                0.4,
                f"세로 lag={lag} 자기상관이 너무 큽니다(타일 이음매 의심)",
            )

    def test_no_block_boundary_discontinuity(self):
        """32px 블록 경계에서 평균 밝기가 계단처럼 튀지 않는지 확인한다."""
        width, height = 256, 128
        flat = Image.new("RGB", (width, height), (128, 128, 128))
        out = pp.paper_grain(flat, strength=0.12, seed=7).convert("L")
        px = pp._pixels(out)

        # 세로 32px 블록별 평균이 전역 평균에서 크게 벗어나지 않아야 한다.
        block = 32
        means = []
        for by in range(0, height, block):
            acc = 0
            count = 0
            for y in range(by, min(by + block, height)):
                for x in range(width):
                    acc += px[y * width + x]
                    count += 1
            means.append(acc / count)
        spread = max(means) - min(means)
        self.assertLess(spread, 2.0, f"블록 평균 편차가 큽니다: {spread:.2f}")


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


class ToneMatchTests(unittest.TestCase):
    def test_deterministic(self):
        image = gradient_image()
        a = pp.tone_match(image, palette="mds-core-light")
        b = pp.tone_match(image, palette="mds-core-light")
        self.assertEqual(fingerprint(a), fingerprint(b))

    def test_does_not_mutate_input(self):
        image = gradient_image()
        before = fingerprint(image)
        pp.tone_match(image, palette="mds-core-light")
        self.assertEqual(fingerprint(image), before)

    def test_mds_core_light_remaps_endpoints_and_desaturates(self):
        # Pure white -> near #fbfbfa (251, 251, 250); pure black -> lifted toward #18181b (24, 24, 27)
        white = Image.new("RGB", (32, 32), (255, 255, 255))
        black = Image.new("RGB", (32, 32), (0, 0, 0))
        vivid = Image.new("RGB", (32, 32), (255, 20, 20))

        w_out = pp.tone_match(white, palette="mds-core-light", strength=1.0, warmth=0.0, accent_tint=0.0)
        b_out = pp.tone_match(black, palette="mds-core-light", strength=1.0, warmth=0.0, accent_tint=0.0)
        v_out = pp.tone_match(vivid, palette="mds-core-light")

        self.assertEqual(w_out.getpixel((0, 0)), (251, 251, 250))
        self.assertEqual(b_out.getpixel((0, 0)), (24, 24, 27))

        # Vivid red should have lower chroma after tone-match saturation=0.88
        r, g, b = v_out.getpixel((0, 0))
        self.assertLess(max(r, g, b) - min(r, g, b), 235)

    def test_cli_tone_match_with_overrides(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "in.png")
            dst = os.path.join(tmp, "out.png")
            gradient_image(64, 48).save(src)
            rc = pp.main(
                [
                    src,
                    "--out",
                    dst,
                    "--op",
                    "tone-match",
                    "--palette",
                    "mds-core-light",
                    "--paper",
                    "#fbfbfa",
                    "--ink",
                    "#18181b",
                    "--accent",
                    "#9e5a03",
                    "--saturation",
                    "0.88",
                    "--warmth",
                    "0.05",
                ]
            )
            self.assertEqual(rc, 0)
            out_img = Image.open(dst)
            self.assertEqual(out_img.size, (64, 48))

    def test_rejects_invalid_params(self):
        img = gradient_image(32, 32)
        with self.assertRaises(ValueError):
            pp.tone_match(img, palette="unknown-palette")
        with self.assertRaises(ValueError):
            pp.tone_match(img, saturation=-0.1)
        with self.assertRaises(ValueError):
            pp.tone_match(img, warmth=2.0)
        with self.assertRaises(ValueError):
            pp.tone_match(img, paper="not-a-hex")


if __name__ == "__main__":
    unittest.main()
