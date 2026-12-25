#!/usr/bin/env python3
"""Pack D 손그림 검정 펜 두들(Pack D, D01..D40)을 순백 PNG + 투명 배경 SVG로 변환·스테이징한다.

Pack A `convert_monoline_pack.py`와 동일한 파이프라인을 재사용한다:
- sonagi-graph `visual_hybrid.py` 모노라인 클린업(white point 215 / black point 30,
  >= white_point는 순백 #FFFFFF로 스냅, black..white 구간 선형 대비 스트레치)
- potrace SVG 벡터화(threshold 160, 투명 배경, 순검정 #000000 잉크)

산출물:
- `<code>_<slug>.png`: 순백 배경 RGB PNG(1024x1024)
- `<code>_<slug>.svg`: 투명 배경 + `#000000` 패스만 담긴 정규화 SVG
- `conversion_report.json`: 컷별 치수·패스 수·순백/검정 비율·검증 결과
- `pack_d_svg_ALL_40_sheet.png`: SVG에서 직접 렌더링한 8x5 라벨 증빙 시트
- `generated-approved/pack-d-doodle/` 스테이징(같은 바이트면 재사용하는 멱등 복사)
- `data/pack-d-doodle-wave2.jsonl` + biome 포맷 요약 JSON(호스트 경로 미포함)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from PIL import Image, ImageDraw

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import asset_tiers  # noqa: E402
import convert_monoline_pack as cmp  # noqa: E402
import package_wave1_bc as pkg  # noqa: E402
import vectorize_monoline as vm  # noqa: E402
import vlm_meta_schema  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

PACK = "pack-d-doodle"
WAVE = 2
DEFAULT_STAGED_PREFIX = f"generated-approved/{PACK}"
DEFAULT_MANIFEST = ROOT / "data/pack-d-doodle-wave2.jsonl"
DEFAULT_SUMMARY = ROOT / "data/pack-d-doodle-wave2_summary.json"
DEFAULT_SHEET_COLUMNS = 8
SCHEMA_VERSION = "roadmap-s14-v1"

MONOLINE_WHITE_POINT = cmp.MONOLINE_WHITE_POINT
MONOLINE_BLACK_POINT = cmp.MONOLINE_BLACK_POINT
POTRACE_THRESHOLD = cmp.POTRACE_THRESHOLD
INK_HEX = cmp.INK_HEX
SVG_BACKGROUND = cmp.SVG_BACKGROUND

HOST_PATH_PATTERN = re.compile(r"(?:/home/|/Users/|/root/|/tmp/|/var/|/mnt/|file://|[A-Za-z]:\\)")

SUBCAT_METADATA: dict[str, dict[str, Any]] = {
    "character-scene": {
        "genre": "studio-creative",
        "industry": "에디토리얼·교육·스타트업 문화 콘텐츠의 손그림 인물·장면 일러스트",
        "mood": "친근한 손그림 검정 펜 드로잉 · 넉넉한 순백 여백",
        "layout_structure": "중앙 단일 인물·장면 손그림 구도 · 사방 균등 순백 여백",
        "cliches_to_avoid": [
            "손그림 두들 선화 위에 그라디언트·컬러 채색·페이퍼 텍스처를 덧입혀 펜 잉크 일관성을 깨는 사용",
            "순백 여백을 잘라내고 조밀한 배경 패턴 위에 올려 두들 가독성을 해치는 사용",
        ],
        "best_use_case": "에디토리얼 섹션 구분, 온보딩·블로그 일러스트, 팀 문화·업무 장면 설명용 손그림 비주얼",
    },
    "concept-metaphor": {
        "genre": "b2b-saas",
        "industry": "B2B SaaS·스타트업 제안서·제품 설명용 손그림 개념 메타포 일러스트",
        "mood": "친근한 손그림 검정 펜 드로잉 · 넉넉한 순백 여백",
        "layout_structure": "중앙 단일 개념 메타포 손그림 구도 · 사방 균등 순백 여백",
        "cliches_to_avoid": [
            "손그림 개념 두들 위에 그라디언트·컬러 채색·페이퍼 텍스처를 덧입혀 펜 잉크 일관성을 깨는 사용",
            "순백 여백을 잘라내고 조밀한 배경 패턴 위에 올려 두들 가독성을 해치는 사용",
        ],
        "best_use_case": "제품 기능·성장 개념 설명 슬라이드, 랜딩 섹션 일러스트, 블로그·뉴스레터 개념 비주얼",
    },
    "studio-object": {
        "genre": "d2c-commerce",
        "industry": "스튜디오·리빙·데스크테리어 브랜드 감성 손그림 오브제 일러스트",
        "mood": "친근한 손그림 검정 펜 드로잉 · 넉넉한 순백 여백",
        "layout_structure": "중앙 단일 오브제 손그림 구도 · 사방 균등 순백 여백",
        "cliches_to_avoid": [
            "손그림 오브제 두들 위에 그라디언트·컬러 채색·페이퍼 텍스처를 덧입혀 펜 잉크 일관성을 깨는 사용",
            "순백 여백을 잘라내고 조밀한 배경 패턴 위에 올려 두들 가독성을 해치는 사용",
        ],
        "best_use_case": "브랜드 무드보드, 에디토리얼 섹션 구분, 스튜디오·리빙 브랜드 감성 손그림 오브제 비주얼",
    },
}


def _select_curriculum_items(curriculum: dict[str, Any] | list[dict[str, Any]], staged_prefix: str) -> list[dict[str, Any]]:
    raw_items = curriculum.get("items") if isinstance(curriculum, dict) else curriculum
    if not isinstance(raw_items, list):
        raise ValueError("curriculum must contain an items list")
    selected = [item for item in raw_items if isinstance(item, dict) and item.get("pack") == PACK and item.get("status") == "done"]
    if not selected:
        raise ValueError(f"no done {PACK} items found in curriculum")
    if len({item.get("code") for item in selected}) != len(selected):
        raise ValueError(f"duplicate code found in done {PACK} items")
    selected.sort(key=lambda item: str(item["code"]))
    prefix = f"{staged_prefix}/"
    for item in selected:
        code = item.get("code")
        slug = item.get("slug")
        subcat = item.get("subcat")
        if not isinstance(code, str) or not code or not isinstance(slug, str) or not slug:
            raise ValueError(f"invalid code/slug in {PACK} item: {item!r}")
        if subcat not in SUBCAT_METADATA:
            raise ValueError(f"{code}: unknown subcat {subcat!r}")
        if item.get("tier") != "A":
            raise ValueError(f"{code}: curriculum tier must be A")
        if item.get("owner_approved") is not True or item.get("reusable") is not True or item.get("client_specific") is not False:
            raise ValueError(f"{code}: curriculum approval flags must be A-tier generated-approved")
        expected_prefix = item.get("storage_prefix") if item.get("storage_prefix") is not None else prefix
        if expected_prefix != prefix:
            raise ValueError(f"{code}: unexpected storage_prefix: {item.get('storage_prefix')}")
        raw_rel = item.get("rel_path")
        if raw_rel is not None:
            rel = PurePosixPath(str(raw_rel))
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"{code}: unsafe rel_path")
            if len(rel.parts) != 2 or rel.parts[0] != PACK or rel.name != f"{code}_{slug}.jpg":
                raise ValueError(f"{code}: unexpected rel_path layout: {raw_rel}")
    return selected


def _stage_file(source: Path, target: Path) -> str:
    """같은 바이트면 건드리지 않고 재사용한다(멱등 스테이징)."""
    if source.resolve() == target.resolve():
        return "reused"
    source_sha = cmp.sha256_file(source)
    if target.is_file() and cmp.sha256_file(target) == source_sha:
        return "reused"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    if cmp.sha256_file(target) != source_sha:
        raise RuntimeError(f"staged copy checksum mismatch: {target}")
    return "copied"


def build_proof_sheet(items: list[dict[str, Any]], out_path: Path, *, columns: int = DEFAULT_SHEET_COLUMNS) -> dict[str, Any]:
    """SVG를 직접 렌더링해 라벨 그리드 시트로 합친다(40컷 기본 8x5)."""
    cell = 320
    pad = 28
    gap = 18
    title_h = 78
    label_h = 60
    columns = max(1, columns)
    rows = math.ceil(len(items) / columns)
    sheet_w = pad * 2 + columns * cell + (columns - 1) * gap
    sheet_h = pad * 2 + title_h + rows * (cell + label_h) + (rows - 1) * gap
    sheet = Image.new("RGB", (sheet_w, sheet_h), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    title_font = cmp._font(30, bold=True)
    sub_font = cmp._font(15)
    label_font = cmp._font(17, bold=True)
    sub_label_font = cmp._font(13)
    first_code = items[0]["code"] if items else ""
    last_code = items[-1]["code"] if items else ""

    draw.text(
        (pad, pad - 4),
        f"Pack D · Doodle SVG Proof Sheet ({first_code}–{last_code}, {len(items)} cuts)",
        fill=(17, 24, 39),
        font=title_font,
    )
    draw.text(
        (pad, pad + 38),
        "Rendered directly from traced .svg files (transparent background, #000000 ink) on pure #FFFFFF",
        fill=(90, 98, 112),
        font=sub_font,
    )

    for idx, item in enumerate(items):
        row, col = divmod(idx, columns)
        x = pad + col * (cell + gap)
        y = pad + title_h + row * (cell + label_h + gap)
        draw.rectangle([x, y, x + cell, y + cell + label_h], outline=(216, 222, 230), width=1)
        rendered = cmp.render_svg_on_white(Path(item["files"]["svg"]), cell - 16)
        sheet.paste(rendered, (x + 8, y + 8))
        code = item["code"]
        slug = item["slug"]
        draw.text((x + 10, y + cell + 4), f"{code}  {slug}", fill=(17, 24, 39), font=label_font)
        draw.text(
            (x + 10, y + cell + 30),
            f"{item['subcat']} · {item['path_count']} path · {item['dimensions']['width']}×{item['dimensions']['height']}",
            fill=(100, 108, 122),
            font=sub_label_font,
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG", optimize=True)
    return {
        "path": str(out_path),
        "columns": columns,
        "rows": rows,
        "count": len(items),
        "width": sheet_w,
        "height": sheet_h,
        "bytes": out_path.stat().st_size,
        "sha256": cmp.sha256_file(out_path),
        "source": "direct_svg_render(cairosvg/inkscape)->Pillow",
    }


def _prompt_sha256(curriculum_item: dict[str, Any]) -> str:
    return hashlib.sha256(str(curriculum_item.get("prompt") or "").encode("utf-8")).hexdigest()


def build_manifest_record(item: dict[str, Any], curriculum_item: dict[str, Any], staged_prefix: str) -> dict[str, Any]:
    code = item["code"]
    slug = item["slug"]
    subcat = item["subcat"]
    meta = SUBCAT_METADATA[subcat]
    stem = f"{code}_{slug}"
    prefix = f"{staged_prefix}/"
    return {
        "asset_id": f"{PACK}-{code}",
        "code": code,
        "slug": slug,
        "subcat": subcat,
        "source": "sonagi-assets",
        "pack": "generated-approved",
        "source_pack": PACK,
        "storage_prefix": prefix,
        "files": {
            "svg": f"{prefix}{stem}.svg",
            "png": f"{prefix}{stem}.png",
        },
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
        "polarity": "light",
        "cliches_to_avoid": list(meta["cliches_to_avoid"]),
        "best_use_case": meta["best_use_case"],
        "winning_rationale": None,
        "contest_group_id": None,
        "outcome": None,
        "tagging_meta": {
            "method": "deterministic-doodle-vectorize",
            "schema_version": SCHEMA_VERSION,
            "pack": "generated-approved",
            "source_pack": PACK,
            "wave": WAVE,
            "code": code,
            "slug": slug,
            "subcat": subcat,
            "prompt_sha256": _prompt_sha256(curriculum_item),
            "vector_backend": "potrace",
            "cleanup": "white_background_contrast",
            "white_point": MONOLINE_WHITE_POINT,
            "black_point": MONOLINE_BLACK_POINT,
            "potrace_threshold": POTRACE_THRESHOLD,
            "ink": INK_HEX,
            "svg_background": SVG_BACKGROUND,
        },
        "conversion": {
            "dimensions": item["dimensions"],
            "svg_viewBox": item["svg_viewBox"],
            "path_count": item["path_count"],
            "pure_white_background_ratio": item["pure_white_background_ratio"],
            "black_ink_ratio": item["black_ink_ratio"],
            "svg_bytes": item["svg_bytes"],
            "png_bytes": item["png_bytes"],
            "source_sha256": item["source"]["sha256"],
            "svg_sha256": item["svg"]["sha256"],
            "png_sha256": item["png"]["sha256"],
        },
    }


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


def build_summary(records: list[dict[str, Any]], report: dict[str, Any], validation: dict[str, Any]) -> dict[str, Any]:
    subcats: dict[str, int] = {}
    for record in records:
        subcat = record["subcat"]
        subcats[subcat] = subcats.get(subcat, 0) + 1
    summary_metrics = dict(report["summary"])
    summary_metrics["subcats"] = dict(sorted(subcats.items()))
    return {
        "pack": PACK,
        "wave": WAVE,
        "count": len(records),
        "codes": [record["code"] for record in records],
        "manifest": "pack-d-doodle-wave2.jsonl",
        "conversion_report": "conversion_report.json",
        "proof_sheet": "pack_d_svg_ALL_40_sheet.png",
        "tier": "A",
        "reusable": True,
        "owner_approved": True,
        "client_specific": False,
        "license_scope": "bundle",
        "summary": summary_metrics,
        "validation": validation,
        "svg_sha256": {f"{record['code']}_{record['slug']}.svg": record["conversion"]["svg_sha256"] for record in records},
        "png_sha256": {f"{record['code']}_{record['slug']}.png": record["conversion"]["png_sha256"] for record in records},
    }


def _assert_no_host_paths(text: str, label: str) -> None:
    if HOST_PATH_PATTERN.search(text) or "/home/" in text:
        raise ValueError(f"host path leak detected in {label}")


def _sanitize_record_paths(record: dict[str, Any], staged_prefix: str) -> None:
    prefix = f"{staged_prefix}/"
    if record.get("storage_prefix") != prefix:
        raise ValueError(f"{record.get('asset_id')}: unexpected storage_prefix")
    for kind in ("svg", "png"):
        rel = PurePosixPath(str(record["files"][kind]))
        if rel.is_absolute() or ".." in rel.parts or not str(rel).startswith(prefix):
            raise ValueError(f"{record.get('asset_id')}: unsafe relative {kind} path: {rel}")


def convert_pack(
    curriculum_path: Path,
    source_dir: Path,
    out_dir: Path,
    *,
    stage_dir: Path | None = None,
    staged_prefix: str = DEFAULT_STAGED_PREFIX,
    report_path: Path,
    sheet_path: Path,
    manifest_path: Path | None = None,
    summary_path: Path | None = None,
    sheet_columns: int | None = None,
) -> dict[str, Any]:
    curriculum = json.loads(curriculum_path.read_text(encoding="utf-8"))
    selected = _select_curriculum_items(curriculum, staged_prefix)

    out_dir.mkdir(parents=True, exist_ok=True)
    if stage_dir is not None:
        stage_dir.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    staging_counts = {"copied": 0, "reused": 0}
    for curriculum_item in selected:
        code = curriculum_item["code"]
        slug = curriculum_item["slug"]
        stem = f"{code}_{slug}"
        source_jpg = source_dir / f"{stem}.jpg"
        if not source_jpg.is_file():
            raise FileNotFoundError(f"source image missing: {source_jpg}")
        png_out = out_dir / f"{stem}.png"
        svg_out = out_dir / f"{stem}.svg"
        cleanup = cmp.clean_monoline_white(source_jpg, png_out)
        vec = vm.vectorize_image(
            png_out,
            svg_out,
            backend="potrace",
            threshold=POTRACE_THRESHOLD,
            ink=INK_HEX,
            background=SVG_BACKGROUND,
        )
        if vec["backend"] != "potrace":
            raise RuntimeError(f"unexpected vectorize backend: {vec['backend']}")
        png_info = cmp.png_metrics(png_out)
        svg_info = cmp.validate_svg(svg_out)
        item = {
            "code": code,
            "slug": slug,
            "subcat": curriculum_item.get("subcat", ""),
            "files": {
                "png": str(png_out),
                "svg": str(svg_out),
            },
            "source": {
                "file": str(source_jpg),
                "bytes": source_jpg.stat().st_size,
                "sha256": cmp.sha256_file(source_jpg),
            },
            "dimensions": {"width": cleanup["width"], "height": cleanup["height"]},
            "path_count": svg_info.get("path_count", 0),
            "svg_viewBox": svg_info.get("viewBox", ""),
            "svg_bytes": svg_info.get("bytes", 0),
            "png_bytes": png_info["bytes"],
            "pure_white_background_ratio": png_info["pure_white_background_ratio"],
            "black_ink_ratio": png_info["black_ink_ratio"],
            "png": png_info,
            "svg": svg_info,
            "cleanup": cleanup,
            "validation": {
                "svg_valid": bool(svg_info.get("valid")),
                "svg_issues": svg_info.get("issues", []),
                "png_corners_pure_white": png_info["corners_pure_white"],
                "png_pure_white_ok": png_info["pure_white_background_ratio"] >= 0.90,
            },
        }
        if not item["validation"]["svg_valid"] or not item["validation"]["png_pure_white_ok"] or not png_info["corners_pure_white"]:
            raise ValueError(f"{code} validation failed: {item['validation']}")
        if stage_dir is not None:
            staging_counts[_stage_file(png_out, stage_dir / png_out.name)] += 1
            staging_counts[_stage_file(svg_out, stage_dir / svg_out.name)] += 1
        items.append(item)

    path_counts = [item["path_count"] for item in items]
    svg_bytes = [item["svg_bytes"] for item in items]
    png_bytes = [item["png_bytes"] for item in items]
    white_ratios = [item["pure_white_background_ratio"] for item in items]
    ink_ratios = [item["black_ink_ratio"] for item in items]
    report = {
        "pack": PACK,
        "wave": WAVE,
        "codes": [item["code"] for item in items],
        "count": len(items),
        "curriculum_source": str(curriculum_path),
        "source_dir": str(source_dir),
        "output_dir": str(out_dir),
        "staging_dir": str(stage_dir) if stage_dir else None,
        "cleanup": {
            "method": "white_background_contrast",
            "white_point": MONOLINE_WHITE_POINT,
            "black_point": MONOLINE_BLACK_POINT,
            "background": "#FFFFFF",
        },
        "svg_vectorization": {
            "backend": "potrace",
            "threshold": POTRACE_THRESHOLD,
            "ink": INK_HEX,
            "background": SVG_BACKGROUND,
        },
        "summary": {
            "all_valid": all(item["validation"]["svg_valid"] for item in items),
            "dimensions": sorted({(item["dimensions"]["width"], item["dimensions"]["height"]) for item in items}),
            "path_count_min": min(path_counts),
            "path_count_max": max(path_counts),
            "path_count_total": sum(path_counts),
            "svg_bytes_min": min(svg_bytes),
            "svg_bytes_max": max(svg_bytes),
            "png_bytes_min": min(png_bytes),
            "png_bytes_max": max(png_bytes),
            "pure_white_background_ratio_min": min(white_ratios),
            "pure_white_background_ratio_max": max(white_ratios),
            "black_ink_ratio_min": min(ink_ratios),
            "black_ink_ratio_max": max(ink_ratios),
            "all_corners_pure_white": all(item["png"]["corners_pure_white"] for item in items),
            "all_svg_transparent_background": all(item["svg"]["transparent_background"] for item in items),
        },
        "items": items,
        "proof_sheet": None,
    }
    columns = sheet_columns or DEFAULT_SHEET_COLUMNS
    report["proof_sheet"] = build_proof_sheet(items, sheet_path, columns=columns)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if manifest_path is not None:
        records = [build_manifest_record(item, curriculum_item, staged_prefix) for item, curriculum_item in zip(items, selected)]
        for record in records:
            _sanitize_record_paths(record, staged_prefix)
        validation = _validate_records(records)
        manifest_text = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records)
        _assert_no_host_paths(manifest_text, manifest_path.name)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(manifest_text, encoding="utf-8")
        if summary_path is not None:
            summary = build_summary(records, report, validation)
            summary_text = pkg.format_biome_json(summary)
            _assert_no_host_paths(summary_text, summary_path.name)
            summary_path.parent.mkdir(parents=True, exist_ok=True)
            summary_path.write_text(summary_text, encoding="utf-8")
    report["staging"] = {"mode": "sha256_idempotent", **staging_counts}
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Convert Pack D doodle JPGs to pure-white PNG + transparent SVG.")
    parser.add_argument("--curriculum", type=Path, required=True)
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--stage-dir", type=Path, default=None)
    parser.add_argument("--staged-prefix", default=DEFAULT_STAGED_PREFIX)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--sheet", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--summary", type=Path, default=None)
    parser.add_argument("--sheet-columns", type=int, default=None)
    args = parser.parse_args(argv)
    report = convert_pack(
        args.curriculum,
        args.source_dir,
        args.out_dir,
        stage_dir=args.stage_dir,
        staged_prefix=args.staged_prefix,
        report_path=args.report,
        sheet_path=args.sheet,
        manifest_path=args.manifest,
        summary_path=args.summary,
        sheet_columns=args.sheet_columns,
    )
    print(
        json.dumps(
            {
                "count": report["count"],
                "summary": report["summary"],
                "proof_sheet": report["proof_sheet"],
                "staging": report["staging"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
