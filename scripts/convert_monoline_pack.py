#!/usr/bin/env python3
"""Pack A 모노라인 생성 원본을 순백(#FFFFFF) PNG와 투명 배경 SVG로 변환한다.

sonagi-graph `graphs/adapters/visual_hybrid.py`의 모노라인 클린업(white point 215 /
black point 30, >= white_point는 순백 #FFFFFF로 스냅, black..white 구간 선형 대비
스트레치)과 potrace SVG 벡터화 규칙(threshold 160, 투명 배경, 순검정 잉크)을
그대로 재사용한다.

산출물:
- `<code>_<slug>.png`: 순백 배경 RGB PNG(1024x1024 등 원본 크기 유지)
- `<code>_<slug>.svg`: 투명 배경 + `#000000` 패스만 담긴 정규화 SVG
- `conversion_report.json`: 컷별 치수·패스 수·순백/검정 비율·검증 결과
- `pack_a_svg_ALL_45_sheet.png`: SVG에서 직접 렌더링한 9x5 라벨 증빙 시트
- 선택: worktree staging 디렉터리에 PNG/SVG 복사 + wave-1 JSONL/summary 생성
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vectorize_monoline as vm  # noqa: E402

# visual_hybrid.py 모노라인 상수와 동일하게 고정한다.
MONOLINE_WHITE_POINT = 215
MONOLINE_BLACK_POINT = 30
POTRACE_THRESHOLD = 160
INK_HEX = "#000000"
SVG_BACKGROUND = "transparent"
WHITE_FILLS = {"", "none", "#fff", "#ffffff", "white", "rgb(255,255,255)", "rgb(255, 255, 255)"}
BLACK_FILLS = {"#000", "#000000", "black", "currentcolor"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _flatten_rgb(rgb: Image.Image) -> list[tuple[int, int, int]]:
    flat = getattr(rgb, "get_flattened_data", None)
    data = list(flat()) if flat is not None else list(rgb.getdata())
    return data


def clean_monoline_white(
    input_path: Path,
    output_path: Path,
    *,
    white_point: int = MONOLINE_WHITE_POINT,
    black_point: int = MONOLINE_BLACK_POINT,
) -> dict[str, Any]:
    """visual_hybrid._clean_monoline_white와 동일한 순백 배경 클린업."""
    if not 0 <= black_point < white_point <= 255:
        raise ValueError(f"invalid monoline thresholds: black={black_point} white={white_point}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(input_path) as source:
        rgb = source.convert("RGB")
    white_mask = rgb.convert("L").point(lambda value: 255 if value >= white_point else 0)
    span = white_point - black_point
    lut = [0 if value <= black_point else 255 if value >= white_point else int(round((value - black_point) * 255 / span)) for value in range(256)]
    leveled = rgb.point(lut * 3)
    pure_white = Image.new("RGB", rgb.size, (255, 255, 255))
    cleaned = Image.composite(pure_white, leveled, white_mask)
    cleaned.save(output_path, format="PNG", optimize=True)
    return {
        "cleanup": "white_background_contrast",
        "background": "#FFFFFF",
        "white_point": white_point,
        "black_point": black_point,
        "width": cleaned.width,
        "height": cleaned.height,
    }


def png_metrics(path: Path) -> dict[str, Any]:
    with Image.open(path) as image:
        rgb = image.convert("RGB")
        width, height = rgb.size
        pixels = _flatten_rgb(rgb)
        corners = [
            rgb.getpixel((0, 0)),
            rgb.getpixel((width - 1, 0)),
            rgb.getpixel((0, height - 1)),
            rgb.getpixel((width - 1, height - 1)),
        ]
    total = len(pixels)
    pure_white = sum(1 for pixel in pixels if pixel == (255, 255, 255))
    near_white = sum(1 for pixel in pixels if pixel != (255, 255, 255) and min(pixel) >= MONOLINE_WHITE_POINT)
    ink = sum(1 for pixel in pixels if (pixel[0] + pixel[1] + pixel[2]) / 3 < 128)
    pure_black = sum(1 for pixel in pixels if pixel == (0, 0, 0))
    return {
        "width": width,
        "height": height,
        "mode": "RGB",
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "pure_white_background_ratio": round(pure_white / total, 6),
        "near_white_nonpure_ratio": round(near_white / total, 6),
        "black_ink_ratio": round(ink / total, 6),
        "pure_black_pixel_ratio": round(pure_black / total, 6),
        "corners_pure_white": all(pixel == (255, 255, 255) for pixel in corners),
    }


def _local_tag(element: ET.Element) -> str:
    return element.tag.split("}")[-1]


def validate_svg(svg_path: Path) -> dict[str, Any]:
    issues: list[str] = []
    raw = svg_path.read_bytes()
    text = raw.decode("utf-8")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        return {"valid": False, "issues": [f"xml_parse_error: {exc}"], "bytes": len(raw)}
    if _local_tag(root) != "svg":
        issues.append("root_not_svg")
    view_box_raw = root.attrib.get("viewBox", "").strip()
    try:
        view_box = [float(part) for part in view_box_raw.replace(",", " ").split()]
    except ValueError:
        view_box = []
    if len(view_box) != 4 or view_box[2] <= 0 or view_box[3] <= 0:
        issues.append("invalid_viewBox")
        width = height = 0.0
    else:
        width, height = view_box[2], view_box[3]
        ratio = width / height
        if not 0.25 <= ratio <= 4.0:
            issues.append(f"aspect_ratio_out_of_bounds:{ratio:.3f}")

    elements = list(root.iter())
    paths = [el for el in elements if _local_tag(el) == "path"]
    images = [el for el in elements if _local_tag(el) == "image"]
    rects = [el for el in elements if _local_tag(el) == "rect"]
    white_fills = [el for el in elements if (el.attrib.get("fill", "").strip().lower() in WHITE_FILLS and el.attrib.get("fill", "").strip())]
    non_empty_paths = []
    for el in paths:
        d = el.attrib.get("d", "").strip()
        if len(d) >= 10 and ("M" in d or "m" in d):
            non_empty_paths.append(el)
    path_count = len(non_empty_paths)
    if path_count < 1:
        issues.append("no_non_empty_paths")
    if path_count > 1000:
        issues.append(f"too_many_paths:{path_count}")
    if len(non_empty_paths) != len(paths):
        issues.append("empty_path_geometry")
    if images:
        issues.append(f"embedded_image_elements:{len(images)}")
    if white_fills:
        issues.append(f"white_fill_elements:{len(white_fills)}")
    if rects:
        issues.append(f"rect_elements_present:{len(rects)}")
    if len(raw) < 500:
        issues.append(f"trivial_svg_bytes:{len(raw)}")

    ink_found = False
    for el in elements:
        fill = el.attrib.get("fill", "").strip().lower()
        if fill in BLACK_FILLS:
            ink_found = True
            break
    if not ink_found:
        issues.append("missing_black_or_currentcolor_ink")

    return {
        "valid": not issues,
        "issues": issues,
        "xml_root": _local_tag(root),
        "viewBox": view_box_raw,
        "width": width,
        "height": height,
        "bytes": len(raw),
        "path_count": path_count,
        "raw_path_elements": len(paths),
        "image_elements": len(images),
        "rect_elements": len(rects),
        "white_fill_elements": len(white_fills),
        "transparent_background": not rects and not white_fills and not images,
        "ink_fill": INK_HEX,
        "sha256": sha256_file(svg_path),
    }


def render_svg_on_white(svg_path: Path, size: int) -> Image.Image:
    """SVG를 투명 배경으로 렌더링한 뒤 흰 종이 위에 합성한다."""
    try:
        import cairosvg  # type: ignore[import-not-found]

        png_bytes = cairosvg.svg2png(url=str(svg_path), output_width=size, output_height=size)
        import io

        rendered = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
    except Exception:  # noqa: BLE001 - cairosvg 미설치 시 inkscape 폴백
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory(prefix="monoline-render-") as tmp:
            out_png = Path(tmp) / "render.png"
            subprocess.run(
                [
                    shutil.which("inkscape") or "inkscape",
                    str(svg_path),
                    "--export-type=png",
                    f"--export-filename={out_png}",
                    "--export-area-page",
                    "--export-background-opacity=0",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            rendered = Image.open(out_png).convert("RGBA")
    canvas = Image.new("RGBA", rendered.size, (255, 255, 255, 255))
    canvas.alpha_composite(rendered)
    return canvas.convert("RGB")


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/lato/Lato-Bold.ttf" if bold else "/usr/share/fonts/truetype/lato/Lato-Regular.ttf"),
    ]
    for path in candidates:
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


def build_proof_sheet(items: list[dict[str, Any]], out_path: Path, *, columns: int = 6) -> dict[str, Any]:
    """SVG를 직접 렌더링해 라벨 그리드 시트로 합친다(기본 45컷은 9x5)."""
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
    title_font = _font(30, bold=True)
    sub_font = _font(15)
    label_font = _font(17, bold=True)
    sub_label_font = _font(13)
    first_code = items[0]["code"] if items else ""
    last_code = items[-1]["code"] if items else ""

    draw.text(
        (pad, pad - 4),
        f"Pack A · Monoline SVG Proof Sheet ({first_code}–{last_code}, {len(items)} cuts)",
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
        rendered = render_svg_on_white(Path(item["files"]["svg"]), cell - 16)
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
        "sha256": sha256_file(out_path),
        "source": "direct_svg_render(cairosvg/inkscape)->Pillow",
    }


def _genre_for(subcat: str) -> str:
    if subcat == "botanical":
        return "studio-creative"
    if subcat == "lifestyle":
        return "d2c-commerce"
    return "b2b-saas"


def _industry_for(subcat: str) -> str:
    if subcat == "botanical":
        return "보태니컬 에디토리얼·허브 브랜드·출판 일러스트"
    if subcat == "lifestyle":
        return "라이프스타일 리빙·커피·홈테크 브랜드 에디토리얼"
    return "B2B SaaS·테크니컬 에디토리얼 콘셉트 일러스트"


def build_manifest_record(item: dict[str, Any], curriculum_item: dict[str, Any], staged_prefix: str) -> dict[str, Any]:
    code = item["code"]
    slug = item["slug"]
    stem = f"{code}_{slug}"
    subcat = item["subcat"]
    genre = _genre_for(subcat)
    return {
        "asset_id": f"pack-a-monoline-{code}",
        "code": code,
        "slug": slug,
        "subcat": subcat,
        "source": "sonagi-assets",
        "pack": "generated-approved",
        "source_pack": "pack-a-monoline",
        "storage_prefix": f"{staged_prefix}/",
        "files": {
            "svg": f"{staged_prefix}/{stem}.svg",
            "png": f"{staged_prefix}/{stem}.png",
        },
        "tier": "A",
        "reusable": True,
        "owner_approved": True,
        "client_specific": False,
        "license_scope": "bundle",
        "origin": "generated",
        "genre": genre,
        "medium": "editorial-web",
        "industry": _industry_for(subcat),
        "mood": "절제된 모노라인 순검정 벡터 잉크 · 넉넉한 순백 여백",
        "layout_structure": "중앙 단일 피사체 모노라인 구도 · 사방 균등 순백 여백",
        "whitespace_band": "airy",
        "polarity": "light",
        "cliches_to_avoid": [
            "모노라인 선화 위에 그라디언트·컬러 채색·그레인 텍스처를 덧입혀 벡터 일관성을 깨는 사용",
            "순백 여백을 잘라내고 조밀한 배경 패턴 위에 올려 선화 가독성을 해치는 사용",
        ],
        "best_use_case": "에디토리얼 섹션 구분 일러스트, 브랜드 스토리·기능 소개의 모노라인 아이콘성 비주얼",
        "winning_rationale": None,
        "contest_group_id": None,
        "outcome": None,
        "tagging_meta": {
            "method": "deterministic-monoline-vectorize",
            "schema_version": "roadmap-s14-v1",
            "pack": "generated-approved",
            "source_pack": "pack-a-monoline",
            "wave": 1,
            "code": code,
            "slug": slug,
            "subcat": subcat,
            "prompt_sha256": hashlib.sha256(str(curriculum_item.get("prompt") or "").encode("utf-8")).hexdigest(),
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


def convert_pack(
    curriculum_path: Path,
    source_dir: Path,
    out_dir: Path,
    *,
    stage_dir: Path | None = None,
    staged_prefix: str = "generated-approved/pack-a-monoline",
    report_path: Path,
    sheet_path: Path,
    manifest_path: Path | None = None,
    summary_path: Path | None = None,
    sheet_columns: int | None = None,
) -> dict[str, Any]:
    curriculum = json.loads(curriculum_path.read_text(encoding="utf-8"))
    raw_items = curriculum.get("items") if isinstance(curriculum, dict) else curriculum
    selected = [item for item in raw_items if item.get("pack") == "pack-a-monoline" and item.get("status") == "done"]
    selected.sort(key=lambda item: item["code"])
    if not selected:
        raise ValueError("no done pack-a-monoline items found in curriculum")
    if len({item["code"] for item in selected}) != len(selected):
        raise ValueError("duplicate code found in done pack-a-monoline items")

    out_dir.mkdir(parents=True, exist_ok=True)
    if stage_dir is not None:
        stage_dir.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    for curriculum_item in selected:
        code = curriculum_item["code"]
        slug = curriculum_item["slug"]
        stem = f"{code}_{slug}"
        source_jpg = source_dir / f"{stem}.jpg"
        if not source_jpg.is_file():
            raise FileNotFoundError(f"source image missing: {source_jpg}")
        png_out = out_dir / f"{stem}.png"
        svg_out = out_dir / f"{stem}.svg"
        cleanup = clean_monoline_white(source_jpg, png_out)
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
        png_info = png_metrics(png_out)
        svg_info = validate_svg(svg_out)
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
                "sha256": sha256_file(source_jpg),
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
            shutil.copy2(png_out, stage_dir / png_out.name)
            shutil.copy2(svg_out, stage_dir / svg_out.name)
        items.append(item)

    path_counts = [item["path_count"] for item in items]
    svg_bytes = [item["svg_bytes"] for item in items]
    png_bytes = [item["png_bytes"] for item in items]
    white_ratios = [item["pure_white_background_ratio"] for item in items]
    ink_ratios = [item["black_ink_ratio"] for item in items]
    report = {
        "pack": "pack-a-monoline",
        "wave": 1,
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
    columns = sheet_columns or (9 if len(items) >= 40 else 6)
    sheet_info = build_proof_sheet(items, sheet_path, columns=columns)
    report["proof_sheet"] = sheet_info
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if manifest_path is not None:
        records = [build_manifest_record(item, curriculum_item, staged_prefix) for item, curriculum_item in zip(items, selected)]
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
            encoding="utf-8",
        )
    if summary_path is not None:
        summary = {
            "pack": "pack-a-monoline",
            "wave": 1,
            "count": len(items),
            "codes": [item["code"] for item in items],
            "manifest": manifest_path.name if manifest_path else None,
            "conversion_report": report_path.name,
            "proof_sheet": sheet_path.name,
            "tier": "A",
            "reusable": True,
            "owner_approved": True,
            "client_specific": False,
            "summary": report["summary"],
            "svg_sha256": {f"{item['code']}_{item['slug']}.svg": item["svg"]["sha256"] for item in items},
            "png_sha256": {f"{item['code']}_{item['slug']}.png": item["png"]["sha256"] for item in items},
        }
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Convert Pack A monoline JPGs to pure-white PNG + transparent SVG.")
    parser.add_argument("--curriculum", type=Path, required=True)
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--stage-dir", type=Path, default=None)
    parser.add_argument("--staged-prefix", default="generated-approved/pack-a-monoline")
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
    print(json.dumps({"count": report["count"], "summary": report["summary"], "proof_sheet": report["proof_sheet"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
