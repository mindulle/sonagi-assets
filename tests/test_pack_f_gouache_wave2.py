"""Pack F 구아슈·파스텔·리소그래프 에디토리얼 일러스트 wave-2 (F01..F40) 스테이징 검증.

- `generated-approved/pack-f-gouache/`의 40개 RGB JPEG가 실제로 존재하고 Pillow로 열리며
  네이티브 치수(1024x1024 35장 + 1152x864 3장 + 1248x832 2장)·pre-commit 1024KiB 상한·
  SHA-256·바이트 크기가 레코드와 일치하는지 확인한다.
- `data/pack-f-gouache-wave2.jsonl` 40레코드가 §14 스키마와 generated-approved 가드를 통과하고
  `asset_tiers` 감사에서 A 40/40(artisan-production 40, draw-sketch 40)으로 판별되는지 고정한다.
- JSONL·요약 JSON·패키징 스크립트 어디에도 절대 호스트 경로가 새지 않았는지 검사한다.
- CI 환경(`/home/ubuntu/...` 부재)에서도 동작하는 임시 디렉터리 멱등성·재인코딩·가로 비율 보존 테스트를 수행한다.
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

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import asset_tiers, package_pack_f_gouache, vlm_meta_schema  # noqa: E402

MANIFEST = ROOT / "data" / "pack-f-gouache-wave2.jsonl"
SUMMARY = ROOT / "data" / "pack-f-gouache-wave2_summary.json"
PACK_DIR = ROOT / "generated-approved" / "pack-f-gouache"
PACKAGER_SCRIPT = ROOT / "scripts" / "package_pack_f_gouache.py"
STORAGE_PREFIX = "generated-approved/pack-f-gouache/"
EXPECTED_CODES = [f"F{idx:02d}" for idx in range(1, 41)]
EXPECTED_SUBCATS = {"editorial-person": 12, "landscape-riso": 14, "still-life": 14}
EXPECTED_LANDSCAPE_DIMS = {
    "F32": (1152, 864),
    "F34": (1152, 864),
    "F36": (1152, 864),
    "F38": (1248, 832),
    "F39": (1248, 832),
}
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


def _make_high_entropy_rgb(width: int, height: int, seed: int = 42) -> Image.Image:
    rng = random.Random(seed)
    raw = rng.randbytes(width * height * 3)
    return Image.frombytes("RGB", (width, height), raw)


class PackFGouacheWave2Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = asset_tiers.load_rules()
        self.overrides = asset_tiers.load_overrides()
        self.records = _load_manifest()
        self.summary = json.loads(SUMMARY.read_text(encoding="utf-8"))

    def test_manifest_has_exactly_40_done_codes_and_subcats(self) -> None:
        self.assertEqual(len(self.records), 40)
        self.assertEqual([record["code"] for record in self.records], EXPECTED_CODES)
        self.assertEqual(len({record["asset_id"] for record in self.records}), 40)
        self.assertEqual({record["source_pack"] for record in self.records}, {"pack-f-gouache"})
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
                self.assertEqual(record["source_pack"], "pack-f-gouache")
                self.assertEqual(record["storage_prefix"], STORAGE_PREFIX)
                self.assertEqual(record["storage_path"], record["files"]["jpg"])
                self.assertEqual(record["asset_id"], f"pack-f-gouache-{record['code']}")
                self.assertIsInstance(record["tags"], list)
                self.assertTrue(record["tags"])
                self.assertIsInstance(record["prompt"], str)
                self.assertTrue(record["prompt"].strip())
                self.assertEqual(record["tagging_meta"]["subcat"], record["subcat"])
                self.assertEqual(record["tagging_meta"]["pack"], "generated-approved")
                self.assertEqual(record["tagging_meta"]["source_pack"], "pack-f-gouache")
                self.assertEqual(record["tagging_meta"]["wave"], 2)
                self.assertEqual(record["tagging_meta"]["schema_version"], "roadmap-s14-v1")
                self.assertEqual(record["tagging_meta"]["media_format"], "jpeg")

    def test_asset_tier_and_schema_cli_report_40_of_40_tier_a(self) -> None:
        audit = asset_tiers.audit_jsonl(MANIFEST, self.rules, self.overrides)
        self.assertEqual(audit["total"], 40)
        self.assertEqual(audit["tiers"], {"A": 40, "B": 0, "X": 0})
        self.assertEqual(audit["surface_counts"], {"artisan-production": 40, "draw-sketch": 40})
        self.assertEqual(audit["overrides_applied"], 0)

        tier_proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "asset_tiers.py"), "--audit-jsonl", str(MANIFEST)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(tier_proc.returncode, 0, tier_proc.stdout + tier_proc.stderr)
        cli_audit = json.loads(tier_proc.stdout)
        self.assertEqual(cli_audit["total"], 40)
        self.assertEqual(cli_audit["tiers"], {"A": 40, "B": 0, "X": 0})

        schema_proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "vlm_meta_schema.py"), str(MANIFEST)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(schema_proc.returncode, 0, schema_proc.stdout + schema_proc.stderr)
        schema_report = json.loads(schema_proc.stdout)
        self.assertEqual(schema_report["total"], 40)
        self.assertEqual(schema_report["valid"], 40)
        self.assertIs(schema_report["all_valid"], True)

    def test_all_40_jpegs_exist_are_valid_rgb_and_match_dimensions_size_and_sha256(self) -> None:
        staged_names: set[str] = set()
        for record in self.records:
            code = record["code"]
            with self.subTest(code=code):
                rel = record["files"]["jpg"]
                posix = PurePosixPath(rel)
                self.assertFalse(posix.is_absolute())
                self.assertNotIn("..", posix.parts)
                self.assertEqual(posix.parts, ("generated-approved", "pack-f-gouache", f"{code}_{record['slug']}.jpg"))

                image_path = (ROOT / rel).resolve()
                self.assertEqual(image_path.parent, PACK_DIR)
                self.assertTrue(image_path.is_file())
                staged_names.add(image_path.name)

                size_bytes = image_path.stat().st_size
                self.assertLessEqual(size_bytes, MAX_PRECOMMIT_BYTES)

                with Image.open(image_path) as image:
                    image.verify()
                with Image.open(image_path) as image:
                    image.load()
                    self.assertEqual(image.format, "JPEG")
                    self.assertEqual(image.mode, "RGB")
                    width, height = image.size

                expected_dims = EXPECTED_LANDSCAPE_DIMS.get(code, (1024, 1024))
                self.assertEqual((width, height), expected_dims)
                expected_orientation = "landscape" if code in EXPECTED_LANDSCAPE_DIMS else "square"
                self.assertEqual(record["tagging_meta"]["orientation"], expected_orientation)

                self.assertEqual(record["dimensions"], {"width": width, "height": height})
                self.assertEqual(record["image_meta"]["format"], "JPEG")
                self.assertEqual(record["image_meta"]["mode"], "RGB")
                self.assertEqual(record["image_meta"]["width"], width)
                self.assertEqual(record["image_meta"]["height"], height)
                self.assertEqual(record["image_meta"]["bytes"], size_bytes)
                self.assertEqual(record["image_meta"]["sha256"], _sha256(image_path))

        actual_names = {path.name for path in PACK_DIR.iterdir() if path.is_file()}
        self.assertEqual(len(actual_names), 40)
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
        self.assertEqual(summary["pack"], "pack-f-gouache")
        self.assertEqual(summary["wave"], 2)
        self.assertEqual(summary["count"], 40)
        self.assertEqual(summary["storage_prefix"], STORAGE_PREFIX)
        self.assertEqual(summary["codes"], EXPECTED_CODES)
        self.assertEqual(summary["tier"], "A")
        self.assertIs(summary["owner_approved"], True)
        self.assertIs(summary["reusable"], True)
        self.assertIs(summary["client_specific"], False)
        self.assertEqual(summary["manifest"], "pack-f-gouache-wave2.jsonl")
        self.assertEqual(summary["validation"]["schema_total"], 40)
        self.assertEqual(summary["validation"]["schema_valid"], 40)
        self.assertIs(summary["validation"]["schema_all_valid"], True)
        self.assertEqual(summary["validation"]["generated_approved_guard_errors"], 0)
        self.assertEqual(summary["validation"]["tier_counts"], {"A": 40, "B": 0, "X": 0})
        self.assertEqual(summary["validation"]["surface_counts"], {"artisan-production": 40, "draw-sketch": 40})
        self.assertEqual(summary["summary"]["dimensions"], [[1024, 1024], [1152, 864], [1248, 832]])
        self.assertEqual(summary["summary"]["orientations"], {"landscape": 5, "square": 35})
        self.assertEqual(summary["summary"]["subcats"], EXPECTED_SUBCATS)
        self.assertIs(summary["summary"]["all_valid"], True)
        self.assertIs(summary["summary"]["all_rgb"], True)
        self.assertIs(summary["summary"]["all_within_precommit_limit"], True)
        self.assertLessEqual(summary["summary"]["jpg_bytes_max"], MAX_PRECOMMIT_BYTES)
        self.assertEqual(len(summary["jpg_sha256"]), 40)
        for record in self.records:
            filename = PurePosixPath(record["files"]["jpg"]).name
            self.assertEqual(summary["jpg_sha256"][filename], record["image_meta"]["sha256"])

    def test_packaging_script_is_idempotent_preserves_landscape_and_reencodes_oversize(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pack-f-test-") as tmp:
            tmp_root = Path(tmp)
            repo_root = tmp_root / "repo"
            source_root = tmp_root / "source" / "pack-f-gouache"
            source_root.mkdir(parents=True)

            # 1) 1024x1024 small JPEG: must preserve pixel- and byte-identical bytes.
            small_path = source_root / "F01_test_still_life.jpg"
            Image.new("RGB", (1024, 1024), (218, 206, 192)).save(small_path, format="JPEG", quality=85)
            small_raw_bytes = small_path.read_bytes()

            # 2) 1152x864 landscape JPEG under 1000KiB: must preserve native landscape dims & bytes.
            landscape_path = source_root / "F32_test_landscape.jpg"
            Image.new("RGB", (1152, 864), (175, 190, 202)).save(landscape_path, format="JPEG", quality=85)
            landscape_raw_bytes = landscape_path.read_bytes()

            # 3) >1000KiB noisy landscape JPEG: must trigger quality=92 optimize=True re-save and stay <=1024KiB.
            oversize_path = source_root / "F39_test_oversize.jpg"
            _make_high_entropy_rgb(1248, 832, seed=7).save(oversize_path, format="JPEG", quality=100, subsampling=0)
            self.assertGreater(oversize_path.stat().st_size, package_pack_f_gouache.RESAVE_THRESHOLD_BYTES)

            curriculum_items = [
                {
                    "code": "F01",
                    "pack": "pack-f-gouache",
                    "subcat": "still-life",
                    "slug": "test_still_life",
                    "rel_path": "pack-f-gouache/F01_test_still_life.jpg",
                    "storage_prefix": STORAGE_PREFIX,
                    "status": "done",
                    "tier": "A",
                    "reusable": True,
                    "owner_approved": True,
                    "client_specific": False,
                    "visual_verified": True,
                    "prompt": "Warm editorial gouache still life test prompt.",
                    "source_artifact": str(small_path),
                },
                {
                    "code": "F32",
                    "pack": "pack-f-gouache",
                    "subcat": "landscape-riso",
                    "slug": "test_landscape",
                    "rel_path": "pack-f-gouache/F32_test_landscape.jpg",
                    "storage_prefix": STORAGE_PREFIX,
                    "status": "done",
                    "tier": "A",
                    "reusable": True,
                    "owner_approved": True,
                    "client_specific": False,
                    "visual_verified": True,
                    "prompt": "Risograph landscape test prompt.",
                    "source_artifact": str(landscape_path),
                },
                {
                    "code": "F39",
                    "pack": "pack-f-gouache",
                    "subcat": "landscape-riso",
                    "slug": "test_oversize",
                    "rel_path": "pack-f-gouache/F39_test_oversize.jpg",
                    "storage_prefix": STORAGE_PREFIX,
                    "status": "done",
                    "tier": "A",
                    "reusable": True,
                    "owner_approved": True,
                    "client_specific": False,
                    "visual_verified": True,
                    "prompt": "Oversize risograph landscape test prompt.",
                    "source_artifact": str(oversize_path),
                },
            ]
            curriculum = tmp_root / "curriculum.json"
            curriculum.write_text(json.dumps({"items": curriculum_items}), encoding="utf-8")
            manifest = tmp_root / "out" / "pack-f-gouache-wave2.jsonl"
            summary = tmp_root / "out" / "pack-f-gouache-wave2_summary.json"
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
            self.assertEqual(first_report["staging"]["reencoded_codes"], ["F39"])

            first_manifest = manifest.read_bytes()
            first_summary = summary.read_bytes()
            self.assertNotIn(str(tmp_root), first_manifest.decode("utf-8"))
            self.assertNotIn(str(tmp_root), first_summary.decode("utf-8"))
            self.assertIsNone(HOST_PATH_PATTERN.search(first_manifest.decode("utf-8")))
            self.assertIsNone(HOST_PATH_PATTERN.search(first_summary.decode("utf-8")))

            staged_dir = repo_root / "generated-approved" / "pack-f-gouache"
            self.assertEqual((staged_dir / "F01_test_still_life.jpg").read_bytes(), small_raw_bytes)
            self.assertEqual((staged_dir / "F32_test_landscape.jpg").read_bytes(), landscape_raw_bytes)
            reencoded_path = staged_dir / "F39_test_oversize.jpg"
            self.assertLessEqual(reencoded_path.stat().st_size, MAX_PRECOMMIT_BYTES)
            with Image.open(reencoded_path) as image:
                self.assertEqual(image.size, (1248, 832))
                self.assertEqual(image.mode, "RGB")

            parsed = [json.loads(line) for line in first_manifest.decode("utf-8").splitlines() if line.strip()]
            orientations = {rec["code"]: rec["tagging_meta"]["orientation"] for rec in parsed}
            self.assertEqual(orientations, {"F01": "square", "F32": "landscape", "F39": "landscape"})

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
