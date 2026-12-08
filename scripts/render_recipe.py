#!/usr/bin/env python3
"""레시피(JSON) + 스타일 팩 + 자산 + 토큰 → 레이어가 살아있는 SVG 1장.

생성 AI를 쓰지 않는다. 같은 레시피·스타일·시드는 항상 같은 바이트를 만든다.
출력 SVG는 `<g id="...">` 그룹으로 구성되어 Figma에서 레이어로 풀린다.

스타일 팩(`styles/*.json`)이 스킨을 결정한다:
색상·반경·보더·그림자·서체·대소문자·밀도·일러스트 처리·히어로 레이아웃.

래스터 정책(`--raster-policy`): `auto`(기본)는 사진·생성 이미지·`raster:preserve`
태그를 단 자산을 다크에서도 원색으로 두고, 태그 없는 선화·레거시 도판만 기존처럼
픽셀 반전한다. `preserve`/`invert`로 전부 고정할 수도 있다.

사용::

    python3 render_recipe.py --recipe recipes/landing-hero.json \\
        --style styles/brutalist.json --catalog catalog/catalog.json \\
        --tokens tokens/semantic.json --out out/
"""

import argparse
import base64
import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import contract  # noqa: E402
import ornament_data  # noqa: E402
from provenance import disclosure_for, origin_from_tags  # noqa: E402
from recipe_schema import RecipeError, normalize  # noqa: E402
from style_axes import load_style  # noqa: E402

HEX_COLOR = re.compile(r"#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b")


def invert_hex(value):
    raw = value[1:]
    if len(raw) == 3:
        raw = "".join(c * 2 for c in raw)
    return "#" + "".join(f"{255 - int(raw[i : i + 2], 16):02x}" for i in (0, 2, 4))


def invert_colors(fragment):
    """다크 모드에서 도판의 종이·잉크를 뒤집는다(색만, 좌표는 그대로)."""
    return HEX_COLOR.sub(lambda m: invert_hex(m.group(0)), fragment)


SVG_OPEN = re.compile(r"<svg\b[^>]*>", re.S)
SVG_CLOSE = re.compile(r"</svg>\s*$")
VIEWBOX = re.compile(r'viewBox="([^"]+)"')

# 블록 사이 세로 여백(px). 블록 메서드는 자기 내용 높이만 돌려주고,
# 호출부가 이 여백을 더해 다음 블록의 시작 y를 정한다(ASSET-2).
# 30이면 작은 라벨로 끝나는 블록(통계·인용)이 붙어 보여 44로 둔다.
BLOCK_GAP = 44

DEFAULT_STYLE = {
    "name": "default",
    "colors": {},
    "geometry": {"radius": 8, "borderWidth": 2, "shadow": "none"},
    "type": {
        "display": "Archivo",
        "sans": "Pretendard",
        "korean": "Pretendard",
        "mono": "JetBrains Mono",
        "scale": 1.0,
        "uppercase": False,
        "tracking": 0,
    },
    "illustration": "color",
    "density": 1.0,
    "hero": "split",
    "features_layout": "cards",
    "header": "rule",
}

STYLE_PROPS = {
    "fill",
    "stroke",
    "stroke-width",
    "stroke-linecap",
    "stroke-linejoin",
    "stroke-miterlimit",
    "fill-rule",
    "clip-rule",
    "opacity",
    "fill-opacity",
    "stroke-opacity",
}


# --- 다크 모드 -------------------------------------------------------------
# 스타일 팩은 라이트 기준 hex를 직접 갖고 있다. 다크는 팔레트를 새로 쓰지 않고
# 역할별 밝기 목표로 변환한다(색상 hue는 유지, 대비는 WCAG로 검증).

DARK_LIGHTNESS = {
    "background": 0.048,
    "surface": 0.105,
    "surface-sunken": 0.028,
    "ink": 0.97,
    "text": 0.95,
    "text-secondary": 0.78,
    "text-muted": 0.62,
    "text-faint": 0.45,
    "border": 0.26,
    "border-strong": 0.66,
    "accent": 0.66,
    "accent-strong": 0.72,
    "success": 0.66,
    "warning": 0.72,
    "danger": 0.64,
    "info": 0.68,
    "terminal": 0.8,
}


def hex_to_rgb(value):
    value = value.lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    return tuple(int(value[i : i + 2], 16) / 255 for i in (0, 2, 4))


def rgb_to_hex(rgb):
    return "#" + "".join(f"{max(0, min(255, round(c * 255))):02x}" for c in rgb)


def luminance(value):
    def channel(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in hex_to_rgb(value))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def to_dark(colors):
    import colorsys

    out = dict(colors)
    accent = colors.get("accent")
    for key, value in colors.items():
        if not isinstance(value, str) or not value.startswith("#"):
            continue
        target = DARK_LIGHTNESS.get(key)
        if target is None:
            continue
        r, g, b = hex_to_rgb(value)
        hue, light, sat = colorsys.rgb_to_hls(r, g, b)
        if key in ("accent", "accent-strong") and sat < 0.06 and light < 0.25:
            # 검정 악센트(브루탈리스트·스케치)는 다크에서 흰색이 된다
            target = 0.95
        elif key not in ("accent", "accent-strong") and sat < 0.06:
            sat = 0.0
        nr, ng, nb = colorsys.hls_to_rgb(hue, target, min(sat, 0.85))
        out[key] = rgb_to_hex((nr, ng, nb))
    if accent:
        base = out.get("accent", accent)
        out["accent-ink"] = "#0d0d0d" if luminance(base) > 0.18 else "#f7f7f7"
    return out


def deep_merge(base, override):
    out = json.loads(json.dumps(base))
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def host_path(p):
    if p.startswith("/app/data/"):
        return os.path.join("/srv/sonagi-assets/library", p[len("/app/data/") :])
    return p


# --- 래스터 다크 정책 ------------------------------------------------------
# 사진·생성 이미지를 RGB 반전하면 하늘은 주황, 피부는 청록이 된다. 반전은
# 선화·레거시 도판(종이/잉크)에만 맞는 변환이므로 자산 단위로 정책을 나눈다.

RASTER_PRESERVE_TAGS = ("kind:photo", "origin:generated", "raster:preserve")
RASTER_INVERT_TAGS = ("raster:invert",)
# 일러스트 슬롯에 들어갈 수 있는 종류(사진도 일러스트 슬롯을 쓴다)
RASTER_SLOT_KINDS = {"kind:illustration", "kind:photo"}
# 벤토 좌하 셀이 담을 수 있는 stats 항목 수(본문 stats도 3개까지만 그린다)
BENTO_METRIC_MAX = 3


def raster_tags(item):
    return {str(tag) for tag in (item.get("tags") or [])}


def artwork_type_for(item):
    """자산의 소재 타입(line_art|dense_photo)을 태그·annotation에서 읽는다.

    우선순위: 태그 `artwork_type:*` > annotation JSON `artwork_type` > None.
    카탈로그에는 `artwork_type` 키도 있을 수 있으므로 그것도 본다.
    """
    direct = item.get("artwork_type")
    if direct in ("line_art", "dense_photo"):
        return direct
    for tag in raster_tags(item):
        if tag.startswith("artwork_type:"):
            value = tag.split(":", 1)[1]
            if value in ("line_art", "dense_photo"):
                return value
    annotation = item.get("annotation")
    if annotation:
        try:
            parsed = json.loads(annotation) if isinstance(annotation, str) else annotation
            value = parsed.get("artwork_type") if isinstance(parsed, dict) else None
        except (TypeError, ValueError):
            value = None
        if value in ("line_art", "dense_photo"):
            return value
    return None


def raster_policy_for(item, policy="auto"):
    """이 래스터를 다크에서 반전할지(invert) 보존할지(preserve) 정한다.

    우선순위: 명시 태그(`raster:invert`/`raster:preserve`) > CLI 전역
    (`preserve`/`invert`) > 보존 태그(`kind:photo`·`origin:generated`) > 반전.
    태그 없는 선화·레거시 도판은 반전으로 떨어져 기존 골든이 그대로다.
    """
    if policy not in ("auto", "preserve", "invert"):
        raise SystemExit(f"알 수 없는 raster_policy: {policy}")
    tags = raster_tags(item)
    if "raster:preserve" in tags:
        return "preserve"
    if "raster:invert" in tags:
        return "invert"
    if policy != "auto":
        return policy
    if tags & set(RASTER_PRESERVE_TAGS):
        return "preserve"
    return "invert"


def inline_styles(body, css):
    """Illustrator의 .st0{} 클래스를 요소 속성으로 옮긴다(클래스 충돌 방지)."""
    rules = {}
    for cls, decl in re.findall(r"\.([\w-]+)\s*\{([^}]*)\}", css):
        props = {}
        for part in decl.split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                if k.strip() in STYLE_PROPS:
                    props[k.strip()] = v.strip()
        if props:
            rules[cls] = props

    def apply(m):
        tag = m.group(0)
        cm = re.search(r'class="([^"]+)"', tag)
        if not cm:
            return tag
        attrs = []
        for cls in cm.group(1).split():
            for k, v in rules.get(cls, {}).items():
                attrs.append(f'{k}="{v}"')
        tag = re.sub(r'\sclass="[^"]*"', "", tag)
        if not attrs:
            return tag
        return tag[:-2] + " " + " ".join(attrs) + tag[-2:] if tag.endswith("/>") else tag

    return re.sub(r'<[a-zA-Z][^>]*class="[^"]*"[^>]*>', apply, body)


def inner_svg(path):
    text = Path(path).read_text(errors="ignore")
    m = SVG_OPEN.search(text)
    if not m:
        return "", "0 0 24 24"
    vb = VIEWBOX.search(m.group(0))
    body = text[m.end() :]
    body = SVG_CLOSE.sub("", body)
    styles = re.findall(r"<style\b.*?</style>", body, flags=re.S)
    css = "\n".join(styles)
    body = re.sub(r"<style\b.*?</style>", "", body, flags=re.S)
    if css:
        body = inline_styles(body, css)
    body = re.sub(r'\sid="[^"]*"', "", body)
    return body, (vb.group(1) if vb else "0 0 24 24")


