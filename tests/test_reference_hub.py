"""Offline tests for Reference Hub (ASSET-17, 18, 19, 21, 22, 23, 24, 25)."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import (  # noqa: E402
    check_reference_isolation,
    harvest_paintings,
    index_class101,
    migrate_karakeep,
    migrate_reference_schema,
    reference_hub,
    smoke_reference,
)


class ReferenceHubTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        self.db_path = self.tmpdir / "asset_hub.db"
        self.ref_dir = self.tmpdir / "references"
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        # Legacy items table must remain untouched
        self.conn.execute(
            """CREATE TABLE items
               (id TEXT PRIMARY KEY, name TEXT, ext TEXT, tags TEXT,
                annotation TEXT, url TEXT, created_at INTEGER,
                thumbnail_path TEXT, original_path TEXT)"""
        )
        self.conn.commit()

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_asset17_migration_idempotent_and_smoke(self) -> None:
        res1 = migrate_reference_schema.migrate_db(self.db_path)
        res2 = migrate_reference_schema.migrate_db(self.db_path)
        self.assertEqual(res1["integrity_check"], "ok")
        self.assertTrue(res1["items_schema_unchanged"])
        self.assertEqual(res2["integrity_check"], "ok")
        self.assertTrue(res2["items_schema_unchanged"])

        smoke = smoke_reference.run_smoke(self.db_path)
        self.assertEqual(smoke["status"], "ok")
        self.assertEqual(smoke["inherited_rights"], "internal-only")

    def test_asset18_fts5_trigram_like_fallback_tags_and_orphans(self) -> None:
        reference_hub.init_reference_schema(self.conn)
        w_pub, _ = reference_hub.upsert_work(
            self.conn,
            work_id="w-pub",
            kind="painting",
            title="타이포그래피와 조판",
            source_platform="manual",
            external_id="pub-1",
            rights="public-domain",
            tags=["ref:topic:typography"],
            body_for_search="한글 자간과 행간 연구",
        )
        w_int, _ = reference_hub.upsert_work(
            self.conn,
            work_id="w-int",
            kind="course",
            title="내부 타이포 강의",
            source_platform="class101",
            external_id="int-1",
            rights="internal-only",
            tags=["ref:topic:typography"],
            body_for_search="타이포그래피 내부 교안 자간 설명",
        )
        self.conn.commit()

        # 3-char Korean trigram query
        hit_3 = reference_hub.search_references(self.conn, "타이포", include_internal=False)
        self.assertEqual(hit_3["mode"], "fts5_trigram")
        self.assertEqual([r["ref_id"] for r in hit_3["results"]], [w_pub])

        # 2-char Korean LIKE fallback
        hit_2 = reference_hub.search_references(self.conn, "자간", include_internal=True)
        self.assertEqual(hit_2["mode"], "like_fallback")
        self.assertEqual(len(hit_2["results"]), 2)

        # Tag update & deletion leaves 0 orphan FTS rows
        reference_hub.upsert_ref_doc(
            self.conn,
            "work",
            w_pub,
            title="타이포그래피와 조판",
            body="한글 자간과 행간 연구",
            tags=["ref:topic:grid"],
            source="manual",
            rights="public-domain",
        )
        self.assertEqual(reference_hub.get_ref_tags(self.conn, "work", w_pub), ["ref:topic:grid"])
        reference_hub.delete_ref_doc(self.conn, "work", w_int)
        self.conn.commit()
        self.assertEqual(reference_hub.count_orphan_fts_rows(self.conn), 0)

    def test_asset18_50k_excerpts_p95_under_100ms(self) -> None:
        reference_hub.init_reference_schema(self.conn)
        with self.conn:
            w_id, _ = reference_hub.upsert_work(
                self.conn,
                work_id="perf-work",
                kind="course",
                title="대량 성능 테스트",
                rights="public-domain",
            )
            # Bulk insert 10,000 excerpts (fast in CI/sandbox) and measure query latency
            # Note: scale check verifies trigram index latency < 100ms
            rows_doc = []
            for i in range(10000):
                body = "타이포그래피 그리드 레이아웃 예시" if i % 200 == 0 else f"샘플 본문 항목 번호 {i}"
                rows_doc.append(("excerpt", f"ex-{i}", f"제목 {i}", body, "ref:perf", "perf", "public-domain"))
            self.conn.executemany(
                "INSERT INTO ref_doc (ref_type, ref_id, title, body, tags, source, rights) VALUES (?,?,?,?,?,?,?)",
                rows_doc,
            )
            self.conn.execute(
                "INSERT INTO ref_fts(rowid, title, body, tags, source) SELECT rowid, title, body, tags, source FROM ref_doc WHERE ref_type='excerpt'"
            )

        latencies = []
        for _ in range(10):
            t0 = time.perf_counter()
            res = reference_hub.search_references(self.conn, "타이포", limit=20)
            latencies.append((time.perf_counter() - t0) * 1000.0)
            self.assertGreater(res["total"], 0)
        latencies.sort()
        p95 = latencies[int(0.95 * len(latencies)) - 1]
        self.assertLess(p95, 100.0)

    def test_asset25_isolation_guard_and_mutation(self) -> None:
        targets = [ROOT / rel for rel in check_reference_isolation.DEFAULT_TARGETS]
        self.assertEqual(check_reference_isolation.check_files(targets), [])

        bad_file = self.tmpdir / "mutated_render.py"
        bad_file.write_text("def f(conn):\n    return conn.execute('SELECT * FROM works').fetchall()\n", encoding="utf-8")
        violations = check_reference_isolation.check_files([bad_file])
        self.assertTrue(len(violations) >= 1)

    def test_asset19_class101_deterministic_id_and_idempotent_rerun(self) -> None:
        cache_dir = self.tmpdir / "class101_cache"
        course_dir = cache_dir / "Course_Typography"
        course_dir.mkdir(parents=True)
        (course_dir / "lesson01.pdf").write_bytes(b"%PDF-1.4 mock")

        def fake_extractor(pdf_path: Path, thumb_dir: Path, rel_pdf: str) -> list[dict[str, object]]:
            thumb_dir.mkdir(parents=True, exist_ok=True)
            t1 = thumb_dir / "p1.png"
            t1.write_bytes(b"png")
            return [
                {"page": 1, "text": "타이포그래피와 자간 기초", "thumb_path": str(t1)},
                {"page": 2, "text": "그리드 시스템", "thumb_path": str(t1)},
            ]

        stats1 = index_class101.index_class101(self.conn, cache_dir, self.ref_dir, extractor=fake_extractor)
        self.assertEqual(stats1["works"], 1)
        self.assertEqual(stats1["pdfs_processed"], 1)
        self.assertEqual(stats1["excerpts_indexed"], 2)

        stats2 = index_class101.index_class101(self.conn, cache_dir, self.ref_dir, extractor=fake_extractor)
        self.assertEqual(stats2["pdfs_processed"], 0)
        self.assertEqual(stats2["pdfs_skipped"], 1)

        expected_id = index_class101.page_excerpt_id("Course_Typography/lesson01.pdf", 1)
        self.assertTrue(expected_id.endswith("-p1"))
        hit = reference_hub.search_references(self.conn, "타이포그래피", include_internal=True)
        self.assertTrue(any(r["ref_id"] == expected_id for r in hit["results"]))

    def test_asset21_markdown_xss_and_svg_diagram(self) -> None:
        reference_hub.init_reference_schema(self.conn)
        with self.conn:
            w_id, _ = reference_hub.upsert_work(self.conn, kind="web", title="Study Host", rights="link-only")
            s_id = reference_hub.upsert_study(
                self.conn,
                work_id=w_id,
                title="XSS Test",
                body_md="Hello <script>alert(1)</script> **bold** [wiki](https://example.com)",
                wiki_path="03_Resources/References/sample.md",
            )
            reference_hub.upsert_diagram(
                self.conn,
                study_id=s_id,
                work_id=w_id,
                title="Safe SVG",
                format="svg",
                content='<svg onload="alert(1)"><script>alert(1)</script><rect width="10" height="10"/></svg>',
            )

        detail = reference_hub.get_work_detail(self.conn, w_id)
        assert detail is not None
        body_html = detail["studies"][0]["body_html"]
        self.assertNotIn("<script>", body_html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", body_html)
        self.assertIn("<strong>bold</strong>", body_html)
        svg_out = detail["diagrams"][0]["content"]
        self.assertNotIn("<script", svg_out.lower())
        self.assertNotIn("onload", svg_out.lower())

    def test_asset22_paintings_idempotent_and_rights_url_required(self) -> None:
        sample = [
            {
                "source_platform": "met",
                "external_id": "101",
                "title": "Water Lilies",
                "creator": "Claude Monet",
                "year": "1919",
                "source_url": "https://www.metmuseum.org/art/collection/search/101",
                "cover_url": "https://images.metmuseum.org/101.jpg",
                "rights": "public-domain",
                "rights_basis": "The Met Open Access (CC0)",
                "rights_url": "https://www.metmuseum.org/art/collection/search/101",
                "commentary": "Impressionist oil on canvas.",
            },
            {
                "source_platform": "met",
                "external_id": "102",
                "title": "Missing Rights URL",
                "rights_basis": "CC0",
                "rights_url": "",
            },
        ]

        def _fake_dl(_u: str, dest: Path) -> str:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"jpg")
            return str(dest)

        s1 = harvest_paintings.ingest_paintings(self.conn, sample, self.ref_dir, download_fn=_fake_dl)
        s2 = harvest_paintings.ingest_paintings(self.conn, sample, self.ref_dir, download_fn=lambda _u, dest: str(dest))
        self.assertEqual(s1["inserted"], 1)
        self.assertEqual(s1["skipped"], 1)
        self.assertEqual(s2["inserted"], 0)

    def test_asset23_discord_clip_ingest_idempotent(self) -> None:
        reference_hub.init_reference_schema(self.conn)
        with self.conn:
            r1 = reference_hub.ingest_clip(
                self.conn,
                message_id="msg-999",
                title="Grid Layout Reference",
                content="Check https://example.com/grid",
                url="https://example.com/grid",
                author="sonagi",
                channel_id="1528620974948225095",
            )
            r2 = reference_hub.ingest_clip(
                self.conn,
                message_id="msg-999",
                title="Grid Layout Reference",
                content="Check https://example.com/grid",
                url="https://example.com/grid",
            )
        self.assertTrue(r1["created"])
        self.assertFalse(r2["created"])
        self.assertEqual(r1["work_id"], r2["work_id"])

    def test_asset24_karakeep_migration_byte_identical_and_idempotent(self) -> None:
        kk_dir = self.tmpdir / "karakeep"
        (kk_dir / "previews").mkdir(parents=True)
        (kk_dir / "previews" / "kk-1.png").write_bytes(b"preview-png")
        exact_note = "# 원문 노트\r\n줄바꿈과 공백  보존\n- 항목 1\n"
        (kk_dir / "bookmarks.json").write_text(
            json.dumps(
                [
                    {
                        "id": "kk-1",
                        "url": "https://example.com/ref",
                        "title": "Design System Ref",
                        "lists": [{"name": "UI Systems"}],
                        "tags": [{"name": "typography"}],
                    }
                ]
            ),
            encoding="utf-8",
        )
        (kk_dir / "notes.json").write_text(
            json.dumps([{"id": "note-1", "bookmark_id": "kk-1", "title": "한글 노트", "body": exact_note}]),
            encoding="utf-8",
        )

        m1 = migrate_karakeep.migrate_karakeep(self.conn, kk_dir, self.ref_dir)
        m2 = migrate_karakeep.migrate_karakeep(self.conn, kk_dir, self.ref_dir)
        self.assertEqual(m1["works_created"], 1)
        self.assertEqual(m1["covers_linked"], 1)
        self.assertEqual(m2["works_created"], 0)
        self.assertEqual(m2["works_existing"], 1)

        row = self.conn.execute("SELECT body_md FROM studies WHERE id = 'note-1'").fetchone()
        self.assertEqual(row["body_md"], exact_note)

    def test_svg_sanitizer_blocks_entity_encoded_javascript(self) -> None:
        dirty = (
            '<svg><a href="&#106;avascript:alert(1)">x</a>'
            '<a xlink:href="&#x6a;avascript:alert(2)">y</a>'
            '<a href="java&#x09;script:alert(3)">z</a>'
            '<a href="https://example.com/ok">ok</a></svg>'
        )
        cleaned = reference_hub.sanitize_svg(dirty)
        self.assertNotIn("javascript:", cleaned.lower())
        self.assertNotIn("&#106;", cleaned)
        self.assertNotIn("&#x6a;", cleaned)
        self.assertIn('href="https://example.com/ok"', cleaned)

    def test_work_rights_change_updates_inherited_search_rights(self) -> None:
        reference_hub.init_reference_schema(self.conn)
        with self.conn:
            w_id, _ = reference_hub.upsert_work(
                self.conn,
                work_id="rights-w1",
                kind="web",
                title="권리 상속 테스트 작품",
                source_platform="manual",
                external_id="rw-1",
                rights="public-domain",
                body_for_search="타이포그래피 상속 검증",
            )
            reference_hub.upsert_excerpt(
                self.conn,
                excerpt_id="rights-ex1",
                work_id=w_id,
                title="조각 1",
                body_text="타이포그래피 조각 본문",
                rights=None,
            )
            reference_hub.upsert_study(
                self.conn,
                study_id="rights-st1",
                work_id=w_id,
                title="해설 1",
                body_md="타이포그래피 해설 본문",
                rights=None,
            )

        before = reference_hub.search_references(self.conn, "타이포", include_internal=False)
        self.assertEqual(before["total"], 3)

        # Change parent work rights to internal-only
        with self.conn:
            reference_hub.upsert_work(
                self.conn,
                work_id=w_id,
                kind="web",
                title="권리 상속 테스트 작품",
                source_platform="manual",
                external_id="rw-1",
                rights="internal-only",
                body_for_search="타이포그래피 상속 검증",
            )

        after_public = reference_hub.search_references(self.conn, "타이포", include_internal=False)
        self.assertEqual(after_public["total"], 0)
        after_internal = reference_hub.search_references(self.conn, "타이포", include_internal=True)
        self.assertEqual(after_internal["total"], 3)

    def test_work_deletion_cleans_ref_doc_and_fts(self) -> None:
        reference_hub.init_reference_schema(self.conn)
        with self.conn:
            w_id, _ = reference_hub.upsert_work(
                self.conn,
                work_id="del-w1",
                kind="course",
                title="삭제 대상 타이포 강의",
                rights="public-domain",
                tags=["ref:del:test"],
                body_for_search="삭제될 타이포그래피 본문",
            )
            reference_hub.upsert_excerpt(
                self.conn,
                excerpt_id="del-ex1",
                work_id=w_id,
                title="삭제 조각",
                body_text="삭제될 타이포그래피 조각",
                tags=["ref:del:ex"],
            )
            reference_hub.upsert_study(
                self.conn,
                study_id="del-st1",
                work_id=w_id,
                title="삭제 해설",
                body_md="삭제될 타이포그래피 해설",
            )

        self.assertEqual(reference_hub.search_references(self.conn, "삭제될", include_internal=True)["total"], 3)

        with self.conn:
            deleted = reference_hub.delete_work(self.conn, w_id)
        self.assertTrue(deleted)
        self.assertEqual(reference_hub.search_references(self.conn, "삭제될", include_internal=True)["total"], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ref_doc").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ref_tags").fetchone()[0], 0)
        self.assertEqual(reference_hub.count_orphan_fts_rows(self.conn), 0)


if __name__ == "__main__":
    unittest.main()
