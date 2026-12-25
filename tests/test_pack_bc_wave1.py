"""Pack B 포디움 45컷 + Pack C 조형 오브제 40컷 = 85개 wave-1 스테이징 검증.

- `generated-approved/pack-b-podiums/` 45개와 `generated-approved/pack-c-objects/` 40개
  JPEG가 실제로 존재하고 Pillow로 열리며 RGB·1024px 이상·SHA-256·치수가 레코드와 일치하는지 확인한다.
- `data/pack-bc-wave1.jsonl` 85레코드가 §14 스키마와 generated-approved 가드를 통과하고
  `asset_tiers` 감사에서 A 85개(artisan-production 85, draw-sketch 85)로 판별되는지 고정한다.
- JSONL·요약 JSON 어디에도 절대 호스트 경로가 새지 않았는지 검사한다.
"""

from __future__ import annotations

import hashlib
import json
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

from scripts import asset_tiers, vlm_meta_schema  # noqa: E402

MANIFEST = ROOT / "data" / "pack-bc-wave1.jsonl"
SUMMARY = ROOT / "data" / "pack-bc-wave1_summary.json"
PACK_DIRS = {
    "pack-b-podiums": ROOT / "generated-approved" / "pack-b-podiums",
    "pack-c-objects": ROOT / "generated-approved" / "pack-c-objects",
}
EXPECTED_CODES = [f"B{idx:02d}" for idx in range(1, 46)] + [f"C{idx:02d}" for idx in range(1, 41)]
HOST_PATH_PATTERN = re.compile(r"(?:/home/|/Users/|/root/|/tmp/|/var/|/mnt/|file://|[A-Za-z]:\\)")
PACK_PREFIXES = {
    "pack-b-podiums": "generated-approved/pack-b-podiums/",
    "pack-c-objects": "generated-approved/pack-c-objects/",
}


