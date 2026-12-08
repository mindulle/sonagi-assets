"""`import_image_pack.py`의 artwork_type 태깅 — 격리된 /tmp SQLite에서만 검증.

프로덕션 DB(`/srv/sonagi-assets/asset_hub.db` 등)는 절대 건드리지 않는다.
각 테스트는 임시 디렉터리에 스키마를 만들고 스크립트를 CLI로 실행한다.
"""

from __future__ import annotations

import json
import math
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "import_image_pack.py"


def make_line_art(path: Path) -> Path:
    im = Image.new("RGB", (640, 480), (250, 249, 244))
    d = ImageDraw.Draw(im)
    for i in range(40):
        d.line([(i * 14, 20), (300 + i * 6, 460)], fill=(20, 18, 14), width=2)
    im.save(path)
    return path


def make_dense_photo(path: Path) -> Path:
    w, h = 640, 480
    im = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(im)
    for y in range(h):
        t = y / h
        d.line([(0, y), (w, y)], fill=(int(40 + 180 * t), int(90 + 60 * math.sin(t * 3)), int(160 - 100 * t)))
    d.ellipse([120, 90, 420, 380], fill=(190, 120, 80))
    im = im.filter(ImageFilter.GaussianBlur(2))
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


def run_import(db: Path, library: Path, src: Path, *extra: str) -> dict:
    cmd = [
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
        "cc0",
        "--provider",
        "local",
        "--url",
        "https://example.test/pack",
        "--style",
        "etching",
        "--palette",
        "mono",
        "--origin",
        "open-source",
        "--apply",
        *extra,
    ]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0:
        raise AssertionError(f"import failed: {done.stdout}\n{done.stderr}")
    # 마지막 JSON 줄이 요약이다(백업 경고 등이 앞에 올 수 있다).
    payload = None
    for line in reversed(done.stdout.strip().splitlines()):
        try:
            payload = json.loads(line)
            break
        except json.JSONDecodeError:
            continue
    return payload or {}


def fetch(db: Path):
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = list(conn.execute("select name, tags, annotation, url from items order by name"))
    conn.close()
    return rows


class ImportImagePackArtworkTypeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.db = self.tmp / "hub.db"
        make_schema(self.db)
        self.library = self.tmp / "lib"
        self.src = self.tmp / "src"
        self.src.mkdir(parents=True)
        make_line_art(self.src / "etching-plate.png")
        make_dense_photo(self.src / "photo-sky.png")

    def test_classifier_tags_line_art_and_dense_photo(self):
        summary = run_import(self.db, self.library, self.src)
        self.assertEqual(summary["created"], 2)
        self.assertEqual(summary["artwork_types"]["etching-plate"], "line_art")
        self.assertEqual(summary["artwork_types"]["photo-sky"], "dense_photo")

        rows = {row["name"]: row for row in fetch(self.db)}
        line_tags = json.loads(rows["etching-plate"]["tags"])
        photo_tags = json.loads(rows["photo-sky"]["tags"])
        self.assertIn("artwork_type:line_art", line_tags)
        self.assertIn("artwork_type:dense_photo", photo_tags)

        line_ann = json.loads(rows["etching-plate"]["annotation"])
        self.assertEqual(line_ann["artwork_type"], "line_art")
        self.assertEqual(line_ann["artwork_type_source"], "classifier")
        self.assertIn("material", line_ann)
        self.assertIn("dense_score", line_ann["material"])

    def test_cli_override_forces_type(self):
        summary = run_import(self.db, self.library, self.src, "--artwork-type", "dense_photo")
        self.assertEqual(summary["artwork_types"]["etching-plate"], "dense_photo")
        rows = {row["name"]: row for row in fetch(self.db)}
        for row in rows.values():
            tags = json.loads(row["tags"])
            self.assertIn("artwork_type:dense_photo", tags)
            self.assertNotIn("artwork_type:line_art", tags)
            annotation = json.loads(row["annotation"])
            self.assertEqual(annotation["artwork_type_source"], "cli")

    def test_meta_json_override_per_file(self):
        meta = self.tmp / "meta.json"
        meta.write_text(json.dumps({"etching-plate": {"artwork_type": "dense_photo"}}))
        summary = run_import(self.db, self.library, self.src, "--meta-json", str(meta))
        self.assertEqual(summary["artwork_types"]["etching-plate"], "dense_photo")
        self.assertEqual(summary["artwork_types"]["photo-sky"], "dense_photo")
        rows = {row["name"]: row for row in fetch(self.db)}
        self.assertEqual(json.loads(rows["etching-plate"]["annotation"])["artwork_type_source"], "meta")

    def test_dry_run_does_not_write(self):
        cmd = [
            sys.executable,
            str(SCRIPT),
            "--db",
            str(self.db),
            "--library-root",
            str(self.library),
            "--src",
            str(self.src),
            "--set",
            "testpack",
            "--license",
            "cc0",
            "--provider",
            "local",
            "--url",
            "https://example.test/pack",
            "--style",
            "etching",
        ]
        done = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(fetch(self.db), [])

    def test_production_db_paths_untouched(self):
        # 방어: 이 테스트가 쓰는 DB는 반드시 /tmp 아래여야 한다.
        self.assertTrue(str(self.db).startswith(tempfile.gettempdir()))
        self.assertNotIn("/srv/sonagi-assets", str(self.db))

    def test_generated_at_defaults_to_utc_without_flag(self):
        """`--generated-at` 없이 돌아도 죽지 않는다(Python 3.10 `datetime.UTC` 부재).

        2단계 파일럿에서 `datetime.datetime.now(datetime.UTC)`가 3.10에서
        `AttributeError: module 'datetime' has no attribute 'UTC'`로 터졌다.
        기본 경로가 `datetime.timezone.utc`를 쓰는지 실제 CLI 실행으로 고정한다.

        Batch 2A부터 `origin=generated`는 provenance(preset·checkpoint·
        control_type·seed)가 필수라, 이 케이스도 그 칸을 함께 넘긴다.
        """
        summary = run_import(
            self.db,
            self.library,
            self.src,
            "--origin",
            "generated",
            "--preset",
            "editorial-brand",
            "--checkpoint",
            "ZavyChromaXL v8.0",
            "--control-type",
            "lineart",
            "--seed",
            "1",
        )
        self.assertEqual(summary["created"], 2)
        rows = {row["name"]: row for row in fetch(self.db)}
        for row in rows.values():
            annotation = json.loads(row["annotation"])
            stamp = annotation["generator"]["generated_at"]
            # ISO8601 + UTC 오프셋(+00:00). 로컬 naive 시간이면 실패한다.
            self.assertTrue(stamp.endswith("+00:00"), stamp)
            self.assertRegex(stamp, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00$")
            self.assertEqual(annotation["provenance"]["seed"], "1")


if __name__ == "__main__":
    unittest.main()
