#!/usr/bin/env python3
"""Pack B(제품 포디움 45컷)·Pack C(미니멀 조형 오브제 40컷) wave-1 스테이징 패키저.

`harvest_curriculum_130.json`에서 status=done인 두 팩 85개 항목을 읽어
`generated-approved/pack-b-podiums/`와 `generated-approved/pack-c-objects/`에
원본 JPEG를 복사(필요 시)하고, Pillow로 무결성·RGB·1024px 이상을 검증한 뒤
§14 `vlm_meta_schema`·`asset_tiers` A등급 가드를 통과하는 JSONL과 요약 JSON을
결정론적으로 생성한다. 절대 경로·호스트 경로는 어떤 산출물에도 기록하지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from PIL import Image, ImageStat

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import asset_tiers  # noqa: E402
import vlm_meta_schema  # noqa: E402

DEFAULT_MANIFEST = ROOT / "data/pack-bc-wave1.jsonl"
DEFAULT_SUMMARY = ROOT / "data/pack-bc-wave1_summary.json"

PACKS = ("pack-b-podiums", "pack-c-objects")
MIN_DIMENSION = 1024
SCHEMA_VERSION = "roadmap-s14-v1"

SUBCAT_METADATA: dict[str, dict[str, Any]] = {
    "beauty-wellness": {
        "genre": "d2c-commerce",
        "industry": "뷰티·웰니스 D2C 브랜드 제품 촬영·상세페이지 합성 배경",
        "mood": "절제된 자연광과 따뜻한 미색 스톤·플라스터 질감의 클린 뷰티 스튜디오 무드",
        "layout_structure": "빈 중앙 제품 합성 존을 중심으로 사방 여백을 확보한 단일 포디움 배경 구도",
        "cliches_to_avoid": [
            "빈 중앙 제품 합성 존에 제품·텍스트·로고를 얹지 않고 배경만 노출해 용도를 잃는 사용",
            "과도한 보정이나 플라스틱 광택을 덧입혀 무광 자연 질감과 부드러운 그림자를 해치는 사용",
        ],
        "best_use_case": "뷰티·웰니스 제품 상세페이지, 커머스 히어로, SNS 광고의 빈 포디움 합성 배경",
    },
    "fnb-organic": {
        "genre": "d2c-commerce",
        "industry": "식음료·유기농·카페 F&B 브랜드 제품 촬영 배경",
        "mood": "소박한 우드·린넨·테라코타 소재의 따뜻하고 유기적인 카페·베이커리 스튜디오 무드",
        "layout_structure": "빈 중앙 제품 합성 존을 중심으로 사방 여백을 확보한 단일 포디움 배경 구도",
        "cliches_to_avoid": [
            "빈 중앙 제품 합성 존에 제품·텍스트·로고를 얹지 않고 배경만 노출해 용도를 잃는 사용",
            "과도한 보정이나 플라스틱 광택을 덧입혀 무광 자연 질감과 부드러운 그림자를 해치는 사용",
        ],
        "best_use_case": "식음료·유기농 브랜드 제품 상세페이지와 패키지 컨셉 제안용 합성 배경",
    },
    "space-interior": {
        "genre": "studio-creative",
        "industry": "공간·인테리어·리빙 브랜드 스튜디오 촬영 배경",
        "mood": "부드러운 창광과 절제된 중립 소재의 차분한 인테리어 스칸디나비아 무드",
        "layout_structure": "빈 중앙 제품 합성 존을 중심으로 사방 여백을 확보한 단일 포디움 배경 구도",
        "cliches_to_avoid": [
            "빈 중앙 제품 합성 존에 제품·텍스트·로고를 얹지 않고 배경만 노출해 용도를 잃는 사용",
            "과도한 보정이나 플라스틱 광택을 덧입혀 무광 자연 질감과 부드러운 그림자를 해치는 사용",
        ],
        "best_use_case": "리빙·인테리어 브랜드 캠페인 히어로와 에디토리얼 제품 합성 배경",
    },
    "tech-modern": {
        "genre": "b2b-saas",
        "industry": "테크·모던 가전·B2B 제품 스튜디오 배경",
        "mood": "무광 메탈·슬레이트·글라스의 차갑고 정밀한 모던 테크 스튜디오 무드",
        "layout_structure": "빈 중앙 제품 합성 존을 중심으로 사방 여백을 확보한 단일 포디움 배경 구도",
        "cliches_to_avoid": [
            "빈 중앙 제품 합성 존에 제품·텍스트·로고를 얹지 않고 배경만 노출해 용도를 잃는 사용",
            "과도한 보정이나 플라스틱 광택을 덧입혀 무광 금속·슬레이트 질감을 해치는 사용",
        ],
        "best_use_case": "테크·가전·B2B SaaS 제품 목업과 랜딩 히어로용 빈 포디움 합성 배경",
    },
    "ceramic-stone": {
        "genre": "studio-creative",
        "industry": "세라믹·스톤 조형 오브제 에디토리얼 스틸라이프",
        "mood": "무광 세라믹·스톤의 조용한 질감과 절제된 원색의 조형 스틸라이프 무드",
        "layout_structure": "중앙 단일 조형 오브제 배치와 사방 균등한 네거티브 스페이스 스틸라이프 구도",
        "cliches_to_avoid": [
            "단일 조형 오브제 주변의 네거티브 스페이스를 잘라내고 조밀한 패턴 배경을 덧입히는 사용",
            "강한 유색 조명을 더해 무광 세라믹·스톤의 절제된 질감과 부드러운 그림자를 해치는 사용",
        ],
        "best_use_case": "브랜드 무드보드, 에디토리얼 섹션 구분, 패키지 컨셉 제안용 미니멀 조형 오브제 비주얼",
    },
    "frosted-glass": {
        "genre": "studio-creative",
        "industry": "프로스티드 글라스 조형 오브제 브랜드 무드 비주얼",
        "mood": "프로스티드 글라스의 반투명 확산광과 은은한 컬러 틴트의 조형 무드",
        "layout_structure": "중앙 단일 조형 오브제 배치와 사방 균등한 네거티브 스페이스 스틸라이프 구도",
        "cliches_to_avoid": [
            "단일 조형 오브제 주변의 네거티브 스페이스를 잘라내고 조밀한 패턴 배경을 덧입히는 사용",
            "강한 네온 조명을 더해 반투명 글라스의 절제된 확산광과 그림자를 해치는 사용",
        ],
        "best_use_case": "뷰티·테크 브랜드 무드보드와 에디토리얼 소재 비주얼, 패키지 컨셉 제안용 오브제 이미지",
    },
    "paper-relief": {
        "genre": "studio-creative",
        "industry": "페이퍼 릴리프·메탈 조형 오브제 에디토리얼 소재 비주얼",
        "mood": "헤비 코튼 페이퍼·메탈의 레이어드 릴리프와 부드러운 그림자의 미니멀 오브제 무드",
        "layout_structure": "중앙 단일 조형 오브제 배치와 사방 균등한 네거티브 스페이스 스틸라이프 구도",
        "cliches_to_avoid": [
            "단일 조형 오브제 주변의 네거티브 스페이스를 잘라내고 조밀한 패턴 배경을 덧입히는 사용",
            "강한 유색 조명을 더해 페이퍼·메탈의 미세한 릴리프 질감과 그림자를 해치는 사용",
        ],
        "best_use_case": "인쇄·패키지·브랜드 아이덴티티 제안서의 소재 무드보드와 에디토리얼 섹션 비주얼",
    },
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _polarity_from_luma(mean_luma: float) -> str:
    if mean_luma < 110:
        return "dark"
    if mean_luma < 150:
        return "mixed"
    return "light"


def inspect_image(path: Path) -> dict[str, Any]:
    """Pillow로 무결성·RGB·최소 1024px를 검증하고 결정론적 메타를 반환한다."""
    if not path.is_file():
        raise FileNotFoundError(f"staged image missing: {path}")
    try:
        with Image.open(path) as image:
            image.verify()
    except Exception as exc:  # noqa: BLE001 - 손상 이미지를 원인과 함께 중단
        raise ValueError(f"corrupt image: {path.name}: {exc}") from exc
    with Image.open(path) as image:
        image.load()
        width, height = image.size
        mode = image.mode
        fmt = image.format
        if mode != "RGB":
            raise ValueError(f"image must be RGB: {path.name} mode={mode}")
        if width < MIN_DIMENSION or height < MIN_DIMENSION:
            raise ValueError(f"image too small: {path.name} {width}x{height}")
        mean_luma = round(float(ImageStat.Stat(image.convert("L")).mean[0]), 2)
    return {
        "format": fmt or "JPEG",
        "mode": mode,
        "width": width,
        "height": height,
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "mean_luma": mean_luma,
    }


def _sanitized_rel_path(item: dict[str, Any]) -> str:
    pack = item["pack"]
    code = item["code"]
    slug = item["slug"]
    expected_name = f"{code}_{slug}.jpg"
    rel = PurePosixPath(str(item.get("rel_path") or ""))
    prefix = f"generated-approved/{pack}/"
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"{code}: unsafe rel_path")
    if len(rel.parts) != 2 or rel.parts[0] != pack:
        raise ValueError(f"{code}: unexpected rel_path layout: {item.get('rel_path')}")
    if rel.name != expected_name:
        raise ValueError(f"{code}: rel_path filename mismatch: {rel.name} != {expected_name}")
    if item.get("storage_prefix") != prefix:
        raise ValueError(f"{code}: unexpected storage_prefix: {item.get('storage_prefix')}")
    return f"{prefix}{rel.name}"


def _select_curriculum_items(curriculum: dict[str, Any]) -> list[dict[str, Any]]:
    raw_items = curriculum.get("items") if isinstance(curriculum, dict) else curriculum
    if not isinstance(raw_items, list):
        raise ValueError("curriculum must contain an items list")
    selected: list[dict[str, Any]] = []
    for pack in PACKS:
        pack_items = [item for item in raw_items if item.get("pack") == pack and item.get("status") == "done"]
        if not pack_items:
            raise ValueError(f"no done {pack} items found in curriculum")
        if len({item.get("code") for item in pack_items}) != len(pack_items):
            raise ValueError(f"duplicate code in {pack} items")
        pack_items.sort(key=lambda item: str(item["code"]))
        selected.extend(pack_items)
    for item in selected:
        if item.get("tier") != "A":
            raise ValueError(f"{item.get('code')}: curriculum tier must be A")
        if item.get("owner_approved") is not True or item.get("reusable") is not True or item.get("client_specific") is not False:
            raise ValueError(f"{item.get('code')}: curriculum approval flags must be A-tier generated-approved")
    return selected


def stage_images(selected: list[dict[str, Any]], source_root: Path, repo_root: Path) -> dict[str, Any]:
    """원본 JPEG를 generated-approved/<pack>/로 복사한다. 같은 바이트면 건드리지 않는다(멱등)."""
    copied = 0
    reused = 0
    for item in selected:
        rel = _sanitized_rel_path(item)
        source = source_root / PurePosixPath(str(item["rel_path"]))
        if not source.is_file():
            raise FileNotFoundError(f"source image missing: {source}")
        target = repo_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        source_sha = sha256_file(source)
        if target.is_file() and sha256_file(target) == source_sha:
            reused += 1
        else:
            shutil.copy2(source, target)
            copied += 1
        inspect_image(target)
    return {"copied": copied, "reused": reused, "staged": len(selected)}


def build_record(item: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    pack = item["pack"]
    code = item["code"]
    slug = item["slug"]
    subcat = item["subcat"]
    meta = SUBCAT_METADATA.get(subcat)
    if meta is None:
        raise ValueError(f"{code}: unknown subcat {subcat!r}")
    rel_path = _sanitized_rel_path(item)
    image = inspect_image(repo_root / rel_path)
    record = {
        "asset_id": f"{pack}-{code}",
        "code": code,
        "slug": slug,
        "subcat": subcat,
        "source": "sonagi-assets",
        "pack": "generated-approved",
        "source_pack": pack,
        "storage_prefix": f"generated-approved/{pack}/",
        "files": {"jpg": rel_path},
        "dimensions": {"width": image["width"], "height": image["height"]},
        "tier": "A",
        "reusable": True,
        "owner_approved": True,
        "client_specific": False,
        "license_scope": "bundle",
        "origin": "generated",
        "genre": meta["genre"],
        "medium": "editorial-web",
        "industry": meta["industry"],
        "mood": meta["mood"],
        "layout_structure": meta["layout_structure"],
        "whitespace_band": "airy",
        "polarity": _polarity_from_luma(image["mean_luma"]),
        "cliches_to_avoid": list(meta["cliches_to_avoid"]),
        "best_use_case": meta["best_use_case"],
        "winning_rationale": None,
        "contest_group_id": None,
        "outcome": None,
        "image_meta": {
            "format": image["format"],
            "mode": image["mode"],
            "width": image["width"],
            "height": image["height"],
            "bytes": image["bytes"],
            "sha256": image["sha256"],
        },
        "tagging_meta": {
            "method": "deterministic-wave1-stage",
            "schema_version": SCHEMA_VERSION,
            "pack": "generated-approved",
            "source_pack": pack,
            "wave": 1,
            "code": code,
            "slug": slug,
            "subcat": subcat,
            "prompt_sha256": sha256_text(str(item.get("prompt") or "")),
            "media_format": "jpeg",
            "orientation": "square" if image["width"] == image["height"] else "landscape" if image["width"] > image["height"] else "portrait",
        },
    }
    return record


def _validate_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    rules = asset_tiers.load_rules()
    overrides = asset_tiers.load_overrides()
    guard_errors: list[str] = []
    schema_errors: list[dict[str, Any]] = []
    tier_counts = {tier: 0 for tier in asset_tiers.ALLOWED_TIERS}
    for record in records:
        asset_id = record["asset_id"]
        guard_errors.extend(f"{asset_id}: {err}" for err in asset_tiers.validate_generated_approved_entry(record, rules, overrides))
        errors = vlm_meta_schema.validate_record(record)
        if errors:
            schema_errors.append({"asset_id": asset_id, "errors": errors})
        tier = asset_tiers.resolve_tier(record, rules, overrides)
        tier_counts[tier] += 1
        if tier != "A":
            guard_errors.append(f"{asset_id}: expected tier A, got {tier}")
    artisan = asset_tiers.filter_for_surface(records, asset_tiers.SURFACE_ARTISAN_PRODUCTION, rules, overrides)
    sketch = asset_tiers.filter_for_surface(records, asset_tiers.SURFACE_DRAW_SKETCH, rules, overrides)
    if guard_errors or schema_errors or tier_counts["A"] != len(records):
        raise ValueError(f"validation failed: guards={guard_errors} schema={schema_errors} tiers={tier_counts}")
    return {
        "schema_total": len(records),
        "schema_valid": len(records) - len(schema_errors),
        "schema_all_valid": not schema_errors,
        "generated_approved_guard_errors": len(guard_errors),
        "tier_counts": tier_counts,
        "surface_counts": {
            asset_tiers.SURFACE_ARTISAN_PRODUCTION: len(artisan),
            asset_tiers.SURFACE_DRAW_SKETCH: len(sketch),
        },
    }


def format_biome_json(value: Any, *, indent_width: int = 4, line_width: int = 100) -> str:
    """biome.json(indentWidth=4, lineWidth=100)과 동일한 결정론적 JSON 포맷터."""

    def render(node: Any, level: int, prefix_len: int) -> str:
        pad = " " * (indent_width * level)
        if isinstance(node, dict):
            if not node:
                return "{}"
            lines = ["{"]
            items = list(node.items())
            for idx, (key, child) in enumerate(items):
                key_json = json.dumps(key, ensure_ascii=False)
                child_prefix = indent_width * (level + 1) + len(key_json) + 2
                child_text = render(child, level + 1, child_prefix)
                comma = "," if idx < len(items) - 1 else ""
                lines.append(f"{' ' * (indent_width * (level + 1))}{key_json}: {child_text}{comma}")
            lines.append(f"{pad}}}")
            return "\n".join(lines)
        if isinstance(node, list):
            if not node:
                return "[]"
            compact = json.dumps(node, ensure_ascii=False)
            if prefix_len + len(compact) <= line_width and "\n" not in compact:
                return compact
            lines = ["["]
            for idx, child in enumerate(node):
                child_prefix = indent_width * (level + 1)
                child_text = render(child, level + 1, child_prefix)
                comma = "," if idx < len(node) - 1 else ""
                lines.append(f"{' ' * (indent_width * (level + 1))}{child_text}{comma}")
            lines.append(f"{pad}]")
            return "\n".join(lines)
        return json.dumps(node, ensure_ascii=False)

    return render(value, 0, 0) + "\n"


def build_summary(records: list[dict[str, Any]], validation: dict[str, Any]) -> dict[str, Any]:
    codes = [record["code"] for record in records]
    pack_sections: dict[str, Any] = {}
    subcats: dict[str, int] = {}
    polarity_counts: dict[str, int] = {}
    jpg_sha256: dict[str, str] = {}
    dimensions: set[tuple[int, int]] = set()
    sizes: list[int] = []
    for pack in PACKS:
        pack_records = [record for record in records if record["source_pack"] == pack]
        pack_sections[pack] = {
            "count": len(pack_records),
            "codes": [record["code"] for record in pack_records],
            "storage_prefix": f"generated-approved/{pack}/",
        }
    for record in records:
        subcat = record["subcat"]
        subcats[subcat] = subcats.get(subcat, 0) + 1
        polarity = record["polarity"]
        polarity_counts[polarity] = polarity_counts.get(polarity, 0) + 1
        image_meta = record["image_meta"]
        dimensions.add((record["dimensions"]["width"], record["dimensions"]["height"]))
        sizes.append(image_meta["bytes"])
        filename = PurePosixPath(record["files"]["jpg"]).name
        jpg_sha256[filename] = image_meta["sha256"]
    summary = {
        "pack": "pack-bc-wave1",
        "wave": 1,
        "count": len(records),
        "packs": pack_sections,
        "codes": codes,
        "manifest": DEFAULT_MANIFEST.name,
        "tier": "A",
        "reusable": True,
        "owner_approved": True,
        "client_specific": False,
        "license_scope": "bundle",
        "summary": {
            "all_valid": bool(validation["schema_all_valid"] and validation["tier_counts"]["A"] == len(records)),
            "dimensions": [list(size) for size in sorted(dimensions)],
            "jpg_bytes_min": min(sizes),
            "jpg_bytes_max": max(sizes),
            "jpg_bytes_total": sum(sizes),
            "subcats": dict(sorted(subcats.items())),
            "polarity": dict(sorted(polarity_counts.items())),
            "all_rgb": all(record["image_meta"]["mode"] == "RGB" for record in records),
            "min_dimension": MIN_DIMENSION,
        },
        "validation": validation,
        "jpg_sha256": jpg_sha256,
    }
    return summary


def package_wave1_bc(
    curriculum_path: Path,
    *,
    source_root: Path | None = None,
    repo_root: Path = ROOT,
    manifest_path: Path | None = None,
    summary_path: Path | None = None,
) -> dict[str, Any]:
    curriculum = json.loads(curriculum_path.read_text(encoding="utf-8"))
    selected = _select_curriculum_items(curriculum)
    staging: dict[str, Any] | None = None
    if source_root is not None:
        staging = stage_images(selected, source_root, repo_root)
    records = [build_record(item, repo_root) for item in selected]
    validation = _validate_records(records)
    manifest_out = manifest_path or (repo_root / "data/pack-bc-wave1.jsonl")
    summary_out = summary_path or (repo_root / "data/pack-bc-wave1_summary.json")
    manifest_text = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records)
    summary = build_summary(records, validation)
    summary_text = format_biome_json(summary)
    manifest_out.parent.mkdir(parents=True, exist_ok=True)
    summary_out.parent.mkdir(parents=True, exist_ok=True)
    manifest_out.write_text(manifest_text, encoding="utf-8")
    summary_out.write_text(summary_text, encoding="utf-8")
    return {
        "count": len(records),
        "packs": {pack: sum(1 for record in records if record["source_pack"] == pack) for pack in PACKS},
        "manifest": str(manifest_out),
        "summary": str(summary_out),
        "validation": validation,
        "staging": staging or {"copied": 0, "reused": len(selected), "staged": len(selected)},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage and package Pack B/C wave-1 (85 A-tier JPEG assets).")
    parser.add_argument("--curriculum", type=Path, required=True, help="harvest_curriculum_130.json 경로")
    parser.add_argument("--source-root", type=Path, default=None, help="원본 pack-b-podiums/·pack-c-objects/ 상위 디렉터리(지정 시 복사)")
    parser.add_argument("--repo-root", type=Path, default=ROOT, help="저장소 루트(기본: 이 스크립트의 리포)")
    parser.add_argument("--manifest", type=Path, default=None, help="JSONL 출력 경로(기본: data/pack-bc-wave1.jsonl)")
    parser.add_argument("--summary", type=Path, default=None, help="요약 JSON 출력 경로(기본: data/pack-bc-wave1_summary.json)")
    args = parser.parse_args(argv)
    result = package_wave1_bc(
        args.curriculum,
        source_root=args.source_root,
        repo_root=args.repo_root,
        manifest_path=args.manifest,
        summary_path=args.summary,
    )
    report = dict(result)
    report["manifest"] = PurePosixPath(Path(result["manifest"]).name).as_posix()
    report["summary"] = PurePosixPath(Path(result["summary"]).name).as_posix()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
