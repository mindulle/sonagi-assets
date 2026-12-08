"""`import_image_pack.py` 생성 자산 provenance 강제 — 격리된 /tmp SQLite.

Batch 2A(Asset & Contract Guards). 고정하는 것:

- `origin=generated`는 `preset`·`checkpoint`·`control_type`·`seed`(+`lora`/
  `ai_disclosure`)가 없으면 **등록 전에** 멈춘다(반쯤 등록되지 않는다).
- 채우면 `annotation.provenance`에 계보가 남는다.
- `origin=generated`가 아니면 provenance가 없어도 지금처럼 통과한다(하위 호환).
- meta JSON의 `provenance`가 CLI 기본값을 이긴다.

프로덕션 DB(`/srv/sonagi-assets/asset_hub.db`)는 절대 건드리지 않는다.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "import_image_pack.py"

GEN_PROVENANCE = (
    "--preset",
    "b2b-tech-object",
    "--checkpoint",
    "ZavyChromaXL v8.0",
    "--control-type",
    "depth",
    "--seed",
    "424242",
)


def make_image(path: Path) -> Path:
    im = Image.new("RGB", (320, 240), (240, 236, 228))
    for x in range(0, 320, 8):
        for y in range(240):
            im.putpixel((x, y), (30, 28, 24))
    im.save(path)
    return path


def make_schema(db: Path) -> None:
    conn = sqlite3.connect(db)
    conn.execute(
        """CREATE TABLE items
           (id TEXT PRIMARY KEY, name TEXT, ext TEXT, tags TEXT, annotation TEXT,
            url TEXT, created_at TEXT, thumbnail_path TEXT, original_path TEXT)"""
    )
    conn.commit()
    conn.close()


def base_cmd(db: Path, library: Path, src: Path, *extra: str) -> list[str]:
    return [
        sys.executable,
        str(SCRIPT),
        "--db",
        str(db),
        "--library-root",
        str(library),
        "--src",
        str(src),
        "--set",
        "testpack",
        "--license",
        "generated",
        "--provider",
        "local",
        "--url",
        "https://example.test/pack",
        "--style",
        "etching",
        "--palette",
        "mono",
        "--apply",
        *extra,
    ]


def run(cmd) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


def fetch(db: Path) -> dict:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = {row["name"]: row for row in conn.execute("select name, tags, annotation from items")}
    conn.close()
    return rows


class GeneratedProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "hub.db"
        make_schema(self.db)
        self.library = self.tmp / "lib"
        self.src = self.tmp / "src"
        self.src.mkdir(parents=True)
        make_image(self.src / "plate.png")

    def test_generated_without_provenance_fails_before_writing(self):
        done = run(base_cmd(self.db, self.library, self.src, "--origin", "generated"))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("provenance", done.stderr)
        # 등록 전에 멈춘다 — 빈 DB, 반쯤 복사된 라이브러리 없음.
        self.assertEqual(fetch(self.db), {})
        self.assertFalse((self.library / "Design.library" / "images").exists())

    def test_generated_with_provenance_records_annotation(self):
        done = run(base_cmd(self.db, self.library, self.src, "--origin", "generated", *GEN_PROVENANCE))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        rows = fetch(self.db)
        annotation = json.loads(rows["plate"]["annotation"])
        provenance = annotation["provenance"]
        self.assertEqual(provenance["origin"], "generated")
        self.assertEqual(provenance["preset"], "b2b-tech-object")
        self.assertEqual(provenance["checkpoint"], "ZavyChromaXL v8.0")
        self.assertEqual(provenance["control_type"], "depth")
        self.assertEqual(provenance["seed"], "424242")
        self.assertEqual(provenance["lora"], "none")
        self.assertTrue(provenance["ai_disclosure"])

    def test_missing_single_field_names_it(self):
        args = [a for a in GEN_PROVENANCE]
        seed_at = args.index("--seed")
        del args[seed_at : seed_at + 2]
        done = run(base_cmd(self.db, self.library, self.src, "--origin", "generated", *args))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("seed", done.stderr)
        self.assertEqual(fetch(self.db), {})

    def test_empty_string_field_counts_as_missing(self):
        args = list(GEN_PROVENANCE)
        args[args.index("--preset") + 1] = ""
        done = run(base_cmd(self.db, self.library, self.src, "--origin", "generated", *args))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("preset", done.stderr)

    def test_meta_provenance_overrides_cli(self):
        meta = self.tmp / "meta.json"
        meta.write_text(
            json.dumps(
                {
                    "plate": {
                        "provenance": {
                            "preset": "care-interior",
                            "checkpoint": "FLUX.1-dev",
                            "control_type": "canny",
                            "lora": "editorial-bw",
                            "seed": "7",
                            "ai_disclosure": "AI 보조 · 사내 검수 완료",
                        }
                    }
                }
            )
        )
        done = run(base_cmd(self.db, self.library, self.src, "--origin", "generated", "--meta-json", str(meta), *GEN_PROVENANCE))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        provenance = json.loads(fetch(self.db)["plate"]["annotation"])["provenance"]
        self.assertEqual(provenance["preset"], "care-interior")
        self.assertEqual(provenance["lora"], "editorial-bw")
        self.assertEqual(provenance["ai_disclosure"], "AI 보조 · 사내 검수 완료")

    def test_meta_fills_missing_cli_fields(self):
        meta = self.tmp / "meta.json"
        meta.write_text(json.dumps({"plate": {"provenance": {"seed": "99"}}}))
        done = run(
            base_cmd(
                self.db,
                self.library,
                self.src,
                "--origin",
                "generated",
                "--meta-json",
                str(meta),
                "--preset",
                "d2c-product-studio",
                "--checkpoint",
                "ZavyChromaXL v8.0",
                "--control-type",
                "tile",
            )
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(fetch(self.db)["plate"]["annotation"])["provenance"]["seed"], "99")

    def test_non_generated_origin_stays_backward_compatible(self):
        db = self.tmp / "plain.db"
        make_schema(db)
        done = run(base_cmd(db, self.library, self.src, "--origin", "public-domain"))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        annotation = json.loads(fetch(db)["plate"]["annotation"])
        self.assertNotIn("provenance", annotation)
        self.assertNotIn("generator", annotation)


class ProvenanceHelpersTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import import_image_pack  # noqa: PLC0415

        self.module = import_image_pack

    def test_missing_provenance_ignores_non_generated(self):
        self.assertEqual(self.module.missing_provenance({}, "open-source"), [])

    def test_missing_provenance_lists_blank_fields(self):
        blank = self.module.missing_provenance({"origin": "generated", "preset": "x"}, "generated")
        self.assertIn("checkpoint", blank)
        self.assertNotIn("preset", blank)

    def test_default_disclosure_present(self):
        self.assertTrue(self.module.AI_DISCLOSURE_DEFAULT)


if __name__ == "__main__":
    unittest.main()
