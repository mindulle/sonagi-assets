"""Pack A 모노라인 wave-1 (A01..A26) 스테이징 검증.

- `generated-approved/pack-a-monoline/`의 26쌍 SVG/PNG가 실제로 존재하고
  SVG는 투명 배경·순검정 패스만, PNG는 순백 배경임을 확인한다.
- manifest 26레코드가 `asset_tiers` 가드와 §14 스키마를 통과하고 모두 `A`로
  판별되는지 고정한다.
"""

from __future__ import annotations

import hashlib
import json
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import asset_tiers, vlm_meta_schema  # noqa: E402

PACK_DIR = ROOT / "generated-approved" / "pack-a-monoline"
MANIFEST = PACK_DIR / "pack-a-monoline-wave1.jsonl"
SUMMARY = PACK_DIR / "pack-a-monoline-wave1_summary.json"
EXPECTED_CODES = [f"A{idx:02d}" for idx in range(1, 27)]


def _load_manifest() -> list[dict]:
    return [json.loads(line) for line in MANIFEST.read_text(encoding="utf-8").splitlines() if line.strip()]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class PackAMonolineWave1Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = asset_tiers.load_rules()
        self.overrides = asset_tiers.load_overrides()
        self.records = _load_manifest()

    def test_manifest_has_exactly_26_done_codes(self) -> None:
        self.assertEqual(len(self.records), 26)
        self.assertEqual([record["code"] for record in self.records], EXPECTED_CODES)
        self.assertEqual(len({record["asset_id"] for record in self.records}), 26)

    def test_every_record_passes_generated_approved_and_tier_a_guards(self) -> None:
        for record in self.records:
            with self.subTest(code=record["code"]):
                self.assertEqual(asset_tiers.validate_generated_approved_entry(record, self.rules, self.overrides), [])
                self.assertEqual(asset_tiers.resolve_tier(record, self.rules, self.overrides), "A")
                self.assertEqual(vlm_meta_schema.validate_record(record), [])
                self.assertIs(record["owner_approved"], True)
                self.assertIs(record["reusable"], True)
                self.assertIs(record["client_specific"], False)
                self.assertEqual(record["tier"], "A")
                self.assertEqual(record["license_scope"], "bundle")
                self.assertTrue(record["storage_prefix"].startswith("generated-approved/pack-a-monoline/"))

    def test_svg_png_pairs_exist_and_are_valid(self) -> None:
        for record in self.records:
            with self.subTest(code=record["code"]):
                svg_path = (ROOT / record["files"]["svg"]).resolve()
                png_path = (ROOT / record["files"]["png"]).resolve()
                self.assertEqual(svg_path.parent, PACK_DIR)
                self.assertEqual(png_path.parent, PACK_DIR)
                self.assertTrue(svg_path.is_file())
                self.assertTrue(png_path.is_file())

                svg_text = svg_path.read_text(encoding="utf-8")
                root = ET.fromstring(svg_text)
                self.assertTrue(root.tag.endswith("svg"))
                self.assertEqual(root.attrib.get("viewBox"), "0 0 1024 1024")
                paths = [el for el in root.iter() if el.tag.endswith("path")]
                self.assertGreaterEqual(len(paths), 1)
                self.assertLessEqual(len(paths), 1000)
                for path in paths:
                    self.assertGreaterEqual(len(path.attrib.get("d", "").strip()), 10)
                images = [el for el in root.iter() if el.tag.endswith("image")]
                rects = [el for el in root.iter() if el.tag.endswith("rect")]
                self.assertEqual(images, [])
                self.assertEqual(rects, [])
                fills = [el.attrib.get("fill", "").strip().lower() for el in root.iter() if el.attrib.get("fill")]
                self.assertNotIn("#ffffff", fills)
                self.assertNotIn("#fff", fills)
                self.assertNotIn("white", fills)
                self.assertIn("#000000", fills)
                self.assertGreaterEqual(svg_path.stat().st_size, 500)

                with Image.open(png_path) as image:
                    self.assertEqual(image.size, (1024, 1024))
                    self.assertEqual(image.mode, "RGB")
                    rgb = image.convert("RGB")
                    flat = getattr(rgb, "get_flattened_data", None)
                    pixels = list(flat()) if flat is not None else list(rgb.getdata())
                    white = sum(1 for pixel in pixels if pixel == (255, 255, 255)) / len(pixels)
                    self.assertGreaterEqual(white, 0.90)
                    for corner in ((0, 0), (1023, 0), (0, 1023), (1023, 1023)):
                        self.assertEqual(rgb.getpixel(corner), (255, 255, 255))

                self.assertEqual(record["conversion"]["svg_sha256"], _sha256(svg_path))
                self.assertEqual(record["conversion"]["png_sha256"], _sha256(png_path))

    def test_summary_matches_manifest_hashes(self) -> None:
        summary = json.loads(SUMMARY.read_text(encoding="utf-8"))
        self.assertEqual(summary["count"], 26)
        self.assertEqual(summary["tier"], "A")
        self.assertIs(summary["owner_approved"], True)
        self.assertIs(summary["reusable"], True)
        self.assertIs(summary["client_specific"], False)
        for record in self.records:
            stem = f"{record['code']}_{record['slug']}"
            self.assertEqual(summary["svg_sha256"][f"{stem}.svg"], record["conversion"]["svg_sha256"])
            self.assertEqual(summary["png_sha256"][f"{stem}.png"], record["conversion"]["png_sha256"])


if __name__ == "__main__":
    unittest.main()
