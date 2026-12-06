import hashlib
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import tag_tones  # noqa: E402


class TagTonesTests(unittest.TestCase):
    def test_load_gemini_workbook_csv_adds_unreviewed_app_provenance(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", encoding="utf-8", newline="", delete=False) as f:
            f.write("idx,id,name,tones,note\n1,asset-1,flower.svg,warm+vivid,gemini-app\n")
            path = f.name
        try:
            records = tag_tones.load_tone_records(path)
        finally:
            os.unlink(path)
        self.assertEqual(records[0]["tones"], ["warm", "vivid"])
        basis = records[0]["tone_basis"]
        self.assertEqual(basis["taxonomy_version"], "0.2")
        self.assertEqual(basis["model"], "Google Gemini app (exact model version unknown)")
        self.assertEqual(basis["prompt_version"], "tone-v0.2-gemini-app")
        self.assertEqual(basis["reviewed_by"], "")
        self.assertEqual(basis["reviewed_at"], "")

    def test_select_spike_sample_excludes_icons_glyphs_junk_and_sorts_by_sha256(self):
        items = [
            {"id": "icon-1", "kind": "asset", "topics": ["icon"], "junk": False},
            {"id": "glyph-1", "kind": "glyph", "topics": [], "junk": False},
            {"id": "junk-1", "kind": "asset", "topics": ["illustration"], "junk": True},
            {"id": "tag-icon", "kind": "asset", "topics": [], "tags": ["topic:icon"], "junk": False},
            {"id": "illu-a", "kind": "asset", "topics": ["illustration"], "junk": False},
            {"id": "illu-b", "kind": "asset", "topics": ["landscape"], "junk": False},
            {"id": "illu-c", "kind": "asset", "topics": [], "junk": False},
        ]
        picked = tag_tones.select_spike_sample(items, limit=2)
        expected_order = sorted(
            ["illu-a", "illu-b", "illu-c"],
            key=lambda x: hashlib.sha256(x.encode("utf-8")).hexdigest(),
        )[:2]
        self.assertEqual([i["id"] for i in picked], expected_order)

    def test_parse_tone_response_caps_at_two_and_filters_invalid(self):
        raw = r"""```json
        {"tones": ["WARM", "editorial", "invalid-tone", "bold", "warm"], "rationale": "크림 배경과 세리프\n"}
        ```"""
        tones, rationale = tag_tones.parse_tone_response(raw)
        self.assertEqual(tones, ["warm", "editorial"])
        self.assertEqual(rationale, "크림 배경과 세리프")

    def test_parse_drops_second_tag_from_same_axis(self):
        tones, _ = tag_tones.parse_tone_response('{"tones": ["minimal", "ornate", "warm"], "rationale": "x"}')
        self.assertEqual(tones, ["minimal", "warm"])

    def test_taxonomy_v02_has_four_axes_and_consistent_keys(self):
        self.assertEqual(tag_tones.TAXONOMY_VERSION, "0.2")
        self.assertEqual(len(tag_tones.TONE_AXES), 4)
        for pair in tag_tones.TONE_AXES.values():
            for key in pair:
                self.assertIn(key, tag_tones.TONE_TAXONOMY)
                self.assertNotEqual(tag_tones.AXIS_OF[key], None)
        self.assertNotIn("calm", tag_tones.TONE_TAXONOMY)

    def test_prompt_lists_axes(self):
        prompt = tag_tones.build_prompt("sample")
        for axis in tag_tones.TONE_AXES:
            self.assertIn(f"[{axis}]", prompt)
        self.assertIn("같은 차원의 두 값은 동시에 고를 수 없습니다", prompt)

    def test_evaluate_agreement_threshold_and_confusion(self):
        preds = [
            {"id": "1", "name": "a", "tones": ["warm", "editorial"]},
            {"id": "2", "name": "b", "tones": ["minimal"]},
            {"id": "3", "name": "c", "tones": ["bold"]},
            {"id": "4", "name": "d", "tones": ["muted"]},
            {"id": "5", "name": "e", "tones": ["ornate"]},
        ]
        reviews = [
            {"id": "1", "tones": ["warm"]},
            {"id": "2", "tones": ["minimal"]},
            {"id": "3", "tones": ["bold"]},
            {"id": "4", "tones": ["muted"]},
            {"id": "5", "tones": ["editorial"]},  # mismatch
        ]
        res = tag_tones.evaluate_agreement(preds, reviews, threshold=0.80)
        self.assertEqual(res["total"], 5)
        self.assertEqual(res["top1_matches"], 4)
        self.assertEqual(res["top1_rate"], 0.8)
        self.assertTrue(res["passed"])
        self.assertEqual(res["confusion"], {"ornate -> editorial": 1})
        md = tag_tones.format_spike_report_md(res)
        self.assertIn("PASS", md)
        self.assertIn("ornate -> editorial", md)

    def test_merge_requires_valid_tone_basis_and_preserves_existing_fields(self):
        catalog = {
            "generated_at": "2026-11-24T00:00:00Z",
            "items": [
                {"id": "1", "name": "etching-1", "license": "cc0", "license_scope": "bundle"},
                {"id": "2", "name": "etching-2", "license": "cc0", "license_scope": "bundle"},
                {"id": "3", "name": "blocked-1", "license": "unknown", "license_scope": "blocked"},
            ],
        }
        valid_basis = tag_tones.build_tone_basis(
            model="gemini-2.5-flash",
            reviewed_by="human",
            reviewed_at="2026-12-02",
        )
        records = [
            {"id": "1", "tones": ["editorial", "warm"], "tone_basis": valid_basis},
            {"id": "2", "tones": ["minimal"], "tone_basis": {"taxonomy_version": "0.1"}},  # incomplete basis
            {"id": "3", "tones": ["bold"], "tone_basis": valid_basis},  # blocked item
        ]
        merged, stats = tag_tones.merge_tones_into_catalog(catalog, records, require_reviewed=True)
        self.assertEqual(stats["updated"], 1)
        self.assertEqual(stats["skipped_invalid"], 1)
        self.assertEqual(merged["items"][0]["tones"], ["editorial", "warm"])
        self.assertEqual(merged["items"][0]["tone_basis"], valid_basis)
        self.assertEqual(merged["items"][0]["license"], "cc0")
        self.assertNotIn("tones", merged["items"][1])
        self.assertNotIn("tones", merged["items"][2])

    def test_merge_skips_tags_from_other_taxonomy_version(self):
        catalog = {"items": [{"id": "1", "name": "etching-1", "license_scope": "bundle"}]}
        basis = tag_tones.build_tone_basis(
            model="gemini-2.5-flash",
            reviewed_by="human",
            reviewed_at="2026-12-02",
        )
        stale = dict(basis, taxonomy_version="0.1")
        merged, stats = tag_tones.merge_tones_into_catalog(
            catalog,
            [{"id": "1", "tones": ["minimal"], "tone_basis": stale}],
            require_reviewed=True,
        )
        self.assertEqual(stats["skipped_invalid"], 1)
        self.assertEqual(stats["updated"], 0)
        self.assertNotIn("tones", merged["items"][0])

    def test_no_hardcoded_proxy_defaults_in_source(self):
        source = open(os.path.join(os.path.dirname(__file__), "..", "scripts", "tag_tones.py"), encoding="utf-8").read()
        self.assertNotIn("38107", source)
        self.assertNotIn("CLIPROXY", source)

    def test_resolve_vision_api_prefers_explicit_args(self):
        base, key = tag_tones.resolve_vision_api("https://example.test/v1", "explicit-key")
        self.assertEqual(base, "https://example.test/v1")
        self.assertEqual(key, "explicit-key")

    def test_resolve_vision_api_uses_openai_env(self):
        env = {"OPENAI_API_KEY": "sk-test", "OPENAI_BASE_URL": "https://compat.test"}
        with mock.patch.dict(os.environ, env, clear=True):
            base, key = tag_tones.resolve_vision_api()
        self.assertEqual(base, "https://compat.test")
        self.assertEqual(key, "sk-test")

    def test_resolve_vision_api_defaults_to_official_openai(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            base, key = tag_tones.resolve_vision_api()
        self.assertEqual(base, tag_tones.DEFAULT_API_BASE)
        self.assertEqual(key, "sk-test")

    def test_resolve_vision_api_errors_when_unconfigured(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(SystemExit) as ctx:
                tag_tones.resolve_vision_api()
        self.assertIn("OPENAI_API_KEY", str(ctx.exception))

    def test_chat_completion_endpoint_normalizes_v1(self):
        self.assertEqual(tag_tones._chat_completions_endpoint("https://api.openai.com"), "https://api.openai.com/v1/chat/completions")
        self.assertEqual(tag_tones._chat_completions_endpoint("https://api.openai.com/"), "https://api.openai.com/v1/chat/completions")
        self.assertEqual(tag_tones._chat_completions_endpoint("https://compat.test/v1"), "https://compat.test/v1/chat/completions")


if __name__ == "__main__":
    unittest.main()
