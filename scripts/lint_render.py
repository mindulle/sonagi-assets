#!/usr/bin/env python3
"""렌더 산출물 L1 기계 판정 — 눈이 아니라 자로 재는 크리틱.

`visual_consistency_graph`는 LLM에게 점수를 묻는다. 점수는 같은 SVG에도
65~85를 오가고, 룰을 바꿨을 때 "좋아졌다"와 "표류했다"를 구분하지 못한다.
이 린터는 그 앞단의 **결정론 게이트**다. LLM 없이 SVG 좌표와 매니페스트만 읽는다.

판정 대상(룰은 `rules/ruleset.json`):

| 룰               | 무엇을 재나                                  |
| ---------------- | -------------------------------------------- |
| `canvas.size`    | 100×100 기본값에 찌그러진 캔버스             |
| `canvas.squash`  | 높이 0~8px로 눌린 블록                       |
| `block.overlap`  | 인접 블록 겹침                               |
| `layer.required` | `<g id>` 레이어 생존(피그마 왕복 전제)       |
| `text.contrast`  | 텍스트 vs 배경/표면 WCAG 대비                |
| `text.overflow`  | 캔버스 오른쪽 경계를 넘는 텍스트             |
| `license.scope`  | blocked 자산 · license_ok=false              |
| `image.layout_match` | 선화(line_art)를 풀블리드 배경에 깐 경우     |
| `contract.present` / `.stale` | 계약 헤더 4칸과 룰셋 최신도     |
| `scope.surface_leak` | client-bespoke 표면의 하우스/연락처 누출   |
| `scope.svg`      | diagrams_and_icons_only SVG 범위 위반         |

표면 계약(`surface_scope`·`svg_scope`)은 매니페스트 `contract` 블록에서 읽고,
없으면 룰을 건너뛴다(하위 호환). 레시피가 선언하면 `contract.stamp()`가 실어 보낸다.

사용::

    lint_render.py --svg out/x.svg --manifest out/x.manifest.json --tokens tokens/semantic.json
    lint_render.py --dir out/x --json
    lint_render.py --dir out/golden --recursive --quiet

종료 코드: FAIL이 있으면 1, 아니면 0. `--strict`면 WARN도 1.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_gaps import BLOCKS, bounds  # noqa: E402
from contract import (  # noqa: E402
    FIELDS,
    RULESET,
    SURFACE_CLIENT_BESPOKE,
    SVG_DIAGRAMS_AND_ICONS,
    describe_leaks,
    leak_findings,
    ruleset_version,
    svg_has_text,
    svg_root_size,
    svg_scope_verdict,
    svg_shape_count,
)

NUM = re.compile(r"-?\d+(?:\.\d+)?")
HEX = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
RGBA = re.compile(r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)")
SEVERITY_RANK = {"pass": 0, "warn": 1, "fail": 2}


def num(el, key, default=0.0):
    raw = el.get(key)
    if raw is None:
        return default
    found = NUM.search(raw)
    return float(found.group(0)) if found else default


def local(tag):
    return tag.split("}")[-1]


def hex_rgb(value):
    if not value or not HEX.match(value.strip()):
        return None
    raw = value.strip()[1:]
    if len(raw) == 3:
        raw = "".join(c * 2 for c in raw)
    return tuple(int(raw[i : i + 2], 16) / 255 for i in (0, 2, 4))


def luminance(rgb):
    def channel(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def rgb_to_hex(rgb):
    return "#" + "".join(f"{max(0, min(255, round(c * 255))):02x}" for c in rgb)


def parse_color(value):
    """HEX 또는 rgba(...) → ((r, g, b) 0~1, alpha 0~1)."""
    if not value:
        return None
    v = value.strip()
    if HEX.match(v):
        rgb = hex_rgb(v)
        return (rgb, 1.0) if rgb else None
    match = RGBA.match(v)
    if match:
        rgb = tuple(float(match.group(i)) / 255 for i in (1, 2, 3))
        alpha = float(match.group(4)) if match.group(4) is not None else 1.0
        return rgb, max(0.0, min(1.0, alpha))
    return None


def composite(fg, alpha, bg):
    return tuple(alpha * f + (1 - alpha) * b for f, b in zip(fg, bg))


def gradient_stops(root):
    """linearGradient id → 가장 불투명한(진한) 정지점 (rgb, alpha).

    텍스트는 보통 스크림의 진한 쪽에 놓이므로 가장 불투명한 정지점을 실효
    면으로 본다 — 그 면이 텍스트 뒤를 실제로 덮는 색에 가장 가깝다.
    """
    stops = {}
    for el in root.iter():
        if local(el.tag) != "linearGradient":
            continue
        ident = el.get("id")
        if not ident:
            continue
        best = None
        for stop in el:
            if local(stop.tag) != "stop":
                continue
            parsed = parse_color(stop.get("stop-color"))
            if parsed is None:
                continue
            if best is None or parsed[1] >= best[1]:
                best = parsed
        if best:
            stops[ident] = best
    return stops


def gradient_profile(root):
    """linearGradient id → [(offset, (rgb, alpha)), ...] (위→아래 순).

    스크림은 한 면이 아니라 세로로 변하는 그라디언트다. 텍스트가 놓인 y에서의
    실제 알파를 구하려면 정지점 전체가 필요하다(`hero_scrim.top_cover`).
    """
    profiles = {}
    for el in root.iter():
        if local(el.tag) != "linearGradient":
            continue
        ident = el.get("id")
        if not ident:
            continue
        rows = []
        for stop in el:
            if local(stop.tag) != "stop":
                continue
            parsed = parse_color(stop.get("stop-color"))
            if parsed is None:
                continue
            try:
                offset = float(stop.get("offset", "0"))
            except ValueError:
                offset = 0.0
            rows.append((max(0.0, min(1.0, offset)), parsed))
        if rows:
            profiles[ident] = sorted(rows)
    return profiles


def gradient_alpha_at(profile, fraction):
    """그라디언트를 위(0)→아래(1) 비율로 선형 보간해 알파를 구한다."""
    fraction = max(0.0, min(1.0, fraction))
    for (o0, c0), (o1, c1) in zip(profile, profile[1:]):
        if o0 <= fraction <= o1:
            span = (fraction - o0) / (o1 - o0) if o1 > o0 else 0.0
            return c0[1] + (c1[1] - c0[1]) * span
    return profile[0][1][1] if fraction < profile[0][0] else profile[-1][1][1]


def text_width(text, size):
    """글자폭 근사 — 한글 1.0em, 숫자/대문자 0.6em, 나머지 0.52em."""
    total = 0.0
    for ch in text:
        if ch == " ":
            total += 0.26
        elif ord(ch) > 0x2E80:
            total += 1.0
        elif ch in "iljI.,:;'|!":
            total += 0.28
        elif ch.isupper() or ch.isdigit():
            total += 0.6
        else:
            total += 0.52
    return total * size


class Lint:
    def __init__(self, ruleset):
        self.version = ruleset["version"]
        self.rules = {r["id"]: r for r in ruleset["rules"]}
        self.findings = []

    def add(self, rule_id, detail, count=1, severity=None):
        rule = self.rules[rule_id]
        self.findings.append(
            {
                "rule": rule_id,
                "severity": severity or rule["severity"],
                "detail": detail,
                "count": count,
            }
        )

    def param(self, rule_id, key, default=None):
        return self.rules.get(rule_id, {}).get(key, default)


def collect_text(root, resolve=None):
    """(text, size, x, anchor, fill, letter-spacing, group_rects, baseline_y).

    `group_rects`는 텍스트가 놓인 그룹(`<g id>`) 안의 rect 채우기·기하
    `[(fill, y, height), ...]`다. 버튼 글자는 캔버스 배경이 아니라 버튼 면 위에
    있으므로, 대비 계산은 둘 다 후보로 둔다. 기하를 함께 넘겨 같은 그라디언트
    스크림이라도 **텍스트가 놓인 높이의 알파**로 잰다 — 상단 스크림이 약해도
    하단의 진한 정지점 덕에 통과하는 구멍을 막는다. `resolve`는 호환용이며
    여기서는 쓰지 않는다(호출부가 기하를 보고 직접 해석한다).
    """
    out = []

    def rect_fills(el, into):
        if local(el.tag) == "rect":
            fill = el.get("fill")
            if not fill:
                return
            fill = fill.strip()
            if HEX.match(fill):
                into.append((fill, num(el, "y"), num(el, "height")))
            elif fill.startswith("url("):
                into.append((fill, num(el, "y"), num(el, "height")))

    def walk(el, fill=None, skip=False, group_rects=None):
        tag = local(el.tag)
        if tag in ("defs", "clipPath", "pattern", "style"):
            skip = True
        if tag == "g" and el.get("id"):
            group_rects = []
            for child in el.iter():
                rect_fills(child, group_rects)
        current = el.get("fill") or fill
        if tag == "text" and not skip:
            size = num(el, "font-size", 16.0)
            anchor = el.get("text-anchor", "start")
            spacing = num(el, "letter-spacing", 0.0)
            baseline = num(el, "y")
            spans = [child for child in el if local(child.tag) == "tspan"]
            if spans:
                # 여러 줄은 tspan마다 따로 잰다. 이어 붙이면 한 줄로 오판한다.
                for span in spans:
                    out.append(
                        (
                            "".join(span.itertext()).strip(),
                            size,
                            num(span, "x", num(el, "x", 0.0)),
                            anchor,
                            current,
                            spacing,
                            list(group_rects or []),
                            baseline,
                        )
                    )
            else:
                out.append(
                    (
                        "".join(el.itertext()).strip(),
                        size,
                        num(el, "x", 0.0),
                        anchor,
                        current,
                        spacing,
                        list(group_rects or []),
                        baseline,
                    )
                )
        for child in el:
            walk(child, current, skip, group_rects)

    walk(root)
    return out


def background_fill(root):
    for el in root.iter():
        if local(el.tag) == "rect" and el.get("id") == "background":
            return el.get("fill")
    return None


def _is_full_bleed(hero_layout, layout):
    """레이아웃이 풀블리드 배경 오버레이인가.

    매니페스트 `layout.hero`가 `full-bleed-scrim`이거나, `layout.spatial`/
    `layout.image`가 `full_bleed`면 풀블리드로 본다.
    """
    hero_layout = (hero_layout or "").strip()
    if hero_layout == "full-bleed-scrim" or hero_layout.startswith("full-bleed"):
        return True
    for key in ("spatial", "image"):
        value = (layout.get(key) or "").strip()
        if value in ("full_bleed", "full-bleed", "full-bleed-overlay"):
            return True
    return False


def _layout_mismatch_detail(hero_layout, artwork_type, allowed=None):
    allowed = allowed or ["split-framed", "gallery-pedestal", "asymmetric-split"]
    return (
        f"{artwork_type} 이미지를 풀블리드 레이아웃('{hero_layout or 'full-bleed'}')에 배치했습니다. "
        f"선화는 프레임·페디스털·분할({', '.join(allowed)})로 보내세요."
    )


# 사진/도판 슬롯 그룹 이름. 이 안에 벡터 `<svg>`를 넣으면 실제 사진을 대신한 것이다.
# `hero`는 블록 그룹 이름이라 제외한다 — 히어로 안의 4단계 도해는 정당하다.
# 사진 슬롯은 `illo-*`/`photo-*`/`product-*`/`space-*`처럼 자산이 놓이는 그룹이다.
PHOTO_SLOT_RE = re.compile(r"(?:^|[-_])(?:illo|photo|product|space)(?:[-_]|$)", re.IGNORECASE)


def svg_scope_violations(root) -> list[str]:
    """`diagrams_and_icons_only` 위반 목록.

    판정 대상은 **중첩 `<svg>`**(페이지에 박힌 자산)다. 페이지 캔버스 자체는
    당연히 크므로 보지 않는다 — 다만 블록 레이어가 없는 단독 SVG(자산 파일)는
    그 자체를 판정한다.

    - 큰 장식·삽화(`blocker`): 라벨 없는 240×180+ SVG 또는 프리미티브 12개 초과
    - 사진 슬롯 안 SVG: `illo-*`/`photo-*`/`hero` 그룹에 벡터를 넣은 경우
      (아이콘 크기는 예외 — 작은 UI 글리프는 사진이 아니다)
    """

    def local(tag):
        return tag.split("}")[-1]

    is_page = any(el.tag.split("}")[-1] == "g" and el.get("id") in BLOCKS for el in root)
    violations = []

    def judge(el, ancestor_ids):
        width, height = svg_root_size(el)
        kind, reason = svg_scope_verdict(width, height, svg_shape_count(el), svg_has_text(el))
        if kind == "blocker":
            violations.append(reason)
            return
        if kind == "icon":
            return
        slot = next((ident for ident in ancestor_ids if PHOTO_SLOT_RE.search(ident)), None)
        if slot:
            violations.append(f"사진 슬롯 '{slot}' 안에 SVG({reason}) — 실제 사진·래스터 자산을 쓰세요")

    def walk(el, ancestor_ids):
        tag = local(el.tag)
        ids = ancestor_ids
        if tag == "g" and el.get("id"):
            ids = ancestor_ids + [el.get("id")]
        if tag == "svg" and (el is not root or not is_page):
            judge(el, ids)
        for child in el:
            walk(child, ids)

    walk(root, [])
    return violations


def lint(svg_path, manifest_path=None, tokens_path=None, ruleset=None):
    ruleset = ruleset or json.loads(RULESET.read_text())
    lint_state = Lint(ruleset)
    svg_path = Path(svg_path)
    root = ET.parse(svg_path).getroot()
    manifest = {}
    if manifest_path and Path(manifest_path).is_file():
        manifest = json.loads(Path(manifest_path).read_text())

    # 1. 캔버스
    width, height = num(root, "width"), num(root, "height")
    min_w = lint_state.param("canvas.size", "min_width")
    min_h = lint_state.param("canvas.size", "min_height")
    if width < min_w or height < min_h:
        lint_state.add("canvas.size", f"캔버스 {width:.0f}×{height:.0f} (최소 {min_w}×{min_h})")

    # 2. 블록 눌림 / 3. 겹침
    min_h_block = lint_state.param("canvas.squash", "min_block_height")
    rows = []
    for el in root:
        ident = el.get("id")
        if ident not in BLOCKS:
            continue
        got = bounds(el)
        if got is None:
            lint_state.add("canvas.squash", f"{ident}: 높이 0")
            continue
        top, bottom = got
        if bottom - top < min_h_block:
            lint_state.add("canvas.squash", f"{ident}: 높이 {bottom - top:.0f}px")
        rows.append((ident, top, bottom))
    rows.sort(key=lambda r: r[1])
    tolerance = lint_state.param("block.overlap", "tolerance")
    for i, (ident, _, bottom) in enumerate(rows):
        if i + 1 >= len(rows) or ident == "header":
            continue
        gap = rows[i + 1][1] - bottom
        if gap < -tolerance:
            lint_state.add("block.overlap", f"{ident} → {rows[i + 1][0]}: {gap:.1f}px")

    # 4. 레이어 — SVG 실물을 기준으로 본다. 매니페스트는 교차 확인용.
    required = lint_state.param("layer.required", "required", [])
    svg_layers = re.findall(r'<g id="([^"]+)"', svg_path.read_text())
    missing = [layer for layer in required if layer not in svg_layers]
    if missing:
        lint_state.add("layer.required", f"레이어 없음: {', '.join(missing)}")
    if len(svg_layers) < lint_state.param("layer.required", "min_layers", 0):
        lint_state.add("layer.required", f"레이어 {len(svg_layers)}개 (최소 {lint_state.param('layer.required', 'min_layers')})")
    manifest_layers = manifest.get("layers") or []
    if manifest_layers and manifest_layers != svg_layers:
        lint_state.add("layer.required", "매니페스트 layers가 SVG와 다릅니다")

    # 5. 대비
    background = hex_rgb(background_fill(root) or "")
    surface = None
    if tokens_path and manifest.get("theme"):
        try:
            tokens = json.loads(Path(tokens_path).read_text())
            surface = hex_rgb(tokens.get(manifest["theme"], {}).get("surface", ""))
        except (OSError, json.JSONDecodeError, AttributeError):
            surface = None
    gradients = gradient_stops(root)
    profiles = gradient_profile(root)

    def scrim_alpha_at(ident, y):
        """`scrim-top` rect가 y를 덮으면 그 높이의 알파, 아니면 None."""
        profile = profiles.get(ident)
        if not profile:
            return None
        for el in root.iter():
            if local(el.tag) != "rect" or el.get("id") != "scrim-top":
                continue
            if (el.get("fill") or "").strip() != f"url(#{ident})":
                continue
            top, height = num(el, "y"), num(el, "height")
            if height > 0 and top <= y <= top + height:
                return gradient_alpha_at(profile, (y - top) / height)
        return None

    body_min = lint_state.param("text.contrast", "body")
    large_min = lint_state.param("text.contrast", "large")
    large_px = lint_state.param("text.contrast", "large_px")
    floor = lint_state.param("text.contrast", "floor", 3.0)
    flunks, warnings = [], []
    for content, size, _, _, fill, _, local_rects, baseline_y in collect_text(root):
        rgb = hex_rgb(fill or "")
        if rgb is None or not content:
            continue
        bases = [b for b in (background, surface) if b is not None]
        top_scrim_ratio = None
        for rect_fill, rect_y, rect_h in local_rects:
            if rect_fill.startswith("url("):
                ident = rect_fill[4:].rstrip(")").lstrip("#")
                parsed = gradients.get(ident)
                if parsed is None:
                    continue
                rgb_scrim, alpha = parsed
                # text.contrast는 원래처럼 가장 진한 정지점을 실효 면으로 쓴다.
                bases.append(composite(rgb_scrim, alpha, background or (0.0, 0.0, 0.0)))
                # 상단 스크림에 놓인 텍스트는 밝은 사진 상단에서도 읽혀야 한다.
                # 그 y의 실제 알파로 밝은/어두운 양 극단을 합성해 **최악**을 잰다.
                actual = scrim_alpha_at(ident, baseline_y)
                if actual is not None:
                    ratio = min(contrast(rgb, composite(rgb_scrim, actual, extreme)) for extreme in ((1.0, 1.0, 1.0), (0.0, 0.0, 0.0)))
                    top_scrim_ratio = ratio if top_scrim_ratio is None else min(top_scrim_ratio, ratio)
            else:
                parsed = hex_rgb(rect_fill)
                if parsed is not None:
                    bases.append(parsed)
        if not bases and top_scrim_ratio is None:
            continue
        ratio = max(contrast(rgb, base) for base in bases) if bases else top_scrim_ratio
        if top_scrim_ratio is not None:
            # 상단 스크림 위 텍스트는 약한 스크림이 밝은 상단에서 지는 경우를 잡는다.
            ratio = min(ratio, top_scrim_ratio)
        threshold = large_min if size >= large_px else body_min
        entry = f"'{content[:24]}' {ratio:.2f}:1 < {threshold} (size {size:.0f})"
        if ratio < floor:
            flunks.append(entry)
        elif ratio < threshold:
            warnings.append(entry)
    if flunks:
        lint_state.add("text.contrast", "; ".join(flunks[:4]), count=len(flunks), severity="fail")
    if warnings:
        lint_state.add("text.contrast", "; ".join(warnings[:4]), count=len(warnings), severity="warn")

    # 6. 오버플로
    margin = lint_state.param("text.overflow", "margin", 0)
    overflow = []
    for content, size, x, anchor, _, spacing, *_rest in collect_text(root):
        if not content:
            continue
        w = text_width(content, size) + spacing * max(0, len(content) - 1)
        start = x - w / 2 if anchor == "middle" else (x - w if anchor == "end" else x)
        if start + w > width - margin:
            overflow.append(f"'{content[:20]}' +{start + w - width:.0f}px")
    if overflow:
        lint_state.add("text.overflow", "; ".join(overflow[:4]), count=len(overflow))

    # 7. 라이선스
    if manifest:
        blocked = [a.get("name") for a in manifest.get("assets", []) if a.get("scope") == "blocked"]
        if blocked or manifest.get("license_ok") is False:
            lint_state.add("license.scope", f"blocked: {', '.join(map(str, blocked)) or 'license_ok=false'}")

    # 8. 계약 헤더
    contract = manifest.get("contract") or {}
    absent = [field for field in FIELDS if not contract.get(field)]
    if manifest and absent:
        lint_state.add("contract.present", f"없음: {', '.join(absent)}")
    if contract.get("ruleset_version") and contract["ruleset_version"] != lint_state.version:
        lint_state.add(
            "contract.stale",
            f"ruleset {contract['ruleset_version']} → 현재 {lint_state.version}",
        )

    # 9. 이미지 소재 ↔ 레이아웃 매칭 (image.layout_match)
    # 선화(line_art)는 풀블리드 배경 위에 올리면 잉크가 흩어져 읽히지 않는다.
    # 선화는 액자형(framed)·페디스털·비대칭 분할로만 보낸다. 사진은 어디든 좋다.
    artwork_type = manifest.get("artwork_type")
    layout = manifest.get("layout") or {}
    hero_layout = layout.get("hero") or ""
    if artwork_type == "line_art" and _is_full_bleed(hero_layout, layout):
        lint_state.add(
            "image.layout_match",
            _layout_mismatch_detail(hero_layout, artwork_type),
            severity=lint_state.param("image.layout_match", "severity", "fail"),
        )

    # 10. 표면 계약 — client-bespoke 누출 (scope.surface_leak)
    # 하우스 토큰·내부 티켓 ID·연락처/URL/QR/SNS는 외부 제출물에 새면 계약 위반이다.
    surface_scope = contract.get("surface_scope")
    if surface_scope == SURFACE_CLIENT_BESPOKE:
        leaks = leak_findings(svg_path.read_text())
        if leaks:
            lint_state.add(
                "scope.surface_leak",
                f"client-bespoke 누출 {len(leaks)}건: {describe_leaks(leaks)}",
                count=len(leaks),
                severity=lint_state.param("scope.surface_leak", "severity", "fail"),
            )

    # 11. svg_scope — diagrams_and_icons_only (scope.svg)
    # 코드/LLM이 그린 큰 장식·삽화 SVG와 사진 슬롯 안 SVG를 잡는다.
    if contract.get("svg_scope") == SVG_DIAGRAMS_AND_ICONS:
        violations = svg_scope_violations(root)
        if violations:
            lint_state.add(
                "scope.svg",
                "; ".join(violations[:4]),
                count=len(violations),
                severity=lint_state.param("scope.svg", "severity", "fail"),
            )

    verdict = "pass"
    for finding in lint_state.findings:
        if SEVERITY_RANK[finding["severity"]] > SEVERITY_RANK[verdict]:
            verdict = finding["severity"]

    return {
        "svg": svg_path.name,
        "ruleset_version": lint_state.version,
        "verdict": verdict,
        "findings": lint_state.findings,
        "counts": {
            "fail": sum(1 for f in lint_state.findings if f["severity"] == "fail"),
            "warn": sum(1 for f in lint_state.findings if f["severity"] == "warn"),
        },
        "contract": contract,
    }


def render_dir(directory, recursive):
    directory = Path(directory)
    pattern = "**/*.svg" if recursive else "*.svg"
    for svg in sorted(directory.glob(pattern)):
        manifest = svg.with_name(svg.name.replace(".svg", ".manifest.json"))
        if not manifest.is_file():
            # `<name>.svg` 옆의 `<name>.manifest.json`
            manifest = None
        yield svg, manifest


def main():
    ap = argparse.ArgumentParser(description="렌더 산출물 L1 기계 판정")
    ap.add_argument("--svg")
    ap.add_argument("--manifest")
    ap.add_argument("--dir")
    ap.add_argument("--tokens", default=None, help="대비 계산용 semantic.json")
    ap.add_argument("--recursive", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", help="판정 JSON 저장 경로")
    ap.add_argument("--strict", action="store_true", help="WARN도 실패로 본다")
    ap.add_argument("--quiet", action="store_true", help="PASS는 출력하지 않는다")
    args = ap.parse_args()

    if not args.svg and not args.dir:
        ap.error("--svg 또는 --dir 중 하나가 필요합니다")

    targets = [(Path(args.svg), Path(args.manifest) if args.manifest else None)] if args.svg else list(render_dir(args.dir, args.recursive))
    if not targets:
        raise SystemExit(f"SVG가 없습니다: {args.dir}")

    results = [lint(svg, manifest, args.tokens) for svg, manifest in targets]
    worst = "pass"
    for result in results:
        if SEVERITY_RANK[result["verdict"]] > SEVERITY_RANK[worst]:
            worst = result["verdict"]
        if args.quiet and result["verdict"] == "pass":
            continue
        if args.json:
            continue
        mark = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}[result["verdict"]]
        print(f"{mark}  {result['svg']}  (ruleset {result['ruleset_version']})")
        for finding in result["findings"]:
            print(f"      [{finding['severity']}] {finding['rule']}: {finding['detail']}")

    if args.json:
        payload = results[0] if len(results) == 1 else results
        print(json.dumps(payload, indent=4, ensure_ascii=False))
    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=4, ensure_ascii=False) + "\n")

    fails = sum(r["counts"]["fail"] for r in results)
    warns = sum(r["counts"]["warn"] for r in results)
    if not args.json:
        print(
            f"\n{len(results)}건 · fail {fails} · warn {warns} · ruleset {ruleset_version()}",
            file=sys.stderr,
        )
    if worst == "fail" or (args.strict and worst == "warn"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
