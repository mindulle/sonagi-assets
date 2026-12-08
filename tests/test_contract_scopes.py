"""표면 계약(surface_scope·svg_scope) — 계약 헤더 + L1 린트.

Batch 2A(Asset & Contract Guards). 고정하는 것:

- 계약 헤더는 표면 칸을 **선언했을 때만** 넣는다(하위 호환).
- `surface_scope=client-bespoke` 산출물에 하우스 토큰(`--mds-*`)·내부 티켓 ID·
  연락처·외부 URL·QR·SNS가 새면 FAIL. `internal`은 통과.
- `svg_scope=diagrams_and_icons_only`는 작은 아이콘(<=64px)·라벨 도해(<=8
  프리미티브)를 허용하고, 라벨 없는 큰 장식 SVG·사진 슬롯 안 SVG를 FAIL.
- 선언이 없으면 두 룰을 건너뛴다(기존 산출물 회귀 없음).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import contract  # noqa: E402
import lint_render  # noqa: E402

TOKENS = Path(__file__).resolve().parents[1] / "tokens/semantic.json"


def make_svg(body: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1440" height="900" viewBox="0 0 1440 900">'
        '<rect id="background" width="1440" height="900" fill="#ffffff"/>'
        f'<g id="hero">{body}</g>'
        "</svg>"
    )


def contract_block(**extra):
    base = {"schema_version": 1, "tokens_version": "x", "style_id": "s@y", "ruleset_version": "1.1.0"}
    base.update(extra)
    return base


class ContractHeaderScopeTests(unittest.TestCase):
    def test_stamp_omits_scopes_by_default(self):
        header = contract.stamp({"name": "editorial"}, TOKENS)
        self.assertEqual(set(header), set(contract.FIELDS))
        self.assertNotIn("surface_scope", header)
        self.assertNotIn("svg_scope", header)

    def test_stamp_includes_declared_scopes(self):
        header = contract.stamp(
            {"name": "editorial"},
            TOKENS,
            surface_scope="client-bespoke",
            svg_scope="diagrams_and_icons_only",
        )
        self.assertEqual(header["surface_scope"], "client-bespoke")
        self.assertEqual(header["svg_scope"], "diagrams_and_icons_only")

    def test_validate_accepts_scope_fields(self):
        contract.validate({"surface_scope": "internal", "svg_scope": "diagrams_and_icons_only"})

    def test_validate_rejects_unknown_surface_scope(self):
        with self.assertRaises(ValueError):
            contract.validate({"surface_scope": "public"})

    def test_validate_rejects_unknown_svg_scope(self):
        with self.assertRaises(ValueError):
            contract.validate({"svg_scope": "everything"})

    def test_validate_rejects_unknown_keys(self):
        with self.assertRaises(ValueError):
            contract.validate({"surface_scope": "internal", "bogus": 1})

    def test_scope_fields_reads_top_level_and_contract_block(self):
        recipe = {"surface_scope": "internal", "contract": {"svg_scope": "diagrams_and_icons_only"}}
        self.assertEqual(
            contract.scope_fields(recipe),
            {"surface_scope": "internal", "svg_scope": "diagrams_and_icons_only"},
        )

    def test_contract_block_wins_over_top_level(self):
        recipe = {"surface_scope": "internal", "contract": {"surface_scope": "client-bespoke"}}
        self.assertEqual(contract.scope_fields(recipe)["surface_scope"], "client-bespoke")


class LeakDetectionTests(unittest.TestCase):
    def kinds(self, text):
        return {finding["kind"] for finding in contract.leak_findings(text)}

    def test_house_token_detected(self):
        self.assertIn("house_token", self.kinds("<style>.a{color:var(--mds-color-accent)}</style>"))

    def test_internal_ticket_ids_detected(self):
        self.assertIn("internal_id", self.kinds("<text>GRAPH-143 처리</text>"))

    def test_email_url_domain_detected(self):
        kinds = self.kinds("<text>hi@example.com</text><text>https://portfolio.example.org/x</text><text>assets.sonagi.space</text>")
        self.assertTrue({"email", "url", "internal_domain"} <= kinds, kinds)

    def test_phone_detected(self):
        self.assertIn("phone", self.kinds("<text>010-1234-5678</text>"))

    def test_qr_and_sns_detected(self):
        self.assertIn("qr", self.kinds("<title>QR CODE</title>"))
        self.assertIn("sns", self.kinds("<text>instagram @studio</text>"))

    def test_base64_embed_does_not_false_positive(self):
        # data URI payload에는 `--mds-`도 URL도 없다 — 임베드를 걷어 오탐을 막는다.
        payload = '<image href="data:image/png;base64,' + "A" * 400 + '"/>'
        self.assertEqual(contract.leak_findings(payload), [])

    def test_visible_house_name_is_not_a_leak(self):
        # 고객사 이름 '소나기'는 브랜드명이지 내부 흔적이 아니다.
        self.assertEqual(contract.leak_findings("<text>소나기 브랜드</text>"), [])


class SurfaceScopeLintTests(unittest.TestCase):
    def lint(self, body, **scope):
        tmp = Path(tempfile.mkdtemp())
        svg = tmp / "scene.svg"
        svg.write_text(make_svg(body))
        manifest = tmp / "scene.manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "theme": "editorial",
                    "contract": contract_block(**scope),
                    "assets": [],
                    "license_ok": True,
                    "layers": ["hero"],
                }
            )
        )
        return lint_render.lint(svg, manifest, None)

    def rules(self, body, **scope):
        return {f["rule"] for f in self.lint(body, **scope)["findings"]}

    def test_internal_scope_allows_house_tokens(self):
        rules = self.rules(
            "<style>.a{color:var(--mds-color-accent)}</style><text>GRAPH-143</text>",
            surface_scope="internal",
        )
        self.assertNotIn("scope.surface_leak", rules)

    def test_client_bespoke_flags_house_token(self):
        rules = self.rules(
            "<style>.a{color:var(--mds-color-accent)}</style><text>고객사</text>",
            surface_scope="client-bespoke",
        )
        self.assertIn("scope.surface_leak", rules)

    def test_client_bespoke_flags_contact_and_id(self):
        result = self.lint(
            "<text>MDS-123 · hi@example.com · 010-1234-5678</text>",
            surface_scope="client-bespoke",
        )
        finding = next(f for f in result["findings"] if f["rule"] == "scope.surface_leak")
        self.assertEqual(finding["severity"], "fail")
        self.assertEqual(finding["count"], 3, finding["detail"])

    def test_client_bespoke_clean_copy_passes(self):
        rules = self.rules("<text>브랜드 이야기 · 2026</text>", surface_scope="client-bespoke")
        self.assertNotIn("scope.surface_leak", rules)

    def test_no_surface_scope_skips_leak_rule(self):
        rules = self.rules("<style>.a{color:var(--mds-color-accent)}</style>")
        self.assertNotIn("scope.surface_leak", rules)


class SvgScopeLintTests(unittest.TestCase):
    def lint(self, body, **scope):
        tmp = Path(tempfile.mkdtemp())
        svg = tmp / "scene.svg"
        svg.write_text(make_svg(body))
        manifest = tmp / "scene.manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "theme": "editorial",
                    "contract": contract_block(**scope),
                    "assets": [],
                    "license_ok": True,
                    "layers": ["hero"],
                }
            )
        )
        return lint_render.lint(svg, manifest, None)

    def scope_findings(self, body, **extra):
        result = self.lint(body, svg_scope="diagrams_and_icons_only", **extra)
        return [f for f in result["findings"] if f["rule"] == "scope.svg"]

    def shapes(self, n, tag="circle"):
        return "".join(f'<{tag} r="{4 + i}"/>' for i in range(n))

    def test_small_icon_allowed(self):
        self.assertEqual(self.scope_findings('<svg width="24" height="24" viewBox="0 0 24 24"><path d="M0 0L24 24"/></svg>'), [])

    def test_boundary_icon_64px_allowed(self):
        self.assertEqual(self.scope_findings('<svg width="64" height="64" viewBox="0 0 64 64"><path d="M0 0L64 64"/></svg>'), [])

    def test_labeled_diagram_allowed(self):
        body = (
            '<svg width="480" height="320" viewBox="0 0 480 320">'
            '<rect x="0" y="0" width="100" height="40"/>'
            '<rect x="120" y="0" width="100" height="40"/>'
            '<path d="M100 20H120"/>'
            '<text x="10" y="24">1 입력</text><text x="130" y="24">2 처리</text>'
            "</svg>"
        )
        self.assertEqual(self.scope_findings(body), [])

    def test_large_decorative_illustration_fails(self):
        body = f'<g id="illo-art"><svg width="600" height="400" viewBox="0 0 600 400">{self.shapes(20)}</svg></g>'
        findings = self.scope_findings(body)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("장식 SVG", findings[0]["detail"])

    def test_large_svg_with_few_shapes_passes(self):
        # 큰 SVG라도 프리미티브가 적으면 장식 삽화로 보지 않는다.
        body = '<svg width="600" height="400" viewBox="0 0 600 400"><rect/><path/></svg>'
        self.assertEqual(self.scope_findings(body), [])

    def test_labeled_diagram_over_node_budget_still_passes(self):
        # 허용은 "라벨 있는 <=8 프리미티브", 실패는 "라벨 없는 >12 프리미티브"다.
        # 9~12개 라벨 도해는 회색지대 — 큰 삽화가 아니므로 통과시킨다.
        body = '<svg width="480" height="320" viewBox="0 0 480 320">' + self.shapes(10) + "<text>1</text></svg>"
        self.assertEqual(self.scope_findings(body), [])

    def test_unlabeled_dense_diagram_fails(self):
        body = '<svg width="480" height="320" viewBox="0 0 480 320">' + self.shapes(14) + "</svg>"
        self.assertTrue(self.scope_findings(body))

    def test_svg_in_photo_slot_fails(self):
        body = '<g id="illo-fake"><svg width="400" height="300" viewBox="0 0 400 300"><rect/><circle/></svg></g>'
        findings = self.scope_findings(body)
        self.assertEqual(len(findings), 1, findings)
        self.assertIn("사진 슬롯", findings[0]["detail"])

    def test_product_slot_svg_fails(self):
        body = '<g id="product-shot"><svg width="400" height="300" viewBox="0 0 400 300"><rect/></svg></g>'
        self.assertTrue(self.scope_findings(body))

    def test_icon_in_photo_slot_is_allowed(self):
        # 아이콘 크기(<=64px)는 사진이 아니라 글리프다.
        body = '<g id="illo-badge"><svg width="24" height="24" viewBox="0 0 24 24"><path d="M0 0"/></svg></g>'
        self.assertEqual(self.scope_findings(body), [])

    def test_no_svg_scope_skips_rule(self):
        body = f'<g id="illo-art"><svg width="600" height="400" viewBox="0 0 600 400">{self.shapes(20)}</svg></g>'
        result = self.lint(body)
        self.assertNotIn("scope.svg", {f["rule"] for f in result["findings"]})


class FrontmatterScopeTests(unittest.TestCase):
    """content.md frontmatter의 표면 계약 — 레시피까지 값이 실린다."""

    def parse(self, text):
        import import_content

        tmp = Path(tempfile.mkdtemp()) / "x.md"
        tmp.write_text(text)
        report = import_content.Report()
        meta, blocks = import_content.parse(str(tmp), report)
        return report, import_content.build_recipe(str(tmp), meta, blocks)

    def test_frontmatter_scopes_flow_into_recipe(self):
        report, recipe = self.parse(
            """---
