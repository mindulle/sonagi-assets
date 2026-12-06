#!/usr/bin/env python3
"""이미지 소재(artwork material) 분류기 — 선화(line_art) vs 사진(dense_photo).

`import_image_pack.py`가 이미지를 등록할 때 `artwork_type` 태그를 붙이는 데
쓴다. 같은 이미지는 항상 같은 답을 내야 하므로(결정론), 픽셀 통계만 쓰고
난수·모델 호출은 없다.

판별 근거(다운샘플 384px 기준):

| 신호 | 뜻 | 선화(line_art) | 사진(dense_photo) |
| --- | --- | --- | --- |
| `chroma_mean` | 픽셀별 (max-min) 평균 0~255 | 낮음(모노·단색 잉크) | 높음(연속 색조) |
| `mid_ratio` | 중간 톤(64~192) 비율 | 낮음(종이/잉크 2값) | 높음(연속 그라데이션) |
| `ground_share` | 최빈 색이 차지하는 비율 | 높음(깨끗한 바탕) | 낮음 |
| `stroke_residual` | 7px 중앙값 필터로 지워지지 않는 고대비 화소 비율 | 높음(가는 획) | 낮음(연속 면) |
| `tone_spread` | 중앙값 필터 후 밝기 표준편차 | 낮음(단일 바탕) | 높음(넓은 톤 분포) |

세 압력(pressure) 중 **큰 값**이 0.5 이상이면 사진으로 본다.

- `color_pressure = clamp((chroma_mean - 20) / 40)` — 색이 풍부하면 사진
- `tone_pressure  = clamp((mid_ratio - 0.45) / 0.30) * stroke_gate` — 중간 톤이
  지배적이어도 획 구조가 보이면 선화로 남긴다.
- `dark_photo_pressure` — **로우키 저조도 사진** 압력. 어두운 화면이
  지배적이고(`dark_ratio`), 선화 획이 거의 없으며(`stroke_residual`),
  밝기 분포가 넓은(`tone_spread`) 경우에만 강해진다. 세 값의 곱이라
  어두운 선화·해칭·반전 선화(획이 남음)나 단일 바탕(톤 분포 좁음)은
  곱에서 0이 되어 선화로 남는다.

`stroke_gate = 1 - clamp((stroke_residual - 0.12) / 0.13)`은 톤·저조도
압력에만 곱한다. 색 압력은 사진 고유 신호라 게이트하지 않는다(컬러 사진은
획이 없어 영향 없음).

이렇게 하면 흑백 사진(chroma≈0이지만 mid_ratio≈0.9)도 사진으로 잡히고,
촘촘한 모노 해칭 에칭(중간 톤이 많아도 chroma가 낮음)은 선화로 남는다.
어두운 바탕에 검은 잉크가 적은 로우키 사진은 `mid_ratio`가 낮아 놓치기
쉬운데, `dark_photo_pressure`가 이를 메운다.
점수와 근거는 `classify_artwork_type_detail`로 노출해 감사/리포트에 쓴다.
CLI에서 `--artwork-type`을 주면 이 분류기를 건너뛴다.
"""

from __future__ import annotations

import math
from collections import Counter

try:
    from PIL import Image, ImageChops, ImageFilter
except ImportError as exc:  # pragma: no cover - CI는 pillow를 설치한다
    raise SystemExit("artwork_classifier에는 Pillow가 필요합니다: pip install pillow") from exc

SAMPLE = 384
LINE_ART = "line_art"
DENSE_PHOTO = "dense_photo"
VALID_TYPES = (LINE_ART, DENSE_PHOTO)

CHROMA_BASE = 20.0
CHROMA_SPAN = 40.0
MID_BASE = 0.45
MID_SPAN = 0.30
DECISION = 0.5

# 선화 획 게이트. 7px 중앙값 필터로 지워지지 않는 고대비 화소 비율이
# 이보다 높으면(=획 구조) 톤·저조도 압력을 깎아 선화로 남긴다.
STROKE_BASE = 0.12
STROKE_SPAN = 0.13

# 로우키 저조도 사진 압력. 어두운 화면 + 획 없음 + 넓은 톤 분포가 모두
# 성립할 때만 강해진다. 스크림 후에는 톤 분포가 눌리므로 기준을 낮게 둔다.
DARK_PHOTO_DARK_BASE = 0.40
DARK_PHOTO_DARK_SPAN = 0.15
TONE_SPREAD_BASE = 12.0
TONE_SPREAD_SPAN = 10.0
STROKE_MEDIAN = 7


def _flatten(image):
    getter = getattr(image, "get_flattened_data", None)
    return list(getter()) if getter is not None else list(image.getdata())


def _clamp01(value):
    return max(0.0, min(1.0, value))


