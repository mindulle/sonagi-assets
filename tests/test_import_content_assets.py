"""`import_content.py` 자산 검사 — 래스터 슬롯이 illustration·photo를 모두 받는다.

HOSTANDARD `entry_pack` 리허설(§5a)에서 드러난 구멍: `asset_index()`는 카탈로그
항목을 모든 `kind:*` 태그로 색인하는데 `check_assets()`는 `"illustration"`만
조회했다. `render_recipe.py`의 `RASTER_SLOT_KINDS`는 `kind:illustration`과
`kind:photo`를 모두 받으므로, `kind:photo` 자산은 렌더는 되지만 임포트가 먼저
`… 을 카탈로그에서 찾을 수 없습니다`로 죽었다.

여기서 고정하는 것:
- `kind:photo` 자산이 hero.illustration·gallery에서 해석된다.
- `kind:illustration` 자산도 계속 해석된다(회귀 방지).
- 둘 다 없으면 여전히 오류다(누락 자산은 조용히 통과하지 않는다).
- 두 파일의 슬롯 종류 집합이 같다(렌더러·임포터 계약 일치).
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import import_content  # noqa: E402
import render_recipe  # noqa: E402


def _item(name, kind, *, scope="bundle", license_="cc0-1.0"):
    return {
        "name": name,
        "tags": [f"kind:{kind}", "origin:open-source", f"scope:{scope}", "license:cc0"],
        "license": license_,
        "license_scope": scope,
    }


def _index(*items):
    index = {}
    for item in items:
        for tag in item["tags"]:
            if tag.startswith("kind:"):
                index.setdefault(tag.split(":", 1)[1], {})[item["name"]] = item
    return index


def _hero(name):
    return {
        "type": "hero",
        "illustration": [name],
        "ctaIcon": "",
    }


def _gallery(name):
    return {"type": "gallery", "items": [name]}


class RasterSlotKindContractTests(unittest.TestCase):
    def test_importer_and_renderer_agree_on_slot_kinds(self):
        self.assertEqual(
            set(import_content.RASTER_SLOT_KINDS),
            {kind.split(":", 1)[1] for kind in render_recipe.RASTER_SLOT_KINDS},
        )


class CheckAssetsRasterResolutionTests(unittest.TestCase):
    def _check(self, blocks, index):
        report = import_content.Report()
        import_content.check_assets(blocks, index, report)
        return report

    def test_photo_resolves_in_hero_illustration(self):
        index = _index(_item("linen-console", "photo"))
        report = self._check([_hero("linen-console")], index)
        self.assertEqual(report.errors, [], report.errors)

    def test_photo_resolves_in_gallery(self):
        index = _index(_item("linen-console", "photo"))
        report = self._check([_gallery("linen-console")], index)
        self.assertEqual(report.errors, [], report.errors)

    def test_illustration_still_resolves(self):
        index = _index(_item("etching-plate", "illustration"))
        report = self._check([_hero("etching-plate"), _gallery("etching-plate")], index)
        self.assertEqual(report.errors, [], report.errors)

    def test_asset_index_with_only_photo_kind_is_visible(self):
        catalog = {"items": [_item("linen-console", "photo")]}
        index = {}
        # 실제 asset_index()를 태우지 않고도 같은 색인 모양을 확인한다.
        for item in catalog["items"]:
            for tag in item["tags"]:
                if tag.startswith("kind:"):
                    index.setdefault(tag.split(":", 1)[1], {})[item["name"]] = item
        self.assertIn("photo", index)
        report = self._check([_hero("linen-console")], index)
        self.assertEqual(report.errors, [], report.errors)

    def test_missing_asset_still_fails(self):
        index = _index(_item("linen-console", "photo"))
        report = self._check([_hero("does-not-exist")], index)
        self.assertEqual(len(report.errors), 1, report.errors)
        self.assertIn("찾을 수 없습니다", report.errors[0])

    def test_missing_asset_suggests_nearest_raster_name(self):
        index = _index(_item("linen-console", "photo"), _item("etching-plate", "illustration"))
        report = self._check([_hero("linen-consol")], index)
        self.assertEqual(len(report.errors), 1, report.errors)
        self.assertIn("linen-console", report.errors[0])

    def test_blocked_photo_is_still_an_error(self):
        index = _index(_item("restricted-photo", "photo", scope="blocked"))
        report = self._check([_hero("restricted-photo")], index)
        self.assertEqual(len(report.errors), 1, report.errors)
        self.assertIn("사용 불가", report.errors[0])

    def test_output_scope_photo_warns_but_passes(self):
        index = _index(_item("generated-photo", "photo", scope="output", license_="generated"))
        report = self._check([_hero("generated-photo")], index)
        self.assertEqual(report.errors, [], report.errors)
        self.assertEqual(len(report.warnings), 1, report.warnings)
        self.assertIn("결과물 전용", report.warnings[0])

    def test_same_name_in_both_kinds_reports_both_scopes(self):
        # 같은 이름이 illustration(정상)·photo(차단)로 겹치면 더 엄격한 쪽을 따른다.
        index = _index(
            _item("shared", "illustration"),
            _item("shared", "photo", scope="blocked"),
        )
        report = self._check([_hero("shared")], index)
        self.assertEqual(len(report.errors), 1, report.errors)
        self.assertIn("사용 불가", report.errors[0])

    def test_icon_slot_does_not_accept_photo(self):
        block = {"type": "features", "items": [{"icon": "only-photo", "title": "T"}]}
        index = _index(_item("only-photo", "photo"))
        report = self._check([block], index)
        self.assertEqual(len(report.errors), 1, report.errors)
        self.assertIn("icon", report.errors[0])


class HeroBodyLimitTests(unittest.TestCase):
    """hero.body 경고 상한(70자)은 생성 중단 없이 경고만 낸다(CONTENT_FORMAT §8)."""

    def test_over_limit_subheadline_warns_but_does_not_error(self):
        # HOSTANDARD §5c: 브리프 부제가 상한을 넘겨도 경고만 하고 생성을 계속한다.
        body = "객실 운영을 표준화해 분산된 숙소를 하나의 네트워크로 연결합니다. 예약·린넨·현장·리포트를 하나의 운영 시스템으로 묶어 관리합니다."
        self.assertGreater(len(body), import_content.LIMITS["hero.body"])
        report = import_content.Report()
        section = {"line": 1, "body": []}
        block = import_content.build_hero(
            section,
            {"title": "t", "body": body},
            {},
            [],
            report,
        )
        self.assertEqual(block["body"], body)
        self.assertEqual(report.errors, [], report.errors)
        self.assertTrue(any("hero.body" in w for w in report.warnings), report.warnings)


if __name__ == "__main__":
    unittest.main()
