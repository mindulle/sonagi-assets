#!/usr/bin/env python3
"""Pack H(따뜻한 스토리북·로파이 회화풍 실내·거리·자연 장면 일러스트 35컷) wave-2 스테이징 패키저.

`pack_h_curriculum_35.json`에서 status=done인 35개 항목(`H01`..`H35`)을 읽어
`generated-approved/pack-h-scenes/`에 1024x1024 RGB JPEG를 복사·정규화(원본이 1000KiB 이하이면
픽셀·바이트 동일 유지하고, 1000KiB를 초과할 때만 `quality=92, optimize=True`로 재저장하며
여전히 1000KiB를 초과하면 `quality=90, optimize=True`로 단계 하향해 모든 스테이징 JPEG를
1000KiB 이하로 보장)한다.
Pillow로 무결성·JPEG·RGB·1024x1024 해상도·pre-commit 1024KiB 상한을 검증한 뒤 §14 `vlm_meta_schema`·
`asset_tiers` A등급 가드를 통과하는 JSONL과 Biome 포맷 요약 JSON을 결정론적으로 생성한다.
절대 경로·호스트 경로는 어떤 산출물에도 기록하지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from PIL import Image, ImageStat

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import asset_tiers  # noqa: E402
import vlm_meta_schema  # noqa: E402

PACK = "pack-h-scenes"
WAVE = 2
STORAGE_PREFIX = f"generated-approved/{PACK}/"
DEFAULT_MANIFEST = ROOT / "data/pack-h-scenes-wave2.jsonl"
DEFAULT_SUMMARY = ROOT / "data/pack-h-scenes-wave2_summary.json"

EXPECTED_WIDTH = 1024
EXPECTED_HEIGHT = 1024
RESAVE_THRESHOLD_BYTES = 1000 * 1024  # 1,024,000 B (1000 KiB)
MAX_PRECOMMIT_BYTES = 1024 * 1024  # 1,048,576 B (1024 KiB pre-commit threshold)
RESAVE_QUALITIES = (92, 90)
SCHEMA_VERSION = "roadmap-s14-v1"

SUBCAT_METADATA: dict[str, dict[str, Any]] = {
    "interior-cozy": {
        "genre": "studio-creative",
        "industry": "라이프스타일·출판·에디토리얼·카페·리빙·크리에이티브 스튜디오 브랜드의 따뜻한 스토리북·로파이 회화풍 아늑한 실내 장면 일러스트",
        "mood": "부드러운 매트 과슈와 수채 붓질로 따뜻한 자연광과 아늑한 실내 공기감을 담아낸 차분한 스토리북·로파이 실내 무드",
        "layout_structure": "창가·작업대·차실·서재 등 아늑한 실내 공간을 깊이감 있는 회화 구도로 풀블리드(full-bleed) 채운 에디토리얼 장면 구도",
        "whitespace_band": "balanced",
        "cliches_to_avoid": [
            "따뜻한 과슈·수채 실내 장면 위에 고채도 네온 UI 박스나 굵은 원색 배지를 무리하게 겹쳐 빛의 온기와 깊이감을 가리는 사용",
            "스토리북 회화 텍스처 위로 과도한 샤프닝·HDR 필터나 밀집된 텍스트 오버레이를 얹어 차분한 에디토리얼 여운을 해치는 사용",
        ],
        "best_use_case": "에디토리얼 히어로·아티클 커버, 브랜드 스토리·어바웃 섹션 비주얼, 뉴스레터·출판·라이프스타일 카드 일러스트",
        "tags": [
            "storybook",
            "lofi-painterly",
            "gouache",
            "watercolor",
            "interior-cozy",
            "warm-light",
            "editorial-scene",
            "full-bleed",
        ],
    },
    "street-village": {
        "genre": "studio-creative",
        "industry": "여행·출판·로컬 컬처·F&B·라이프스타일·에디토리얼 브랜드의 따뜻한 스토리북·로파이 회화풍 골목·마을 풍경 일러스트",
        "mood": "노을·아침빛·비 내리는 저녁 등 시간대의 온기와 정겨운 동네 골목의 서정을 매트 과슈·수채 붓질로 풀어낸 시적인 마을 무드",
        "layout_structure": "골목길·상점 외관·다리·항구·역 플랫폼 등 마을 풍경의 원근과 등불·햇살 대비를 풀블리드(full-bleed)로 배치한 구도",
        "whitespace_band": "balanced",
        "cliches_to_avoid": [
            "잔잔한 마을 골목 일러스트에 인위적인 간판 텍스트나 과도한 프로모션 스티커를 덧입혀 서정적 분위기와 여백을 깨는 사용",
            "매트 과슈의 부드러운 빛 번짐을 무시하고 고대비 디지털 글로우나 과포화 필터를 씌워 스토리북 회화 결을 손상하는 사용",
        ],
        "best_use_case": "브랜드 저널·로컬 스토리·여행 에디토리얼 커버, 계절·시간대별 캠페인 히어로 비주얼, 웹 매거진 챕터 일러스트",
        "tags": [
            "storybook",
            "lofi-painterly",
            "gouache",
            "watercolor",
            "street-village",
            "atmospheric",
            "editorial-scene",
            "full-bleed",
        ],
    },
    "nature-landscape": {
        "genre": "studio-creative",
        "industry": "웰니스·티·아웃도어·출판·친환경·라이프스타일 브랜드의 따뜻한 스토리북·로파이 회화풍 자연·풍경 일러스트",
        "mood": "안개 낀 아침 산능선·노을 호수·초원·계절 숲의 고요한 숨결을 매트 과슈와 파스텔·수채 레이어로 담아낸 평온한 자연 풍경 무드",
        "layout_structure": "광활한 하늘·능선·수면·오솔길의 자연 원근을 여유로운 호흡과 풀블리드(full-bleed) 회화 구도로 펼친 랜드스케이프 구도",
        "whitespace_band": "airy",
        "cliches_to_avoid": [
            "서정적인 자연 풍경 회화 중앙에 불투명한 대형 모달이나 복잡한 데이터 표를 무겁게 얹어 탁 트인 원근과 계절감을 가리는 사용",
            "부드러운 과슈·수채 자연광 위에 차가운 네온 그라디언트나 과도한 노이즈를 덧입혀 평온한 스토리북 톤을 흐리는 사용",
        ],
        "best_use_case": "웰니스·에디토리얼·브랜드 매니페스토 히어로 배경, 계절 캠페인·뉴스레터 헤더, 스토리텔링 챕터 및 카드 일러스트",
        "tags": [
            "storybook",
            "lofi-painterly",
            "gouache",
            "watercolor",
            "nature-landscape",
            "atmospheric",
            "editorial-scene",
            "full-bleed",
        ],
    },
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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


def _orientation_from_size(width: int, height: int) -> str:
    if width == height:
        return "square"
    if width > height:
        return "landscape"
    return "portrait"


def inspect_image(path: Path, *, enforce_precommit_limit: bool = True) -> dict[str, Any]:
    """Pillow로 무결성·JPEG·RGB·1024x1024 해상도·파일 크기 상한을 검증하고 결정론적 메타를 반환한다."""
    if not path.is_file():
        raise FileNotFoundError(f"staged image missing: {path.name}")
    size_bytes = path.stat().st_size
    if enforce_precommit_limit and size_bytes > MAX_PRECOMMIT_BYTES:
        raise ValueError(f"image exceeds {MAX_PRECOMMIT_BYTES}B pre-commit limit: {path.name} bytes={size_bytes}")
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
        if fmt != "JPEG":
            raise ValueError(f"image must be JPEG: {path.name} format={fmt}")
        if mode != "RGB":
            raise ValueError(f"image must be RGB: {path.name} mode={mode}")
        if (width, height) != (EXPECTED_WIDTH, EXPECTED_HEIGHT):
            raise ValueError(f"image must be {EXPECTED_WIDTH}x{EXPECTED_HEIGHT}: {path.name} {width}x{height}")
        mean_luma = round(float(ImageStat.Stat(image.convert("L")).mean[0]), 2)
    return {
        "format": fmt,
        "mode": mode,
        "width": width,
        "height": height,
        "bytes": size_bytes,
        "sha256": sha256_file(path),
        "mean_luma": mean_luma,
    }


def _sanitized_rel_path(item: dict[str, Any]) -> str:
    pack = item["pack"]
    code = item["code"]
    slug = item["slug"]
    expected_name = f"{code}_{slug}.jpg"
    rel = PurePosixPath(str(item.get("rel_path") or ""))
    if pack != PACK:
        raise ValueError(f"{code}: unexpected pack {pack!r}")
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"{code}: unsafe rel_path")
    if len(rel.parts) != 2 or rel.parts[0] != PACK:
        raise ValueError(f"{code}: unexpected rel_path layout: {item.get('rel_path')}")
    if rel.name != expected_name:
        raise ValueError(f"{code}: rel_path filename mismatch: {rel.name} != {expected_name}")
    if item.get("storage_prefix") != STORAGE_PREFIX:
        raise ValueError(f"{code}: unexpected storage_prefix: {item.get('storage_prefix')}")
    return f"{STORAGE_PREFIX}{rel.name}"


def _select_curriculum_items(curriculum: dict[str, Any]) -> list[dict[str, Any]]:
    raw_items = curriculum.get("items") if isinstance(curriculum, dict) else curriculum
    if not isinstance(raw_items, list):
        raise ValueError("curriculum must contain an items list")
    selected = [item for item in raw_items if item.get("pack") == PACK and item.get("status") == "done"]
    if not selected:
        raise ValueError(f"no done {PACK} items found in curriculum")
    if len({item.get("code") for item in selected}) != len(selected):
        raise ValueError(f"duplicate code in {PACK} items")
    selected.sort(key=lambda item: str(item["code"]))
    for item in selected:
        code = item.get("code")
        if item.get("tier") != "A":
            raise ValueError(f"{code}: curriculum tier must be A")
        if item.get("owner_approved") is not True or item.get("reusable") is not True or item.get("client_specific") is not False:
            raise ValueError(f"{code}: curriculum approval flags must be A-tier generated-approved")
        if "visual_verified" in item and item.get("visual_verified") is not True:
            raise ValueError(f"{code}: curriculum item must be visual_verified=true")
        if not isinstance(item.get("has_simple_figure"), bool):
            raise ValueError(f"{code}: curriculum has_simple_figure must be boolean")
    return selected


def _resolve_source_path(item: dict[str, Any], source_root: Path | None) -> Path | None:
    if source_root is not None:
        return source_root / PurePosixPath(str(item["rel_path"]))
    artifact = item.get("source_artifact")
    if isinstance(artifact, str) and artifact.strip():
        return Path(artifact)
    return None


def _normalize_jpeg_bytes(source: Path) -> tuple[bytes, bool, int | None]:
    """원본 1024x1024 RGB JPEG를 검증하고, 1000KiB 초과 시에만 quality=92→90 optimize=True로 재저장한다.

    1000KiB 이하의 유효한 RGB JPEG는 픽셀·바이트 동일하게 보존한다.
    반환값: (bytes, was_reencoded, used_quality_or_None)
    """
    inspect_image(source, enforce_precommit_limit=False)
    raw = source.read_bytes()
    if len(raw) <= RESAVE_THRESHOLD_BYTES:
        return raw, False, None
    with Image.open(source) as image:
        image.load()
        rgb = image if image.mode == "RGB" else image.convert("RGB")
        last_len = len(raw)
        for quality in RESAVE_QUALITIES:
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=quality, optimize=True)
            normalized = buf.getvalue()
            last_len = len(normalized)
            if last_len <= RESAVE_THRESHOLD_BYTES:
                return normalized, True, quality
    raise ValueError(f"re-encoded image still exceeds {RESAVE_THRESHOLD_BYTES}B after qualities {RESAVE_QUALITIES}: {source.name} bytes={last_len}")


def stage_images(
    selected: list[dict[str, Any]],
    repo_root: Path,
    *,
    source_root: Path | None = None,
    use_source_artifacts: bool = True,
) -> dict[str, Any]:
    """원본 JPEG를 generated-approved/pack-h-scenes/로 복사·정규화한다(멱등)."""
    copied = 0
    reencoded = 0
    reused = 0
    reencoded_codes: list[str] = []
    reencoded_qualities: dict[str, int] = {}
    for item in selected:
        rel = _sanitized_rel_path(item)
        target = repo_root / rel
        source = _resolve_source_path(item, source_root) if (source_root is not None or use_source_artifacts) else None

        if source is not None and source.is_file():
            normalized, was_reencoded, used_quality = _normalize_jpeg_bytes(source)
            normalized_sha = sha256_bytes(normalized)
            if was_reencoded:
                code = str(item["code"])
                reencoded_codes.append(code)
                if used_quality is not None:
                    reencoded_qualities[code] = used_quality
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file() and sha256_file(target) == normalized_sha:
                reused += 1
            else:
                target.write_bytes(normalized)
                if was_reencoded:
                    reencoded += 1
                else:
                    copied += 1
        elif target.is_file():
            reused += 1
        else:
            missing_label = source.name if source is not None else rel
            raise FileNotFoundError(f"source image missing for {item['code']}: {missing_label}")

        staged_meta = inspect_image(target, enforce_precommit_limit=True)
        if staged_meta["bytes"] > RESAVE_THRESHOLD_BYTES:
            raise ValueError(f"staged image exceeds {RESAVE_THRESHOLD_BYTES}B threshold: {target.name} bytes={staged_meta['bytes']}")

    return {
        "copied": copied,
        "reencoded": reencoded,
        "reused": reused,
        "staged": len(selected),
        "reencoded_codes": reencoded_codes,
        "reencoded_qualities": reencoded_qualities,
    }


def build_record(item: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    code = item["code"]
    slug = item["slug"]
    subcat = item["subcat"]
    has_simple_figure = bool(item["has_simple_figure"])
    meta = SUBCAT_METADATA.get(subcat)
    if meta is None:
        raise ValueError(f"{code}: unknown subcat {subcat!r}")
    rel_path = _sanitized_rel_path(item)
    image = inspect_image(repo_root / rel_path, enforce_precommit_limit=True)
    prompt = str(item.get("prompt") or "").strip()
    orientation = _orientation_from_size(image["width"], image["height"])
    tags = [*meta["tags"], "simple-figure" if has_simple_figure else "unmanned"]
    record = {
        "asset_id": f"{PACK}-{code}",
        "code": code,
        "slug": slug,
        "subcat": subcat,
        "has_simple_figure": has_simple_figure,
        "source": "sonagi-assets",
        "pack": "generated-approved",
        "source_pack": PACK,
        "storage_prefix": STORAGE_PREFIX,
        "storage_path": rel_path,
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
        "whitespace_band": meta["whitespace_band"],
        "polarity": _polarity_from_luma(image["mean_luma"]),
        "cliches_to_avoid": list(meta["cliches_to_avoid"]),
        "best_use_case": meta["best_use_case"],
        "tags": tags,
        "prompt": prompt,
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
            "method": "deterministic-wave2-stage",
            "schema_version": SCHEMA_VERSION,
            "pack": "generated-approved",
            "source_pack": PACK,
            "wave": WAVE,
            "code": code,
            "slug": slug,
            "subcat": subcat,
            "has_simple_figure": has_simple_figure,
            "prompt_sha256": sha256_text(prompt),
            "media_format": "jpeg",
            "orientation": orientation,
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
    subcats: dict[str, int] = {}
    polarity_counts: dict[str, int] = {}
    orientation_counts: dict[str, int] = {}
    jpg_sha256: dict[str, str] = {}
    dimensions: set[tuple[int, int]] = set()
    sizes: list[int] = []
    figure_count = 0
    for record in records:
        subcat = record["subcat"]
        subcats[subcat] = subcats.get(subcat, 0) + 1
        polarity = record["polarity"]
        polarity_counts[polarity] = polarity_counts.get(polarity, 0) + 1
        orientation = record["tagging_meta"]["orientation"]
        orientation_counts[orientation] = orientation_counts.get(orientation, 0) + 1
        if record["has_simple_figure"]:
            figure_count += 1
        image_meta = record["image_meta"]
        dimensions.add((record["dimensions"]["width"], record["dimensions"]["height"]))
        sizes.append(image_meta["bytes"])
        filename = PurePosixPath(record["files"]["jpg"]).name
        jpg_sha256[filename] = image_meta["sha256"]
    return {
        "pack": PACK,
        "wave": WAVE,
        "count": len(records),
        "storage_prefix": STORAGE_PREFIX,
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
            "orientations": dict(sorted(orientation_counts.items())),
            "jpg_bytes_min": min(sizes),
            "jpg_bytes_max": max(sizes),
            "jpg_bytes_total": sum(sizes),
            "max_precommit_bytes": MAX_PRECOMMIT_BYTES,
            "resave_threshold_bytes": RESAVE_THRESHOLD_BYTES,
            "all_within_precommit_limit": all(size <= MAX_PRECOMMIT_BYTES for size in sizes),
            "all_within_resave_threshold": all(size <= RESAVE_THRESHOLD_BYTES for size in sizes),
            "subcats": dict(sorted(subcats.items())),
            "figure_count": figure_count,
            "unmanned_count": len(records) - figure_count,
            "polarity": dict(sorted(polarity_counts.items())),
            "all_rgb": all(record["image_meta"]["mode"] == "RGB" for record in records),
            "expected_width": EXPECTED_WIDTH,
            "expected_height": EXPECTED_HEIGHT,
        },
        "validation": validation,
        "jpg_sha256": jpg_sha256,
    }


def package_pack_h_scenes(
    curriculum_path: Path,
    *,
    source_root: Path | None = None,
    repo_root: Path = ROOT,
    manifest_path: Path | None = None,
    summary_path: Path | None = None,
    use_source_artifacts: bool = True,
) -> dict[str, Any]:
    curriculum = json.loads(curriculum_path.read_text(encoding="utf-8"))
    selected = _select_curriculum_items(curriculum)
    staging = stage_images(
        selected,
        repo_root,
        source_root=source_root,
        use_source_artifacts=use_source_artifacts,
    )
    records = [build_record(item, repo_root) for item in selected]
    validation = _validate_records(records)
    manifest_out = manifest_path or (repo_root / "data/pack-h-scenes-wave2.jsonl")
    summary_out = summary_path or (repo_root / "data/pack-h-scenes-wave2_summary.json")
    manifest_text = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records)
    summary = build_summary(records, validation)
    summary_text = format_biome_json(summary)
    manifest_out.parent.mkdir(parents=True, exist_ok=True)
    summary_out.parent.mkdir(parents=True, exist_ok=True)
    manifest_out.write_text(manifest_text, encoding="utf-8")
    summary_out.write_text(summary_text, encoding="utf-8")
    return {
        "pack": PACK,
        "wave": WAVE,
        "count": len(records),
        "manifest": str(manifest_out),
        "summary": str(summary_out),
        "validation": validation,
        "staging": staging,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage and package Pack H wave-2 (35 A-tier warm storybook & lo-fi painterly scene JPEG assets).")
    parser.add_argument("--curriculum", type=Path, required=True, help="pack_h_curriculum_35.json 경로")
    parser.add_argument(
        "--source-root",
        type=Path,
        default=None,
        help="원본 pack-h-scenes/ 상위 디렉터리(미지정 시 각 항목의 source_artifact 사용)",
    )
    parser.add_argument("--repo-root", type=Path, default=ROOT, help="저장소 루트(기본: 이 스크립트의 리포)")
    parser.add_argument("--manifest", type=Path, default=None, help="JSONL 출력 경로(기본: data/pack-h-scenes-wave2.jsonl)")
    parser.add_argument("--summary", type=Path, default=None, help="요약 JSON 출력 경로(기본: data/pack-h-scenes-wave2_summary.json)")
    parser.add_argument(
        "--skip-source-artifacts",
        action="store_true",
        help="source_artifact를 읽지 않고 이미 스테이징된 generated-approved/pack-h-scenes/ JPEG만 검증·패키징",
    )
    args = parser.parse_args(argv)
    result = package_pack_h_scenes(
        args.curriculum,
        source_root=args.source_root,
        repo_root=args.repo_root,
        manifest_path=args.manifest,
        summary_path=args.summary,
        use_source_artifacts=not args.skip_source_artifacts,
    )
    report = dict(result)
    report["manifest"] = PurePosixPath(Path(result["manifest"]).name).as_posix()
    report["summary"] = PurePosixPath(Path(result["summary"]).name).as_posix()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
