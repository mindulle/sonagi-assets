"""Pack D 손그림 두들 wave-2 (D01..D40) 스테이징 검증.

- `generated-approved/pack-d-doodle/`의 40쌍 SVG/PNG가 실제로 존재하고
  SVG는 viewBox 0 0 1024 1024·투명 배경·`#000000` 잉크 패스만, PNG는
  1024x1024 RGB·사방 순백 코너임을 확인한다.
- `data/pack-d-doodle-wave2.jsonl` 40레코드가 `asset_tiers` 가드와 §14 스키마를
  통과하고 감사에서 Tier A 40/40(artisan-production 40, draw-sketch 40)으로
  판별되는지 고정한다.
- JSONL·요약 JSON 어디에도 절대 호스트 경로가 새지 않았는지 검사한다.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import asset_tiers, vlm_meta_schema  # noqa: E402

MANIFEST = ROOT / "data" / "pack-d-doodle-wave2.jsonl"
SUMMARY = ROOT / "data" / "pack-d-doodle-wave2_summary.json"
PACK_DIR = ROOT / "generated-approved" / "pack-d-doodle"
EXPECTED_CODES = [f"D{idx:02d}" for idx in range(1, 41)]
EXPECTED_SUBCATS = {"character-scene": 12, "concept-metaphor": 14, "studio-object": 14}
HOST_PATH_PATTERN = re.compile(r"(?:/home/|/Users/|/root/|/tmp/|/var/|/mnt/|file://|[A-Za-z]:\\)")
WHITE_FILLS = {"#fff", "#ffffff", "white", "rgb(255,255,255)", "rgb(255, 255, 255)"}
STORAGE_PREFIX = "generated-approved/pack-d-doodle/"


def _load_manifest() -> list[dict]:
    return [json.loads(line) for line in MANIFEST.read_text(encoding="utf-8").splitlines() if line.strip()]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class PackDDoodleWave2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = asset_tiers.load_rules()
        self.overrides = asset_tiers.load_overrides()
        self.records = _load_manifest()
        self.summary = json.loads(SUMMARY.read_text(encoding="utf-8"))

    def test_manifest_has_exactly_40_done_codes(self) -> None:
        self.assertEqual(len(self.records), 40)
        self.assertEqual([record["code"] for record in self.records], EXPECTED_CODES)
        self.assertEqual(len({record["asset_id"] for record in self.records}), 40)
        self.assertEqual({record["source_pack"] for record in self.records}, {"pack-d-doodle"})
        subcats: dict[str, int] = {}
        for record in self.records:
            subcats[record["subcat"]] = subcats.get(record["subcat"], 0) + 1
        self.assertEqual(subcats, EXPECTED_SUBCATS)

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
                self.assertEqual(record["pack"], "generated-approved")
                self.assertEqual(record["storage_prefix"], STORAGE_PREFIX)
                self.assertEqual(record["asset_id"], f"pack-d-doodle-{record['code']}")
                self.assertEqual(record["tagging_meta"]["subcat"], record["subcat"])
                self.assertEqual(record["tagging_meta"]["source_pack"], "pack-d-doodle")
                self.assertEqual(record["tagging_meta"]["wave"], 2)
                self.assertEqual(record["tagging_meta"]["schema_version"], "roadmap-s14-v1")
                self.assertEqual(record["tagging_meta"]["method"], "deterministic-doodle-vectorize")
                self.assertEqual(record["tagging_meta"]["vector_backend"], "potrace")
                self.assertEqual(record["tagging_meta"]["cleanup"], "white_background_contrast")
                self.assertEqual(record["tagging_meta"]["white_point"], 215)
                self.assertEqual(record["tagging_meta"]["black_point"], 30)
                self.assertEqual(record["tagging_meta"]["potrace_threshold"], 160)
                self.assertEqual(record["tagging_meta"]["ink"], "#000000")
                self.assertEqual(record["tagging_meta"]["svg_background"], "transparent")
                self.assertEqual(record["conversion"]["dimensions"], {"width": 1024, "height": 1024})
                self.assertEqual(record["conversion"]["svg_viewBox"], "0 0 1024 1024")
                for kind, suffix in (("svg", ".svg"), ("png", ".png")):
                    rel = PurePosixPath(record["files"][kind])
                    self.assertFalse(rel.is_absolute())
                    self.assertNotIn("..", rel.parts)
                    self.assertEqual(rel.parts, ("generated-approved", "pack-d-doodle", f"{record['code']}_{record['slug']}{suffix}"))

    def test_asset_tier_audit_reports_40_of_40_tier_a_on_both_surfaces(self) -> None:
        audit = asset_tiers.audit_jsonl(MANIFEST, self.rules, self.overrides)
        self.assertEqual(audit["total"], 40)
        self.assertEqual(audit["tiers"], {"A": 40, "B": 0, "X": 0})
        self.assertEqual(audit["surface_counts"], {"artisan-production": 40, "draw-sketch": 40})
        self.assertEqual(audit["overrides_applied"], 0)
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "asset_tiers.py"), "--audit-jsonl", str(MANIFEST)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        cli_audit = json.loads(proc.stdout)
        self.assertEqual(cli_audit["total"], 40)
        self.assertEqual(cli_audit["tiers"], {"A": 40, "B": 0, "X": 0})
        self.assertEqual(cli_audit["surface_counts"], {"artisan-production": 40, "draw-sketch": 40})

    def test_vlm_meta_schema_validates_40_of_40(self) -> None:
        result = vlm_meta_schema.validate_jsonl_file(MANIFEST)
        self.assertEqual(result["total"], 40)
        self.assertEqual(result["valid"], 40)
        self.assertEqual(result["invalid"], [])
        self.assertIs(result["all_valid"], True)

    def test_all_40_svgs_have_1024_viewbox_black_ink_and_transparent_background(self) -> None:
        for record in self.records:
            with self.subTest(code=record["code"]):
                svg_path = (ROOT / record["files"]["svg"]).resolve()
                self.assertEqual(svg_path.parent, PACK_DIR)
                self.assertTrue(svg_path.is_file())
                svg_text = svg_path.read_text(encoding="utf-8")
                root = ET.fromstring(svg_text)
                self.assertTrue(root.tag.endswith("svg"))
                self.assertEqual(root.attrib.get("viewBox"), "0 0 1024 1024")
                self.assertEqual(root.attrib.get("width"), "1024")
                self.assertEqual(root.attrib.get("height"), "1024")

                paths = [el for el in root.iter() if el.tag.endswith("path")]
                self.assertGreaterEqual(len(paths), 1)
                self.assertLessEqual(len(paths), 1000)
                for path in paths:
                    d = path.attrib.get("d", "").strip()
                    self.assertGreaterEqual(len(d), 10)
                    self.assertTrue(d.startswith("M") or d.startswith("m"))

                images = [el for el in root.iter() if el.tag.endswith("image")]
                rects = [el for el in root.iter() if el.tag.endswith("rect")]
                self.assertEqual(images, [])
                self.assertEqual(rects, [])
                fills = [el.attrib.get("fill", "").strip().lower() for el in root.iter() if el.attrib.get("fill")]
                white_fills = [fill for fill in fills if fill in WHITE_FILLS]
                self.assertEqual(white_fills, [])
                self.assertIn("#000000", fills)
                self.assertGreaterEqual(svg_path.stat().st_size, 500)
                self.assertEqual(record["conversion"]["svg_sha256"], _sha256(svg_path))

    def test_all_40_pngs_are_1024_rgb_with_pure_white_corners(self) -> None:
        for record in self.records:
            with self.subTest(code=record["code"]):
                png_path = (ROOT / record["files"]["png"]).resolve()
                self.assertEqual(png_path.parent, PACK_DIR)
                self.assertTrue(png_path.is_file())
                with Image.open(png_path) as image:
                    self.assertEqual(image.format, "PNG")
                    self.assertEqual(image.size, (1024, 1024))
                    self.assertEqual(image.mode, "RGB")
                    rgb = image.convert("RGB")
                    flat = getattr(rgb, "get_flattened_data", None)
                    pixels = list(flat()) if flat is not None else list(rgb.getdata())
                    white = sum(1 for pixel in pixels if pixel == (255, 255, 255)) / len(pixels)
                    self.assertGreaterEqual(white, 0.90)
                    for corner in ((0, 0), (1023, 0), (0, 1023), (1023, 1023)):
                        self.assertEqual(rgb.getpixel(corner), (255, 255, 255))
                self.assertEqual(record["conversion"]["png_sha256"], _sha256(png_path))
                self.assertEqual(record["conversion"]["png_bytes"], png_path.stat().st_size)

    def test_staged_directory_contains_exactly_80_assets_no_extras(self) -> None:
        expected = set()
        for record in self.records:
            expected.add(PurePosixPath(record["files"]["svg"]).name)
            expected.add(PurePosixPath(record["files"]["png"]).name)
        self.assertEqual(len(expected), 80)
        actual = {path.name for path in PACK_DIR.iterdir() if path.is_file()}
        self.assertEqual(len(actual), 80)
        self.assertEqual(actual, expected)

    def test_zero_host_path_leaks_in_manifest_summary_and_records(self) -> None:
        for path in (MANIFEST, SUMMARY):
            with self.subTest(path=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertIsNone(HOST_PATH_PATTERN.search(text), f"host path leak in {path.name}")
                self.assertNotIn("/home/", text)
        for record in self.records:
            serialized = json.dumps(record, ensure_ascii=False)
            self.assertIsNone(HOST_PATH_PATTERN.search(serialized))
            for value in (record["files"]["svg"], record["files"]["png"], record["storage_prefix"]):
                self.assertFalse(PurePosixPath(value).is_absolute())
                self.assertIsNone(HOST_PATH_PATTERN.search(value))
        self.assertEqual(self.summary["proof_sheet"], "pack_d_svg_ALL_40_sheet.png")
        self.assertEqual(self.summary["conversion_report"], "conversion_report.json")

    def test_summary_matches_manifest_hashes_and_validation(self) -> None:
        summary = self.summary
        self.assertEqual(summary["pack"], "pack-d-doodle")
        self.assertEqual(summary["wave"], 2)
        self.assertEqual(summary["count"], 40)
        self.assertEqual(summary["codes"], EXPECTED_CODES)
        self.assertEqual(summary["tier"], "A")
        self.assertIs(summary["owner_approved"], True)
        self.assertIs(summary["reusable"], True)
        self.assertIs(summary["client_specific"], False)
        self.assertEqual(summary["manifest"], "pack-d-doodle-wave2.jsonl")
        self.assertEqual(summary["validation"]["schema_total"], 40)
        self.assertEqual(summary["validation"]["schema_valid"], 40)
        self.assertIs(summary["validation"]["schema_all_valid"], True)
        self.assertEqual(summary["validation"]["generated_approved_guard_errors"], 0)
        self.assertEqual(summary["validation"]["tier_counts"], {"A": 40, "B": 0, "X": 0})
        self.assertEqual(summary["validation"]["surface_counts"], {"artisan-production": 40, "draw-sketch": 40})
        self.assertEqual(summary["summary"]["dimensions"], [[1024, 1024]])
        self.assertIs(summary["summary"]["all_valid"], True)
        self.assertIs(summary["summary"]["all_corners_pure_white"], True)
        self.assertIs(summary["summary"]["all_svg_transparent_background"], True)
        self.assertEqual(summary["summary"]["path_count_min"], 1)
        self.assertEqual(summary["summary"]["path_count_max"], 1)
        self.assertEqual(summary["summary"]["path_count_total"], 40)
        self.assertEqual(summary["summary"]["subcats"], EXPECTED_SUBCATS)
        for record in self.records:
            stem = f"{record['code']}_{record['slug']}"
            self.assertEqual(summary["svg_sha256"][f"{stem}.svg"], record["conversion"]["svg_sha256"])
            self.assertEqual(summary["png_sha256"][f"{stem}.png"], record["conversion"]["png_sha256"])

    def test_conversion_script_is_idempotent_and_copy_safe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pack-d-test-") as tmp:
            tmp_root = Path(tmp)
            repo_root = tmp_root / "repo"
            source_root = tmp_root / "source"
            source_root.mkdir(parents=True)
            curriculum_items = []
            for code, subcat, slug in (
                ("D01", "character-scene", "test_person"),
                ("D02", "concept-metaphor", "test_concept"),
            ):
                image = Image.new("RGB", (1024, 1024), (255, 255, 255))
                draw = ImageDraw.Draw(image)
                draw.rectangle([362, 362, 662, 662], outline=(0, 0, 0), width=12)
                draw.line([362, 512, 662, 512], fill=(0, 0, 0), width=12)
                draw.ellipse([432, 432, 592, 592], outline=(0, 0, 0), width=10)
                draw.line([512, 390, 512, 634], fill=(0, 0, 0), width=10)
                image.save(source_root / f"{code}_{slug}.jpg", format="JPEG", quality=90)
                curriculum_items.append(
                    {
                        "code": code,
                        "pack": "pack-d-doodle",
                        "subcat": subcat,
                        "slug": slug,
                        "rel_path": f"pack-d-doodle/{code}_{slug}.jpg",
                        "storage_prefix": STORAGE_PREFIX,
                        "status": "done",
                        "tier": "A",
                        "reusable": True,
                        "owner_approved": True,
                        "client_specific": False,
                        "prompt": f"test prompt for {code}",
                    }
                )
            curriculum = tmp_root / "curriculum.json"
            curriculum.write_text(json.dumps({"items": curriculum_items}), encoding="utf-8")
            fake_bin = tmp_root / "bin"
            fake_bin.mkdir()
            fake_potrace = fake_bin / "potrace"
            fake_d = " ".join(
                f"M{3600 + idx * 200} {3600 + idx * 200} L{3800 + idx * 200} {3600 + idx * 200} "
                f"L{3800 + idx * 200} {3800 + idx * 200} L{3600 + idx * 200} {3800 + idx * 200} Z"
                for idx in range(7)
            )
            fake_potrace.write_text(
                "#!/bin/sh\n"
                'out=""\n'
                'prev=""\n'
                'for arg in "$@"; do\n'
                '  if [ "$prev" = "-o" ]; then out="$arg"; fi\n'
                '  prev="$arg"\n'
                "done\n"
                "cat > \"$out\" <<'SVG'\n"
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">\n'
                '<g transform="translate(0,1024) scale(0.1,-0.1)">\n'
                f'<path d="{fake_d}"/>\n'
                "</g>\n"
                "</svg>\n"
                "SVG\n",
                encoding="utf-8",
            )
            fake_potrace.chmod(0o755)
            fake_inkscape = fake_bin / "inkscape"
            fake_inkscape.write_text(
                f"#!{sys.executable}\n"
                "import sys\n"
                "from PIL import Image\n"
                'out = next(arg.split("=", 1)[1] for arg in sys.argv if arg.startswith("--export-filename="))\n'
                'Image.new("RGB", (304, 304), (255, 255, 255)).save(out)\n',
                encoding="utf-8",
            )
            fake_inkscape.chmod(0o755)
            env = {**os.environ, "PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"}
            out_dir = tmp_root / "out"
            stage_dir = repo_root / "generated-approved" / "pack-d-doodle"
            manifest = out_dir / "pack-d-doodle-wave2.jsonl"
            summary = out_dir / "pack-d-doodle-wave2_summary.json"
            report = out_dir / "conversion_report.json"
            sheet = out_dir / "pack_d_svg_ALL_40_sheet.png"
            cmd = [
                sys.executable,
                str(ROOT / "scripts" / "convert_doodle_pack.py"),
                "--curriculum",
                str(curriculum),
                "--source-dir",
                str(source_root),
                "--out-dir",
                str(out_dir),
                "--stage-dir",
                str(stage_dir),
                "--report",
                str(report),
                "--sheet",
                str(sheet),
                "--manifest",
                str(manifest),
                "--summary",
                str(summary),
                "--sheet-columns",
                "8",
            ]
            first = subprocess.run(cmd, capture_output=True, text=True, check=False, env=env)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            tracked_names = (
                "D01_test_person.png",
                "D01_test_person.svg",
                "D02_test_concept.png",
                "D02_test_concept.svg",
            )
            first_bytes = {name: (out_dir / name).read_bytes() for name in tracked_names}
            first_bytes["report"] = report.read_bytes()
            first_bytes["sheet"] = sheet.read_bytes()
            first_bytes["manifest"] = manifest.read_bytes()
            first_bytes["summary"] = summary.read_bytes()
            self.assertNotIn(str(tmp_root), manifest.read_text(encoding="utf-8"))
            self.assertNotIn(str(tmp_root), summary.read_text(encoding="utf-8"))
            self.assertIsNone(HOST_PATH_PATTERN.search(manifest.read_text(encoding="utf-8")))
            self.assertIsNone(HOST_PATH_PATTERN.search(summary.read_text(encoding="utf-8")))
            records = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(records), 2)
            self.assertEqual({path.name for path in stage_dir.iterdir()}, set(tracked_names))

            second = subprocess.run(cmd, capture_output=True, text=True, check=False, env=env)
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            second_result = json.loads(second.stdout)
            self.assertEqual(second_result["staging"]["copied"], 0)
            self.assertEqual(second_result["staging"]["reused"], 4)
            for name in tracked_names:
                self.assertEqual((out_dir / name).read_bytes(), first_bytes[name])
            self.assertEqual(report.read_bytes(), first_bytes["report"])
            self.assertEqual(sheet.read_bytes(), first_bytes["sheet"])
            self.assertEqual(manifest.read_bytes(), first_bytes["manifest"])
            self.assertEqual(summary.read_bytes(), first_bytes["summary"])


if __name__ == "__main__":
    unittest.main()
