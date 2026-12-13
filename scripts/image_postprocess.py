#!/usr/bin/env python3
"""§11 래스터 후처리 4종 — 결정론적, LLM 없음, Pillow만 쓴다.

렌더 파이프라인은 사진·생성 이미지를 그대로 박는 대신 네 가지 후처리를
선택적으로 적용한다. 모두 같은 입력·인자에 대해 같은 픽셀을 만든다(시드
기반). 외부 서비스·모델 호출은 없다.

| 함수               | 무엇을 하나                                   | 쓰는 곳                    |
| ------------------ | --------------------------------------------- | -------------------------- |
| `paper_grain`      | 지류 질감(미세 모노 노이즈) 블렌드            | 스캔 도판·빈티지 표지      |
| `palette_quantize` | 팔레트 축소(디더 없음)                        | 리소 인쇄 느낌·용량 절감   |
| `contrast_scrim`   | 방향성 스크림(그라데이션)으로 글자 대비 확보  | 풀블리드·오버랩 히어로     |
| `smart_crop`       | 초점/엔트로피 기반 크롭으로 목표 종횡비 맞춤  | 사진 슬롯·썸네일           |

설계 원칙:

- **순수 함수**: 입력 Image를 바꾸지 않고 새 Image를 돌려준다.
- **결정론**: 난수는 시드 기반이며, 좌표 탐색은 고정 순서로 훑는다.
- **무주기**: `paper_grain`은 전 프레임 1회 난수를 써서 타일 이음매가 없다.
- **의존성 최소**: Pillow만 쓴다(CI 결정론 잡과 같은 버전).

사용::

    from image_postprocess import paper_grain, palette_quantize, contrast_scrim, smart_crop

    out = smart_crop(photo, aspect=(16, 9), focal=(0.5, 0.35))
    out = contrast_scrim(out, color=(12, 12, 12), alpha=0.6)
"""

from __future__ import annotations

import argparse
import random
from pathlib import Path

try:
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps
except ImportError as exc:  # pragma: no cover - CI는 pillow를 설치한다
    raise SystemExit("image_postprocess.py에는 Pillow가 필요합니다: pip install pillow") from exc

DEFAULT_SEED = 7

TONE_MATCH_PALETTES: dict[str, dict[str, object]] = {
    "mds-core-light": {
        "paper": "#fbfbfa",
        "ink": "#18181b",
        "accent": "#9e5a03",
        "saturation": 0.88,
        "warmth": 0.06,
        "strength": 0.65,
        "accent_tint": 0.06,
    },
    "mds-core-dark": {
        "paper": "#18181b",
        "ink": "#fbfbfa",
        "accent": "#d97706",
        "saturation": 0.90,
        "warmth": 0.04,
        "strength": 0.55,
        "accent_tint": 0.05,
    },
}


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _as_rgb(image: Image.Image) -> Image.Image:
    if image.mode == "RGB":
        return image
    if image.mode == "RGBA":
        return image.convert("RGB")
    return image.convert("RGB")


def _pixels(image: Image.Image) -> list[int]:
    """픽셀 평탄화 — Pillow 14에서 사라지는 `getdata` 대신 안정 API를 쓴다."""
    getter = getattr(image, "get_flattened_data", None)
    if getter is not None:
        return list(getter())
    return list(image.getdata())


def paper_grain(image: Image.Image, strength: float = 0.06, seed: int = DEFAULT_SEED) -> Image.Image:
    """미세한 모노 노이즈를 블렌드해 지류 질감을 준다.

    `strength`는 0~1. 0이면 원본과 같은 픽셀을 돌려주고, 0.05~0.1이면
    인쇄물의 종이 알갱이처럼 보인다. 시드가 같으면 항상 같은 알갱이가
    나오도록, 이미지 **전체 크기**의 노이즈를 시드 기반 난수로 한 번에
    만든다. 작은 타일을 확대하지 않으므로 주기적 사각 격자(블록 이음매)가
    생기지 않고, 픽셀 단위로 결정론이 유지된다.
    """
    if not 0.0 <= strength <= 1.0:
        raise ValueError("strength는 0~1 사이여야 합니다")
    rgb = _as_rgb(image)
    if strength == 0.0:
        return rgb.copy()
    width, height = rgb.size
    rnd = random.Random(seed)
    # 전 프레임 1회 난수 → 타일 반복 없음. Pillow 9+ `randbytes`로 결정론 유지.
    noise = Image.frombytes("L", (width, height), rnd.randbytes(width * height))
    noise = noise.filter(ImageFilter.GaussianBlur(0.6))
    noise_rgb = Image.merge("RGB", (noise, noise, noise))
    # 노이즈를 평균으로 당겨 원본 밝기를 유지한 채 알갱이만 얹는다.
    neutral = Image.new("RGB", rgb.size, (128, 128, 128))
    grain = Image.blend(neutral, noise_rgb, 0.5)
    return Image.blend(rgb, grain, strength)