def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class Renderer:
    def __init__(self, catalog, tokens, theme, style, strict=True):
        self.theme = theme
        self.style = style
        self.colors = dict(tokens[theme])
        self.colors.update(style.get("colors") or {})
        self.strict = strict
        g = style["geometry"]
        self.radius = g["radius"]
        self.border_w = g["borderWidth"]
        self.shadow = g["shadow"]
        t = style["type"]
        self.f_display = t["display"]
        self.f_sans = t["sans"]
        self.f_mono = t["mono"]
        self.f_korean = t.get("korean") or self.f_sans
        self.scale = t["scale"]
        self.upper = t["uppercase"]
        self.tracking = t["tracking"]
        self.density = style["density"]
        self.illustration_mode = style["illustration"]
        self.hero_layout = style.get("hero", "split")
        self.ornament = style.get("ornament") or {"motif": "none", "frame": "none"}
        self.features_layout = style.get("features_layout", "cards")

        self.items = {}
        priority = {"lucide": 0, "tabler": 1, "phosphor": 2, "illlustrations": 3}

        def rank(item):
            sets = [x.split(":", 1)[1] for x in item["tags"] if x.startswith("set:")]
            return min((priority.get(s, 9) for s in sets), default=9)

        for item in sorted(catalog["items"], key=lambda i: (rank(i), i["name"])):
            kinds = {x for x in item["tags"] if x.startswith("kind:")}
            if kinds & {"kind:icon", "kind:illustration"}:
                self.items.setdefault(item["name"], item)
        for item in sorted(catalog["items"], key=lambda i: (rank(i), i["name"])):
            self.items.setdefault(item["name"], item)
        self.used = []
        self.output_only = []
        self._clip_seq = 0
        self.bp = "desktop"
        self.M = 56
        self.K = 1.0
        # 래스터 임베드 방식: embed(기본, data URI) | link(파일 1벌 + 상대 경로)
        self.raster_mode = "embed"
        self.raster_dir = "assets"
        self.out_dir = None
        self.raster_written = {}
        # 다크 래스터 정책: auto(태그로 판단) | preserve(전부 보존) | invert(전부 반전)
        self.raster_policy = "auto"
        # 보존 래스터에 적용할 부드러운 대비/스크림 안전 패스(0=끔)
        self.raster_soft_contrast = 0.0
        # 벤토 하단 셀이 형제 블록(stats/features/quote/header)에서 슬롯 내용을
        # 읽는다. 같은 eyebrow/부제를 반복하지 않기 위한 구조화 소스.
        self.recipe = {}
        # 벤토 밴드가 내용을 흡수한 섹션 타입. 아래 본문에서 같은 섹션을 다시
        # 그리면 stats·quote가 두 번 나온다(HOSTANDARD §5b). 렌더러가 실제로
        # 흡수한 것만 기록하고, 페이지 루프가 그 섹션을 건너뛴다.
        self.consumed = set()
        self._bento_ctx = None

    def case(self, text):
        return text.upper() if self.upper else text

    # --- asset -------------------------------------------------------------
    def asset(self, name, kind):
        item = self.items.get(name)
        if not item:
            raise SystemExit(f"asset not found: {name}")
        kinds = {x for x in item["tags"] if x.startswith("kind:")}
        if kind == "icon" and "kind:icon" not in kinds:
            raise SystemExit(f"asset kind mismatch: {name} is not an icon")
        if kind == "illustration" and not (kinds & RASTER_SLOT_KINDS):
            raise SystemExit(f"asset kind mismatch: {name} is not an illustration")
        scope = item.get("license_scope")
        if scope == "blocked" and self.strict:
            raise SystemExit(f"asset blocked: {name} (scope={scope}, license={item.get('license')})")
        if scope == "output":
            # 결과물에는 쓸 수 있지만 파일 재배포는 금지 → 매니페스트에 남긴다
            self.output_only.append(name)
        origin = origin_from_tags(item.get("tags"))
        if origin == "generated" and item.get("license_scope") != "output":
            raise SystemExit(f"generated asset must be scope:output: {name}")
        self.used.append(
            {
                "name": name,
                "kind": kind,
                "license": item.get("license"),
                "scope": item.get("license_scope"),
                "origin": origin,
                "annotation": item.get("annotation"),
                "artwork_type": artwork_type_for(item),
            }
        )
        return item

    def icon(self, name, x, y, size, color=None, stroke=2):
        item = self.asset(name, "icon")
        body, _vb = inner_svg(host_path(item["path"]))
        color = color or self.colors["text"]
        return (
            f'<g id="icon-{name}" transform="translate({x} {y}) scale({size / 24:.4f})" '
            f'fill="none" stroke="{color}" stroke-width="{stroke}" '
            f'stroke-linecap="round" stroke-linejoin="round">{body}</g>'
        )

    def pick_illustration(self, spec):
        candidates = [spec] if isinstance(spec, str) else list(spec)
        pref = self.style.get("illustration_set")
        if pref:
            for name in candidates:
                item = self.items.get(name)
                if item and f"set:{pref}" in item["tags"]:
                    return name
        return candidates[0]

    def raster_href(self, raw, mime):
        """래스터 페이로드의 참조를 만든다.

        embed: data URI(파일 단독으로 열린다)
        link: `assets/<내용해시>-<폭>.jpg` 상대 경로(같은 이미지는 1벌만 쓴다)
        """
        if self.raster_mode != "link":
            return f"data:{mime};base64,{base64.b64encode(raw).decode()}"

        digest = hashlib.sha256(raw).hexdigest()[:12]
        ext = "png" if mime == "image/png" else "jpg"
        name = f"{digest}.{ext}"
        target = Path(self.out_dir or ".") / self.raster_dir / name
        if name not in self.raster_written:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            self.raster_written[name] = len(raw)
        return f"{self.raster_dir}/{name}"

    def raster_image(self, path, x, y, w, h, clip, policy="invert"):
        ext = Path(path).suffix.lower()
        mime = "image/png" if ext == ".png" else "image/jpeg"
        raw = Path(path).read_bytes()
        limit = getattr(self, "embed_max_width", 0)
        if getattr(self, "dark", False):
            # 다크 처리: 선화·레거시 도판은 픽셀을 뒤집고(종이↔잉크),
            # 사진·생성 이미지는 원색을 지킨다(반전하면 하늘이 주황이 된다).
            if policy == "invert":
                raw, mime = self._invert_raster(raw, mime)
            elif getattr(self, "raster_soft_contrast", 0.0):
                raw, mime = self._soften_raster(raw, mime)
        if limit and ext in (".jpg", ".jpeg", ".png"):
            try:
                from io import BytesIO

                from PIL import Image

                im = Image.open(BytesIO(raw))
                if im.width > limit:
                    im = im.convert("RGB").resize((limit, int(im.height * limit / im.width)), Image.LANCZOS)
                    buf = BytesIO()
                    im.save(buf, "JPEG", quality=82, optimize=True)
                    raw = buf.getvalue()
                    mime = "image/jpeg"
            except Exception:
                pass
        href = self.raster_href(raw, mime)
        # href 하나만 쓴다. xlink:href를 함께 넣으면 같은 base64가 두 번 들어가
        # SVG가 정확히 2배가 된다(ASSET-3). Chromium·Figma 모두 href를 읽는다.
        return (
            f'<g id="illo-raster" clip-path="url(#{clip})">'
            f'<image x="{x}" y="{y}" width="{w}" height="{h}" preserveAspectRatio="xMidYMid slice" '
            f'href="{href}"/></g>'
        )

    def _invert_raster(self, raw, mime):
        """선화 도판의 종이·잉크를 뒤집는다(기존 동작, 바이트 고정)."""
        try:
            from io import BytesIO

            from PIL import Image, ImageOps
        except ImportError as exc:  # pragma: no cover
            raise SystemExit("다크 래스터 반전에는 Pillow가 필요합니다: pip install pillow") from exc
        im = Image.open(BytesIO(raw))
        if im.mode in ("RGBA", "LA", "P"):
            rgba = im.convert("RGBA")
            r, g, b, a = rgba.split()
            im = Image.merge(
                "RGBA",
                (ImageOps.invert(r), ImageOps.invert(g), ImageOps.invert(b), a),
            )
        else:
            im = ImageOps.invert(im.convert("RGB"))
        buf = BytesIO()
        if im.mode == "RGBA":
            im.save(buf, "PNG", optimize=True)
            mime = "image/png"
        else:
            im.save(buf, "JPEG", quality=82, optimize=True)
            mime = "image/jpeg"
        return buf.getvalue(), mime

    def _soften_raster(self, raw, mime):
        """보존 래스터에 부드러운 대비만 얹는다(반전 아님, 스크림 아래 가독 보정)."""
        from io import BytesIO

        from PIL import Image, ImageEnhance

        factor = 1.0 + max(0.0, min(1.0, float(self.raster_soft_contrast)))
        im = Image.open(BytesIO(raw)).convert("RGB")
        im = ImageEnhance.Contrast(im).enhance(factor)
        buf = BytesIO()
        im.save(buf, "JPEG", quality=88, optimize=True)
        return buf.getvalue(), "image/jpeg"

    def illustration(self, spec, x, y, w, h):
        if not spec:
            return ""
        name = self.pick_illustration(spec)
        if self.illustration_mode == "hidden":
            border = self.colors["border"]
            return (
                f'<g id="illo-slot"><rect x="{x}" y="{y}" width="{w}" height="{h}" '
                f'rx="{self.radius}" fill="none" stroke="{border}" '
                f'stroke-width="{self.border_w}" stroke-dasharray="6 8"/></g>'
            )
        item = self.asset(name, "illustration")
        if item.get("ext") in ("jpg", "jpeg", "png"):
            # 같은 자산을 여러 번 쓰면 clipPath id가 겹쳐 두 번째가 사라진다
            self._clip_seq += 1
            clip = f"clip-{name}-{self._clip_seq}"
            clip_def = f'<clipPath id="{clip}"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{self.radius}"/></clipPath>'
            policy = raster_policy_for(item, self.raster_policy)
            return clip_def + self.raster_image(host_path(item["path"]), x, y, w, h, clip, policy=policy)
        body, vb = inner_svg(host_path(item["path"]))
        if getattr(self, "dark", False):
            body = invert_colors(body)
        self._clip_seq += 1
        clip = f"clip-{name}-{self._clip_seq}"
        clip_def = f'<clipPath id="{clip}"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{self.radius}"/></clipPath>'
        filt = ' filter="url(#mono)"' if self.illustration_mode == "mono" else ""
        return (
            clip_def
            + f'<g id="illo-{name}" clip-path="url(#{clip})"><g{filt}>'
            + f'<svg x="{x}" y="{y}" width="{w}" height="{h}" viewBox="{vb}" '
            + f'preserveAspectRatio="xMidYMid slice">{body}</svg></g></g>'
        )

    def illustration_bare(self, spec, x, y, w, h):
        """클립·프레임 없이 도판 본체만 그린다(풀블리드 배경용)."""
        if not spec:
            return ""
        name = self.pick_illustration(spec)
        if self.illustration_mode == "hidden":
            return ""
        item = self.asset(name, "illustration")
        if item.get("ext") in ("jpg", "jpeg", "png"):
            self._clip_seq += 1
            clip = f"clip-{name}-{self._clip_seq}"
            clip_def = f'<clipPath id="{clip}"><rect x="{x}" y="{y}" width="{w}" height="{h}"/></clipPath>'
            policy = raster_policy_for(item, self.raster_policy)
            return clip_def + self.raster_image(host_path(item["path"]), x, y, w, h, clip, policy=policy)
        body, vb = inner_svg(host_path(item["path"]))
        if getattr(self, "dark", False):
            body = invert_colors(body)
        self._clip_seq += 1
        clip = f"clip-{name}-{self._clip_seq}"
        clip_def = f'<clipPath id="{clip}"><rect x="{x}" y="{y}" width="{w}" height="{h}"/></clipPath>'
        return (
            clip_def
            + f'<g id="illo-{name}" clip-path="url(#{clip})">'
            + f'<svg x="{x}" y="{y}" width="{w}" height="{h}" viewBox="{vb}" '
            + f'preserveAspectRatio="xMidYMid slice">{body}</svg></g>'
        )

    # --- text --------------------------------------------------------------
    @staticmethod
    def measure(text, size):
        """글자 폭을 대략 재서 줄바꿈에 쓴다(CJK 1em, 라틴 0.55em)."""
        total = 0.0
        for ch in str(text):
            if ch == "\n":
                continue
            if ord(ch) >= 0x2E80:
                total += size
            elif ch == " ":
                total += size * 0.3
            else:
                total += size * 0.55
        return total

    def wrap(self, text, size, max_width):
        lines, current = [], ""
        for word in str(text).split(" "):
            trial = (current + " " + word).strip()
            if not current or self.measure(trial, size) <= max_width:
                current = trial
                continue
            lines.append(current)
            current = word
            # 공백 없는 긴 덩어리는 글자 단위로 자른다
            while self.measure(current, size) > max_width:
                cut = max(1, int(len(current) * max_width / max(self.measure(current, size), 1)))
                lines.append(current[:cut])
                current = current[cut:]
        if current:
            lines.append(current)
        return "\n".join(lines) or str(text)

    def wrap_title(self, text, size, max_width):
        """작가가 넣은 줄바꿈은 유지하고, 넘치는 줄만 접는다."""
        return "\n".join(self.wrap(line, size, max_width) for line in str(text).split("\n"))

    def text(self, x, y, content, size, weight, color=None, family=None, anchor="start", tracking=None, leading=1.18):
        color = color or self.colors["text"]
        family = family or self.f_sans
        # 라틴 전용 서체에 한글이 오면 Figma에서 글자가 깨진다 → 한글 서체로 교체
        if re.search(r"[가-힣]", str(content)) and family in (self.f_display, self.f_mono):
            family = self.f_korean
        tracking = self.tracking if tracking is None else tracking
        lines = str(content).split("\n")
        head = (
            f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" font-weight="{weight}" '
            f'fill="{color}" text-anchor="{anchor}" letter-spacing="{tracking}">'
        )
        if len(lines) == 1:
            return head + esc(lines[0]) + "</text>"
        dy = round(size * leading, 2)
        spans = [f'<tspan x="{x}" dy="{0 if i == 0 else dy}">{esc(line)}</tspan>' for i, line in enumerate(lines)]
        return head + "".join(spans) + "</text>"

    def card(self, x, y, w, h, fill=None):
        fill = fill or self.colors["surface"]
        parts = []
        if self.shadow == "crisp":
            parts.append(f'<rect x="{x + 6}" y="{y + 6}" width="{w}" height="{h}" rx="{self.radius}" fill="{self.colors["border"]}"/>')
        parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{self.radius}" fill="{fill}" '
            f'stroke="{self.colors["border"]}" stroke-width="{self.border_w}"/>'
        )
        return "".join(parts)

    # --- blocks ------------------------------------------------------------
    def header(self, block, W):
        rule_w = 1 if self.border_w <= 2 else self.border_w
        if self.bp == "mobile":
            m = self.M
            return (
                f'<g id="header">{self.text(m, 44, self.case(block["brand"]), 15, 700, family=self.f_display)}'
                f'<line x1="0" y1="70" x2="{W}" y2="70" stroke="{self.colors["border"]}" stroke-width="1"/></g>'
            )
        parts = [self.text(56, 52, self.case(block["brand"]), 20, 700, family=self.f_display)]
        x = W - 56
        for label in reversed(block.get("nav", [])):
            parts.append(self.text(x, 52, self.case(label), 15, 500, self.colors["text-muted"], anchor="end"))
            x -= 96
        if self.style.get("header") == "rule":
            parts.append(f'<line x1="0" y1="88" x2="{W}" y2="88" stroke="{self.colors["border"]}" stroke-width="{rule_w}"/>')
        return f'<g id="header">{"".join(parts)}</g>'

    def header_height(self):
        """헤더는 페이지 최상단 고정 좌표를 쓴다. 아래 기준선을 돌려준다."""
        return 70 if self.bp == "mobile" else 88

    def footer_height(self):
        return 58 if self.bp == "mobile" else 46

    def render_block(self, kind, block, W, top):
        """블록 하나를 `top`에서 그리고 (svg, 내용 높이)를 돌려준다.

        반환하는 높이는 `top`부터 자기 내용이 끝나는 지점까지다. 블록 사이
        여백은 호출부가 BLOCK_GAP으로 더한다 — 블록이 여백을 직접 만들지 않는다.
        """
        renderers = {
            "hero": self.hero,
            "stats": self.stats_mobile if self.bp == "mobile" else self.stats,
            "features": self.features_mobile if self.bp == "mobile" else self.features,
            "logos": self.logos_mobile if self.bp == "mobile" else self.logos,
            "quote": self.quote,
            "faq": self.faq,
            "table": self.table_mobile if self.bp == "mobile" else self.table,
            "pricing": self.pricing_mobile if self.bp == "mobile" else self.pricing,
            "gallery": self.gallery,
            "cta": self.cta_band_mobile if self.bp == "mobile" else self.cta_band,
        }
        if kind not in renderers:
            raise SystemExit(f"unknown block: {kind}")
        return renderers[kind](block, W, top)

    def hero_mobile(self, block, W, y0):
        c = self.colors
        s = self.scale * self.K
        m = self.M
        big = self.bp == "tablet"
        size = (54 if big else 40) * s
        title = self.wrap_title(self.case(block["title"]), size, W - 2 * m)
        lines = title.count("\n") + 1
        title_h = size * 1.16 * lines
        parts = [
            self.text(m, y0 + 24, self.case(block["eyebrow"]), 10, 600, c["accent"], family=self.f_mono, tracking=2),
            self.text(m, y0 + 24 + size, title, size, 700, family=self.f_display, leading=1.16),
        ]
        body_y = y0 + 24 + 24 + title_h + 16
        parts.append(self.text(m, body_y, self.case(block["body"]), 14 * s, 400, c["text-secondary"], leading=1.6))
        illo_y = body_y + 34
        if block.get("illustration"):
            aspect = 0.58 if big else 0.72
            parts.append(self.illustration(block["illustration"], m, illo_y, W - 2 * m, (W - 2 * m) * aspect))
            by = illo_y + (W - 2 * m) * aspect + 28
        else:
            by = body_y + 34
        bw, bh = W - 2 * m, 52
        parts.append(
            f'<g id="cta">{self.card(m, by, bw, bh, c["accent"])}'
            + self.text(m + 20, by + 34, self.case(block["cta"]), 15, 700, c["accent-ink"])
            + self.icon(block["ctaIcon"], m + bw - 40, by + 16, 18, c["accent-ink"])
            + "</g>"
        )
        parts.append(self.text(m, by + bh + 22, self.case(block.get("note", "")), 11, 400, c["text-muted"]))
        return f'<g id="hero">{"".join(parts)}</g>', by + bh + 26 - y0

    # --- 이미지 중심 히어로 ------------------------------------------------
    # 세 모드 모두 배경 이미지와 텍스트 사이에 스크림/카드 면을 둔다. 텍스트는
    # 그 면 위에 놓이므로 대비는 토큰 쌍(background↔text)으로 보장된다.

    @staticmethod
    def _rgba(value, alpha):
        raw = value.lstrip("#")
        if len(raw) == 3:
            raw = "".join(ch * 2 for ch in raw)
        r, g, b = (int(raw[i : i + 2], 16) for i in (0, 2, 4))
        return f"rgba({r},{g},{b},{max(0.0, min(1.0, alpha)):.3f})"

    #: 하단 스크림 — 이미지 위 텍스트 블록을 받치는 기본 페이드.
    SCRIM_BOTTOM_STOPS = ((0.0, 0.0), (0.45, 0.12), (0.72, 0.58), (1.0, 0.94))
    #: 상단 스크림 — eyebrow·헤드라인이 놓이는 영역을 실제로 덮는다. 하단 페이드만
    #: 있으면 밝은 사진 상단에서 라이트/악센트 eyebrow가 사라진다(2단계 파일럿 결함).
    #: 사각형 위쪽(offset 0)을 짙게 두고 아래로 갈수록 투명해진다. 라이트 팔레트
    #: 악센트(#9e5a03)도 검은 사진 픽셀 위에서 4.5:1을 넘도록 평탄 구간을 0.96로 둔다.
    SCRIM_TOP_STOPS = ((0.0, 0.96), (0.55, 0.96), (0.78, 0.42), (0.92, 0.10), (1.0, 0.0))

    def _gradient_def(self, ident, color, direction="bottom", stops=None):
        """direction 방향으로 짙어지는 선형 그라디언트. `stops`는 (offset, alpha).

        `offset`은 스크림 사각형의 위→아래 기준이다. `top`은 위쪽(offset 0)이
        가장 짙고 아래로 갈수록 투명해지는 상단 스크림이다.
        """
        if direction == "bottom":
            coords = 'x1="0" y1="0" x2="0" y2="1"'
        elif direction == "top":
            coords = 'x1="0" y1="0" x2="0" y2="1"'
        elif direction == "right":
            coords = 'x1="0" y1="0" x2="1" y2="0"'
        else:
            coords = 'x1="1" y1="0" x2="0" y2="0"'
        stops = stops or self.SCRIM_BOTTOM_STOPS
        inner = "".join(f'<stop offset="{offset}" stop-color="{self._rgba(color, alpha)}"/>' for offset, alpha in stops)
        return f'<defs><linearGradient id="{ident}" {coords}>{inner}</linearGradient></defs>'

    def hero_center(self, block, W, y0):
        """중앙 정렬 히어로 + 도판. 예전 center 분기는 도판을 조용히 버렸다."""
        c = self.colors
        s = self.scale
        cx = W / 2
        m = self.M
        art_w = min(W - 2 * m, 1000)
        art_h = art_w * 0.5
        text_max = min(W - 2 * m, 900)
        size = 74 * s
        title = self.wrap_title(self.case(block["title"]), size, text_max)
        lines = title.count("\n") + 1
        title_y = y0 + 150
        body_y = title_y + (lines - 1) * size * 1.12 + 56
        body = self.wrap(self.case(block["body"]), 18 * s, text_max)
        body_lines = body.count("\n") + 1
        bw, bh = 244, 60
        bx = cx - bw / 2
        by = body_y + (body_lines - 1) * 18 * s * 1.55 + 52
        art_y = by + bh + 52
        parts = [
            self.text(cx, y0 + 70, self.case(block["eyebrow"]), 12, 600, c["accent"], family=self.f_mono, anchor="middle", tracking=4),
            self.text(cx, title_y, title, size, 700, family=self.f_display, anchor="middle", leading=1.12),
            self.text(cx, body_y, body, 18 * s, 400, c["text-secondary"], anchor="middle", leading=1.55),
            f'<g id="cta">{self.card(bx, by, bw, bh, c["accent"])}'
            + self.text(cx, by + 39, self.case(block["cta"]), 16, 700, c["accent-ink"], anchor="middle")
            + "</g>",
            self.illustration(block["illustration"], cx - art_w / 2, art_y, art_w, art_h),
        ]
        note_y = art_y + art_h + 26
        if block.get("note"):
            parts.append(self.text(cx, note_y, self.case(block["note"]), 12, 400, c["text-muted"], anchor="middle"))
        bottom = note_y + 6
        return f'<g id="hero">{"".join(parts)}</g>', bottom - y0

    def hero_full_bleed_scrim(self, block, W, y0):
        """풀블리드 배경 이미지 + 방향성 스크림 + 하단 타이포/CTA.

        헤드라인이 한 줄이든 여러 줄이든 겹치지 않도록 **실제 줄 수**로 세로
        상자를 계산한다. 예전에는 `title_baseline`을 첫 줄 baseline으로 쓰면서
        줄 수만큼 위로 밀어, 두 줄 한국어 헤드라인의 둘째 줄이 부제와 겹쳤다
        (2단계 파일럿 `full-bleed-scrim` 결함). 이제는 하단 CTA에서 위로
        쌓아 올려 제목/부제/CTA 사이 간격을 고정하고, 내용이 640px를 넘으면
        히어로가 그만큼 자란다.
        """
        c = self.colors
        s = self.scale
        m = 56
        size = 68 * s
        title_lead = 1.12
        body_size = 18 * s
        body_lead = 1.55
        text_max = min(W - 2 * m, 820)
        title = self.wrap_title(self.case(block["title"]), size, text_max)
        lines = title.count("\n") + 1
        body = self.wrap(self.case(block["body"]), body_size, text_max)
        body_lines = body.count("\n") + 1
        bw, bh = 232, 58
        bottom_pad = 96
        gap_cta_body = 36
        gap_body_title = 40
        gap_eyebrow = 26
        min_top_pad = 64

        def layout(hero_h):
            by = y0 + hero_h - bottom_pad - bh
            body_last = by - gap_cta_body - body_size * 0.24
            body_first = body_last - (body_lines - 1) * body_size * body_lead
            body_top = body_first - body_size * 0.8
            title_last = body_top - gap_body_title
            title_first = title_last - (lines - 1) * size * title_lead
            title_top = title_first - size * 0.8
            eyebrow = title_top - gap_eyebrow
            return {
                "by": by,
                "body_first": body_first,
                "body_top": body_top,
                "title_first": title_first,
                "title_top": title_top,
                "title_bottom": title_last + size * 0.24,
                "eyebrow": eyebrow,
            }

        hero_h = 640
        pos = layout(hero_h)
        # 상단 여백이 모자라면 히어로를 그만큼 키운다(하단 기준 앵커 유지).
        deficit = (y0 + min_top_pad) - pos["eyebrow"]
        if deficit > 0:
            hero_h += int(deficit) + 1
            pos = layout(hero_h)

        # 상단 스크림: eyebrow + 헤드라인 상자를 실제로 덮는다. 하단 페이드만
        # 있으면 밝은 사진 상단에서 라이트/악센트 eyebrow가 사라진다.
        top_h = max(140, min(hero_h * 0.72, pos["title_bottom"] + 32 - y0))
        top_grad = f"scrim-top-{self._clip_seq}"
        bot_grad = f"scrim-grad-{self._clip_seq}"
        self._clip_seq += 1
        parts = [
            self._gradient_def(top_grad, c["background"], "top", stops=self.SCRIM_TOP_STOPS),
            self._gradient_def(bot_grad, c["background"], "bottom", stops=self.SCRIM_BOTTOM_STOPS),
            self.illustration_bare(block["illustration"], 0, y0, W, hero_h),
            # 하단 페이드(위→아래 짙어짐): 부제·CTA 구간을 받친다. 히어로 전체를 덮는다.
            f'<rect id="scrim" x="0" y="{y0}" width="{W}" height="{hero_h}" fill="url(#{bot_grad})"/>',
            # 상단 스크림: eyebrow·헤드라인 구간에 겹쳐 밝은 사진 상단에서도 대비를 지킨다.
            f'<rect id="scrim-top" x="0" y="{y0}" width="{W}" height="{top_h:.1f}" fill="url(#{top_grad})"/>',
            self.text(
                m,
                pos["eyebrow"],
                self.case(block["eyebrow"]),
                12,
                600,
                c["accent"],
                family=self.f_mono,
                tracking=3.2,
            ),
            self.text(m, pos["title_first"], title, size, 700, c["text"], family=self.f_display, leading=title_lead),
            self.text(m, pos["body_first"], body, body_size, 400, c["text-secondary"], leading=body_lead),
            f'<g id="cta">{self.card(m, pos["by"], bw, bh, c["accent"])}'
            + self.text(m + 28, pos["by"] + 37, self.case(block["cta"]), 16, 700, c["accent-ink"])
            + self.icon(block["ctaIcon"], m + bw - 44, pos["by"] + 20, 18, c["accent-ink"])
            + "</g>",
        ]
        if block.get("note"):
            parts.append(self.text(m + bw + 24, pos["by"] + 37, self.case(block["note"]), 13, 400, c["text-muted"]))
        return f'<g id="hero">{"".join(parts)}</g>', hero_h

    def hero_editorial_overlap(self, block, W, y0):
        """비대칭 대형 이미지(약 64%) + 좌측 표면 카드가 겹치는 편집 레이아웃."""
        c = self.colors
        s = self.scale
        hero_h = 600
        img_w = W * 0.64
        img_x = W - img_w - 56
        img_y = y0 + 10
        img_h = hero_h - 20
        card_w = min(W * 0.46, 620)
        card_x = 56
        card_h = 420
        card_y = y0 + (hero_h - card_h) / 2
        pad = 44
        size = 60 * s
        inner_w = card_w - pad * 2
        title = self.wrap_title(self.case(block["title"]), size, inner_w)
        lines = title.count("\n") + 1
        title_y = card_y + 128
        body = self.wrap(self.case(block["body"]), 16 * s, inner_w)
        body_y = title_y + (lines - 1) * size * 1.12 + 44
        bw, bh = 220, 56
        by = card_y + card_h - 40 - bh
        parts = [
            self.illustration(block["illustration"], img_x, img_y, img_w, img_h),
            (
                f'<rect id="hero-card" x="{card_x}" y="{card_y}" width="{card_w}" height="{card_h}" '
                f'rx="{self.radius}" fill="{c["surface"]}" stroke="{c["border"]}" stroke-width="{self.border_w}"/>'
            ),
            self.text(card_x + pad, card_y + 66, self.case(block["eyebrow"]), 12, 600, c["accent"], family=self.f_mono, tracking=3),
            self.text(card_x + pad, title_y, title, size, 700, c["text"], family=self.f_display, leading=1.12),
            self.text(card_x + pad, body_y, body, 16 * s, 400, c["text-secondary"], leading=1.5),
            f'<g id="cta">{self.card(card_x + pad, by, bw, bh, c["accent"])}'
            + self.text(card_x + pad + 28, by + 36, self.case(block["cta"]), 16, 700, c["accent-ink"])
            + self.icon(block["ctaIcon"], card_x + pad + bw - 44, by + 19, 18, c["accent-ink"])
            + "</g>",
        ]
        if block.get("note"):
            parts.append(self.text(card_x + pad, by + bh + 24, self.case(block["note"]), 11, 400, c["text-muted"]))
        return f'<g id="hero">{"".join(parts)}</g>', hero_h

    def hero_split_framed(self, block, W, y0):
        """편집형 58:42 분할 — 오른쪽 이미지에 헤어라인 프레임과 캡션."""
        c = self.colors
        s = self.scale
        hero_h = 520
        gap = 56
        text_w = (W - 112 - gap) * 0.58
        img_w = (W - 112 - gap) - text_w
        img_x = 56 + text_w + gap
        img_y = y0 + 8
        img_h = hero_h - 46
        size = 60 * s
        title = self.wrap_title(self.case(block["title"]), size, text_w)
        lines = title.count("\n") + 1
        title_y = y0 + 132
        body = self.wrap(self.case(block["body"]), 17 * s, text_w)
        body_lines = body.count("\n") + 1
        body_y = title_y + (lines - 1) * size * 1.12 + 44
        bw, bh = 220, 56
        by = body_y + (body_lines - 1) * 17 * s * 1.5 + 44
        parts = [
            self.text(56, y0 + 44, self.case(block["eyebrow"]), 12, 600, c["accent"], family=self.f_mono, tracking=3),
            self.text(56, title_y, title, size, 700, family=self.f_display, leading=1.12),
            self.text(56, body_y, body, 17 * s, 400, c["text-secondary"], leading=1.5),
            f'<g id="cta">{self.card(56, by, bw, bh, c["accent"])}'
            + self.text(56 + 28, by + 36, self.case(block["cta"]), 16, 700, c["accent-ink"])
            + self.icon(block["ctaIcon"], 56 + bw - 44, by + 19, 18, c["accent-ink"])
            + "</g>",
            self.illustration(block["illustration"], img_x, img_y, img_w, img_h),
            # 헤어라인 프레임 — 이미지 바로 바깥을 1px로 두른다.
            (
                f'<rect x="{img_x - 10}" y="{img_y - 10}" width="{img_w + 20}" height="{img_h + 20}" '
                f'fill="none" stroke="{c["border"]}" stroke-width="1"/>'
            ),
            self.text(
                img_x,
                img_y + img_h + 32,
                self.case(block.get("note") or block.get("eyebrow") or ""),
                11,
                400,
                c["text-muted"],
                family=self.f_mono,
                tracking=1.2,
            ),
        ]
        return f'<g id="hero">{"".join(parts)}</g>', hero_h

    def hero_gallery_pedestal(self, block, W, y0):
        """갤러리 페디스털 — 넉넉한 밝은 여백 + 비대칭으로 놓인 고대비 다크 초점 블록.

        미술관 벽처럼 배경은 조용히 비우고, 도판은 오른쪽(58~72%)으로 밀어
        '페디스털' 위에 올린다. 초점 블록은 배경과 WCAG 4:1 이상 대비하는 어두운
        사각 면이라, 감사기가 `gallery-pedestal` 아키타입으로 식별한다.
        """
        c = self.colors
        s = self.scale
        hero_h = 620
        m = 96
        # 초점 블록(도판)은 오른쪽으로 비대칭 배치. 폭은 캔버스의 44%.
        img_w = W * 0.44
        img_x = W * 0.52
        img_y = y0 + 60
        img_h = 440
        text_w = min(W * 0.38, 460)
        size = 56 * s
        title = self.wrap_title(self.case(block["title"]), size, text_w)
        lines = title.count("\n") + 1
        title_y = y0 + 196
        body = self.wrap(self.case(block["body"]), 16 * s, text_w)
        body_y = title_y + (lines - 1) * size * 1.12 + 44
        bw, bh = 214, 54
        by = body_y + (body.count("\n")) * 16 * s * 1.5 + 40
        # 페디스털: 도판을 받치는 얇은 받침. 배경과 다른 톤의 넓은 면.
        pedestal_y = img_y + img_h
        parts = [
            self.text(m, y0 + 120, self.case(block["eyebrow"]), 12, 600, c["accent"], family=self.f_mono, tracking=3.4),
            self.text(m, title_y, title, size, 700, family=self.f_display, leading=1.12),
            self.text(m, body_y, body, 16 * s, 400, c["text-secondary"], leading=1.5),
            f'<g id="cta">{self.card(m, by, bw, bh, c["accent"])}'
            + self.text(m + 26, by + 35, self.case(block["cta"]), 15, 700, c["accent-ink"])
            + self.icon(block["ctaIcon"], m + bw - 44, by + 18, 18, c["accent-ink"])
            + "</g>",
            # 고대비 초점 블록: 도판 뒤의 어두운 매트. 배경과 4:1 이상 대비.
            f'<rect id="pedestal-matt" x="{img_x - 28}" y="{img_y - 28}" width="{img_w + 56}" height="{img_h + 56}" fill="{c["text"]}"/>',
            self.illustration(block["illustration"], img_x, img_y, img_w, img_h),
            # 받침 선 — 매트 아래로 이어지는 가는 페디스털.
            f'<rect x="{img_x}" y="{pedestal_y + 28}" width="{img_w}" height="6" fill="{c["accent"]}"/>',
        ]
        if block.get("note"):
            parts.append(self.text(img_x, pedestal_y + 64, self.case(block["note"]), 11, 400, c["text-muted"], family=self.f_mono, tracking=1.2))
        return f'<g id="hero">{"".join(parts)}</g>', hero_h

    def _bento_geometry(self, W):
        """벤토 그리드 기하 — `prepare_consumed`와 `hero_modular_bento`가 공유한다."""
        m = 56
        gap = 20
        hero_h = 640
        total_w = W - 2 * m
        col_l = total_w * 0.56
        col_r = total_w - col_l - gap
        row_top_h = 360
        row_bot_h = hero_h - row_top_h - gap - 20
        bot_left_w = col_l * 0.46
        w4 = col_r + col_l * 0.54 - gap
        return {
            "m": m,
            "gap": gap,
            "hero_h": hero_h,
            "col_l": col_l,
            "col_r": col_r,
            "row_top_h": row_top_h,
            "row_bot_h": row_bot_h,
            "bot_left_w": bot_left_w,
            "w4": w4,
        }

    def prepare_consumed(self, W):
        """페이지 루프 전에 벤토 밴드가 흡수할 섹션을 미리 계산한다.

        레시피에서 hero가 stats/quote보다 뒤에 와도 소비 판정이 흔들리지 않도록,
        렌더 순서와 무관하게 한 번 계산해 둔다. 결과는 `_bento_ctx`에 두고
        `hero_modular_bento`가 재사용한다.
        """
        if self.hero_layout != "modular-bento":
            return None
        if self.bp != "desktop":
            # 벤토 밴드는 데스크톱 전용이다. 모바일/태블릿은 hero_mobile을 쓰므로
            # 아무 섹션도 흡수하지 않는다(흡수하면 본문이 사라진다).
            return None
        hero = next((b for b in (getattr(self, "recipe", None) or {}).get("blocks", []) if b.get("type") == "hero"), None)
        if not hero or not hero.get("illustration"):
            return None
        geo = self._bento_geometry(W)
        self._bento_ctx = self._bento_slots(
            hero,
            callout_width=geo["w4"] * 0.40,
            callout_height=geo["row_bot_h"] - 96,
        )
        return self._bento_ctx

    def hero_modular_bento(self, block, W, y0):
        """모듈러 벤토 — 비대칭 멀티셀 카드 그리드. 한 셀은 도판, 나머지는 정보.

        2열 × 2행(불규칙 높이) 그리드로 캔버스를 분할한다. 히어로 안에 60px 이상
        사각 셀이 4개 이상 생기므로 감사기가 `modular-bento`로 식별한다.

        하단 두 셀은 상단 셀의 eyebrow/부제를 그대로 되풀이하지 않는다(2단계
        파일럿 결함: 거대한 빈 상자에 작은 중복 텍스트). 대신 레시피의 구조화된
        내용 — stats의 핵심 수치, features의 하이라이트, quote의 편집 콜아웃 —
        을 슬롯으로 채워 두 셀이 서로 다른 정보를 담는다.
        """
        c = self.colors
        s = self.scale
        geo = self._bento_geometry(W)
        m = geo["m"]
        gap = geo["gap"]
        hero_h = geo["hero_h"]
        col_l = geo["col_l"]
        col_r = geo["col_r"]
        x_l = m
        x_r = m + col_l + gap
        row_top = y0 + 20
        row_top_h = geo["row_top_h"]
        row_bot_y = row_top + row_top_h + gap
        row_bot_h = geo["row_bot_h"]
        size = 52 * s
        # 큰 셀: 제목 + 도판(텍스트 카드)
        title = self.wrap_title(self.case(block["title"]), size, col_l - 72)
        lines = title.count("\n") + 1
        body = self.wrap(self.case(block["body"]), 15 * s, col_l - 72)
        cell_style = f'rx="{self.radius}" stroke="{c["border"]}" stroke-width="{self.border_w}"'
        bot_left_w = geo["bot_left_w"]
        x4 = x_l + bot_left_w + gap
        w4 = geo["w4"]
        ctx = getattr(self, "_bento_ctx", None) or self._bento_slots(block, callout_width=w4 * 0.40, callout_height=row_bot_h - 96)
        parts = [
            # 셀1: 큰 텍스트 카드(좌상, 56%×360)
            f'<rect id="bento-cell-1" x="{x_l}" y="{row_top}" width="{col_l}" height="{row_top_h}" fill="{c["background"]}" {cell_style}/>',
            self.text(x_l + 32, row_top + 52, self.case(block["eyebrow"]), 11, 600, c["accent"], family=self.f_mono, tracking=3),
            self.text(x_l + 32, row_top + 52 + size, title, size, 700, family=self.f_display, leading=1.1),
            self.text(
                x_l + 32,
                row_top + 52 + size + (lines - 1) * size * 1.1 + 40,
                body,
                15 * s,
                400,
                c["text-secondary"],
                leading=1.5,
            ),
            f'<g id="cta">{self.card(x_l + 32, row_top + row_top_h - 82, 200, 50, c["accent"])}'
            + self.text(x_l + 32 + 24, row_top + row_top_h - 52, self.case(block["cta"]), 14, 700, c["accent-ink"])
            + self.icon(block["ctaIcon"], x_l + 32 + 200 - 40, row_top + row_top_h - 66, 18, c["accent-ink"])
            + "</g>",
            # 셀2: 도판 카드(우상, 44%×360)
            f'<rect id="bento-cell-2" x="{x_r}" y="{row_top}" width="{col_r}" height="{row_top_h}" fill="{c["surface"]}" {cell_style}/>',
            self.illustration(block["illustration"], x_r + 16, row_top + 16, col_r - 32, row_top_h - 32),
            # 셀3: 핵심 수치 카드(좌하) — stats의 값/라벨. 얇은 강조 바.
            f'<rect id="bento-cell-3" x="{x_l}" y="{row_bot_y}" width="{bot_left_w}" height="{row_bot_h}" fill="{c["surface"]}" {cell_style}/>',
            f'<rect x="{x_l}" y="{row_bot_y}" width="{self.border_w * 2}" height="{row_bot_h}" fill="{c["accent"]}"/>',
        ]
        parts += self._bento_metrics_cell(ctx, x_l, row_bot_y, bot_left_w, row_bot_h)
        # 셀4: 하이라이트 + 편집 콜아웃 카드(우하)
        parts.append(f'<rect id="bento-cell-4" x="{x4}" y="{row_bot_y}" width="{w4}" height="{row_bot_h}" fill="{c["background"]}" {cell_style}/>')
        parts += self._bento_highlights_cell(ctx, x4, row_bot_y, w4, row_bot_h)
        return f'<g id="hero">{"".join(parts)}</g>', hero_h

    def _bento_slots(self, block, *, callout_width=None, callout_height=None):
        """벤토 하단 셀에 넣을 구조화 슬롯 — eyebrow/부제의 반복을 배제한다.

        레시피의 stats(수치)·features(하이라이트)·quote(콜아웃)·header nav(태그)를
        모으고, 상단 셀이 이미 보여준 eyebrow/제목과 같은 문자열은 버린다.

        슬롯에 실제로 넣은 섹션은 `self.consumed`에 기록해, 페이지 루프가
        같은 섹션을 아래 본문에서 한 번 더 그리지 않게 한다(HOSTANDARD §5b:
        stats·quote가 벤토 밴드와 하단 본문에 두 번 나오던 결함). 순서는
        보장하지 않는다 — `quote`가 `stats`보다 앞서도 서로 독립이다.
        """
        metrics, highlights, tags, callout = [], [], [], ""

        def normalize(value):
            return " ".join(str(value or "").split()).casefold()

        forbidden = {normalize(block.get("eyebrow"))}
        forbidden |= {normalize(line) for line in str(block.get("title", "")).split("\n")}
        forbidden.discard("")

        def keep(value):
            text = " ".join(str(value or "").split())
            return text if text and normalize(text) not in forbidden else ""

        for candidate in self._bento_siblings():
            kind = candidate.get("type")
            if kind == "stats" and not metrics:
                picked = []
                for item in candidate.get("items", []):
                    value = keep(item.get("value"))
                    if value and len(picked) < BENTO_METRIC_MAX:
                        picked.append({"value": value, "label": keep(item.get("label"))})
                # 본문 stats 렌더러도 3개까지만 그리므로, 벤토가 앞 3개를 담으면
                # 같은 값을 두 번 그리지 않는다(4개 이상이어도 본문은 3개만 보인다).
                if picked:
                    metrics = picked
                    self._consume(candidate)
            elif kind == "features" and not highlights:
                # features는 제목만 미리보기로 보여 주고 본문 섹션은 그대로 둔다.
                highlights = [name for name in (keep(item.get("title")) for item in candidate.get("items", [])) if name][:3]
            elif kind == "header" and not tags:
                tags = [t for t in (keep(name) for name in candidate.get("nav", [])) if t][:4]
            elif kind == "quote" and not callout:
                text = keep(candidate.get("text"))
                # 콜아웃 칸에 다 들어가는 인용만 흡수한다. 넘치면 벤토에 넣지 않고
                # 본문 quote를 그대로 남긴다(잘린 인용도, 두 번 그린 인용도 결함).
                if text and self._callout_fits(text, callout_width, callout_height):
                    callout = text
                    self._consume(candidate)

        # 레시피에 형제 블록이 없을 때: 히어로 블록 자체의 선택 슬롯으로 폴백.
        if not metrics:
            for item in block.get("metrics") or []:
                if isinstance(item, dict):
                    value, label = keep(item.get("value")), keep(item.get("label"))
                else:
                    value, label = keep(item), ""
                if value and len(metrics) < 2:
                    metrics.append({"value": value, "label": label})
        if not highlights:
            for name in block.get("highlights") or []:
                text = keep(name)
                if text and len(highlights) < 3:
                    highlights.append(text)
        if not tags:
            tags = [t for t in (keep(name) for name in block.get("tags") or []) if t][:4]
        if not callout:
            callout = keep(block.get("callout"))
        return {"metrics": metrics, "highlights": highlights, "tags": tags, "callout": callout}

    def _bento_siblings(self):
        """벤토 밴드가 슬롯을 읽을 형제 블록 — 타입별 첫 항목만.

        레시피 순서와 무관하게 stats·features·quote·header의 **첫** 블록을
        고른다. `import_content.py`가 카드 타입이 아닌 섹션의 중복을 이미
        막으므로 첫 항목이 유일하다.
        """
        recipe = getattr(self, "recipe", None) or {}
        picked, seen = [], set()
        for candidate in recipe.get("blocks", []):
            kind = candidate.get("type")
            if kind in ("stats", "features", "quote", "header") and kind not in seen:
                seen.add(kind)
                picked.append(candidate)
        return picked

    def _consume(self, block):
        """벤토 밴드가 흡수한 섹션을 기록한다(페이지 루프가 건너뛴다)."""
        if block.get("type") in ("stats", "features", "quote"):
            self.consumed.add(block.get("type"))

    def _callout_fits(self, text, width, height):
        """콜아웃이 벤토 셀 안에 다 들어가는지 근사로 본다.

        넘치면 잘라 그리지 않고 본문 quote로 남긴다(잘린 인용은 결함이다).
        """
        if not width or not height:
            return True
        wrapped = self.wrap(self.case(text), 19, width)
        lines = wrapped.count("\n") + 1
        return lines * 19 * 1.4 <= height

    def _bento_metrics_cell(self, ctx, x, y, w, h):
        """좌하 셀 — 핵심 수치(stats 항목 전부, 최대 3개). 없으면 태그를 세로로 쌓는다."""
        c = self.colors
        parts = []
        metrics = ctx["metrics"]
        if metrics:
            if len(metrics) <= 2:
                rows = [(68, 38, 100, 11), (168, 26, 190, 11)][: len(metrics)]
            else:
                # 3개는 큰 수치를 줄이고 행 간격을 균등하게 좁힌다(셀 240px).
                rows = [(56, 30, 74, 10), (124, 30, 142, 10), (192, 30, 210, 10)]
            for index, metric in enumerate(metrics[: len(rows)]):
                value_y, value_size, label_y, label_size = rows[index]
                parts.append(
                    self.text(
                        x + 28,
                        y + value_y,
                        metric["value"],
                        value_size,
                        700,
                        c["text"],
                        family=self.f_display,
                    )
                )
                if metric["label"]:
                    parts.append(
                        self.text(
                            x + 28,
                            y + label_y,
                            metric["label"],
                            label_size,
                            500,
                            c["text-muted"],
                            family=self.f_mono,
                            tracking=1.2,
                        )
                    )
            return parts

        if ctx["tags"]:
            parts.append(f'<rect x="{x + 28}" y="{y + 40}" width="28" height="3" fill="{c["accent"]}"/>')
            tag_y = y + 72
            for tag in ctx["tags"][:4]:
                parts.append(self.text(x + 28, tag_y, tag, 13, 600, c["text-secondary"], family=self.f_sans))
                tag_y += 30
            return parts

        # 수치도 태그도 없을 때: 하이라이트 제목을 짧게 이어 붙인다(중복 금지).
        item_y = y + 64
        for name in ctx["highlights"][:2]:
            parts.append(self.text(x + 28, item_y, name, 16, 700, c["text"], family=self.f_display))
            item_y += 28
        return parts

    def _bento_highlights_cell(self, ctx, x, y, w, h):
        """우하 셀 — 하이라이트 목록 + 편집 콜아웃. 두 슬롯이 서로 다른 정보를 담는다."""
        c = self.colors
        parts = []
        highlights = ctx["highlights"]
        callout = ctx["callout"]
        has_side = bool(callout)
        list_w = w * (0.50 if has_side else 0.84)
        if highlights:
            start_y = y + 62 if len(highlights) <= 2 else y + 54
            step = 50 if len(highlights) <= 2 else 42
            for index, name in enumerate(highlights[:3]):
                base = start_y + index * step
                parts.append(
                    self.text(
                        x + 28,
                        base,
                        f"{index + 1:02d}",
                        11,
                        600,
                        c["accent"],
                        family=self.f_mono,
                        tracking=1.4,
                    )
                )
                wrapped = self.wrap(self.case(name), 16 if len(highlights) <= 2 else 15, list_w - 52)
                parts.append(
                    self.text(
                        x + 64,
                        base,
                        wrapped,
                        16 if len(highlights) <= 2 else 15,
                        700,
                        c["text"],
                        family=self.f_display,
                        leading=1.25,
                    )
                )
        elif ctx["tags"]:
            parts.append(self.text(x + 28, y + 64, " · ".join(ctx["tags"]), 14, 600, c["text-secondary"], family=self.f_sans))

        if has_side:
            col_x = x + w * 0.56
            parts.append(f'<rect x="{col_x}" y="{y + 40}" width="36" height="3" fill="{c["accent"]}"/>')
            parts.append(
                self.text(
                    col_x,
                    y + 80,
                    self.wrap(self.case(callout), 19, w * 0.40),
                    19,
                    500,
                    c["text-secondary"],
                    family=self.f_display,
                    leading=1.4,
                )
            )
        return parts

    def hero_asymmetric_split(self, block, W, y0):
        """비대칭 4:6 분할 — 텍스트 40% / 도판 60%. 50:50 split과 구분되는 구조.

        `hero_split_framed`(58:42 텍스트 우세)의 반대다. 도판이 더 크고, 텍스트
        기둥은 왼쪽 40%에 좁게 선다. 이미지 중심 편집 레이아웃의 기본형.
        """
        c = self.colors
        s = self.scale
        m = 56
        gap = 48
        hero_h = 560
        total = W - 2 * m
        text_w = total * 0.40
        img_w = total - text_w - gap
        img_x = m + text_w + gap
        img_y = y0 + 12
        img_h = hero_h - 24
        size = 58 * s
        title = self.wrap_title(self.case(block["title"]), size, text_w)
        lines = title.count("\n") + 1
        title_y = y0 + 128
        body = self.wrap(self.case(block["body"]), 16 * s, text_w)
        body_lines = body.count("\n") + 1
        body_y = title_y + (lines - 1) * size * 1.12 + 44
        bw, bh = 204, 54
        by = body_y + (body_lines - 1) * 16 * s * 1.5 + 42
        parts = [
            self.text(m, y0 + 48, self.case(block["eyebrow"]), 12, 600, c["accent"], family=self.f_mono, tracking=3),
            self.text(m, title_y, title, size, 700, family=self.f_display, leading=1.12),
            self.text(m, body_y, body, 16 * s, 400, c["text-secondary"], leading=1.5),
            f'<g id="cta">{self.card(m, by, bw, bh, c["accent"])}'
            + self.text(m + 26, by + 35, self.case(block["cta"]), 15, 700, c["accent-ink"])
            + self.icon(block["ctaIcon"], m + bw - 44, by + 18, 18, c["accent-ink"])
            + "</g>",
            self.illustration(block["illustration"], img_x, img_y, img_w, img_h),
        ]
        if block.get("note"):
            parts.append(self.text(m, by + bh + 26, self.case(block["note"]), 11, 400, c["text-muted"], family=self.f_mono, tracking=1.2))
        return f'<g id="hero">{"".join(parts)}</g>', hero_h

    def hero(self, block, W, y0):
        c = self.colors
        s = self.scale
        if self.bp in ("mobile", "tablet"):
            return self.hero_mobile(block, W, y0)
        if not block.get("illustration"):
            return self.hero_plain(block, W, y0)
        if self.hero_layout == "full-bleed-scrim":
            return self.hero_full_bleed_scrim(block, W, y0)
        if self.hero_layout == "editorial-overlap":
            return self.hero_editorial_overlap(block, W, y0)
        if self.hero_layout == "split-framed":
            return self.hero_split_framed(block, W, y0)
        if self.hero_layout == "gallery-pedestal":
            return self.hero_gallery_pedestal(block, W, y0)
        if self.hero_layout == "modular-bento":
            return self.hero_modular_bento(block, W, y0)
        if self.hero_layout == "asymmetric-split":
            return self.hero_asymmetric_split(block, W, y0)
        if self.hero_layout == "asymmetric":
            return self.hero_asymmetric(block, W, y0)
        if self.hero_layout == "poster":
            return self.hero_poster(block, W, y0)
        if self.hero_layout == "split-reverse":
            return self.hero_split_reverse(block, W, y0)
        if self.hero_layout == "center":
            return self.hero_center(block, W, y0)
        size = 64 * s
        lines = block["title"].count("\n") + 1
        title_h = size * 1.12 * lines
        body_y = y0 + 108 + (title_h - size) + 46
        parts = [
            self.text(56, y0 + 40, self.case(block["eyebrow"]), 12, 600, c["accent"], family=self.f_mono, tracking=2.6),
            self.text(56, y0 + 108, self.case(block["title"]), size, 700, family=self.f_display, leading=1.12),
            self.text(56, body_y, self.case(block["body"]), 18 * s, 400, c["text-secondary"]),
        ]
        btn_w, btn_h = 208, 56
        by = body_y + 46
        parts.append(
            f'<g id="cta">{self.card(56, by, btn_w, btn_h, c["accent"])}'
            + self.text(56 + 28, by + 36, self.case(block["cta"]), 16, 700, c["accent-ink"])
            + self.icon(block["ctaIcon"], 56 + btn_w - 46, by + 19, 18, c["accent-ink"])
            + "</g>"
        )
        parts.append(self.text(288, by + 36, self.case(block.get("note", "")), 13, 400, c["text-muted"]))
        parts.append(self.illustration(block["illustration"], W - 56 - 520, y0 + 30, 520, 380))
        return f'<g id="hero">{"".join(parts)}</g>', max(by + btn_h, y0 + 410) + 4 - y0

    def hero_split_reverse(self, block, W, y0):
        """글은 오른쪽, 그림은 왼쪽. split의 거울상."""
        c = self.colors
        s = self.scale
        col_w = 520
        tx = 56 + col_w + 40
        size = 64 * s
        lines = block["title"].count("\n") + 1
        title_h = size * 1.12 * lines
        body_y = y0 + 108 + (title_h - size) + 46
        parts = [
            self.text(tx, y0 + 40, self.case(block["eyebrow"]), 12, 600, c["accent"], family=self.f_mono, tracking=2.6),
            self.text(tx, y0 + 108, self.case(block["title"]), size, 700, family=self.f_display, leading=1.12),
            self.text(tx, body_y, self.case(block["body"]), 18 * s, 400, c["text-secondary"]),
        ]
        btn_w, btn_h = 208, 56
        by = body_y + 46
        parts.append(
            f'<g id="cta">{self.card(tx, by, btn_w, btn_h, c["accent"])}'
            + self.text(tx + 28, by + 36, self.case(block["cta"]), 16, 700, c["accent-ink"])
            + self.icon(block["ctaIcon"], tx + btn_w - 46, by + 19, 18, c["accent-ink"])
            + "</g>"
        )
        parts.append(self.text(tx + btn_w + 24, by + 36, self.case(block.get("note", "")), 13, 400, c["text-muted"]))
        parts.append(self.illustration(block["illustration"], 56, y0 + 30, 520, 380))
        return f'<g id="hero">{"".join(parts)}</g>', max(by + btn_h, y0 + 410) + 4 - y0

    def hero_plain(self, block, W, y0):
        c = self.colors
        s = self.scale
        m = self.M
        if self.hero_layout == "center":
            cx = W / 2
            size = 76 * s
            lines = block["title"].count("\n") + 1
            title_y = y0 + 196
            body_y = title_y + (lines - 1) * size * 1.12 + 60
            bw, bh = 232, 58
            by = body_y + 44
            parts = [
                '<g id="hero">',
                self.text(cx, y0 + 96, self.case(block.get("eyebrow", "")), 11, 600, c["accent"], family=self.f_mono, anchor="middle", tracking=3.2),
                self.text(cx, title_y, self.case(block["title"]), size, 700, family=self.f_display, anchor="middle", leading=1.12),
                self.text(cx, body_y, self.case(block["body"]), 17 * s, 400, c["text-secondary"], anchor="middle", leading=1.55),
                f'<g id="cta">{self.card(cx - bw / 2, by, bw, bh, c["accent"])}'
                + self.text(cx, by + 37, self.case(block["cta"]), 15, 700, c["accent-ink"], anchor="middle")
                + "</g>",
                self.text(cx, by + bh + 32, self.case(block.get("note", "")), 11, 400, c["text-muted"], anchor="middle"),
                "</g>",
            ]
            return "".join(parts), by + bh + 38 - y0
        size = 84 * s
        lines = block["title"].count("\n") + 1
        body_y = y0 + 140 + size + (lines - 1) * size * 1.12 + 40
        parts = [
            '<g id="hero">',
            self.text(m, y0 + 140, self.case(block.get("eyebrow", "")), 12, 600, c["accent"], family=self.f_mono, tracking=3.2),
            self.text(m, y0 + 140 + size, self.case(block["title"]), size, 700, family=self.f_display, leading=1.12),
            self.text(m, body_y, self.case(block["body"]), 18 * s, 400, c["text-secondary"], leading=1.5),
        ]
        bw, bh = 232, 58
        by = body_y + 46
        parts.append(
            f'<g id="cta">{self.card(m, by, bw, bh, c["accent"])}'
            + self.text(m + 26, by + 37, self.case(block["cta"]), 16, 700, c["accent-ink"])
            + self.icon(block["ctaIcon"], m + bw - 44, by + 20, 18, c["accent-ink"])
            + "</g>"
        )
        parts.append(self.text(m + bw + 24, by + 37, self.case(block.get("note", "")), 13, 400, c["text-muted"]))
        parts.append("</g>")
        return "".join(parts), by + bh + 4 - y0

    def hero_asymmetric(self, block, W, y0):
        c = self.colors
        s = self.scale
        size = 84 * s
        lines = block["title"].count("\n") + 1
        title_h = size * 1.12 * lines
        parts = [
            self.illustration(block["illustration"], W - 600, y0 - 20, 600, 470),
            self.text(56, y0 + 150, self.case(block["eyebrow"]), 12, 600, c["accent"], family=self.f_mono, tracking=3.2),
            self.text(56, y0 + 150 + size, self.case(block["title"]), size, 700, family=self.f_display, leading=1.12),
        ]
        body_y = y0 + 150 + size + title_h + 24
        parts.append(self.text(56, body_y, self.case(block["body"]), 17 * s, 400, c["text-secondary"]))
        by = body_y + 42
        bw, bh = 208, 56
        parts.append(
            f'<g id="cta">{self.card(56, by, bw, bh, c["accent"])}'
            + self.text(84, by + 36, self.case(block["cta"]), 16, 700, c["accent-ink"])
            + self.icon(block["ctaIcon"], 56 + bw - 46, by + 19, 18, c["accent-ink"])
            + "</g>"
        )
        parts.append(self.text(288, by + 36, self.case(block.get("note", "")), 13, 400, c["text-muted"]))
        return f'<g id="hero">{"".join(parts)}</g>', max(y0 + 450, by + bh + 4) - y0

    def hero_poster(self, block, W, y0):
        c = self.colors
        s = self.scale
        h = 600
        panel_w = 660
        size = 68 * s
        lines = block["title"].count("\n") + 1
        title_h = size * 1.06 * lines
        parts = [
            self.illustration(block["illustration"], panel_w, y0, W - panel_w, h),
            f'<rect id="panel" x="0" y="{y0}" width="{panel_w}" height="{h}" fill="{c["background"]}"/>',
            self.text(56, y0 + 90, self.case(block["eyebrow"]), 12, 600, c["accent"], family=self.f_mono, tracking=4),
            self.text(56, y0 + 90 + size, self.case(block["title"]), size, 700, family=self.f_display, leading=1.06),
            self.text(56, y0 + 90 + size + title_h + 34, self.case(block["body"]), 18 * s, 400, c["text-secondary"]),
        ]
        by = y0 + 90 + size + title_h + 84
        bw, bh = 232, 60
        parts.append(
            f'<g id="cta">{self.card(56, by, bw, bh, c["accent"])}'
            + self.text(84, by + 39, self.case(block["cta"]), 16, 700, c["accent-ink"])
            + self.icon(block["ctaIcon"], 56 + bw - 46, by + 21, 18, c["accent-ink"])
            + "</g>"
        )
        parts.append(self.text(56, by + 100, self.case(block.get("note", "")), 13, 400, c["text-muted"]))
        return f'<g id="hero">{"".join(parts)}</g>', max(h, by + 106 - y0)

    def features(self, block, W, y0):
        if self.bp == "mobile":
            return self.features_mobile(block, W, y0)
        if self.features_layout == "list":
            return self.features_list(block, W, y0)
        if self.features_layout == "columns":
            return self.features_columns(block, W, y0)
        if self.features_layout == "magazine":
            return self.features_magazine(block, W, y0)
        c = self.colors
        parts = [self.text(56, y0, self.case(block["title"]), 36 * self.scale, 700, family=self.f_display)]
        gap = 24
        card_w = (W - 112 - gap * 2) / 3
        for i, item in enumerate(block["items"][:3]):
            x = 56 + i * (card_w + gap)
            y = y0 + 40
            parts.append(
                f'<g id="feature-{i + 1}">'
                + self.card(x, y, card_w, 212)
                + self.icon(item["icon"], x + 28, y + 28, 26, c["text"])
                + self.text(
                    x + 28,
                    y + 108,
                    self.wrap(self.case(item["title"]), 22, card_w - 56),
                    22,
                    700,
                    family=self.f_display,
                )
                + self.text(
                    x + 28,
                    y + 146,
                    self.wrap(self.case(item["body"]), 15, card_w - 56),
                    15,
                    400,
                    c["text-secondary"],
                    leading=1.45,
                )
                + "</g>"
            )
        return f'<g id="features">{"".join(parts)}</g>', 252

    def features_list(self, block, W, y0):
        c = self.colors
        parts = [self.text(56, y0, self.case(block["title"]), 30 * self.scale, 700, family=self.f_display)]
        for i, item in enumerate(block["items"][:3]):
            y = y0 + 56 + i * 108
            parts.append(f'<g id="feature-{i + 1}">')
            parts.append(self.text(56, y + 30, f"0{i + 1}", 14, 600, c["text-muted"], family=self.f_mono))
            parts.append(self.text(120, y + 30, self.case(item["title"]), 24, 700, family=self.f_display))
            parts.append(self.text(120, y + 62, self.case(item["body"]), 15, 400, c["text-secondary"]))
            parts.append(f'<line x1="56" y1="{y + 84}" x2="{W - 56}" y2="{y + 84}" stroke="{c["border"]}" stroke-width="1"/>')
            parts.append(self.icon(item["icon"], W - 88, y + 8, 22, c["text"]))
            parts.append("</g>")
        return f'<g id="features">{"".join(parts)}</g>', 56 + 108 * min(len(block["items"]), 3) - 108 + 84

    def features_columns(self, block, W, y0):
        c = self.colors
        parts = [self.text(56, y0, self.case(block["title"]), 28 * self.scale, 700, family=self.f_display)]
        gap = 32
        col_w = (W - 112 - gap * 2) / 3
        for i, item in enumerate(block["items"][:3]):
            x = 56 + i * (col_w + gap)
            y = y0 + 48
            parts.append(f'<g id="feature-{i + 1}">')
            parts.append(f'<line x1="{x}" y1="{y}" x2="{x + col_w}" y2="{y}" stroke="{c["border"]}" stroke-width="{self.border_w}"/>')
            parts.append(self.text(x, y + 34, f"0{i + 1} /", 11, 600, c["accent"], family=self.f_mono, tracking=2))
            parts.append(self.text(x, y + 78, self.case(item["title"]), 19, 700, family=self.f_display))
            parts.append(
                self.text(
                    x,
                    y + 112,
                    self.wrap(self.case(item["body"]), 14, col_w),
                    14,
                    400,
                    c["text-secondary"],
                    leading=1.5,
                )
            )
            parts.append("</g>")
        return f'<g id="features">{"".join(parts)}</g>', 194

    def features_magazine(self, block, W, y0):
        """2단 비대칭: 왼쪽 큰 카드 하나 + 오른쪽 작은 카드 둘."""
        c = self.colors
        parts = [self.text(56, y0, self.case(block["title"]), 34 * self.scale, 700, family=self.f_display)]
        items = block["items"][:3]
        gap = 24
        left_w = (W - 112) * 0.58
        right_w = (W - 112) - left_w - gap
        top = y0 + 40
        if items:
            item = items[0]
            parts.append(
                '<g id="feature-1">'
                + self.card(56, top, left_w, 260)
                + self.icon(item["icon"], 56 + 32, top + 36, 30, c["text"])
                + self.text(56 + 32, top + 130, self.case(item["title"]), 26, 700, family=self.f_display)
                + self.text(56 + 32, top + 172, self.case(item["body"]), 16, 400, c["text-secondary"], leading=1.6)
                + "</g>"
            )
        for i, item in enumerate(items[1:], start=2):
            y = top + (i - 2) * 156
            parts.append(
                f'<g id="feature-{i}">'
                + self.card(56 + left_w + gap, y, right_w, 132)
                + self.icon(item["icon"], 56 + left_w + gap + 24, y + 24, 22, c["text"])
                + self.text(56 + left_w + gap + 60, y + 44, self.case(item["title"]), 18, 700, family=self.f_display)
                + self.text(56 + left_w + gap + 60, y + 76, self.case(item["body"]), 13, 400, c["text-secondary"], leading=1.5)
                + "</g>"
            )
        return f'<g id="features">{"".join(parts)}</g>', 40 + 260

    def stats(self, block, W, y0):
        c = self.colors
        gap = 24
        col_w = (W - 112 - gap * 2) / 3
        parts = []
        for i, item in enumerate(block["items"][:3]):
            x = 56 + i * (col_w + gap)
            parts.append(f'<g id="stat-{i + 1}">')
            parts.append(f'<line x1="{x}" y1="{y0}" x2="{x + col_w}" y2="{y0}" stroke="{c["border"]}" stroke-width="{self.border_w}"/>')
            parts.append(self.text(x, y0 + 78 * self.scale, self.case(item["value"]), 56 * self.scale, 700, family=self.f_display))
            parts.append(self.text(x, y0 + 112 * self.scale, self.case(item["label"]), 13, 400, c["text-muted"]))
            parts.append("</g>")
        return f'<g id="stats">{"".join(parts)}</g>', 112 * self.scale + 10

    def quote(self, block, W, y0):
        c = self.colors
        m = self.M
        size = 36 * self.scale * self.K
        wrapped = self.wrap(self.case(block["text"]), size, W - 2 * m - 48)
        lines = wrapped.count("\n") + 1
        body_h = lines * size * 1.35
        author_y = y0 + 44 + body_h + 14
        parts = [
            '<g id="quote">',
            f'<line x1="{m}" y1="{y0}" x2="{m}" y2="{author_y + 6}" stroke="{c["accent"]}" stroke-width="{self.border_w * 2}"/>',
            self.text(m + 24, y0 + 44, wrapped, size, 400, family=self.f_display, leading=1.35),
            self.text(m + 24, author_y, self.case(block.get("author", "")), 12, 600, c["text-muted"], family=self.f_mono, tracking=1.6),
        ]
        parts.append("</g>")
        return f"{''.join(parts)}", author_y + 6 - y0

    def logos(self, block, W, y0):
        c = self.colors
        names = block.get("items", [])[:5]
        gap = 24
        col_w = (W - 112 - gap * (len(names) - 1)) / max(1, len(names))
        parts = []
        for i, name in enumerate(names):
            x = 56 + i * (col_w + gap) + col_w / 2
            parts.append(self.text(x, y0 + 40, self.case(name), 18, 700, c["text-muted"], family=self.f_display, anchor="middle", tracking=1.2))
        return f'<g id="logos">{"".join(parts)}</g>', 46

    def faq(self, block, W, y0):
        c = self.colors
        m = self.M
        parts = [self.text(m, y0, self.case(block.get("title", "자주 묻는 질문")), 30 * self.scale * self.K, 700, family=self.f_display)]
        y = y0 + 56
        for i, item in enumerate(block["items"][:3]):
            question = self.wrap(self.case(item["q"]), 16 * self.K, W - 2 * m)
            answer = self.wrap(self.case(item["a"]), 13 * self.K, W - 2 * m)
            answer_h = (answer.count("\n") + 1) * 13 * self.K * 1.5
            parts.append(f'<g id="faq-{i + 1}">')
            parts.append(self.text(m, y + 24, question, 16 * self.K, 700, family=self.f_display))
            parts.append(self.text(m, y + 52, answer, 13 * self.K, 400, c["text-secondary"], leading=1.5))
            sep = max(y + 76, y + 52 + answer_h)
            parts.append(f'<line x1="{m}" y1="{sep}" x2="{W - m}" y2="{sep}" stroke="{c["border"]}" stroke-width="1"/>')
            parts.append("</g>")
            y = sep + 16
        # 항목 수에 맞춰 높이를 잡는다(2개일 때 빈 공간이 남던 문제)
        return f'<g id="faq">{"".join(parts)}</g>', (y - 16) - y0 + 2

    def cta_band(self, block, W, y0):
        c = self.colors
        h = 220
        parts = [
            '<g id="cta-band">',
            self.card(56, y0, W - 112, h, c["surface"]),
            self.text(96, y0 + 72, self.case(block.get("eyebrow", "")), 12, 600, c["accent"], family=self.f_mono, tracking=2.6),
            self.text(96, y0 + 118, self.case(block["title"]), 34 * self.scale, 700, family=self.f_display),
            self.text(96, y0 + 152, self.case(block.get("body", "")), 15, 400, c["text-secondary"]),
        ]
        bw, bh = 208, 56
        bx = W - 96 - bw
        by = y0 + 82
        parts.append(f'<g id="cta">{self.card(bx, by, bw, bh, c["accent"])}')
        parts.append(self.text(bx + 28, by + 36, self.case(block["cta"]), 16, 700, c["accent-ink"]))
        parts.append(self.icon(block.get("ctaIcon", "arrow-right"), bx + bw - 46, by + 19, 18, c["accent-ink"]))
        parts.append("</g></g>")
        return "".join(parts), h

    def table(self, block, W, y0):
        c = self.colors
        m = self.M
        k = self.K
        cols = block["columns"] or [""]
        rows = block["rows"]
        n = len(cols)
        width = W - 2 * m
        col_w = width / n
        featured = block.get("featured", 0)
        y = y0
        parts = ['<g id="table">']
        if block.get("title"):
            parts.append(
                self.text(
                    m,
                    y + 30 * self.scale * k,
                    self.case(block["title"]),
                    28 * self.scale * k,
                    700,
                    family=self.f_display,
                )
            )
            y += 58
        header_h = 44
        body_h = header_h + len(rows) * 54
        if featured and 1 <= featured <= n:
            fx = m + (featured - 1) * col_w
            parts.append(f'<rect id="table-featured" x="{fx}" y="{y}" width="{col_w}" height="{body_h}" fill="{c["surface"]}"/>')
        for i, col in enumerate(cols):
            on = featured == i + 1
            parts.append(
                self.text(
                    m + i * col_w + 16,
                    y + 28,
                    self.case(col),
                    11 * k,
                    700 if on else 600,
                    c["accent"] if on else c["text-muted"],
                    family=self.f_mono,
                    tracking=1.6,
                )
            )
        parts.append(
            f'<line x1="{m}" y1="{y + header_h}" x2="{W - m}" y2="{y + header_h}" '
            f'stroke="{c["text"]}" stroke-width="{2 if self.border_w <= 2 else self.border_w}"/>'
        )
        for r, cells in enumerate(rows):
            ry = y + header_h + r * 54
            for i, cell in enumerate(cells[:n]):
                on = featured == i + 1
                parts.append(
                    self.text(
                        m + i * col_w + 16,
                        ry + 34,
                        cell if i else self.case(cell),
                        13 * k,
                        700 if on else (600 if i == 0 else 400),
                        c["text"] if (on or i == 0) else c["text-secondary"],
                        family=self.f_display if i == 0 else None,
                    )
                )
            parts.append(f'<line x1="{m}" y1="{ry + 54}" x2="{W - m}" y2="{ry + 54}" stroke="{c["border"]}" stroke-width="1"/>')
        if block.get("note"):
            parts.append(
                self.text(
                    m,
                    y + header_h + len(rows) * 54 + 22,
                    self.case(block["note"]),
                    11,
                    400,
                    c["text-muted"],
                )
            )
        parts.append("</g>")
        # 표 아래 여백은 남기고 블록 사이 여백은 호출부가 더한다
        return "".join(parts), (y - y0) + body_h + (26 if block.get("note") else 4)

    def table_mobile(self, block, W, y0):
        c = self.colors
        m = self.M
        k = self.K
        cols = block["columns"] or [""]
        rows = block["rows"]
        step = 36 + (len(cols) - 1) * 21
        parts = ['<g id="table">']
        y = y0
        if block.get("title"):
            parts.append(self.text(m, y + 22 * k, self.case(block["title"]), 22 * k, 700, family=self.f_display))
            y += 44
        for r, cells in enumerate(rows):
            ry = y + r * step
            parts.append(self.text(m, ry + 18, self.case(cells[0]), 13.5 * k, 700, family=self.f_display))
            for i, col in enumerate(cols[1:], start=1):
                value = cells[i] if i < len(cells) else ""
                parts.append(self.text(m, ry + 18 + i * 21, f"{col}  {value}", 11 * k, 400, c["text-muted"]))
            parts.append(f'<line x1="{m}" y1="{ry + step - 12}" x2="{W - m}" y2="{ry + step - 12}" stroke="{c["border"]}" stroke-width="1"/>')
        parts.append("</g>")
        return "".join(parts), (y - y0) + len(rows) * step + 2

    def price_card(self, item, x, y, w, h):
        c = self.colors
        featured = item.get("featured")
        bullets = item.get("features", [])
        parts = [
            '<g id="plan">',
            self.card(x, y, w, h, c["surface"] if featured else c["background"]),
        ]
        if featured:
            parts.append(
                f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{self.radius}" fill="none" '
                f'stroke="{c["accent"]}" stroke-width="{max(2, self.border_w)}"/>'
            )
        parts.append(
            self.text(
                x + 20,
                y + 32,
                self.case(item["title"]),
                12,
                700,
                c["accent"] if featured else c["text-muted"],
                family=self.f_mono,
                tracking=1.8,
            )
        )
        parts.append(self.text(x + 20, y + 78, item["price"], 32 * self.scale, 700, family=self.f_display))
        if item.get("period"):
            parts.append(self.text(x + 20, y + 98, item["period"], 11, 400, c["text-muted"]))
        for i, line in enumerate(bullets):
            parts.append(self.text(x + 20, y + 134 + i * 26, f"· {line}", 12.5, 400, c["text-secondary"]))
        bw, bh = w - 40, 40
        by = y + h - 26 - bh
        parts.append(
            '<g id="plan-cta">'
            + self.card(x + 20, by, bw, bh, c["accent"] if featured else c["surface"])
            + self.text(x + 36, by + 26, self.case(item["cta"]), 13, 700, c["accent-ink"] if featured else c["text"])
            + "</g>"
        )
        parts.append("</g>")
        return "".join(parts)

    def pricing(self, block, W, y0):
        m = self.M
        items = block["items"][:3]
        gap = 20
        cols = max(1, len(items))
        card_w = (W - 2 * m - gap * (cols - 1)) / cols
        bullets = max((len(item.get("features", [])) for item in items), default=0)
        h = 134 + bullets * 26 + 66
        parts = ['<g id="pricing">']
        y = y0
        if block.get("title"):
            parts.append(self.text(m, y + 30 * self.scale * self.K, self.case(block["title"]), 28 * self.scale * self.K, 700, family=self.f_display))
            y += 58
        for i, item in enumerate(items):
            parts.append(self.price_card(item, m + i * (card_w + gap), y, card_w, h))
        if block.get("note"):
            parts.append(self.text(m, y + h + 26, self.case(block["note"]), 11, 400, self.colors["text-muted"]))
        parts.append("</g>")
        return "".join(parts), (y - y0) + h + (30 if block.get("note") else 0)

    def pricing_mobile(self, block, W, y0):
        m = self.M
        items = block["items"][:3]
        parts = ['<g id="pricing">']
        y = y0
        if block.get("title"):
            parts.append(self.text(m, y + 22 * self.K, self.case(block["title"]), 22 * self.K, 700, family=self.f_display))
            y += 44
        for item in items:
            bullets = len(item.get("features", []))
            h = 130 + bullets * 26 + 66
            parts.append(self.price_card(item, m, y, W - 2 * m, h))
            y += h + 16
        if block.get("note"):
            parts.append(self.text(m, y + 6, self.case(block["note"]), 11, 400, self.colors["text-muted"]))
            y += 26
        parts.append("</g>")
        return "".join(parts), (y - y0) - 16 + (26 if block.get("note") else 0)

    def gallery(self, block, W, y0):
        c = self.colors
        m = self.M
        names = block["items"][:6]
        max_cols = 2 if self.bp == "mobile" else 3
        cols = min(max_cols, max(1, len(names)))
        # 빈 칸이 적은 열 수를 고른다(4개면 3열 2줄 대신 2×2).
        best = ((max_cols * ((len(names) + max_cols - 1) // max_cols)) - len(names), -max_cols)
        for candidate in range(2, max_cols + 1):
            rows = (len(names) + candidate - 1) // candidate
            score = (rows * candidate - len(names), -candidate)
            if score < best:
                best, cols = score, candidate
        gap = 16
        cell_w = (W - 2 * m - gap * (cols - 1)) / cols
        cell_h = cell_w * 0.78
        rows = (len(names) + cols - 1) // cols
        parts = ['<g id="gallery">']
        y = y0
        if block.get("title"):
            parts.append(self.text(m, y + 30 * self.scale * self.K, self.case(block["title"]), 28 * self.scale * self.K, 700, family=self.f_display))
            y += 58
        for i, name in enumerate(names):
            row, col = divmod(i, cols)
            x = m + col * (cell_w + gap)
            ty = y + row * (cell_h + gap)
            parts.append(self.illustration(name, x, ty, cell_w, cell_h))
        height = rows * cell_h + (rows - 1) * gap
        if block.get("note"):
            parts.append(self.text(m, y + height + 26, self.case(block["note"]), 11, 400, c["text-muted"]))
        parts.append("</g>")
        return "".join(parts), (y - y0) + height + (30 if block.get("note") else 0)

    def features_mobile(self, block, W, y0):
        c = self.colors
        m = self.M
        parts = [self.text(m, y0, self.case(block["title"]), 24 * self.scale, 700, family=self.f_display)]
        y = y0 + 40
        for i, item in enumerate(block["items"][:3]):
            body = self.wrap(self.case(item["body"]), 12.5, W - 2 * m - 32)
            body_h = (body.count("\n") + 1) * 12.5 * 1.5
            parts.append(f'<g id="feature-{i + 1}">')
            parts.append(self.icon(item["icon"], m, y + 6, 20, c["text"]))
            parts.append(self.text(m + 32, y + 22, self.case(item["title"]), 17, 700, family=self.f_display))
            parts.append(self.text(m + 32, y + 48, body, 12.5, 400, c["text-secondary"], leading=1.5))
            sep = y + 48 + body_h + 7
            parts.append(f'<line x1="{m}" y1="{sep}" x2="{W - m}" y2="{sep}" stroke="{c["border"]}" stroke-width="1"/>')
            parts.append("</g>")
            y = sep + 22
        return f'<g id="features">{"".join(parts)}</g>', (y - 22) - y0

    def stats_mobile(self, block, W, y0):
        c = self.colors
        m = self.M
        parts = []
        for i, item in enumerate(block["items"][:3]):
            y = y0 + i * 92
            parts.append(f'<g id="stat-{i + 1}">')
            parts.append(self.text(m, y + 42, self.case(item["value"]), 38 * self.scale, 700, family=self.f_display))
            parts.append(self.text(m, y + 66, self.case(item["label"]), 12, 400, c["text-muted"]))
            parts.append(f'<line x1="{m}" y1="{y + 84}" x2="{W - m}" y2="{y + 84}" stroke="{c["border"]}" stroke-width="1"/>')
            parts.append("</g>")
        return f'<g id="stats">{"".join(parts)}</g>', 92 * (min(len(block["items"]), 3) - 1) + 84

    def logos_mobile(self, block, W, y0):
        c = self.colors
        m = self.M
        names = block.get("items", [])[:4]
        parts = []
        for i, name in enumerate(names):
            row, col = divmod(i, 2)
            x = m + col * ((W - 2 * m) / 2)
            parts.append(self.text(x, y0 + 24 + row * 34, self.case(name), 13, 700, c["text-muted"], family=self.f_display, tracking=1))
        return f'<g id="logos">{"".join(parts)}</g>', 24 + 34 * ((len(names) - 1) // 2) + 20

    def cta_band_mobile(self, block, W, y0):
        c = self.colors
        m = self.M
        h = 260
        parts = [
            '<g id="cta-band">',
            self.card(m, y0, W - 2 * m, h, c["surface"]),
            self.text(m + 24, y0 + 48, self.case(block.get("eyebrow", "")), 10, 600, c["accent"], family=self.f_mono, tracking=2),
            self.text(m + 24, y0 + 82, self.case(block["title"]), 24 * self.scale, 700, family=self.f_display),
            self.text(
                m + 24,
                y0 + 110,
                self.wrap(self.case(block.get("body", "")), 12.5, W - 2 * m - 48),
                12.5,
                400,
                c["text-secondary"],
            ),
        ]
        bw, bh = W - 2 * m - 48, 48
        by = y0 + 140
        parts.append(f'<g id="cta">{self.card(m + 24, by, bw, bh, c["accent"])}')
        parts.append(self.text(m + 44, by + 31, self.case(block["cta"]), 15, 700, c["accent-ink"]))
        parts.append(self.icon(block.get("ctaIcon", "arrow-right"), m + 24 + bw - 40, by + 14, 18, c["accent-ink"]))
        parts.append("</g></g>")
        return "".join(parts), h

    # --- 장식(ornament) ----------------------------------------------------
    # 모티프는 데이터다: styles/ornaments.json의 SVG 템플릿을 그리고,
    # 스타일의 `ornament` 축은 {motif, frame, weight, height}만 정한다.

    def ornament_divider(self, x1, x2, y):
        motif = self.ornament.get("motif", "none")
        if motif == "none":
            return "", 0
        height = int(self.ornament.get("height", 46))
        offset = int(self.ornament.get("offset", 0))
        variables = {
            "x1": x1,
            "x2": x2,
            "cx": (x1 + x2) / 2,
            "y": y + offset,
            "weight": self.ornament.get("weight", 1),
            "accent": self.colors["accent"],
        }
        body = ornament_data.draw("divider", motif, variables)
        if not body:
            return "", 0
        return f'<g id="ornament">{body}</g>', height + offset

    def background_layer(self, W, H):
        """스타일이 background 패턴을 선언하면 본문 뒤에 반복 장식을 깐다."""
        name = self.ornament.get("background") if isinstance(self.ornament, dict) else None
        if not name:
            return ""
        body = ornament_data.draw(
            "background",
            name,
            {
                "W": W,
                "H": H,
                "accent": self.colors.get("text-faint") or self.colors["border"],
                "weight": self.ornament.get("weight", 1),
            },
        )
        return f'<g id="background-pattern">{body}</g>' if body else ""

    def ornament_frame(self, W, H):
        motif = self.ornament.get("frame", "none")
        if motif == "none":
            return ""
        variables = {
            "W": W,
            "H": H,
            "i": 8 if self.bp == "mobile" else 18,
            "weight": self.ornament.get("weight", 1),
            "accent": self.colors["accent"],
        }
        body = ornament_data.draw("frame", motif, variables)
        return f'<g id="ornament-frame">{body}</g>' if body else ""

    def footer(self, block, W, y):
        c = self.colors
        if self.bp == "mobile":
            m = self.M
            return (
                f'<g id="footer"><line x1="{m}" y1="{y}" x2="{W - m}" y2="{y}" stroke="{c["border"]}" stroke-width="1"/>'
                + self.text(m, y + 32, self.case(block.get("left", "")), 11, 400, c["text-muted"], family=self.f_mono)
                + self.text(m, y + 54, self.case(block.get("right", "")), 11, 400, c["text-muted"], family=self.f_mono)
                + "</g>"
            )
        parts = [
            f'<line x1="56" y1="{y}" x2="{W - 56}" y2="{y}" stroke="{c["border"]}" stroke-width="{1 if self.border_w <= 2 else self.border_w}"/>',
            self.text(56, y + 40, self.case(block.get("left", "")), 12, 400, c["text-muted"], family=self.f_mono),
            self.text(W - 56, y + 40, self.case(block.get("right", "")), 12, 400, c["text-muted"], family=self.f_mono, anchor="end"),
        ]
        return f'<g id="footer">{"".join(parts)}</g>'


def write_credits(path, manifest):
    """납품용 출처·고지 문서."""
    lines = [f"# Credits — {manifest['recipe']}", "", f"- 스타일: `{manifest['style']}`", ""]
    lines += ["| 자산 | 종류 | 라이선스 | 출처 | 범위 |", "| --- | --- | --- | --- | --- |"]
    seen = set()
    for a in manifest["assets"]:
        key = (a["name"], a["kind"], a["license"], a["origin"], a["scope"])
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"| {a['name']} | {a['kind']} | {a['license']} | {a['origin']} | {a['scope']} |")
    generated = []
    for a in manifest["assets"]:
        meta = a.get("annotation")
        if a["origin"] != "generated" or not meta:
            continue
        try:
            info = json.loads(meta).get("generator", {})
        except (TypeError, ValueError):
            continue
        if info and (a["name"], info) not in generated:
            generated.append((a["name"], info))
    if generated:
        lines += ["", "## 생성 정보", ""]
        for name, info in generated:
            parts = [f"`{name}`", f"모델 `{info.get('model')}`"]
            if info.get("generated_at"):
                parts.append(f"생성 {info['generated_at']}")
            lines.append("- " + " · ".join(parts))
            if info.get("prompt"):
                lines.append(f"  - 프롬프트: {info['prompt']}")

    output_only = manifest.get("output_only") or []
    if output_only:
        lines += ["", "## 재배포 제한", ""]
        lines += [f"- `{name}`: 결과물에만 사용. 파일 재배포·에셋 팩 포함 금지" for name in output_only]
    lines += ["", "## 고지", ""]
    for note in manifest["disclosure"]:
        lines.append(f"- {note}")
    if not any(a["origin"] == "generated" for a in manifest["assets"]):
        lines += ["", "AI 생성 자산은 포함되지 않았습니다."]
    path.write_text("\n".join(lines) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--recipe", required=True)
    ap.add_argument("--catalog", required=True)
    ap.add_argument("--tokens", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--style", default=None, help="styles/*.json")
    ap.add_argument("--layout", default=None, help="styles/axes.json의 layout 축 이름 (스타일 덮어쓰기)")
    ap.add_argument(
        "--artwork-type",
        default=None,
        choices=("line_art", "dense_photo"),
        help="소재를 강제한다(레시피/자산 메타보다 우선). 없으면 자산 태그·annotation을 따른다",
    )
    ap.add_argument(
        "--palette-override",
        default=None,
        help='색상 오버라이드 JSON (다크 변환 뒤 적용, 예: {"accent": "#b86a04"})',
    )
    ap.add_argument("--allow-blocked", action="store_true")
    ap.add_argument("--force-height", type=int, default=0, help="프레임 고정 높이(0이면 무시)")
    ap.add_argument("--embed-max-width", type=int, default=1200, help="래스터 임베드 최대 폭(0=원본)")
    ap.add_argument("--breakpoint", default="desktop", choices=("desktop", "tablet", "mobile"))
    ap.add_argument("--dark", action="store_true", help="팔레트를 다크로 변환(레시피의 dark:true 보다 우선)")
    ap.add_argument("--raster-mode", default="embed", choices=("embed", "link"), help="래스터 임베드(embed) 또는 파일 1벌 참조(link)")
    ap.add_argument("--raster-dir", default="assets", help="link 모드에서 이미지를 둘 하위 폴더")
    ap.add_argument(
        "--raster-policy",
        default="auto",
        choices=("auto", "preserve", "invert"),
        help="다크 래스터 정책: auto(사진·생성 이미지 보존, 선화 반전) · preserve(전부 보존) · invert(전부 반전)",
    )
    ap.add_argument("--no-invert-raster", action="store_true", help="--raster-policy preserve의 별칭(사진 반전 금지)")
    ap.add_argument(
        "--raster-soft-contrast",
        type=float,
        default=0.0,
        help="보존 래스터에 다크에서 얹는 부드러운 대비(0=끔, 0.15 권장)",
    )
    ap.add_argument(
        "--pattern-mode",
        default="tile",
        choices=("tile", "line"),
        help="배경 패턴: tile=SVG pattern(작음, Figma는 버림) · line=선 그리드(큼, Figma 안전)",
    )
    ap.add_argument(
        "--surface-scope",
        default=None,
        choices=("internal", "client-bespoke"),
        help="표면 계약: 내부 생태계(internal) 또는 고객 맞춤(client-bespoke). 레시피 값을 덮어쓴다",
    )
    ap.add_argument(
        "--svg-scope",
        default=None,
        choices=("diagrams_and_icons_only",),
        help="SVG 범위: 도해·아이콘만. 레시피 값을 덮어쓴다",
    )
    args = ap.parse_args()

    try:
        recipe, schema = normalize(json.loads(Path(args.recipe).read_text()), name=args.recipe)
    except RecipeError as exc:
        raise SystemExit(str(exc)) from exc
    if schema != "blocks":
        print(f"참고: 레거시 레시피를 blocks로 변환했습니다 ({args.recipe})", file=sys.stderr)
    try:
        contract.validate(recipe.get("contract"), name=f"{args.recipe}: contract")
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    scopes = contract.scope_fields(recipe)
    if args.surface_scope:
        scopes["surface_scope"] = args.surface_scope
    if args.svg_scope:
        scopes["svg_scope"] = args.svg_scope
    catalog = json.loads(Path(args.catalog).read_text())
    tokens = json.loads(Path(args.tokens).read_text())

    style_path = args.style or recipe.get("style")
    style = DEFAULT_STYLE
    if style_path:
        style = deep_merge(DEFAULT_STYLE, load_style(style_path, layout=args.layout))
    elif args.layout:
        from style_axes import resolve as resolve_style_axes

        style = deep_merge(DEFAULT_STYLE, resolve_style_axes({"layout": args.layout}))

    W = recipe["canvas"]["width"]
    if args.breakpoint == "tablet":
        W = 768
    elif args.breakpoint == "mobile":
        W = 390
    H = recipe["canvas"]["height"]
    auto_height = (H == "auto" or bool(style.get("auto_height"))) and args.force_height == 0
    if args.force_height:
        H = args.force_height
    ornament = style.get("ornament") or {}
    if isinstance(ornament, dict) and ornament.get("background"):
        background = ornament["background"]
        if args.pattern_mode == "line" and background in ("dots", "hatch"):
            ornament["background"] = f"{background}-lines"
            style["ornament"] = ornament
        elif args.pattern_mode == "tile" and background in ("dots", "hatch"):
            print(
                "참고: 배경 패턴을 <pattern> 타일로 그립니다. Figma는 이 채우기를 버립니다 — 피그마 왕복이면 --pattern-mode line",
                file=sys.stderr,
            )

    theme = style.get("theme") or recipe["theme"]
    r = Renderer(catalog, tokens, theme, style, strict=not args.allow_blocked)
    dark = args.dark or bool(recipe.get("dark"))
    if dark:
        r.colors = to_dark(r.colors)
    if args.palette_override:
        try:
            override = json.loads(args.palette_override)
        except ValueError as exc:
            raise SystemExit(f"--palette-override JSON 파싱 실패: {exc}") from exc
        if not isinstance(override, dict):
            raise SystemExit("--palette-override는 JSON 객체여야 합니다")
        r.colors.update({str(key): str(value) for key, value in override.items() if isinstance(value, str)})
    r.dark = dark
    r.embed_max_width = args.embed_max_width
    r.recipe = recipe
    r.raster_mode = args.raster_mode
    r.raster_dir = args.raster_dir
    r.raster_policy = "preserve" if args.no_invert_raster else args.raster_policy
    r.raster_soft_contrast = args.raster_soft_contrast
    # 소재 타입: CLI > 레시피 최상위 필드 > 자산 태그/annotation.
    # 렌더가 끝난 뒤 r.used에 강제값을 덮어쓴다(렌더 중에는 자산을 모으기만 한다).
    forced_artwork = args.artwork_type or recipe.get("artwork_type")
    if forced_artwork and forced_artwork not in ("line_art", "dense_photo"):
        raise SystemExit(f"--artwork-type은 line_art|dense_photo 중 하나여야 합니다: {forced_artwork}")
    r.out_dir = Path(args.out)
    r.bp = args.breakpoint
    r.M = 56 if args.breakpoint == "desktop" else (32 if args.breakpoint == "tablet" else 20)
    r.K = 1.0 if args.breakpoint == "desktop" else (0.88 if args.breakpoint == "tablet" else 0.72)
    # 벤토 밴드가 흡수할 섹션을 렌더 순서와 무관하게 먼저 확정한다.
    r.prepare_consumed(W)

    body = []
    body.append('<defs><filter id="mono"><feColorMatrix type="saturate" values="0"/></filter></defs>')
    y = 0
    ornament_types = {"stats", "features", "quote", "faq", "table", "pricing", "gallery", "logos", "cta"}
    for index, block in enumerate(recipe["blocks"]):
        kind = block["type"]
        if kind == "header":
            body.append(r.header(block, W))
            y = r.header_height()
            continue
        if r.consumed and kind in r.consumed:
            # 벤토 밴드가 이미 흡수한 섹션(stats/quote)은 본문에서 다시 그리지
            # 않는다(HOSTANDARD §5b: 상단 벤토 + 하단 본문 중복).
            continue
        if r.ornament.get("motif", "none") != "none" and index > 0 and kind in ornament_types:
            # 장식은 블록 사이에 자기 자리를 차지한다(앞뒤로 BLOCK_GAP)
            y += BLOCK_GAP
            divider, adv = r.ornament_divider(56, W - 56, y)
            body.append(divider)
            y += adv
        top = y + BLOCK_GAP
        if kind == "footer":
            body.append(r.footer(block, W, top))
            y = top + r.footer_height()
            continue
        svg, adv = r.render_block(kind, block, W, top)
        body.append(svg)
        y = top + adv

    # 소재 타입: CLI > 레시피 최상위 필드가 자산 태그/annotation보다 우선한다.
    forced_artwork = args.artwork_type or recipe.get("artwork_type")
    if forced_artwork:
        if forced_artwork not in ("line_art", "dense_photo"):
            raise SystemExit(f"--artwork-type은 line_art|dense_photo 중 하나여야 합니다: {forced_artwork}")
        for used in r.used:
            used["artwork_type"] = forced_artwork
    else:
        for used in r.used:
            if not used.get("artwork_type"):
                used["artwork_type"] = None

    if auto_height:
        H = int(y + 110)
    # 배경은 최종 높이가 정해진 뒤에 그린다(auto 높이에서 height="auto"가 되던 버그)
    body.insert(0, f'<rect id="background" width="{W}" height="{H}" fill="{r.colors["background"]}"/>')
    pattern = r.background_layer(W, H)
    if pattern:
        body.insert(1, pattern)
    if r.ornament.get("frame", "none") != "none":
        body.append(r.ornament_frame(W, H))
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{W}" height="{H}" viewBox="0 0 {W} {H}">'
        + "".join(body)
        + "</svg>"
    )
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    name = recipe.get("name", "output")
    svg_path = out / f"{name}.svg"
    svg_path.write_text(svg)

    def file_hash(path):
        from pathlib import Path as _P

        return hashlib.sha256(_P(path).read_bytes()).hexdigest() if path and _P(path).is_file() else ""

    manifest = {
        "contract": contract.stamp(
            style,
            args.tokens,
            surface_scope=scopes.get("surface_scope"),
            svg_scope=scopes.get("svg_scope"),
        ),
        "recipe": recipe.get("name"),
        "inputs": {
            "recipe": file_hash(args.recipe),
            "style": file_hash(args.style),
            "tokens": file_hash(args.tokens),
            "catalog": file_hash(args.catalog),
        },
        "style": style.get("name"),
        "seed": recipe.get("seed"),
        "theme": theme,
        "dark": dark,
        "layout": {
            "hero": r.hero_layout,
            "features": r.features_layout,
            "archetype": style.get("archetype"),
            "spatial": style.get("spatial"),
            "image": style.get("image"),
        },
        "artwork_type": args.artwork_type or (r.used[0]["artwork_type"] if r.used else None),
        "artwork_types": sorted({a["artwork_type"] for a in r.used if a.get("artwork_type")}),
        "canvas": {"width": W, "height": H},
        "embed_max_width": args.embed_max_width,
        "raster_mode": r.raster_mode,
        "raster_assets": dict(sorted(r.raster_written.items())),
        "output": svg_path.name,
        "sha256": hashlib.sha256(svg.encode()).hexdigest(),
        "layers": re.findall(r'<g id="([^"]+)"', svg),
        "assets": r.used,
        "license_ok": all(a["scope"] != "blocked" for a in r.used),
        "output_only": sorted(set(r.output_only)),
        "disclosure": sorted({disclosure_for(a["origin"]) for a in r.used}),
    }
    (out / f"{name}.manifest.json").write_text(json.dumps(manifest, indent=4, ensure_ascii=False) + "\n")
    write_credits(out / f"{name}-CREDITS.md", manifest)
    print(
        json.dumps(
            {"recipe": manifest["recipe"], "style": manifest["style"], "sha256": manifest["sha256"], "license_ok": manifest["license_ok"]},
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
