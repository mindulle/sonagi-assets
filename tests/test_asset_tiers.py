"""sonagi-assets A/B/X 3단 등급 판별기 · generated-approved 편입 가드 테스트."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import asset_tiers  # noqa: E402

DEFECT_OVERRIDE_IDS = {
    "B1A9ED18-D141-43E1-9ED0-64F5E980B54C": "illlustrations",
    "892B2F61-3851-4520-A1A8-40515A9FF7A4": "illlustrations",
    "7CE69CA3-6167-477C-AE68-D29E37A199BB": "illlustrations",
    "dcec8aa1-cfca-4cf0-aab1-701db1c51dc4": "the-met",
    "f192a18a-b935-43ba-b52e-908787417176": "the-met",
    "FDA6B0BA-21DE-40A2-8023-0A6E5D761895": "etchings",
    "47F3F48A-DF87-4728-BB63-B41555A5B681": "etchings",
    "ABD47B09-3EC1-4504-882A-B2AA6B191410": "etchings",
}


def _asset(asset_id: str = "asset-1", pack: str = "illlustrations", scope: str = "bundle") -> dict:
    return {"asset_id": asset_id, "source": "sonagi-assets", "license_scope": scope, "pack": pack}


def _valid_generated_approved() -> dict:
    return {
        "asset_id": "gen-approved-1",
        "owner_approved": True,
        "reusable": True,
        "client_specific": False,
        "storage_prefix": "generated-approved/2026/travel-hero.png",
        "tier": "A",
        "derived_from": "B-asset-original-1",
    }


class TierRulesConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = asset_tiers.load_rules()
        self.overrides = asset_tiers.load_overrides()

    def test_policy_constants_and_config_are_valid(self) -> None:
        policy = self.rules["policy"]
        self.assertEqual(policy["allowed_tiers"], ["A", "B", "X"])
        self.assertIs(policy["usage_frequency_affects_tier"], False)
        self.assertEqual(policy["artisan_production_allowed"], ["A"])
        self.assertEqual(policy["draw_sketch_allowed"], ["A", "B"])
        self.assertEqual(asset_tiers.validate_tier_config(self.rules, self.overrides), [])

    def test_defect_override_ids_are_all_x(self) -> None:
        self.assertEqual(len(self.overrides["overrides"]), 8)
        for asset_id, pack in DEFECT_OVERRIDE_IDS.items():
            with self.subTest(asset_id=asset_id):
                self.assertIn(asset_id, self.overrides["overrides"])
                self.assertEqual(self.overrides["overrides"][asset_id]["tier"], "X")
                self.assertEqual(self.overrides["overrides"][asset_id]["pack"], pack)
                self.assertEqual(asset_tiers.resolve_tier(_asset(asset_id, pack), self.rules, self.overrides), "X")


class ResolveTierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = asset_tiers.load_rules()
        self.overrides = asset_tiers.load_overrides()

    def test_non_bundle_is_forced_x_even_with_override_promotion(self) -> None:
        for scope in ("blocked", "output", "owner-research", "", None):
            with self.subTest(scope=scope):
                asset = _asset("force-x-1", "generated-approved", scope=scope)
                self.assertEqual(asset_tiers.resolve_tier(asset, self.rules, self.overrides), "X")
                override = {"overrides": {"force-x-1": {"tier": "A", "reason": "tamper"}}}
                self.assertEqual(asset_tiers.resolve_tier(asset, self.rules, override), "X")

    def test_a_packs_resolve_a(self) -> None:
        for pack in ("mindulle-icons", "icon-pack", "textures-cc0", "overlays-cc0", "generated-approved"):
            with self.subTest(pack=pack):
                self.assertEqual(asset_tiers.resolve_tier(_asset(pack=pack), self.rules, self.overrides), "A")

    def test_b_packs_resolve_b_and_unregistered_defaults_b(self) -> None:
        for pack in ("illlustrations", "opendoodles", "etchings", "the-met", "cma", "unknown-pack"):
            with self.subTest(pack=pack):
                self.assertEqual(asset_tiers.resolve_tier(_asset(pack=pack), self.rules, self.overrides), "B")

    def test_pack_from_tagging_meta_and_generated_approved_storage_prefix(self) -> None:
        tagging_asset = {
            "asset_id": "d-e25",
            "license_scope": "bundle",
            "tagging_meta": {"pack": "opendoodles"},
        }
        self.assertEqual(asset_tiers.resolve_tier(tagging_asset, self.rules, self.overrides), "B")
        gen_asset = {"asset_id": "gen-1", "license_scope": "bundle", "storage_prefix": "generated-approved/x/y.png"}
        self.assertEqual(asset_tiers.resolve_tier(gen_asset, self.rules, self.overrides), "A")

    def test_b_original_cannot_be_promoted_to_a_by_override(self) -> None:
        asset = _asset("b-original-1", "illlustrations")
        override = {"overrides": {"b-original-1": {"tier": "A", "pack": "illlustrations"}}}
        self.assertEqual(asset_tiers.resolve_tier(asset, self.rules, override), "B")
        self.assertTrue(asset_tiers.validate_tier_config(self.rules, override))
        # A 팩 강등 오버라이드는 허용한다.
        downgrade = {"overrides": {"a-original-1": {"tier": "B", "pack": "icon-pack"}}}
        self.assertEqual(asset_tiers.resolve_tier(_asset("a-original-1", "icon-pack"), self.rules, downgrade), "B")


class SurfaceFilterTests(unittest.TestCase):
    def test_draw_sketch_allows_a_and_b_blocks_x_artisan_allows_only_a(self) -> None:
        assets = [
            _asset("icon-1", "icon-pack"),
            _asset("illu-1", "illlustrations"),
            _asset("doodle-1", "opendoodles"),
            _asset("etching-1", "etchings"),
            _asset("defect-1", "illlustrations"),
            _asset("license-blocked", "icon-pack", scope="blocked"),
        ]
        overrides = {"overrides": {"defect-1": {"tier": "X"}}}
        sketch = asset_tiers.filter_for_surface(assets, surface="draw-sketch", rules=asset_tiers.load_rules(), overrides=overrides)
        self.assertEqual([a["asset_id"] for a in sketch], ["icon-1", "illu-1", "doodle-1", "etching-1"])
        artisan = asset_tiers.filter_for_surface(assets, surface="artisan-production", rules=asset_tiers.load_rules(), overrides=overrides)
        self.assertEqual([a["asset_id"] for a in artisan], ["icon-1"])
        self.assertEqual(artisan, [assets[0]])

    def test_unknown_surface_raises(self) -> None:
        with self.assertRaises(ValueError):
            asset_tiers.filter_for_surface([], surface="unknown")


class GeneratedApprovedGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = asset_tiers.load_rules()
        self.overrides = asset_tiers.load_overrides()

    def test_valid_generated_approved_entry_passes(self) -> None:
        record = _valid_generated_approved()
        self.assertEqual(asset_tiers.validate_generated_approved_entry(record, self.rules, self.overrides), [])

    def test_owner_approval_reusable_and_client_specific_guards(self) -> None:
        cases = [
            ("owner_approved", False),
            ("owner_approved", None),
            ("reusable", False),
            ("client_specific", True),
            ("client_specific", None),
        ]
        for field, bad_value in cases:
            with self.subTest(field=field, value=bad_value):
                record = _valid_generated_approved()
                record[field] = bad_value
                errors = asset_tiers.validate_generated_approved_entry(record, self.rules, self.overrides)
                self.assertTrue(any(field in err for err in errors), errors)

    def test_storage_prefix_and_tier_are_forced(self) -> None:
        record = _valid_generated_approved()
        record["storage_prefix"] = "assets/generated-approved-typo/x.png"
        record["tier"] = "B"
        errors = asset_tiers.validate_generated_approved_entry(record, self.rules, self.overrides)
        self.assertTrue(any("storage_prefix" in err for err in errors), errors)
        self.assertTrue(any("tier" in err for err in errors), errors)

    def test_derived_from_preserved_and_original_b_tier_unchanged(self) -> None:
        record = _valid_generated_approved()
        self.assertEqual(record["derived_from"], "B-asset-original-1")
        errors = asset_tiers.validate_generated_approved_entry(record, self.rules, self.overrides)
        self.assertEqual(errors, [])
        original = _asset(record["derived_from"], "illlustrations")
        self.assertEqual(asset_tiers.resolve_tier(original, self.rules, self.overrides), "B")
        self.assertNotIn(record["derived_from"], self.overrides["overrides"])

    def test_derived_from_rejects_empty_or_promoted_original(self) -> None:
        record = _valid_generated_approved()
        record["derived_from"] = "  "
        errors = asset_tiers.validate_generated_approved_entry(record, self.rules, self.overrides)
        self.assertTrue(any("derived_from" in err for err in errors), errors)

        record = _valid_generated_approved()
        tampered = {"overrides": {record["derived_from"]: {"tier": "A", "pack": "illlustrations"}}}
        errors = asset_tiers.validate_generated_approved_entry(record, self.rules, tampered)
        self.assertTrue(any("must not be promoted" in err for err in errors), errors)
        # 검증 호출은 오버라이드 원본을 변조하지 않는다.
        self.assertEqual(tampered["overrides"][record["derived_from"]]["tier"], "A")


class AuditCliTests(unittest.TestCase):
    def test_audit_jsonl_distribution_for_canonical_dataset(self) -> None:
        dataset = ROOT / "data/vlm_meta_tags_v1.jsonl"
        result = asset_tiers.audit_jsonl(dataset)
        self.assertEqual(result["total"], 231)
        self.assertEqual(result["tiers"], {"A": 0, "B": 223, "X": 8})
        self.assertEqual(result["overrides_applied"], 8)
        self.assertEqual(result["surface_counts"], {"artisan-production": 0, "draw-sketch": 223})
        self.assertEqual(result["by_pack"]["illlustrations"], {"A": 0, "B": 130, "X": 3})
        self.assertEqual(result["by_pack"]["the-met"], {"A": 0, "B": 18, "X": 2})
        self.assertEqual(result["by_pack"]["etchings"], {"A": 0, "B": 22, "X": 3})

    def test_cli_audit_jsonl_and_check_config(self) -> None:
        dataset = ROOT / "data/vlm_meta_tags_v1.jsonl"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = asset_tiers.main(["--audit-jsonl", str(dataset)])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["tiers"]["X"], 8)
        self.assertEqual(payload["tiers"]["B"], 223)
        self.assertEqual(payload["tiers"]["A"], 0)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = asset_tiers.main(["--check-config"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue()), {"valid": True, "errors": []})


if __name__ == "__main__":
    unittest.main()