def palette_quantize(image: Image.Image, colors: int = 8, dither: bool = False) -> Image.Image:
    """팔레트를 `colors`개로 줄인다(기본 디더 없음 → 재현 가능).

    디더를 켜면 체커 패턴이 생겨 바이트가 커지고, 같은 입력에도 픽셀이
    번지는 폭이 넓어진다. 인쇄 느낌은 유지하되 CI 해시를 안정적으로 두려면
    기본은 끈 상태가 맞다.
    """
    if not 2 <= int(colors) <= 256:
        raise ValueError("colors는 2~256 사이여야 합니다")
    rgb = _as_rgb(image)
    quantized = rgb.quantize(
        colors=int(colors),
        method=Image.Quantize.MEDIANCUT,
        dither=Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE,
    )
    return quantized.convert("RGB")


def _linear_mask(size: tuple[int, int], direction: str, alpha: float, extent: float) -> Image.Image:
    """방향성 알파 마스크. 가장자리에서 alpha, 반대쪽으로 extent까지 선형 감쇠."""
    width, height = size
    extent = _clamp(extent, 0.05, 1.0)
    if direction in ("left", "right"):
        base = Image.linear_gradient("L").rotate(90, expand=True).resize((width, height), Image.Resampling.BILINEAR)
    else:
        base = Image.linear_gradient("L").resize((width, height), Image.Resampling.BILINEAR)
    if direction in ("bottom", "right"):
        base = ImageOps.flip(base) if direction == "bottom" else ImageOps.mirror(base)
    # extent 구간에서만 1 → 0으로 떨어지고 나머지는 0으로 둔다.
    lut = []
    peak = int(round(alpha * 255))
    for i in range(256):
        t = _clamp(i / 255.0 / extent, 0.0, 1.0)
        lut.append(int(round(peak * (1.0 - t))))
    return base.point(lut)


def contrast_scrim(
    image: Image.Image,
    color: tuple[int, int, int] = (0, 0, 0),
    alpha: float = 0.45,
    direction: str = "bottom",
    extent: float = 1.0,
) -> Image.Image:
    """방향성 스크림을 덧대 글자 대비를 확보한다.

    `direction`은 스크림이 가장 진한 쪽이다(`bottom`이면 아래가 어둡다).
    `extent`는 스크림이 번지는 비율(1.0이면 반대편까지 선형). 색은 보통
    배경/표면 톤을 그대로 주고, 실제 대비는 렌더 단계에서 텍스트 색으로
    검증한다.
    """
    if not 0.0 <= alpha <= 1.0:
        raise ValueError("alpha는 0~1 사이여야 합니다")
    if direction not in ("top", "bottom", "left", "right"):
        raise ValueError("direction은 top/bottom/left/right 중 하나여야 합니다")
    rgb = _as_rgb(image)
    if alpha == 0.0:
        return rgb.copy()
    mask = _linear_mask(rgb.size, direction, alpha, extent)
    solid = Image.new("RGB", rgb.size, tuple(int(_clamp(c, 0, 255)) for c in color))
    return Image.composite(solid, rgb, mask)


def _target_size(width: int, height: int, aspect: float) -> tuple[int, int]:
    """원본 안에 들어가는, 목표 종횡비의 최대 크롭 크기."""
    aspect = max(0.01, float(aspect))
    if width / height > aspect:
        # 원본이 더 넓다 → 높이를 꽉 채우고 폭을 줄인다
        crop_h = height
        crop_w = min(width, int(round(height * aspect)))
    else:
        crop_w = width
        crop_h = min(height, int(round(width / aspect)))
    return max(1, crop_w), max(1, crop_h)