def image_material_metrics(path, sample=SAMPLE):
    """다운샘플 이미지에서 소재 판별용 통계를 뽑는다(결정론)."""
    image = Image.open(path).convert("RGB")
    image.thumbnail((sample, sample), Image.Resampling.LANCZOS)
    width, height = image.size
    pixels = width * height
    if pixels == 0:
        raise ValueError(f"빈 이미지: {path}")

    gray = image.convert("L")
    hist = gray.histogram()
    dark = sum(hist[:64]) / pixels
    mid = sum(hist[64:192]) / pixels
    light = sum(hist[192:]) / pixels
    near_black = sum(hist[:25]) / pixels
    near_white = sum(hist[232:]) / pixels

    channels = [_flatten(channel) for channel in image.split()]
    chroma = [max(px) - min(px) for px in zip(*channels)]
    chroma_mean = sum(chroma) / pixels
    gray_share = sum(1 for diff in chroma if diff < 12) / pixels

    luminance = _flatten(gray)
    mean = sum(luminance) / pixels
    stdev = math.sqrt(sum((value - mean) ** 2 for value in luminance) / pixels)

    quantized = image.quantize(colors=16, method=Image.Quantize.MEDIANCUT).convert("RGB")
    counts = Counter(_flatten(quantized))
    mode_count = counts.most_common(1)[0][1]
    ground_share = mode_count / pixels
    unique_colors = len(counts)

    entropy = 0.0
    for count in hist:
        if count:
            p = count / pixels
            entropy -= p * math.log2(p)

    # 선화 획 잔차: 7px 중앙값 필터로 지워지는 가는 획과, 살아남는 넓은
    # 연속 면을 구분한다. 선화·해칭·반전 선화는 고대비 잔차가 많고,
    # 사진(연속 색조)은 거의 없다.
    median = gray.filter(ImageFilter.MedianFilter(STROKE_MEDIAN))
    residual = ImageChops.difference(gray, median)
    stroke_pixels = sum(1 for value in _flatten(residual) if value >= 24)
    stroke_residual = stroke_pixels / pixels

    # 톤 분포 폭: 중앙값 필터 후 밝기 표준편차. 단일 바탕(종이/잉크)은
    # 좁고, 연속 그라데이션 사진은 넓다.
    blurred_hist = median.histogram()
    tone_sum = sum(value * count for value, count in enumerate(blurred_hist))
    tone_mean = tone_sum / pixels
    tone_variance = sum((value - tone_mean) ** 2 * count for value, count in enumerate(blurred_hist)) / pixels
    tone_spread = math.sqrt(tone_variance)

    return {
        "size": [width, height],
        "dark_ratio": round(dark, 4),
        "mid_ratio": round(mid, 4),
        "light_ratio": round(light, 4),
        "near_black_ratio": round(near_black, 4),
        "near_white_ratio": round(near_white, 4),
        "chroma_mean": round(chroma_mean, 2),
        "gray_share": round(gray_share, 4),
        "ground_share": round(ground_share, 4),
        "stdev": round(stdev, 2),
        "stroke_residual": round(stroke_residual, 4),
        "tone_spread": round(tone_spread, 2),
        "unique_colors": unique_colors,
        "entropy": round(entropy, 3),
    }


def classify_artwork_type_detail(path):
    """소재 분류 결과(dict) — artwork_type, dense_score, 신호, 원시 메트릭."""
    m = image_material_metrics(path)
    color_pressure = _clamp01((m["chroma_mean"] - CHROMA_BASE) / CHROMA_SPAN)
    # 획 잔차가 많으면(=선화 구조) 톤·저조도 압력을 깎는다. 색 압력은
    # 사진 고유 신호라 게이트하지 않는다(컬러 사진은 획이 없어 영향 없음).
    stroke_gate = 1.0 - _clamp01((m["stroke_residual"] - STROKE_BASE) / STROKE_SPAN)
    tone_pressure = _clamp01((m["mid_ratio"] - MID_BASE) / MID_SPAN) * stroke_gate
    dark_photo_pressure = (
        _clamp01((m["dark_ratio"] - DARK_PHOTO_DARK_BASE) / DARK_PHOTO_DARK_SPAN)
        * stroke_gate
        * _clamp01((m["tone_spread"] - TONE_SPREAD_BASE) / TONE_SPREAD_SPAN)
    )
    dense_score = max(color_pressure, tone_pressure, dark_photo_pressure)
    artwork_type = DENSE_PHOTO if dense_score >= DECISION else LINE_ART
    return {
        "artwork_type": artwork_type,
        "dense_score": round(dense_score, 4),
        "line_score": round(1.0 - dense_score, 4),
        "signals": {
            "color_pressure": round(color_pressure, 4),
            "tone_pressure": round(tone_pressure, 4),
            "dark_photo_pressure": round(dark_photo_pressure, 4),
        },
        "metrics": m,
    }


def classify_artwork_type(path):
    """이미지 경로 → `"line_art"` 또는 `"dense_photo"`."""
    return classify_artwork_type_detail(path)["artwork_type"]


def main():
    import argparse
    import json

    ap = argparse.ArgumentParser(description="이미지 소재 분류(선화 vs 사진)")
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    rows = [{"path": str(path), **classify_artwork_type_detail(path)} for path in map(__import__("pathlib").Path, args.paths)]
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
    else:
        for row in rows:
            print(f"{row['artwork_type']:10s} dense={row['dense_score']:.2f}  {row['path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
