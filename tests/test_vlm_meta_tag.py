"""§14 VLM 메타 태깅 준비 단위 테스트 (스키마·매니페스트 빌더·드라이런 러너)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import build_vlm_manifest, vlm_meta_schema, vlm_meta_tag_batch  # noqa: E402

CANONICAL_DATASET = ROOT / "data/vlm_meta_tags_v1.jsonl"
CANONICAL_SUMMARY = ROOT / "data/vlm_meta_tags_v1_summary.json"


def valid_sonagi_record() -> dict:
    return {
        "asset_id": "sonagi-asset-1",
        "source": "sonagi-assets",
        "genre": "b2b-saas",
        "medium": "editorial-web",
        "license_scope": "bundle",
        "industry": "B2B SaaS · 업무 자동화",
        "mood": "절제된 클리어",
        "layout_structure": "비대칭 2단 + 여백 중심 히어로",
        "whitespace_band": "balanced",
        "polarity": "light",
        "cliches_to_avoid": ["보라색 그라디언트 버튼"],
        "best_use_case": "랜딩 히어로 보조 일러스트",
        "winning_rationale": None,
        "contest_group_id": None,
        "outcome": None,
    }


def valid_research_record() -> dict:
    return {
        "asset_id": "rw-contest-42-winner",
        "source": "research-winner",
        "genre": "d2c-commerce",
        "medium": "product-ui",
        "license_scope": "owner-collected-research",
        "industry": "D2C 커머스",
        "mood": "대담한 대비",
        "layout_structure": "중앙 정렬 카드 그리드",
        "whitespace_band": "tight",
        "polarity": "dark",
        "cliches_to_avoid": ["의미 없는 3D 유리 구체"],
        "best_use_case": "상세페이지 상단 키비주얼",
        "winning_rationale": "동일 콘테스트 대비 정보 위계와 브랜드 적합도가 높다",
        "contest_group_id": "contest-42",
        "outcome": "winner",
    }


class VlmMetaSchemaTests(unittest.TestCase):
    def test_valid_sonagi_assets_record_passes(self) -> None:
        self.assertEqual(vlm_meta_schema.validate_record(valid_sonagi_record()), [])
        self.assertTrue(vlm_meta_schema.is_valid_record(valid_sonagi_record()))

    def test_sonagi_assets_non_null_winning_rationale_fails(self) -> None:
        record = valid_sonagi_record()
        record["winning_rationale"] = "VLM이 지어낸 선정 이유"
        errors = vlm_meta_schema.validate_record(record)
        self.assertTrue(any("winning_rationale" in err for err in errors), errors)

    def test_sonagi_assets_other_source_specific_guards(self) -> None:
        record = valid_sonagi_record()
        record["license_scope"] = "output"
        self.assertTrue(any("license_scope" in e for e in vlm_meta_schema.validate_record(record)))

        record = valid_sonagi_record()
        record["contest_group_id"] = "contest-1"
        self.assertTrue(any("contest_group_id" in e for e in vlm_meta_schema.validate_record(record)))

        record = valid_sonagi_record()
        record["outcome"] = "winner"
        self.assertTrue(any("outcome" in e for e in vlm_meta_schema.validate_record(record)))

        record = valid_sonagi_record()
        record.pop("best_use_case")
        self.assertTrue(any("best_use_case" in e for e in vlm_meta_schema.validate_record(record)))

        record = valid_sonagi_record()
        record.pop("winning_rationale")
        self.assertTrue(any("winning_rationale" in e for e in vlm_meta_schema.validate_record(record)))

    def test_sonagi_assets_omitted_nullable_fields_are_normalized_to_none(self) -> None:
        record = valid_sonagi_record()
        record.pop("contest_group_id")
        record.pop("outcome")
        normalized = vlm_meta_schema.assert_valid_record(record)
        self.assertIsNone(normalized["contest_group_id"])
        self.assertIsNone(normalized["outcome"])

    def test_valid_research_winner_record_passes(self) -> None:
        self.assertEqual(vlm_meta_schema.validate_record(valid_research_record()), [])
        record = valid_research_record()
        record["outcome"] = "non_winner"
        record["best_use_case"] = None
        self.assertEqual(vlm_meta_schema.validate_record(record), [])

    def test_research_winner_missing_required_fields_fail(self) -> None:
        for field in ("winning_rationale", "contest_group_id", "outcome"):
            with self.subTest(field=field):
                record = valid_research_record()
                record.pop(field)
                errors = vlm_meta_schema.validate_record(record)
                self.assertTrue(any(field in err for err in errors), errors)

    def test_invalid_enums_fail(self) -> None:
        cases = {
            "genre": "unknown-genre",
            "medium": "print-poster",
            "whitespace_band": "wide",
            "polarity": "neon",
            "source": "unknown-source",
        }
        for field, bad_value in cases.items():
            with self.subTest(field=field):
                record = valid_sonagi_record()
                record[field] = bad_value
                errors = vlm_meta_schema.validate_record(record)
                self.assertTrue(any(field in err for err in errors), errors)

    def test_license_scope_must_be_non_empty_string(self) -> None:
        record = valid_research_record()
        record["license_scope"] = "  "
        self.assertTrue(any("license_scope" in e for e in vlm_meta_schema.validate_record(record)))

    def test_cliches_must_be_non_empty_list_of_non_empty_strings(self) -> None:
        record = valid_sonagi_record()
        record["cliches_to_avoid"] = []
        self.assertTrue(any("cliches_to_avoid" in e for e in vlm_meta_schema.validate_record(record)))
        record["cliches_to_avoid"] = [""]
        self.assertTrue(any("cliches_to_avoid" in e for e in vlm_meta_schema.validate_record(record)))

    def test_optional_cielab_palette_slot_is_accepted_separately(self) -> None:
        record = valid_sonagi_record()
        record["cielab_palette"] = [{"hex": "#faf7f2", "lab": [97.2, 0.4, 2.1], "share": 0.62}]
        self.assertEqual(vlm_meta_schema.validate_record(record), [])
        record = valid_sonagi_record()
        record["cielab_palette"] = "not-a-palette"
        self.assertTrue(any("cielab_palette" in e for e in vlm_meta_schema.validate_record(record)))

    def test_validate_jsonl_file_reports_invalid_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mixed.jsonl"
            bad = valid_sonagi_record()
            bad["winning_rationale"] = "hallucinated"
            path.write_text(
                json.dumps(valid_sonagi_record(), ensure_ascii=False) + "\n" + json.dumps(bad, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            result = vlm_meta_schema.validate_jsonl_file(str(path))
            self.assertEqual(result["total"], 2)
            self.assertEqual(result["valid"], 1)
            self.assertEqual(len(result["invalid"]), 1)
            self.assertFalse(result["all_valid"])


def _row(item_id: str, name: str, ext: str, tags: list[str], original_path: str, thumbnail_path: str) -> dict:
    return {
        "id": item_id,
        "name": name,
        "ext": ext,
        "tags": json.dumps(tags, ensure_ascii=False),
        "annotation": "",
        "url": "",
        "thumbnail_path": thumbnail_path,
        "original_path": original_path,
        "created_at": 0,
    }


def make_fixture_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.execute(
        """CREATE TABLE items (
            id TEXT PRIMARY KEY, name TEXT, ext TEXT, tags TEXT, annotation TEXT,
            url TEXT, thumbnail_path TEXT, original_path TEXT, created_at INTEGER
        )"""
    )
    rows = [
        _row(
            "good-illu-1",
            "Illu A",
            "svg",
            [
                "scope:bundle",
                "src:asset-pack",
                "category:ui-component",
                "kind:illustration",
                "topic:illustration",
                "set:illlustrations",
                "style:flat",
                "palette:color",
                "license:mit",
                "origin:open-source",
            ],
            "/app/data/images/good-illu-1.svg",
            "/app/data/thumbs/good-illu-1.png",
        ),
        _row(
            "good-doodle-2",
            "Doodle B",
            "svg",
            [
                "scope:bundle",
                "src:asset-pack",
                "category:ui-component",
                "kind:illustration",
                "topic:illustration",
                "set:opendoodles",
                "style:line",
                "palette:mono",
                "license:cc0",
                "origin:public-domain",
            ],
            "/app/data/images/good-doodle-2.svg",
            "/app/data/thumbs/good-doodle-2.png",
        ),
        _row(
            "good-etching-3",
            "Etching C",
            "jpg",
            [
                "scope:bundle",
                "src:asset-pack",
                "category:ui-component",
                "kind:illustration",
                "topic:illustration",
                "set:etchings",
                "style:etching",
                "palette:mono",
                "license:cc0",
                "origin:public-domain",
            ],
            "/app/data/images/good-etching-3.jpg",
            "/app/data/thumbs/good-etching-3.png",
        ),
        _row(
            "good-met-4",
            "Met D",
            "jpg",
            ["scope:bundle", "src:the-met", "category:painting", "origin:public-domain", "medium:oil"],
            "/app/data/images/good-met-4.jpg",
            "/app/data/thumbs/good-met-4.png",
        ),
        _row(
            "good-cma-5",
            "CMA E",
            "jpg",
            ["scope:bundle", "src:cma", "category:lace", "origin:public-domain", "topic:abstract"],
            "/app/data/images/good-cma-5.jpg",
            "/app/data/thumbs/good-cma-5.png",
        ),
        _row("blocked-1", "Blocked", "svg", ["scope:blocked", "origin:unknown"], "/app/data/images/blocked.svg", "/app/data/thumbs/b.png"),
        _row(
            "output-1",
            "Output Generated",
            "png",
            ["scope:output", "src:asset-pack", "category:ui-component", "kind:illustration"],
            "/app/data/images/output.png",
            "/app/data/thumbs/o.png",
        ),
        _row(
            "icon-1",
            "arrow",
            "svg",
            [
                "scope:bundle",
                "src:icon-pack",
                "category:ui-component",
                "kind:icon",
                "topic:icon",
                "palette:mono",
                "form:line",
            ],
            "/app/data/images/icon.svg",
            "/app/data/thumbs/icon.png",
        ),
        _row("font-1", "SomeFont", "ttf", ["scope:bundle", "category:typography"], "/app/data/f.otf", "/app/data/thumbs/f.png"),
        _row("json-1", "spec-only", "json", ["scope:bundle", "src:asset-pack"], "/app/data/spec.json", "/app/data/thumbs/s.png"),
        _row(
            "missing-path-1",
            "Broken path",
            "svg",
            ["scope:bundle", "src:asset-pack", "kind:illustration"],
            "",
            "/app/data/thumbs/x.png",
        ),
    ]
    conn.executemany(
        "INSERT INTO items (id, name, ext, tags, annotation, url, thumbnail_path, original_path, created_at) "
        "VALUES (:id, :name, :ext, :tags, :annotation, :url, :thumbnail_path, :original_path, :created_at)",
        rows,
    )
    conn.commit()
    conn.close()


class VlmManifestBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        self.db = self.tmpdir / "asset_hub.db"
        make_fixture_db(self.db)
        self.image_root = self.tmpdir / "library"
        (self.image_root / "images").mkdir(parents=True)
        (self.image_root / "thumbs").mkdir(parents=True)
        for item_id, ext in (
            ("good-illu-1", "svg"),
            ("good-doodle-2", "svg"),
            ("good-etching-3", "jpg"),
            ("good-met-4", "jpg"),
            ("good-cma-5", "jpg"),
        ):
            (self.image_root / "images" / f"{item_id}.{ext}").write_text("x", encoding="utf-8")
            (self.image_root / "thumbs" / f"{item_id}.png").write_text("x", encoding="utf-8")
        self.styles_dir = self.tmpdir / "styles"
        self.styles_dir.mkdir()
        (self.styles_dir / "editorial.json").write_text(
            json.dumps({"name": "editorial", "theme": "editorial", "illustration": "color", "illustration_set": "illlustrations"}),
            encoding="utf-8",
        )
        (self.styles_dir / "etching.json").write_text(
            json.dumps({"name": "etching", "theme": "editorial", "illustration": "color", "illustration_set": "etchings"}),
            encoding="utf-8",
        )
        (self.styles_dir / "axes.json").write_text(json.dumps({"palette": {"minimal": {}}}), encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_filters_blocked_icons_auxiliary_and_keeps_bundle_representatives(self) -> None:
        before_hash = build_vlm_manifest.file_sha256(str(self.db))
        manifest_path = self.tmpdir / "manifest.jsonl"
        summary_path = self.tmpdir / "audit.json"
        summary = build_vlm_manifest.build_manifest(
            str(self.db),
            out_path=str(manifest_path),
            summary_path=str(summary_path),
            styles_dir=str(self.styles_dir),
        )
        self.assertEqual(build_vlm_manifest.file_sha256(str(self.db)), before_hash, "builder must not modify DB")
        self.assertEqual(summary["total_items"], 11)
        self.assertEqual(summary["by_license_scope"], {"bundle": 9, "blocked": 1, "output": 1})
        self.assertEqual(summary["excluded"]["non_bundle_license"], 2)
        self.assertEqual(summary["excluded"]["non_bundle_license_breakdown"], {"blocked": 1, "output": 1})
        self.assertEqual(summary["excluded"]["monochrome_icon"], 1)
        self.assertEqual(summary["excluded"]["auxiliary_non_visual"], 3)
        self.assertEqual(summary["excluded"]["auxiliary_breakdown"]["font_or_typography"], 1)
        self.assertEqual(summary["excluded"]["auxiliary_breakdown"]["non_visual_ext"], 1)
        self.assertEqual(summary["excluded"]["auxiliary_breakdown"]["missing_path"], 1)
        self.assertEqual(summary["included"]["full_curated"], 5)
        self.assertEqual(summary["included"]["tier1_representative"], 5)
        self.assertEqual(summary["eligible_by_pack"], {"cma": 1, "etchings": 1, "illlustrations": 1, "opendoodles": 1, "the-met": 1})

        lines = [json.loads(line) for line in manifest_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual({r["asset_id"] for r in lines}, {"good-illu-1", "good-doodle-2", "good-etching-3", "good-met-4", "good-cma-5"})
        # 모노크롬이어도 일러스트(opendoodles)는 아이콘으로 배제하지 않는다.
        self.assertIn("good-doodle-2", {r["asset_id"] for r in lines})
        self.assertEqual(summary["styles_json"]["by_illustration_set"], {"etchings": 1, "illlustrations": 1})
        self.assertIn("cma", summary["styles_json"]["unreferenced_eligible_packs"])
        saved = json.loads(summary_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["included"]["manifest_written"], 5)

    def test_verify_files_excludes_missing_file_and_tier1_is_deterministic(self) -> None:
        conn = sqlite3.connect(str(self.db))
        row = _row(
            "missing-file-1",
            "Missing file",
            "svg",
            ["scope:bundle", "src:asset-pack", "kind:illustration", "set:illlustrations"],
            "/app/data/images/missing-file.svg",
            "/app/data/thumbs/missing-file.png",
        )
        conn.execute(
            "INSERT INTO items (id, name, ext, tags, annotation, url, thumbnail_path, original_path, created_at) "
            "VALUES (:id, :name, :ext, :tags, :annotation, :url, :thumbnail_path, :original_path, :created_at)",
            row,
        )
        conn.commit()
        conn.close()
        manifest_path = self.tmpdir / "manifest_verify.jsonl"
        summary_path = self.tmpdir / "audit_verify.json"
        summary = build_vlm_manifest.build_manifest(
            str(self.db),
            out_path=str(manifest_path),
            summary_path=str(summary_path),
            library_root=str(self.image_root),
            verify_files=True,
            styles_dir=str(self.styles_dir),
        )
        self.assertEqual(summary["excluded"]["auxiliary_breakdown"]["missing_file"], 1)
        self.assertEqual(summary["included"]["full_curated"], 5)

        dummy = [{"asset_id": f"asset-{i:02d}", "pack": "pack-a"} for i in range(15)]
        dummy.append({"asset_id": "other-1", "pack": "pack-b"})
        picked1 = build_vlm_manifest.select_tier1(dummy, per_pack=10)
        picked2 = build_vlm_manifest.select_tier1(dummy, per_pack=10)
        self.assertEqual(picked1, picked2)
        self.assertEqual(len(picked1), 11)
        self.assertIn("other-1", picked1)
        self.assertEqual(len([p for p in picked1 if p != "other-1"]), 10)

    def test_tier1_cli_emits_only_representatives(self) -> None:
        manifest_path = self.tmpdir / "tier1.jsonl"
        summary_path = self.tmpdir / "tier1_audit.json"
        with contextlib.redirect_stdout(io.StringIO()):
            rc = build_vlm_manifest.main(
                [
                    "--db",
                    str(self.db),
                    "--out",
                    str(manifest_path),
                    "--summary-out",
                    str(summary_path),
                    "--tier",
                    "tier1",
                    "--styles-dir",
                    str(self.styles_dir),
                    "--tier1-per-pack",
                    "1",
                ]
            )
        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in manifest_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 5)
        self.assertTrue(all(r["tier1"] for r in lines))


class VlmBatchRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        self.db = self.tmpdir / "asset_hub.db"
        make_fixture_db(self.db)
        self.image_root = self.tmpdir / "library"
        (self.image_root / "images").mkdir(parents=True)
        (self.image_root / "thumbs").mkdir(parents=True)
        for item_id, ext in (
            ("good-illu-1", "svg"),
            ("good-doodle-2", "svg"),
            ("good-etching-3", "jpg"),
            ("good-met-4", "jpg"),
            ("good-cma-5", "jpg"),
        ):
            (self.image_root / "images" / f"{item_id}.{ext}").write_text("x", encoding="utf-8")
            (self.image_root / "thumbs" / f"{item_id}.png").write_text("x", encoding="utf-8")
        self.manifest_path = self.tmpdir / "manifest.jsonl"
        build_vlm_manifest.build_manifest(
            str(self.db),
            out_path=str(self.manifest_path),
            summary_path=str(self.tmpdir / "audit.json"),
            styles_dir=None,
        )
        all_lines = self.manifest_path.read_text(encoding="utf-8").splitlines()
        self.manifest_3_path = self.tmpdir / "manifest_3.jsonl"
        self.manifest_3_path.write_text("\n".join(all_lines[:3]) + "\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_dry_run_limit_3_is_idempotent_and_schema_valid(self) -> None:
        out_path = self.tmpdir / "dryrun_3.jsonl"
        report_path = self.tmpdir / "dryrun_report.json"
        with contextlib.redirect_stdout(io.StringIO()):
            rc = vlm_meta_tag_batch.main(
                [
                    "--manifest",
                    str(self.manifest_3_path),
                    "--out",
                    str(out_path),
                    "--dry-run",
                    "--limit",
                    "3",
                    "--image-root",
                    str(self.image_root),
                    "--report-out",
                    str(report_path),
                ]
            )
        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)
        result = vlm_meta_schema.validate_jsonl_file(str(out_path))
        self.assertTrue(result["all_valid"], result)
        for record in lines:
            self.assertEqual(record["source"], "sonagi-assets")
            self.assertEqual(record["license_scope"], "bundle")
            self.assertIsNone(record["winning_rationale"])
            self.assertIsNone(record["contest_group_id"])
            self.assertIsNone(record["outcome"])
            self.assertEqual(record["tagging_meta"]["mode"], "dry-run")
            self.assertTrue(record["tagging_meta"]["image_check"]["thumbnail_exists"])
        first_report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(first_report["processed"], 3)
        self.assertEqual(first_report["already_processed"], 0)

        # 동일 명령 재실행: 이미 처리된 asset_id를 스킵해 append 0건, 줄 수·내용 불변
        before_text = out_path.read_text(encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            rc2 = vlm_meta_tag_batch.main(
                [
                    "--manifest",
                    str(self.manifest_3_path),
                    "--out",
                    str(out_path),
                    "--dry-run",
                    "--limit",
                    "3",
                    "--image-root",
                    str(self.image_root),
                ]
            )
        self.assertEqual(rc2, 0)
        self.assertEqual(out_path.read_text(encoding="utf-8"), before_text)
        second = vlm_meta_tag_batch.run_batch(
            manifest_path=str(self.manifest_3_path),
            out_path=str(out_path),
            limit=3,
            execute=False,
            confirm_quota_approved=False,
            image_root=str(self.image_root),
        )
        self.assertEqual(second["processed"], 0)
        self.assertEqual(second["already_processed"], 3)

    def test_dry_run_resumes_from_partial_checkpoint(self) -> None:
        out_path = self.tmpdir / "resume.jsonl"
        manifest = vlm_meta_tag_batch.load_manifest(str(self.manifest_path))
        first_record = vlm_meta_tag_batch.build_mock_record(manifest[0])
        first_record["tagging_meta"] = {"mode": "dry-run"}
        vlm_meta_tag_batch.append_jsonl(str(out_path), first_record)

        summary = vlm_meta_tag_batch.run_batch(
            manifest_path=str(self.manifest_path),
            out_path=str(out_path),
            limit=2,
            execute=False,
            confirm_quota_approved=False,
            image_root=str(self.image_root),
        )
        self.assertEqual(summary["already_processed"], 1)
        self.assertEqual(summary["processed"], 2)
        lines = [json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(len({r["asset_id"] for r in lines}), 3)
        self.assertTrue(vlm_meta_schema.validate_jsonl_file(str(out_path))["all_valid"])

    def test_execute_safety_lock_fails_closed_without_confirm_flag(self) -> None:
        out_path = self.tmpdir / "execute.jsonl"
        with self.assertRaises(SystemExit) as ctx:
            vlm_meta_tag_batch.run_batch(
                manifest_path=str(self.manifest_path),
                out_path=str(out_path),
                limit=1,
                execute=True,
                confirm_quota_approved=False,
                image_root=str(self.image_root),
                environ={"OPENAI_API_KEY": "sk-test", "GEMINI_API_KEY": "gem-test"},
            )
        self.assertIn("confirm-quota-approved", str(ctx.exception))
        self.assertFalse(out_path.exists())

    def test_execute_safety_lock_fails_closed_without_api_key(self) -> None:
        out_path = self.tmpdir / "execute_no_key.jsonl"
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(SystemExit) as ctx:
                vlm_meta_tag_batch.run_batch(
                    manifest_path=str(self.manifest_path),
                    out_path=str(out_path),
                    limit=1,
                    execute=True,
                    confirm_quota_approved=True,
                    image_root=str(self.image_root),
                    environ={},
                )
        self.assertIn("GEMINI_API_KEY", str(ctx.exception))
        self.assertIn("OPENAI_API_KEY", str(ctx.exception))
        self.assertFalse(out_path.exists())

    def test_execute_safety_lock_cli_rejects_without_confirm_flag(self) -> None:
        out_path = self.tmpdir / "execute_cli.jsonl"
        with self.assertRaises(SystemExit):
            vlm_meta_tag_batch.main(["--manifest", str(self.manifest_path), "--out", str(out_path), "--execute", "--limit", "1"])
        self.assertFalse(out_path.exists())

    def test_mock_research_winner_record_valid_and_prompt_branches(self) -> None:
        record = vlm_meta_tag_batch.build_mock_record(
            {
                "asset_id": "rw-1",
                "source": "research-winner",
                "license_scope": "owner-research",
                "contest_group_id": "contest-9",
                "outcome": "non_winner",
            }
        )
        self.assertEqual(vlm_meta_schema.validate_record(record), [])
        self.assertEqual(record["outcome"], "non_winner")
        self.assertNotIn("winning_rationale: 반드시 null", vlm_meta_tag_batch.build_prompt({"asset_id": "r", "source": "research-winner"}))
        self.assertIn(
            "winning_rationale: 반드시 null",
            vlm_meta_tag_batch.build_prompt({"asset_id": "s", "source": "sonagi-assets"}),
        )


class CanonicalVlmTeacherDatasetTests(unittest.TestCase):
    def test_canonical_jsonl_231_records_pass_schema_and_hygiene(self) -> None:
        self.assertTrue(CANONICAL_DATASET.is_file(), "canonical teacher JSONL must be committed")
        result = vlm_meta_schema.validate_jsonl_file(str(CANONICAL_DATASET))
        self.assertTrue(result["all_valid"], result["invalid"][:3])
        self.assertEqual(result["total"], 231)
        self.assertEqual(result["valid"], 231)
        self.assertEqual(result["invalid"], [])

        raw_text = CANONICAL_DATASET.read_text(encoding="utf-8")
        self.assertNotIn("/home/ubuntu/", raw_text)
        records = [json.loads(line) for line in raw_text.splitlines() if line.strip()]
        self.assertEqual(len({r["asset_id"] for r in records}), 231, "asset_id 중복 0건")
        for idx, record in enumerate(records):
            with self.subTest(line=idx + 1):
                self.assertEqual(record["source"], "sonagi-assets")
                self.assertEqual(record["license_scope"], "bundle")
                self.assertIn("winning_rationale", record)
                self.assertIsNone(record["winning_rationale"])
                self.assertTrue(record.get("cielab_palette"), "cielab_palette must not be empty")
                self.assertEqual(record.get("tagging_meta", {}).get("schema_version"), "roadmap-s14-v1")

    def test_canonical_summary_is_sanitized_and_matches_jsonl_hash(self) -> None:
        summary = json.loads(CANONICAL_SUMMARY.read_text(encoding="utf-8"))
        self.assertNotIn("/home/ubuntu/", CANONICAL_SUMMARY.read_text(encoding="utf-8"))
        summary_text = json.dumps(summary, ensure_ascii=False)
        self.assertNotIn("/home/ubuntu/", summary_text)
        self.assertEqual(summary["output_jsonl"], "data/vlm_meta_tags_v1.jsonl")
        self.assertEqual(summary["proof_sheet"], "data/vlm_meta_tags_v1_proof_sheet.png")
        self.assertFalse(str(summary["output_jsonl"]).startswith("/"))
        self.assertFalse(str(summary["proof_sheet"]).startswith("/"))
        digest = hashlib.sha256(CANONICAL_DATASET.read_bytes()).hexdigest()
        self.assertEqual(summary["sha256"], digest)
        self.assertEqual(summary["bytes"], CANONICAL_DATASET.stat().st_size)
        self.assertEqual(summary["validation"]["total"], 231)
        self.assertEqual(summary["validation"]["valid"], 231)
        self.assertTrue(summary["validation"]["all_valid"])


if __name__ == "__main__":
    unittest.main()