def _load_manifest() -> list[dict]:
    return [json.loads(line) for line in MANIFEST.read_text(encoding="utf-8").splitlines() if line.strip()]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class PackBCWave1Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = asset_tiers.load_rules()
        self.overrides = asset_tiers.load_overrides()
        self.records = _load_manifest()
        self.summary = json.loads(SUMMARY.read_text(encoding="utf-8"))

    def test_manifest_has_exactly_85_done_codes(self) -> None:
        self.assertEqual(len(self.records), 85)
        self.assertEqual([record["code"] for record in self.records], EXPECTED_CODES)
        self.assertEqual(len({record["asset_id"] for record in self.records}), 85)
        pack_counts = {pack: sum(1 for record in self.records if record["source_pack"] == pack) for pack in PACK_DIRS}
        self.assertEqual(pack_counts, {"pack-b-podiums": 45, "pack-c-objects": 40})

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
                self.assertEqual(record["storage_prefix"], PACK_PREFIXES[record["source_pack"]])
                self.assertEqual(record["tagging_meta"]["subcat"], record["subcat"])
                self.assertEqual(record["tagging_meta"]["source_pack"], record["source_pack"])

    def test_asset_tier_audit_reports_85_of_85_tier_a_on_both_surfaces(self) -> None:
        audit = asset_tiers.audit_jsonl(MANIFEST, self.rules, self.overrides)
        self.assertEqual(audit["total"], 85)
        self.assertEqual(audit["tiers"], {"A": 85, "B": 0, "X": 0})
        self.assertEqual(audit["surface_counts"], {"artisan-production": 85, "draw-sketch": 85})
        self.assertEqual(audit["overrides_applied"], 0)

    def test_all_85_jpegs_exist_are_valid_and_match_dimensions_and_sha256(self) -> None:
        staged_names: dict[str, set[str]] = {pack: set() for pack in PACK_DIRS}
        for record in self.records:
            with self.subTest(code=record["code"]):
                rel = record["files"]["jpg"]
                posix = PurePosixPath(rel)
                self.assertFalse(posix.is_absolute())
                self.assertNotIn("..", posix.parts)
                self.assertEqual(len(posix.parts), 3)
                self.assertEqual(posix.parts[:2], ("generated-approved", record["source_pack"]))
                image_path = (ROOT / rel).resolve()
                self.assertEqual(image_path.parent, PACK_DIRS[record["source_pack"]])
                self.assertTrue(image_path.is_file())
                self.assertTrue(image_path.name.startswith(f"{record['code']}_{record['slug']}.jpg"))
                staged_names[record["source_pack"]].add(image_path.name)

                with Image.open(image_path) as image:
                    image.verify()
                with Image.open(image_path) as image:
                    image.load()
                    self.assertEqual(image.format, "JPEG")
                    self.assertEqual(image.mode, "RGB")
                    width, height = image.size
                self.assertGreaterEqual(width, 1024)
                self.assertGreaterEqual(height, 1024)
                self.assertEqual(record["dimensions"], {"width": width, "height": height})
                self.assertEqual(record["image_meta"]["width"], width)
                self.assertEqual(record["image_meta"]["height"], height)
                self.assertEqual(record["image_meta"]["mode"], "RGB")
                self.assertEqual(record["image_meta"]["bytes"], image_path.stat().st_size)
                self.assertEqual(record["image_meta"]["sha256"], _sha256(image_path))

        for pack, directory in PACK_DIRS.items():
            with self.subTest(pack=pack):
                actual = {path.name for path in directory.iterdir() if path.is_file()}
                self.assertEqual(len(actual), 45 if pack == "pack-b-podiums" else 40)
                self.assertEqual(actual, staged_names[pack])

    def test_no_absolute_host_paths_leak_into_tracked_manifest_or_summary(self) -> None:
        for path in (MANIFEST, SUMMARY):
            with self.subTest(path=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertIsNone(HOST_PATH_PATTERN.search(text), f"host path leak in {path.name}")
                self.assertNotIn("/home/", text)
        for record in self.records:
            for value in (record["files"]["jpg"], record["storage_prefix"]):
                self.assertFalse(PurePosixPath(value).is_absolute())
                self.assertIsNone(HOST_PATH_PATTERN.search(value))

    def test_summary_matches_manifest_hashes_and_validation(self) -> None:
        summary = self.summary
        self.assertEqual(summary["count"], 85)
        self.assertEqual(summary["packs"]["pack-b-podiums"]["count"], 45)
        self.assertEqual(summary["packs"]["pack-c-objects"]["count"], 40)
        self.assertEqual(summary["codes"], EXPECTED_CODES)
        self.assertEqual(summary["tier"], "A")
        self.assertIs(summary["owner_approved"], True)
        self.assertIs(summary["reusable"], True)
        self.assertIs(summary["client_specific"], False)
        self.assertEqual(summary["manifest"], "pack-bc-wave1.jsonl")
        self.assertEqual(summary["validation"]["schema_total"], 85)
        self.assertEqual(summary["validation"]["schema_valid"], 85)
        self.assertIs(summary["validation"]["schema_all_valid"], True)
        self.assertEqual(summary["validation"]["generated_approved_guard_errors"], 0)
        self.assertEqual(summary["validation"]["tier_counts"], {"A": 85, "B": 0, "X": 0})
        self.assertEqual(summary["validation"]["surface_counts"], {"artisan-production": 85, "draw-sketch": 85})
        self.assertEqual(summary["summary"]["dimensions"], [[1024, 1024]])
        self.assertIs(summary["summary"]["all_valid"], True)
        self.assertIs(summary["summary"]["all_rgb"], True)
        self.assertEqual(summary["summary"]["subcats"]["beauty-wellness"], 13)
        self.assertEqual(summary["summary"]["subcats"]["frosted-glass"], 16)
        for record in self.records:
            filename = PurePosixPath(record["files"]["jpg"]).name
            self.assertEqual(summary["jpg_sha256"][filename], record["image_meta"]["sha256"])

    def test_packaging_script_is_idempotent_and_copy_safe(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pack-bc-test-") as tmp:
            tmp_root = Path(tmp)
            repo_root = tmp_root / "repo"
            source_root = tmp_root / "source"
            curriculum_items = []
            for pack, code, subcat, slug in (
                ("pack-b-podiums", "B01", "beauty-wellness", "test_podium"),
                ("pack-c-objects", "C01", "ceramic-stone", "test_object"),
            ):
                src_dir = source_root / pack
                src_dir.mkdir(parents=True)
                image = Image.new("RGB", (1024, 1024), (210, 205, 198))
                image.save(src_dir / f"{code}_{slug}.jpg", format="JPEG", quality=85)
                curriculum_items.append(
                    {
                        "code": code,
                        "pack": pack,
                        "subcat": subcat,
                        "slug": slug,
                        "rel_path": f"{pack}/{code}_{slug}.jpg",
                        "storage_prefix": f"generated-approved/{pack}/",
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
            manifest = tmp_root / "out" / "pack-bc-wave1.jsonl"
            summary = tmp_root / "out" / "pack-bc-wave1_summary.json"
            cmd = [
                sys.executable,
                str(ROOT / "scripts" / "package_wave1_bc.py"),
                "--curriculum",
                str(curriculum),
                "--source-root",
                str(source_root),
                "--repo-root",
                str(repo_root),
                "--manifest",
                str(manifest),
                "--summary",
                str(summary),
            ]
            first = subprocess.run(cmd, capture_output=True, text=True, check=False)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            first_manifest = manifest.read_bytes()
            first_summary = summary.read_bytes()
            self.assertNotIn(str(tmp_root), first_manifest.decode("utf-8"))
            self.assertNotIn(str(tmp_root), first_summary.decode("utf-8"))
            second = subprocess.run(cmd, capture_output=True, text=True, check=False)
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            self.assertEqual(manifest.read_bytes(), first_manifest)
            self.assertEqual(summary.read_bytes(), first_summary)
            self.assertIn('"reused": 2', second.stdout)
            for pack in PACK_DIRS:
                self.assertTrue((repo_root / "generated-approved" / pack).is_dir())


if __name__ == "__main__":
    unittest.main()
