import hashlib
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import tag_tones  # noqa: E402


class TagTonesTests(unittest.TestCase):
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

    def test_evaluate_agreement_threshold_and_confusion(self):
        preds = [
            {"id": "1", "name": "a", "tones": ["warm", "editorial"]},
            {"id": "2", "name": "b", "tones": ["minimal"]},
            {"id": "3", "name": "c", "tones": ["bold"]},
            {"id": "4", "name": "d", "tones": ["calm"]},
            {"id": "5", "name": "e", "tones": ["ornate"]},
        ]
        reviews = [
            {"id": "1", "tones": ["warm"]},
            {"id": "2", "tones": ["minimal"]},
            {"id": "3", "tones": ["bold"]},
            {"id": "4", "tones": ["calm"]},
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


if __name__ == "__main__":
    unittest.main()