def _saliency_offset(image: Image.Image, crop_w: int, crop_h: int) -> tuple[int, int]:
    """엣지 에너지가 가장 많은 크롭 위치를 고정 순서로 찾는다."""
    width, height = image.size
    if crop_w >= width and crop_h >= height:
        return 0, 0
    gray = _as_rgb(image).convert("L").filter(ImageFilter.FIND_EDGES)
    small_w = max(1, min(96, width))
    small_h = max(1, int(round(height * small_w / width)))
    small = gray.resize((small_w, small_h), Image.Resampling.BOX)
    pixels = _pixels(small)
    # 2D 누적합
    integral = [[0] * (small_w + 1) for _ in range(small_h + 1)]
    for y in range(small_h):
        row = pixels[y * small_w : (y + 1) * small_w]
        running = 0
        for x in range(small_w):
            running += row[x]
            integral[y + 1][x + 1] = integral[y][x + 1] + running
    win_w = max(1, int(round(crop_w * small_w / width)))
    win_h = max(1, int(round(crop_h * small_h / height)))
    win_w = min(win_w, small_w)
    win_h = min(win_h, small_h)
    best_score = -1
    best = (0, 0)
    for y in range(0, small_h - win_h + 1):
        for x in range(0, small_w - win_w + 1):
            total = integral[y + win_h][x + win_w] - integral[y][x + win_w] - integral[y + win_h][x] + integral[y][x]
            if total > best_score:  # 동점은 먼저 훑은(작은) 좌표를 남긴다
                best_score = total
                best = (x, y)
    return int(round(best[0] * width / small_w)), int(round(best[1] * height / small_h))


def smart_crop(
    image: Image.Image,
    aspect: float | tuple[int, int] = 16 / 9,
    focal: tuple[float, float] | None = None,
    mode: str = "saliency",
) -> Image.Image:
    """목표 종횡비로 크롭한다.

    `focal=(fx, fy)`(0~1)이 주어지면 그 점을 크롭 창 중앙에 둔다 — 인물
    얼굴·제품 중심을 지키는 결정론 경로다. 초점이 없으면 엔트로피(엣지
    에너지) 합이 가장 큰 창을 고른다. `mode="center"`면 단순 중앙 크롭.
    """
    if isinstance(aspect, (tuple, list)):
        if len(aspect) != 2 or aspect[0] <= 0 or aspect[1] <= 0:
            raise ValueError("aspect 튜플은 (w, h) 양수여야 합니다")
        ratio = float(aspect[0]) / float(aspect[1])
    else:
        ratio = float(aspect)
    if mode not in ("saliency", "center") and focal is None:
        raise ValueError("mode는 saliency/center 중 하나이거나 focal이 필요합니다")

    width, height = image.size
    crop_w, crop_h = _target_size(width, height, ratio)
    if focal is not None:
        fx, fy = focal
        x = int(round(fx * width - crop_w / 2))
        y = int(round(fy * height - crop_h / 2))
    elif mode == "center":
        x = (width - crop_w) // 2
        y = (height - crop_h) // 2
    else:
        x, y = _saliency_offset(image, crop_w, crop_h)
    x = int(_clamp(x, 0, width - crop_w))
    y = int(_clamp(y, 0, height - crop_h))
    box = (x, y, x + crop_w, y + crop_h)
    return image.crop(box)


def _parse_hex_color(color: str | tuple[int, int, int]) -> tuple[int, int, int]:
    """Parse '#rrggbb', 'rrggbb', or an RGB 3-tuple into clamped (r, g, b)."""
    if isinstance(color, tuple):
        if len(color) != 3:
            raise ValueError("RGB 색상은 3개 요소여야 합니다")
        return tuple(int(_clamp(c, 0, 255)) for c in color)
    text = str(color).strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) != 6:
        raise ValueError(f"유효하지 않은 hex 색상입니다: {color!r}")
    try:
        return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
    except ValueError as exc:
        raise ValueError(f"유효하지 않은 hex 색상입니다: {color!r}") from exc


