#!/usr/bin/env python3
"""공간 레이아웃 아키타입 감사 — "스킨만 다른가, 구조도 다른가"를 좌표로 잰다.

스타일 29종은 이름·색·서체가 다르다. 하지만 이름이 다르다고 **공간 구조**가
다른 것은 아니다. 이 감사기는 렌더된 SVG의 히어로/피처 블록 좌표만 읽어서
(색·서체는 보지 않는다) 스타일을 공간 시그니처로 묶는다.

측정값(모두 캔버스 폭 대비 비율):

- `image_w_ratio` · `image_x_ratio` · `image_cx` · `image_h_ratio`
- `image_y_ratio` — 이미지가 히어로 상단에 붙었는가
- `full_bleed` — 이미지가 캔버스 폭 92% 이상을 x≈0에서 덮는가
- `focal_block_contrast` — 배경과 WCAG 4:1 이상 대비하는 큰 사각 면(페이스트/페디스털)
- `hero_cells` — 히어로 안의 60px 이상 사각 셀 개수(벤토 그리드 판별)
- `text_left_ratio` — 히어로 텍스트가 시작하는 x

분류기(`classify_hero`)는 위 측정값만 쓴다. 스타일 이름을 보고 분류하지 않는다.

사용::

    audit_layout_archetypes.py --label before
    audit_layout_archetypes.py --label after --with-layouts gallery-pedestal,modular-bento
    audit_layout_archetypes.py --label after --with-layouts all --json out.json --markdown out.md
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
FIXTURE = ROOT / "test_data/golden/all-blocks.md"
CATALOG = ROOT / "test_data/golden/catalog.json"
TOKENS = ROOT / "tokens/semantic.json"
WORK = Path("/tmp/opencode/archetype-audit")

sys.path.insert(0, str(SCRIPTS))
from check_gaps import BLOCKS  # noqa: E402
from render_recipe import DEFAULT_STYLE, deep_merge  # noqa: E402
from style_axes import load_axes, load_style  # noqa: E402

FLAGSHIP = ("full-bleed", "asymmetric-split", "gallery-pedestal", "modular-bento")
SKIP_STYLES = {"axes.json", "ornaments.json"}


def local(tag):
    return tag.split("}")[-1]


def num(el, key, default=0.0):
    raw = el.get(key)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def hex_luminance(value):
    if not value or not value.startswith("#"):
        return None
    raw = value.lstrip("#")
    if len(raw) == 3:
        raw = "".join(c * 2 for c in raw)
    try:
        r, g, b = (int(raw[i : i + 2], 16) / 255 for i in (0, 2, 4))
    except (ValueError, IndexError):
        return None

    def channel(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast_ratio(a, b):
    if a is None or b is None:
        return 0.0
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def find_group(root, ident):
    for el in root.iter():
        if el.get("id") == ident:
            return el
    return None


def background_luminance(root):
    for el in root.iter():
        if local(el.tag) == "rect" and el.get("id") == "background":
            return hex_luminance(el.get("fill"))
    return None


def element_box(el):
    tag = local(el.tag)
    if tag in ("image", "svg", "rect"):
        return (num(el, "x"), num(el, "y"), num(el, "width"), num(el, "height"))
    return None


def union_box(boxes):
    if not boxes:
        return None
    left = min(b[0] for b in boxes)
    top = min(b[1] for b in boxes)
    right = max(b[0] + b[2] for b in boxes)
    bottom = max(b[1] + b[3] for b in boxes)
    return (left, top, right - left, bottom - top)


def descendant_boxes(el):
    """서브트리의 그릴 수 있는 요소(image/svg/rect/line/text) 상자를 모은다.

    좌표는 클립 그룹(`<g>`)에서 변환을 쓰지 않으므로 부모 기준 절대값이다.
    텍스트는 baseline 기준으로 상·하를 근사한다(±0.7em).
    """
    boxes = []
    for node in el.iter():
        tag = local(node.tag)
        if tag in ("image", "svg", "rect"):
            box = element_box(node)
            if box and box[2] > 0 and box[3] > 0:
                boxes.append(box)
        elif tag == "line":
            x1, y1, x2, y2 = num(node, "x1"), num(node, "y1"), num(node, "x2"), num(node, "y2")
            boxes.append((min(x1, x2), min(y1, y2), abs(x2 - x1) or 1.0, abs(y2 - y1) or 1.0))
        elif tag == "text":
            size = num(node, "font-size", 16.0)
            x, y = num(node, "x"), num(node, "y")
            text = "".join(node.itertext()).strip()
            width = max(size * 0.5, len(text) * size * 0.5)
            boxes.append((x, y - size * 0.72, width, size * 1.1))
    return boxes


def hero_metrics(svg_path):
    root = ET.parse(svg_path).getroot()
    width = num(root, "width", 1440.0)
    height = num(root, "height", 900.0)
    bg = background_luminance(root)
    hero = find_group(root, "hero")
    base = {
        "canvas": {"width": width, "height": height},
        "image_w_ratio": 0.0,
        "image_h_ratio": 0.0,
        "image_x_ratio": 0.0,
        "image_y_ratio": 0.0,
        "image_cx": 0.0,
        "image_right_ratio": 0.0,
        "full_bleed": False,
        "hero_cells": 0,
        "focal_block_contrast": 0.0,
        "focal_block_area": 0.0,
        "hero_h_ratio": 0.0,
        "hero_body_h_ratio": 0.0,
        "text_left_ratio": 1.0,
        "hero_elements": 0,
    }
    if hero is None:
        return base

    image_boxes, cell_boxes, focal_boxes, text_xs = [], [], [], []
    for el in hero.iter():
        tag = local(el.tag)
        base["hero_elements"] += 1
        if tag == "image":
            box = element_box(el)
            if box:
                image_boxes.append(box)
        elif tag == "svg":
            box = element_box(el)
            if box:
                image_boxes.append(box)
        elif tag == "text":
            text_xs.append(num(el, "x"))
        elif tag == "rect":
            box = element_box(el)
            if not box:
                continue
            fill = (el.get("fill") or "").strip()
            if fill.startswith("url("):
                continue
            lum = hex_luminance(fill)
            area_ratio = (box[2] * box[3]) / (width * height)
            if box[2] >= 60 and box[3] >= 60:
                cell_boxes.append(box)
            ratio = contrast_ratio(lum, bg)
            if ratio >= 4.0 and area_ratio >= 0.04:
                focal_boxes.append((box, ratio, area_ratio))

    raw_boxes = descendant_boxes(hero)
    hero_box = union_box(raw_boxes)
    hero_h = hero_box[3] if hero_box else (height or 1.0)
    # 캔버스 전체가 아니라 '히어로 내용'만의 높이를 쓴다. 페이지 배경·프레임처럼
    # 히어로를 넘어서는 큰 면(캔버스의 40% 이상)은 내용 높이에서 제외한다.
    content_boxes = [b for b in raw_boxes if (b[2] * b[3]) <= 0.4 * width * height]
    content_box = union_box(content_boxes)
    body_h = content_box[3] if content_box else hero_h
    image_box = union_box(image_boxes)
    if image_box:
        base["image_w_ratio"] = round(image_box[2] / width, 4)
        base["image_h_ratio"] = round(image_box[3] / max(body_h, 1.0), 4)
        base["image_x_ratio"] = round(image_box[0] / width, 4)
        base["image_y_ratio"] = round(image_box[1] / max(body_h, 1.0), 4)
        base["image_cx"] = round((image_box[0] + image_box[2] / 2) / width, 4)
        base["image_right_ratio"] = round((image_box[0] + image_box[2]) / width, 4)
        base["full_bleed"] = image_box[0] <= width * 0.02 and image_box[2] >= width * 0.92
    base["hero_cells"] = len(cell_boxes)
    if focal_boxes:
        best = max(focal_boxes, key=lambda item: item[2])
        base["focal_block_contrast"] = round(best[1], 2)
        base["focal_block_area"] = round(best[2], 4)
    base["hero_h_ratio"] = round(hero_h / height, 4)
    base["hero_body_h_ratio"] = round(body_h / height, 4)
    if text_xs:
        base["text_left_ratio"] = round(min(text_xs) / width, 4)
    return base


def features_metrics(svg_path):
    root = ET.parse(svg_path).getroot()
    features = find_group(root, "features")
    out = {"cells": 0, "widths": [], "heights": [], "lines": 0, "rects": 0}
    if features is None:
        return out
    groups = [el for el in features.iter() if (el.get("id") or "").startswith("feature-")]
    out["cells"] = len(groups)
    for group in groups:
        rects = [el for el in group.iter() if local(el.tag) == "rect"]
        if rects:
            box = element_box(rects[0])
            if box:
                out["widths"].append(round(box[2], 1))
                out["heights"].append(round(box[3], 1))
        out["lines"] += sum(1 for el in group.iter() if local(el.tag) == "line")
        out["rects"] += len(rects)
    return out


def classify_hero(m):
    """측정값만으로 히어로 공간 아키타입을 정한다(스타일 이름 미사용)."""
    if m["full_bleed"]:
        return "full-bleed"
    if m["hero_elements"] == 0:
        return "empty"
    if m["image_w_ratio"] == 0.0:
        return "text-only"
    if m["hero_cells"] >= 4:
        return "modular-bento"
    if m["focal_block_contrast"] >= 4.0 and 0.04 <= m["focal_block_area"] <= 0.5 and m["image_w_ratio"] <= 0.55 and 0.3 <= m["image_cx"] <= 0.8:
        return "gallery-pedestal"
    if m["image_w_ratio"] >= 0.5 and 0.15 <= m["image_x_ratio"] <= 0.55 and abs(m["image_cx"] - 0.5) > 0.06 and m["focal_block_area"] >= 0.04:
        return "editorial-overlap"
    if m["image_h_ratio"] >= 0.85 and m["image_w_ratio"] >= 0.45 and m["image_x_ratio"] >= 0.4 and m["image_right_ratio"] >= 0.97:
        return "poster-split"
    if abs(m["image_cx"] - 0.5) <= 0.06 and m["image_w_ratio"] >= 0.5:
        return "centered-stack"
    if m["image_w_ratio"] <= 0.5 and (m["image_x_ratio"] >= 0.5 or m["image_x_ratio"] <= 0.1):
        return "asymmetric-split"
    if m["image_w_ratio"] <= 0.62 and abs(m["image_cx"] - 0.5) >= 0.08:
        return "asymmetric-split"
    return "other"


def classify_features(fm):
    widths = fm["widths"]
    heights = fm["heights"]
    distinct_w = len({round(w / 10) for w in widths})
    distinct_h = len({round(h / 10) for h in heights})
    if fm["cells"] == 0:
        return "none"
    if fm["cells"] >= 4 and distinct_w >= 2 and distinct_h >= 2:
        return "bento"
    if distinct_w >= 2 and fm["cells"] >= 3:
        return "magazine"
    if fm["rects"] >= fm["cells"] and fm["cells"] >= 3:
        return "cards"
    if fm["lines"] > 0:
        return "list"
    return "grid"


def skin_signature(style):
    keys = ("colors", "type", "geometry", "ornament", "illustration", "density", "theme")
    payload = {key: style.get(key) for key in keys}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:12]


def block_stack(svg_path):
    root = ET.parse(svg_path).getroot()
    ids = [el.get("id") for el in root if el.get("id") in BLOCKS]
    return [ident for ident in ids if ident != "background"]


def run(cmd):
    done = subprocess.run([sys.executable, *map(str, cmd)], capture_output=True, text=True)
    if done.returncode != 0:
        sys.stderr.write(done.stdout)
        sys.stderr.write(done.stderr)
        raise SystemExit(f"실패: {' '.join(map(str, cmd))}")
    return done


def style_paths():
    return sorted(p for p in (ROOT / "styles").glob("*.json") if p.name not in SKIP_STYLES)


def build_recipe(out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    recipe = out_dir / "recipe.json"
    run([SCRIPTS / "import_content.py", FIXTURE, "--catalog", CATALOG, "--out", recipe])
    return json.loads(recipe.read_text())["name"], recipe


def render(recipe, style_file, layout, theme, out_dir):
    cmd = [
        SCRIPTS / "render_recipe.py",
        "--recipe",
        recipe,
        "--style",
        style_file,
        "--catalog",
        CATALOG,
        "--tokens",
        TOKENS,
        "--out",
        out_dir,
        "--breakpoint",
        "desktop",
    ]
    if layout:
        cmd += ["--layout", layout]
    if theme == "dark":
        cmd.append("--dark")
    run(cmd)
    return None


def collect(label, layouts, theme):
    out_root = WORK / label
    name, recipe = build_recipe(out_root)
    records = []
    for path in style_paths():
        layout_names = [None] + list(layouts)
        for layout in layout_names:
            tag = layout or "style"
            out_dir = out_root / path.stem / theme / tag
            render(recipe, path, layout, theme, out_dir)
            svg = out_dir / f"{name}.svg"
            manifest = json.loads((out_dir / f"{name}.manifest.json").read_text())
            hero = hero_metrics(svg)
            fm = features_metrics(svg)
            style = deep_merge(DEFAULT_STYLE, load_style(path, layout=layout))
            hero_arch = classify_hero(hero)
            feature_arch = classify_features(fm)
            records.append(
                {
                    "style": path.stem,
                    "layout": layout or manifest.get("style"),
                    "theme": theme,
                    "archetype": hero_arch,
                    "features_archetype": feature_arch,
                    "spatial_signature": f"{hero_arch}|{feature_arch}",
                    "skin_signature": skin_signature(style),
                    "block_stack": block_stack(svg),
                    "metrics": hero,
                    "features": fm,
                    "hero_style": style.get("hero"),
                    "features_layout": style.get("features_layout"),
                }
            )
    return records


def summarize(records, label):
    styles = {r["style"] for r in records}
    spatial = {r["spatial_signature"] for r in records}
    skins = {r["skin_signature"] for r in records}
    archetypes = sorted({r["archetype"] for r in records})
    flagship_present = sorted(set(archetypes) & set(FLAGSHIP))
    stacks = {tuple(r["block_stack"]) for r in records}
    by_sig = {}
    for record in records:
        by_sig.setdefault(record["spatial_signature"], []).append(record["style"])
    biggest = max(by_sig.values(), key=len) if by_sig else []
    return {
        "label": label,
        "styles": len(styles),
        "renders": len(records),
        "unique_spatial_signatures": len(spatial),
        "unique_skin_signatures": len(skins),
        "unique_block_stacks": len(stacks),
        "archetypes": archetypes,
        "flagship_present": flagship_present,
        "flagship_count": len(flagship_present),
        "largest_spatial_cluster": {"signature": max(by_sig, key=lambda k: len(by_sig[k])) if by_sig else "", "size": len(biggest)},
        "archetype_counts": {key: sum(1 for r in records if r["archetype"] == key) for key in archetypes},
        "spatial_groups": {key: sorted(set(value)) for key, value in sorted(by_sig.items())},
    }


def markdown(summary, records):
    largest = summary["largest_spatial_cluster"]
    lines = [
        f"### {summary['label']}",
        "",
        f"- styles: **{summary['styles']}**, renders: **{summary['renders']}**",
        f"- unique spatial signatures: **{summary['unique_spatial_signatures']}** (skin signatures: {summary['unique_skin_signatures']})",
        f"- unique vertical block stacks: **{summary['unique_block_stacks']}**",
        f"- flagship archetypes present: **{summary['flagship_count']}/4** — {', '.join(summary['flagship_present']) or 'none'}",
        f"- hero archetypes: {', '.join(f'{k}={v}' for k, v in summary['archetype_counts'].items())}",
        f"- largest spatial cluster: {largest['size']} styles ({largest['signature']})",
        "",
        "| style | layout | hero archetype | features | spatial signature | image w ratio | "
        "image x ratio | full bleed | focal contrast | hero cells |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for record in records:
        m = record["metrics"]
        lines.append(
            f"| {record['style']} | {record['layout'] or '-'} | {record['archetype']} | {record['features_archetype']} | "
            f"`{record['spatial_signature']}` | {m['image_w_ratio']:.2f} | {m['image_x_ratio']:.2f} | "
            f"{'yes' if m['full_bleed'] else 'no'} | {m['focal_block_contrast']:.1f} | {m['hero_cells']} |"
        )
    lines.append("")
    lines.append("**공간 시그니처 그룹** (같은 그룹은 스킨만 다르다):")
    lines.append("")
    for signature, names in summary["spatial_groups"].items():
        lines.append(f"- `{signature}` — {', '.join(names)}")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="공간 레이아웃 아키타입 감사")
    ap.add_argument("--label", default="audit")
    ap.add_argument("--theme", default="light", choices=("light", "dark"))
    ap.add_argument("--with-layouts", default="", help="추가로 렌더할 layout 이름(콤마). all이면 axes layout 전체")
    ap.add_argument("--json", default=None)
    ap.add_argument("--markdown", default=None)
    args = ap.parse_args()

    axes = load_axes()
    if args.with_layouts == "all":
        layouts = sorted(axes["layout"])
    else:
        layouts = [x.strip() for x in args.with_layouts.split(",") if x.strip()]
    records = collect(args.label, layouts, args.theme)
    summary = summarize(records, args.label)
    payload = {"summary": summary, "records": records}
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    if args.markdown:
        Path(args.markdown).parent.mkdir(parents=True, exist_ok=True)
        Path(args.markdown).write_text(markdown(summary, records) + "\n")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
