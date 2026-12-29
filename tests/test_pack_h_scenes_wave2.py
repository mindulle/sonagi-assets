"""Pack H 따뜻한 스토리북·로파이 회화풍 실내·거리·자연 장면 일러스트 wave-2 (H01..H35) 스테이징 검증.

- `generated-approved/pack-h-scenes/`의 35개 RGB JPEG가 실제로 존재하고 Pillow로 열리며
  1024x1024 해상도·1000KiB 재인코딩 상한(및 pre-commit 1024KiB 상한)·SHA-256·바이트 크기가 레코드와 일치하는지 확인한다.
- `data/pack-h-scenes-wave2.jsonl` 35레코드가 §14 스키마와 generated-approved 가드를 통과하고
  `asset_tiers` 감사에서 A 35/35(artisan-production 35, draw-sketch 35)으로 판별되는지 고정한다.
- 서브카테고리 분포(interior-cozy 12, street-village 12, nature-landscape 11)와
  단순 인물 포함 수(figure_count=12, unmanned_count=23)를 검증한다.
- JSONL·요약 JSON·패키징 스크립트 어디에도 절대 호스트 경로가 새지 않았는지 검사한다.
- CI 환경(`/home/ubuntu/...` 부재)에서도 동작하는 임시 디렉터리 멱등성·재인코딩 테스트를 수행한다.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath

from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import asset_tiers, package_pack_h_scenes, vlm_meta_schema  # noqa: E402

MANIFEST = ROOT / "data" / "pack-h-scenes-wave2.jsonl"
SUMMARY = ROOT / "data" / "pack-h-scenes-wave2_summary.json"
PACK_DIR = ROOT / "generated-approved" / "pack-h-scenes"
PACKAGER_SCRIPT = ROOT / "scripts" / "package_pack_h_scenes.py"
STORAGE_PREFIX = "generated-approved/pack-h-scenes/"
EXPECTED_CODES = [f"H{idx:02d}" for idx in range(1, 36)]
EXPECTED_SUBCATS = {"interior-cozy": 12, "nature-landscape": 11, "street-village": 12}
EXPECTED_FIGURE_COUNT = 12
EXPECTED_UNMANNED_COUNT = 23
EXPECTED_DIMS = (1024, 1024)
RESAVE_THRESHOLD_BYTES = 1000 * 1024
MAX_PRECOMMIT_BYTES = 1024 * 1024
HOST_PATH_PATTERN = re.compile(r"(?:/home/|/Users/|/root/|/tmp/|/var/|/mnt/|file://|[A-Za-z]:\\)")


def _load_manifest() -> list[dict]:
    return [json.loads(line) for line in MANIFEST.read_text(encoding="utf-8").splitlines() if line.strip()]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _make_textured_oversize_rgb(width: int, height: int, seed: int = 42) -> Image.Image:
    """quality=100 subsampling=0에서는 1000KiB를 넘지만 quality=92/90에서는 1000KiB 이하로 압축되는 회화풍 텍스처 이미지."""
    rng = random.Random(seed)
    raw = rng.randbytes(width * height * 3)
    img = Image.frombytes("RGB", (width, height), raw)
    return img.filter(ImageFilter.GaussianBlur(radius=1.1))


class PackHScenesWave2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = asset_tiers.load_rules()
        self.overrides = asset_tiers.load_overrides()
        self.records = _load_manifest()
        self.summary = json.loads(SUMMARY.read_text(encoding="utf-8"))

    def test_manifest_has_exactly_35_done_codes_subcats_and_figure_counts(self) -> None:
        self.assertEqual(len(self.records), 35)
        self.assertEqual([record["code"] for record in self.records], EXPECTED_CODES)
        self.assertEqual(len({record["asset_id"] for record in self.records}), 35)
        self.assertEqual({record["source_pack"] for record in self.records}, {"pack-h-scenes"})
        subcats: dict[str, int] = {}
        figure_count = 0
        for record in self.records:
            subcats[record["subcat"]] = subcats.get(record["subcat"], 0) + 1
            if record["has_simple_figure"]:
                figure_count += 1
        self.assertEqual(subcats, EXPECTED_SUBCATS)
        self.assertEqual(figure_count, EXPECTED_FIGURE_COUNT)
        self.assertEqual(len(self.records) - figure_count, EXPECTED_UNMANNED_COUNT)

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
                self.assertEqual(record["source_pack"], "pack-h-scenes")
                self.assertEqual(record["storage_prefix"], STORAGE_PREFIX)
                self.assertEqual(record["storage_path"], record["files"]["jpg"])
                self.assertEqual(record["asset_id"], f"pack-h-scenes-{record['code']}")
                self.assertIsInstance(record["has_simple_figure"], bool)
                self.assertIsInstance(record["tags"], list)
                self.assertTrue(record["tags"])
                expected_figure_tag = "simple-figure" if record["has_simple_figure"] else "unmanned"
                self.assertIn(expected_figure_tag, record["tags"])
                self.assertIsInstance(record["prompt"], str)
                self.assertTrue(record["prompt"].strip())
                self.assertEqual(record["tagging_meta"]["subcat"], record["subcat"])
                self.assertEqual(record["tagging_meta"]["has_simple_figure"], record["has_simple_figure"])
                self.assertEqual(record["tagging_meta"]["pack"], "generated-approved")
                self.assertEqual(record["tagging_meta"]["source_pack"], "pack-h-scenes")
                self.assertEqual(record["tagging_meta"]["wave"], 2)
                self.assertEqual(record["tagging_meta"]["schema_version"], "roadmap-s14-v1")
                self.assertEqual(record["tagging_meta"]["media_format"], "jpeg")

    def test_asset_tier_and_schema_cli_report_35_of_35_tier_a(self) -> None:
        audit = asset_tiers.audit_jsonl(MANIFEST, self.rules, self.overrides)
        self.assertEqual(audit["total"], 35)
        self.assertEqual(audit["tiers"], {"A": 35, "B": 0, "X": 0})
        self.assertEqual(audit["surface_counts"], {"artisan-production": 35, "draw-sketch": 35})
        self.assertEqual(audit["overrides_applied"], 0)

        tier_proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "asset_tiers.py"), "--audit-jsonl", str(MANIFEST)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(tier_proc.returncode, 0, tier_proc.stdout + tier_proc.stderr)
        cli_audit = json.loads(tier_proc.stdout)
        self.assertEqual(cli_audit["total"], 35)
        self.assertEqual(cli_audit["tiers"], {"A": 35, "B": 0, "X": 0})

        schema_proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "vlm_meta_schema.py"), str(MANIFEST)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(schema_proc.returncode, 0, schema_proc.stdout + schema_proc.stderr)
        schema_report = json.loads(schema_proc.stdout)
        self.assertEqual(schema_report["total"], 35)
        self.assertEqual(schema_report["valid"], 35)
        self.assertIs(schema_report["all_valid"], True)

    def test_all_35_jpegs_exist_are_valid_rgb_1024x1024_and_match_size_and_sha256(self) -> None:
        staged_names: set[str] = set()
        for record in self.records:
            code = record["code"]
            with self.subTest(code=code):
                rel = record["files"]["jpg"]
                posix = PurePosixPath(rel)
                self.assertFalse(posix.is_absolute())
                self.assertNotIn("..", posix.parts)
                self.assertEqual(posix.parts, ("generated-approved", "pack-h-scenes", f"{code}_{record['slug']}.jpg"))

                image_path = (ROOT / rel).resolve()
                self.assertEqual(image_path.parent, PACK_DIR)
                self.assertTrue(image_path.is_file())
                staged_names.add(image_path.name)

                size_bytes = image_path.stat().st_size
                self.assertLessEqual(size_bytes, RESAVE_THRESHOLD_BYTES)
                self.assertLessEqual(size_bytes, MAX_PRECOMMIT_BYTES)

                with Image.open(image_path) as image:
                    image.verify()
                with Image.open(image_path) as image:
                    image.load()
                    self.assertEqual(image.format, "JPEG")
                    self.assertEqual(image.mode, "RGB")
                    width, height = image.size

                self.assertEqual((width, height), EXPECTED_DIMS)
                self.assertEqual(record["tagging_meta"]["orientation"], "square")

                self.assertEqual(record["dimensions"], {"width": width, "height": height})
                self.assertEqual(record["image_meta"]["format"], "JPEG")
                self.assertEqual(record["image_meta"]["mode"], "RGB")
                self.assertEqual(record["image_meta"]["width"], width)
                self.assertEqual(record["image_meta"]["height"], height)
                self.assertEqual(record["image_meta"]["bytes"], size_bytes)
                self.assertEqual(record["image_meta"]["sha256"], _sha256(image_path))

        actual_names = {path.name for path in PACK_DIR.iterdir() if path.is_file()}
        self.assertEqual(len(actual_names), 35)
        self.assertEqual(actual_names, staged_names)

    def test_no_absolute_host_paths_leak_into_tracked_artifacts_or_script(self) -> None:
        for path in (MANIFEST, SUMMARY, PACKAGER_SCRIPT):
            with self.subTest(path=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertIsNone(HOST_PATH_PATTERN.search(text), f"host path leak in {path.name}")
                self.assertNotIn("/home/", text)
        for record in self.records:
            for value in (record["files"]["jpg"], record["storage_path"], record["storage_prefix"]):
                self.assertFalse(PurePosixPath(value).is_absolute())
                self.assertIsNone(HOST_PATH_PATTERN.search(value))

    def test_summary_matches_manifest_hashes_and_validation(self) -> None:
        summary = self.summary
        self.assertEqual(summary["pack"], "pack-h-scenes")
        self.assertEqual(summary["wave"], 2)
        self.assertEqual(summary["count"], 35)
        self.assertEqual(summary["storage_prefix"], STORAGE_PREFIX)
        self.assertEqual(summary["codes"], EXPECTED_CODES)
        self.assertEqual(summary["tier"], "A")
        self.assertIs(summary["owner_approved"], True)
        self.assertIs(summary["reusable"], True)
        self.assertIs(summary["client_specific"], False)
        self.assertEqual(summary["manifest"], "pack-h-scenes-wave2.jsonl")
        self.assertEqual(summary["validation"]["schema_total"], 35)
        self.assertEqual(summary["validation"]["schema_valid"], 35)
        self.assertIs(summary["validation"]["schema_all_valid"], True)
        self.assertEqual(summary["validation"]["generated_approved_guard_errors"], 0)
        self.assertEqual(summary["validation"]["tier_counts"], {"A": 35, "B": 0, "X": 0})
        self.assertEqual(summary["validation"]["surface_counts"], {"artisan-production": 35, "draw-sketch": 35})
        self.assertEqual(summary["summary"]["dimensions"], [[1024, 1024]])
        self.assertEqual(summary["summary"]["orientations"], {"square": 35})
        self.assertEqual(summary["summary"]["subcats"], EXPECTED_SUBCATS)
        self.assertEqual(summary["summary"]["figure_count"], EXPECTED_FIGURE_COUNT)
        self.assertEqual(summary["summary"]["unmanned_count"], EXPECTED_UNMANNED_COUNT)
        self.assertIs(summary["summary"]["all_valid"], True)
        self.assertIs(summary["summary"]["all_rgb"], True)
        self.assertIs(summary["summary"]["all_within_precommit_limit"], True)
        self.assertIs(summary["summary"]["all_within_resave_threshold"], True)
        self.assertLessEqual(summary["summary"]["jpg_bytes_max"], RESAVE_THRESHOLD_BYTES)
        self.assertLessEqual(summary["summary"]["jpg_bytes_max"], MAX_PRECOMMIT_BYTES)
        self.assertEqual(len(summary["jpg_sha256"]), 35)
        for record in self.records:
            filename = PurePosixPath(record["files"]["jpg"]).name
            self.assertEqual(summary["jpg_sha256"][filename], record["image_meta"]["sha256"])

    def test_packaging_script_is_idempotent_and_reencodes_oversize_in_tmp_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pack-h-test-") as tmp:
            tmp_root = Path(tmp)
            repo_root = tmp_root / "repo"
            source_root = tmp_root / "source" / "pack-h-scenes"
            source_root.mkdir(parents=True)

            # 1) 1024x1024 small JPEG: must preserve pixel- and byte-identical bytes.
            small_path = source_root / "H01_test_interior.jpg"
            Image.new("RGB", (1024, 1024), (242, 228, 208)).save(small_path, format="JPEG", quality=90)
            small_raw_bytes = small_path.read_bytes()

            # 2) 1024x1024 street-village JPEG under 1000KiB with figure: byte-identical preservation.
            street_path = source_root / "H02_test_street.jpg"
            Image.new("RGB", (1024, 1024), (82, 92, 128)).save(street_path, format="JPEG", quality=90)
            street_raw_bytes = street_path.read_bytes()

            # 3) >1000KiB high-detail 1024x1024 JPEG: must re-save at quality=92 (or 90) optimize=True and stay <=1000KiB.
            oversize_path = source_root / "H25_test_nature_oversize.jpg"
            _make_textured_oversize_rgb(1024, 1024, seed=11).save(oversize_path, format="JPEG", quality=100, subsampling=0)
            self.assertGreater(oversize_path.stat().st_size, package_pack_h_scenes.RESAVE_THRESHOLD_BYTES)

            curriculum_items = [
                {
                    "code": "H01",
                    "pack": "pack-h-scenes",
                    "subcat": "interior-cozy",
                    "slug": "test_interior",
                    "has_simple_figure": False,
                    "rel_path": "pack-h-scenes/H01_test_interior.jpg",
                    "storage_prefix": STORAGE_PREFIX,
                    "status": "done",
                    "tier": "A",
                    "reusable": True,
                    "owner_approved": True,
                    "client_specific": False,
                    "visual_verified": True,
                    "prompt": "Warm painterly storybook interior desk beside a sunlit wooden window.",
                    "source_artifact": str(small_path),
                },
                {
                    "code": "H02",
                    "pack": "pack-h-scenes",
                    "subcat": "street-village",
                    "slug": "test_street",
                    "has_simple_figure": True,
                    "rel_path": "pack-h-scenes/H02_test_street.jpg",
                    "storage_prefix": STORAGE_PREFIX,
                    "status": "done",
                    "tier": "A",
                    "reusable": True,
                    "owner_approved": True,
                    "client_specific": False,
                    "visual_verified": True,
                    "prompt": "Warm painterly twilight bookshop alley with a tiny distant back-view silhouette.",
                    "source_artifact": str(street_path),
                },
                {
                    "code": "H25",
                    "pack": "pack-h-scenes",
                    "subcat": "nature-landscape",
                    "slug": "test_nature_oversize",
                    "has_simple_figure": False,
                    "rel_path": "pack-h-scenes/H25_test_nature_oversize.jpg",
                    "storage_prefix": STORAGE_PREFIX,
                    "status": "done",
                    "tier": "A",
                    "reusable": True,
                    "owner_approved": True,
                    "client_specific": False,
                    "visual_verified": True,
                    "prompt": "Warm painterly sunlit golden meadow hills under cumulus clouds.",
                    "source_artifact": str(oversize_path),
                },
            ]
            curriculum = tmp_root / "curriculum.json"
            curriculum.write_text(json.dumps({"items": curriculum_items}), encoding="utf-8")
            manifest = tmp_root / "out" / "pack-h-scenes-wave2.jsonl"
            summary = tmp_root / "out" / "pack-h-scenes-wave2_summary.json"
            cmd = [
                sys.executable,
                str(PACKAGER_SCRIPT),
                "--curriculum",
                str(curriculum),
                "--repo-root",
                str(repo_root),
                "--manifest",
                str(manifest),
                "--summary",
                str(summary),
            ]
            first = subprocess.run(cmd, capture_output=True, text=True, check=False)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            first_report = json.loads(first.stdout)
            self.assertEqual(first_report["staging"]["copied"], 2)
            self.assertEqual(first_report["staging"]["reencoded"], 1)
            self.assertEqual(first_report["staging"]["reencoded_codes"], ["H25"])

            first_manifest = manifest.read_bytes()
            first_summary = summary.read_bytes()
            self.assertNotIn(str(tmp_root), first_manifest.decode("utf-8"))
            self.assertNotIn(str(tmp_root), first_summary.decode("utf-8"))
            self.assertIsNone(HOST_PATH_PATTERN.search(first_manifest.decode("utf-8")))
            self.assertIsNone(HOST_PATH_PATTERN.search(first_summary.decode("utf-8")))

            staged_dir = repo_root / "generated-approved" / "pack-h-scenes"
            self.assertEqual((staged_dir / "H01_test_interior.jpg").read_bytes(), small_raw_bytes)
            self.assertEqual((staged_dir / "H02_test_street.jpg").read_bytes(), street_raw_bytes)
            reencoded_path = staged_dir / "H25_test_nature_oversize.jpg"
            self.assertLessEqual(reencoded_path.stat().st_size, RESAVE_THRESHOLD_BYTES)
            with Image.open(reencoded_path) as image:
                self.assertEqual(image.size, (1024, 1024))
                self.assertEqual(image.mode, "RGB")

            parsed = [json.loads(line) for line in first_manifest.decode("utf-8").splitlines() if line.strip()]
            orientations = {rec["code"]: rec["tagging_meta"]["orientation"] for rec in parsed}
            self.assertEqual(orientations, {"H01": "square", "H02": "square", "H25": "square"})
            parsed_summary = json.loads(first_summary.decode("utf-8"))
            self.assertEqual(parsed_summary["summary"]["figure_count"], 1)
            self.assertEqual(parsed_summary["summary"]["unmanned_count"], 2)

            second = subprocess.run(cmd, capture_output=True, text=True, check=False)
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            second_report = json.loads(second.stdout)
            self.assertEqual(second_report["staging"]["copied"], 0)
            self.assertEqual(second_report["staging"]["reencoded"], 0)
            self.assertEqual(second_report["staging"]["reused"], 3)
            self.assertEqual(manifest.read_bytes(), first_manifest)
            self.assertEqual(summary.read_bytes(), first_summary)


if __name__ == "__main__":
    unittest.main()