def tone_match(
    image: Image.Image,
    palette: str = "mds-core-light",
    *,
    paper: str | tuple[int, int, int] | None = None,
    ink: str | tuple[int, int, int] | None = None,
    accent: str | tuple[int, int, int] | None = None,
    saturation: float | None = None,
    warmth: float | None = None,
    strength: float | None = None,
    accent_tint: float | None = None,
) -> Image.Image:
    """에디토리얼 사진·래스터를 목표 지류/잉크/강조 톤에 결정론적으로 맞춘다.

    `palette="mds-core-light"` 기본값은 지류 `#fbfbfa`, 잉크 `#18181b`,
    강조 `#9e5a03`, 채도 `0.88`, 온기 `0.06`을 사용해 MDS Core Light 지면에
    자연스럽게 어우러지게 한다. 개별 인자로 어느 항목이든 덮어쓸 수 있다.
    """
    if palette not in TONE_MATCH_PALETTES:
        raise ValueError(f"알 수 없는 palette입니다: {palette!r} (지원: {', '.join(TONE_MATCH_PALETTES)})")

    preset = TONE_MATCH_PALETTES[palette]
    paper_rgb = _parse_hex_color(preset["paper"] if paper is None else paper)  # type: ignore[arg-type]
    ink_rgb = _parse_hex_color(preset["ink"] if ink is None else ink)  # type: ignore[arg-type]
    accent_rgb = _parse_hex_color(preset["accent"] if accent is None else accent)  # type: ignore[arg-type]
    sat = float(preset["saturation"] if saturation is None else saturation)
    warm = float(preset["warmth"] if warmth is None else warmth)
    mix = float(preset["strength"] if strength is None else strength)
    acc_mix = float(preset["accent_tint"] if accent_tint is None else accent_tint)

    if sat < 0.0:
        raise ValueError("saturation은 0 이상이어야 합니다")
    if not -1.0 <= warm <= 1.0:
        raise ValueError("warmth는 -1~1 사이여야 합니다")
    if not 0.0 <= mix <= 1.0:
        raise ValueError("strength는 0~1 사이여야 합니다")
    if not 0.0 <= acc_mix <= 1.0:
        raise ValueError("accent_tint는 0~1 사이여야 합니다")

    rgb = _as_rgb(image)
    if mix == 0.0 and sat == 1.0 and warm == 0.0 and acc_mix == 0.0:
        return rgb.copy()

    out = ImageEnhance.Color(rgb).enhance(sat) if sat != 1.0 else rgb.copy()

    # 채널별 LUT: 온기 이동 + 잉크/지류 끝점 매핑 + 미세 강조 중조 보정
    warm_deltas = (20.0 * warm, 6.0 * warm, -20.0 * warm)
    luts: list[list[int]] = []
    for ch in range(3):
        delta = warm_deltas[ch]
        low_c = ink_rgb[ch]
        high_c = paper_rgb[ch]
        acc_c = accent_rgb[ch]
        lut: list[int] = []
        for v in range(256):
            warmed = _clamp(v + delta, 0.0, 255.0)
            t = warmed / 255.0
            mapped = low_c + (high_c - low_c) * t
            if acc_mix > 0.0:
                mid = 4.0 * t * (1.0 - t)
                mapped = mapped * (1.0 - acc_mix * mid) + acc_c * (acc_mix * mid)
            blended = warmed * (1.0 - mix) + mapped * mix
            lut.append(int(round(_clamp(blended, 0.0, 255.0))))
        luts.append(lut)

    r_band, g_band, b_band = out.split()
    return Image.merge("RGB", (r_band.point(luts[0]), g_band.point(luts[1]), b_band.point(luts[2])))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="§11 래스터 후처리 5종")
    ap.add_argument("input")
    ap.add_argument("--out", required=True)
    ap.add_argument("--op", choices=("grain", "quantize", "scrim", "crop", "tone-match"), required=True)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--strength", type=float, default=None, help="grain(기본 0.06) 또는 tone-match(기본 팔레트 값) 강도")
    ap.add_argument("--colors", type=int, default=8)
    ap.add_argument("--alpha", type=float, default=0.45)
    ap.add_argument("--direction", default="bottom")
    ap.add_argument("--aspect", type=float, default=16 / 9)
    ap.add_argument("--focal", default=None, help="fx,fy (0~1)")
    ap.add_argument("--palette", choices=tuple(TONE_MATCH_PALETTES), default="mds-core-light")
    ap.add_argument("--paper", default=None, help="목표 지류 hex 색 (예: #fbfbfa)")
    ap.add_argument("--ink", default=None, help="목표 잉크 hex 색 (예: #18181b)")
    ap.add_argument("--accent", default=None, help="목표 강조 hex 색 (예: #9e5a03)")
    ap.add_argument("--saturation", type=float, default=None, help="채도 배율 (예: 0.88)")
    ap.add_argument("--warmth", type=float, default=None, help="온기 이동 (-1~1)")
    ap.add_argument("--accent-tint", type=float, default=None, help="중간 톤 강조 블렌드 (0~1)")
    args = ap.parse_args(argv)

    image = Image.open(args.input)
    if args.op == "grain":
        strength = 0.06 if args.strength is None else args.strength
        result = paper_grain(image, strength=strength, seed=args.seed)
    elif args.op == "quantize":
        result = palette_quantize(image, colors=args.colors)
    elif args.op == "scrim":
        result = contrast_scrim(image, alpha=args.alpha, direction=args.direction)
    elif args.op == "tone-match":
        result = tone_match(
            image,
            palette=args.palette,
            paper=args.paper,
            ink=args.ink,
            accent=args.accent,
            saturation=args.saturation,
            warmth=args.warmth,
            strength=args.strength,
            accent_tint=args.accent_tint,
        )
    else:
        focal = None
        if args.focal:
            fx, fy = (float(part) for part in args.focal.split(","))
            focal = (fx, fy)
        result = smart_crop(image, aspect=args.aspect, focal=focal)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    result.save(args.out)
    print(f"{args.out} {result.width}x{result.height}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