name: oil-change
surface_scope: client-bespoke
svg_scope: diagrams_and_icons_only
---

## header
brand: O일

## footer
left: L
"""
        )
        self.assertEqual(report.errors, [])
        self.assertEqual(
            recipe["contract"],
            {"surface_scope": "client-bespoke", "svg_scope": "diagrams_and_icons_only"},
        )

    def test_invalid_frontmatter_scope_is_error(self):
        report, _ = self.parse(
            """---
name: y
surface_scope: public
---

## header
brand: B

## footer
left: L
"""
        )
        self.assertTrue(any("surface_scope" in error for error in report.errors), report.errors)

    def test_no_scope_means_no_contract_key(self):
        report, recipe = self.parse(
            """---
name: z
---

## header
brand: B

## footer
left: L
"""
        )
        self.assertEqual(report.errors, [])
        self.assertNotIn("contract", recipe)


class SvgScopeVerdictTests(unittest.TestCase):
    def test_icon_boundary(self):
        self.assertEqual(contract.svg_scope_verdict(64, 64, 40, False)[0], "icon")
        self.assertNotEqual(contract.svg_scope_verdict(65, 65, 2, False)[0], "icon")

    def test_blocker_requires_no_label_and_many_shapes(self):
        self.assertEqual(contract.svg_scope_verdict(600, 400, 13, False)[0], "blocker")
        self.assertEqual(contract.svg_scope_verdict(600, 400, 12, False)[0], "graphic")
        self.assertEqual(contract.svg_scope_verdict(600, 400, 13, True)[0], "graphic")

    def test_labeled_compact_is_diagram(self):
        self.assertEqual(contract.svg_scope_verdict(600, 400, 8, True)[0], "diagram")


if __name__ == "__main__":
    unittest.main()
