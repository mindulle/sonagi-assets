"""content.md ↔ catalog.json 일러스트 ID 정합성 (`sonagi-graph#47`).

원인: content 파일이 카탈로그에 없는 illustration ID를 참조해 `craft_node`가
임포트 단계에서 죽었다. 여기서 고정하는 것:

- 저장소의 모든 `content/*.md` 참조가 **커밋된 스냅숏**에 존재한다(결정론, CI).
- 없는 이름은 오류, `scope=output|blocked`는 경고다(임포터와 같은 규칙).
- 새 content가 카탈로그에 없는 이름을 참조하면 스냅숏 검사가 즉시 실패한다.
- 스냅숏은 참조된 이름만 남긴 슬림 목록이다(불필요한 15k 항목을 커밋하지 않음).
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_content_catalog as ccc  # noqa: E402

CONTENT = ROOT / "content"
SNAPSHOT = ROOT / "test_data/content/catalog-snapshot.json"


def item(name, kind="illustration", scope="bundle", license_="cc0", origin="public-domain"):
    return {
        "name": name,
        "kind": kind,
        "tags": [f"kind:{kind}"],
        "license": license_,
        "license_scope": scope,
        "origin": origin,
    }


def write_content(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text(body)
    return path


class RepoContentParityTests(unittest.TestCase):
    """실제 저장소 content가 커밋된 스냅숏과 맞는지 — #47의 회귀 가드."""

    def test_snapshot_exists(self):
        self.assertTrue(SNAPSHOT.is_file(), "test_data/content/catalog-snapshot.json이 없습니다")

    def test_every_content_reference_resolves(self):
        references = ccc.scan_content(CONTENT)
        index = ccc.catalog_index(json.loads(SNAPSHOT.read_text()))
        errors, _warnings = ccc.check_parity(references, index)
        self.assertEqual(errors, [], "\n".join(errors))

    def test_repo_content_references_actual_illustrations(self):
        # 스냅숏이 통과해도, content가 참조하는 래스터 이름이 스냅숏의 illustration이어야 한다.
        references = ccc.scan_content(CONTENT)
        index = ccc.catalog_index(json.loads(SNAPSHOT.read_text()))
        for filename, refs in references.items():
            for name in refs["raster"]:
                self.assertIn(
                    name,
                    {n for kind in ("illustration", "photo") for n in index.get(kind, {})},
                    f"{filename}: `{name}`이 스냅숏의 illustration/photo에 없습니다",
                )

    def test_snapshot_is_slim(self):
        # 참조된 이름만 남긴다 — 실수로 전체 카탈로그(15k)가 커밋되지 않게 한다.
        payload = json.loads(SNAPSHOT.read_text())
        self.assertLess(len(payload["items"]), 200, "스냅숏이 너무 큽니다 — 참조된 이름만 남겨야 합니다")


class ParityCheckTests(unittest.TestCase):
    def index(self, *items):
        return ccc.catalog_index({"items": list(items)})

    def test_missing_illustration_is_error(self):
        refs = {"x.md": {"raster": {"ghost-plate"}, "icons": set()}}
        errors, warnings = ccc.check_parity(refs, self.index(item("real-plate")))
        self.assertEqual(len(errors), 1)
        self.assertIn("ghost-plate", errors[0])
        self.assertEqual(warnings, [])

    def test_photo_slot_resolves_photo_kind(self):
        refs = {"x.md": {"raster": {"linen"}, "icons": set()}}
        errors, _ = ccc.check_parity(refs, self.index(item("linen", kind="photo")))
        self.assertEqual(errors, [])

    def test_missing_icon_is_error(self):
        refs = {"x.md": {"raster": set(), "icons": {"ghost-icon"}}}
        errors, _ = ccc.check_parity(refs, self.index(item("real-icon", kind="icon")))
        self.assertEqual(len(errors), 1)
        self.assertIn("icon", errors[0])

    def test_output_scope_is_warning(self):
        refs = {"x.md": {"raster": {"gen-plate"}, "icons": set()}}
        errors, warnings = ccc.check_parity(refs, self.index(item("gen-plate", scope="output", license_="generated", origin="generated")))
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("output", warnings[0])

    def test_blocked_scope_is_warning(self):
        refs = {"x.md": {"raster": {"commercial-plate"}, "icons": set()}}
        _errors, warnings = ccc.check_parity(refs, self.index(item("commercial-plate", scope="blocked")))
        self.assertIn("blocked", warnings[0])


class ContentScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_reads_hero_gallery_and_icons(self):
        write_content(
            self.tmp,
            "a.md",
            """---
name: a
theme: editorial
---

## header
brand: B

## hero
title: T
cta: C
illustration:
  - plate-a

## gallery
- plate-b

## features
### 하나
icon: sparkle
본문

## footer
left: L
""",
        )
        refs = ccc.scan_content(self.tmp)["a.md"]
        self.assertEqual(refs["raster"], {"plate-a", "plate-b"})
        self.assertIn("sparkle", refs["icons"])

    def test_new_content_referencing_ghost_fails_parity(self):
        write_content(
            self.tmp,
            "new.md",
            """---
name: new
---

## header
brand: B

## hero
title: T
cta: C
illustration:
  - does-not-exist

## footer
left: L
""",
        )
        references = ccc.scan_content(self.tmp)
        errors, _ = ccc.check_parity(references, ccc.catalog_index(json.loads(SNAPSHOT.read_text())))
        self.assertTrue(errors)
        self.assertIn("does-not-exist", errors[0])


class SnapshotWriterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_snapshot_keeps_only_referenced_names(self):
        refs = {"x.md": {"raster": {"keep-a"}, "icons": {"keep-icon"}}}
        catalog = {
            "items": [
                item("keep-a"),
                item("keep-icon", kind="icon"),
                item("unused-plate"),
            ]
        }
        payload = ccc.snapshot_payload(refs, catalog)
        names = {entry["name"] for entry in payload["items"]}
        self.assertEqual(names, {"keep-a", "keep-icon"})
        self.assertEqual(payload["schema"], ccc.SNAPSHOT_SCHEMA)

    def test_cli_update_and_check_roundtrip(self):
        content = self.tmp / "content"
        content.mkdir()
        write_content(
            content,
            "a.md",
            """---
name: a
---

## header
brand: B

## hero
title: T
cta: C
illustration:
  - plate-a

## footer
left: L
""",
        )
        catalog = self.tmp / "catalog.json"
        catalog.write_text(json.dumps({"items": [item("plate-a"), item("plate-b"), item("arrow-right", kind="icon")]}))
        snapshot = self.tmp / "snapshot.json"

        import subprocess

        script = ROOT / "scripts/check_content_catalog.py"
        update = subprocess.run(
            [sys.executable, str(script), "--content", str(content), "--catalog", str(catalog), "--update-snapshot", str(snapshot)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(update.returncode, 0, update.stdout + update.stderr)
        check = subprocess.run(
            [sys.executable, str(script), "--content", str(content), "--catalog", str(snapshot)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)


if __name__ == "__main__":
    unittest.main()
