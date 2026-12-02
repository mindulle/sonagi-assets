#!/usr/bin/env python3
"""비아이콘 자산 톤 태깅 · 스파이크 검수 · 카탈로그 병합 (ASSET-14).

상세 규격: docs/TONE_TAGGING.md (§2 택소노미 v0.1, §3 스키마, §5 스파이크, §6 런북).
"""

from __future__ import annotations

import argparse
import base64
import collections
import datetime
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request

TAXONOMY_VERSION = "0.1"
PROMPT_VERSION = "tone-1"
MAX_TONES = 2
PASS_THRESHOLD = 0.80

TONE_TAXONOMY = {
    "minimal": "장식 최소, 여백 큼, 단색 위주 (예: 스위스 포스터, 선 아이콘 / 반례: 장식 테두리, 다색 일러스트)",
    "warm": "따뜻한 색온도(황토·크림·테라코타) (예: 빈티지 도판, 크림 배경 / 반례: 순백·순흑, 차가운 블루)",
    "bold": "큰 활자, 강한 대비, 굵은 선 (예: 브루탈리스트, 캡션 대문자 / 반례: 얇은 세리프, 파스텔)",
    "editorial": "신문·잡지 조판, 세리프, 컬럼 (예: 에디토리얼 랜딩 / 반례: 앱 UI, 카드 그리드)",
    "ornate": "장식 모티프, 곡선, 프레임 (예: 아르누보, 빅토리안 / 반례: 미니멀, 스위스)",
    "calm": "낮은 채도, 넓은 여백, 느린 리듬 (예: 오션·포레스트 팔레트 / 반례: 네온, 고채도)",
}
VALID_TONES = tuple(TONE_TAXONOMY.keys())

REQUIRED_BASIS_FIELDS = (
    "taxonomy_version",
    "method",
    "model",
    "prompt_version",
    "reviewed_by",
    "reviewed_at",
)


FONT_EXTS = {"ttf", "otf", "woff", "woff2"}


def is_non_icon_target(item: dict) -> bool:
    """비아이콘 이미지(icon·glyph·typography·blocked·junk 제외) 대상 여부를 판정한다."""
    if item.get("junk"):
        return False
    if item.get("kind") == "glyph":
        return False
    if item.get("license_scope") == "blocked":
        return False
    if str(item.get("ext") or "").lower() in FONT_EXTS:
        return False
    if item.get("category") == "typography":
        return False
    topics = set(item.get("topics") or [])
    if "icon" in topics:
        return False
    tags = {str(t) for t in (item.get("tags") or [])}
    excluded = {
        "kind:icon",
        "kind:glyph",
        "topic:icon",
        "icons",
        "category:typography",
        "typography",
        "scope:blocked",
    }
    if tags & excluded:
        return False
    return True


def select_spike_sample(items: list[dict], limit: int = 50) -> list[dict]:
    """sha256(id) 정렬 상위 limit건을 결정론적으로 추출한다."""
    targets = [i for i in items if is_non_icon_target(i) and i.get("id")]
    targets.sort(key=lambda i: hashlib.sha256(str(i["id"]).encode("utf-8")).hexdigest())
    return targets[:limit]


def build_prompt(item_name: str = "") -> str:
    """vision 모델에 전달할 톤 태깅 프롬프트를 생성한다."""
    lines = [
        "다음 이미지를 보고 아래 6개 톤 축 중 가장 잘 맞는 톤을 최대 2개(1개 권장) 고르고, 근거를 1줄로 적으세요.",
        "반드시 JSON 객체만 출력하세요: {\"tones\": [\"...\"], \"rationale\": \"...\"}",
        "해당하는 톤이 전혀 없으면 {\"tones\": [], \"rationale\": \"...\"}로 답하세요.",
        "",
        f"택소노미 (v{TAXONOMY_VERSION}):",
    ]
    for key, desc in TONE_TAXONOMY.items():
        lines.append(f"- {key}: {desc}")
    if item_name:
        lines.append(f"\n참고 제목(슬러그일 수 있음): {item_name}")
    return "\n".join(lines)


def parse_tone_response(raw_text: str) -> tuple[list[str], str]:
    """모델 응답에서 유효한 tones(최대 2개)와 rationale을 파싱한다."""
    text = (raw_text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    else:
        brace = re.search(r"\{.*\}", text, re.DOTALL)
        if brace:
            text = brace.group(0)

    data = json.loads(text)
    raw_tones = data.get("tones")
    if not isinstance(raw_tones, list):
        raise ValueError("tones 필드가 리스트가 아닙니다.")

    cleaned: list[str] = []
    for tone in raw_tones:
        key = str(tone).strip().lower()
        if key in TONE_TAXONOMY and key not in cleaned:
            cleaned.append(key)
        if len(cleaned) >= MAX_TONES:
            break

    rationale = str(data.get("rationale") or "").strip().splitlines()[0] if data.get("rationale") else ""
    return cleaned, rationale


def build_tone_basis(
    model: str,
    method: str = "vision-model",
    prompt_version: str = PROMPT_VERSION,
    reviewed_by: str = "",
    reviewed_at: str = "",
) -> dict:
    """§3 스키마 규격의 tone_basis 객체를 만든다."""
    return {
        "taxonomy_version": TAXONOMY_VERSION,
        "method": method,
        "model": model,
        "prompt_version": prompt_version,
        "reviewed_by": reviewed_by,
        "reviewed_at": reviewed_at,
    }


def validate_tone_basis(basis: dict | None, require_reviewed: bool = True) -> bool:
    """tone_basis 유효성을 검사한다. 출처 없는 값은 허용하지 않는다."""
    if not isinstance(basis, dict):
        return False
    core_fields = ("taxonomy_version", "method", "model", "prompt_version")
    for field in core_fields:
        if not str(basis.get(field) or "").strip():
            return False
    if require_reviewed:
        for field in ("reviewed_by", "reviewed_at"):
            if not str(basis.get(field) or "").strip():
                return False
    return True


def evaluate_agreement(
    predictions: list[dict],
    reviews: list[dict],
    threshold: float = PASS_THRESHOLD,
) -> dict:
    """모델 예측(predictions)과 사람 검수(reviews)의 top-1 일치율 및 오탐 유형을 집계한다."""
    pred_by_id = {str(r["id"]): r for r in predictions if r.get("id")}
    rev_by_id = {str(r["id"]): r for r in reviews if r.get("id")}
    common_ids = [item_id for item_id in pred_by_id if item_id in rev_by_id]

    top1_matches = 0
    confusion: collections.Counter[str] = collections.Counter()
    mismatches: list[dict] = []

    for item_id in common_ids:
        pred_tones = [t for t in (pred_by_id[item_id].get("tones") or []) if t in TONE_TAXONOMY]
        human_tones = [t for t in (rev_by_id[item_id].get("tones") or []) if t in TONE_TAXONOMY]
        pred_top1 = pred_tones[0] if pred_tones else "none"
        human_top1 = human_tones[0] if human_tones else "none"

        if pred_top1 == human_top1:
            top1_matches += 1
        else:
            confusion[f"{pred_top1} -> {human_top1}"] += 1
            mismatches.append(
                {
                    "id": item_id,
                    "name": pred_by_id[item_id].get("name") or rev_by_id[item_id].get("name") or "",
                    "predicted": pred_tones,
                    "human": human_tones,
                    "rationale": pred_by_id[item_id].get("rationale") or "",
                    "note": rev_by_id[item_id].get("note") or "",
                }
            )

    total = len(common_ids)
    top1_rate = (top1_matches / total) if total else 0.0
    return {
        "taxonomy_version": TAXONOMY_VERSION,
        "total": total,
        "top1_matches": top1_matches,
        "top1_rate": round(top1_rate, 4),
        "threshold": threshold,
        "passed": total > 0 and top1_rate >= threshold,
        "confusion": dict(confusion.most_common()),
        "mismatches": mismatches,
    }


def format_spike_report_md(eval_result: dict) -> str:
    """스파이크 검수 리포트를 Markdown으로 포맷한다."""
    status = "PASS" if eval_result["passed"] else "FAIL"
    lines = [
        f"# 톤 태깅 스파이크 검수 리포트 ({status})",
        "",
        f"- 택소노미 버전: `v{eval_result['taxonomy_version']}`",
        f"- 검수 건수: {eval_result['total']}건",
        f"- Top-1 일치: {eval_result['top1_matches']} / {eval_result['total']} ({eval_result['top1_rate'] * 100:.1f}%)",
        f"- 합격 기준: {eval_result['threshold'] * 100:.0f}% 이상",
        "",
        "## 오탐 유형 (Predicted → Human)",
        "",
    ]
    if not eval_result["confusion"]:
        lines.append("- 오탐 없음")
    else:
        for pair, count in eval_result["confusion"].items():
            lines.append(f"- `{pair}`: {count}건")
    if eval_result["mismatches"]:
        lines.extend(["", "## 불일치 상세", ""])
        for row in eval_result["mismatches"]:
            lines.append(
                f"- `{row['id']}` ({row['name']}): pred={row['predicted']} / human={row['human']} — {row['rationale']}"
            )
    return "\n".join(lines) + "\n"


def merge_tones_into_catalog(
    catalog: dict,
    tone_records: list[dict],
    require_reviewed: bool = True,
) -> tuple[dict, dict]:
    """기존 카탈로그 항목의 다른 필드는 건드리지 않고 tones/tone_basis만 병합한다."""
    by_id: dict[str, dict] = {}
    skipped_invalid = 0
    for rec in tone_records:
        item_id = str(rec.get("id") or "")
        tones = rec.get("tones")
        basis = rec.get("tone_basis")
        if not item_id or not isinstance(tones, list):
            skipped_invalid += 1
            continue
        if not validate_tone_basis(basis, require_reviewed=require_reviewed):
            skipped_invalid += 1
            continue
        valid_tones = []
        for t in tones:
            key = str(t).strip().lower()
            if key in TONE_TAXONOMY and key not in valid_tones:
                valid_tones.append(key)
            if len(valid_tones) >= MAX_TONES:
                break
        by_id[item_id] = {"tones": valid_tones, "tone_basis": basis}

    updated = 0
    new_items = []
    for item in catalog.get("items") or []:
        cloned = dict(item)
        patch = by_id.get(str(cloned.get("id") or ""))
        if patch is not None and cloned.get("license_scope") != "blocked":
            cloned["tones"] = patch["tones"]
            cloned["tone_basis"] = patch["tone_basis"]
            updated += 1
        new_items.append(cloned)

    merged = dict(catalog)
    merged["items"] = new_items
    return merged, {"updated": updated, "skipped_invalid": skipped_invalid}


def _fetch_items_from_hub(hub_url: str, page_size: int = 100) -> list[dict]:
    items: list[dict] = []
    offset = 0
    base = hub_url.rstrip("/")
    while True:
        url = f"{base}/api/items?limit={page_size}&offset={offset}"
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        batch = data.get("items") or []
        items.extend(batch)
        total = int(data.get("total") or len(items))
        if not batch or len(items) >= total:
            break
        offset += len(batch)
    return items


def _image_to_data_url(path: str) -> str:
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    mime = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext or 'png'}"
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _call_vision_api(
    api_base: str,
    model: str,
    prompt: str,
    image_url_or_data: str,
    api_key: str = "",
) -> str:
    endpoint = api_base.rstrip("/") + "/v1/chat/completions"
    payload = {
        "model": model,
        "temperature": 0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_url_or_data}},
                ],
            }
        ],
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body["choices"][0]["message"]["content"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ASSET-14 에칭·톤 vision 태깅 도구")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sample = sub.add_parser("sample", help="sha256(id) 상위 N건 샘플 추출")
    p_sample.add_argument("--catalog", default="", help="catalog.json 경로")
    p_sample.add_argument("--hub-url", default="", help="Asset Hub URL (예: http://100.82.121.40:34920)")
    p_sample.add_argument("--limit", type=int, default=50)
    p_sample.add_argument("--out", required=True, help="출력 JSON 경로")

    p_tag = sub.add_parser("tag", help="vision 모델로 샘플 태깅")
    p_tag.add_argument("--samples", required=True, help="샘플 목록 JSON 경로")
    p_tag.add_argument("--api-base", default="http://127.0.0.1:38107", help="cliproxy/OpenAI 호환 URL")
    p_tag.add_argument("--model", default="gemini-2.5-flash")
    p_tag.add_argument("--api-key", default=os.environ.get("CLIPROXY_API_KEY", ""))
    p_tag.add_argument("--image-url-template", default="", help="예: http://100.82.121.40:34920/api/image/{id}/thumbnail")
    p_tag.add_argument("--library-root", default="")
    p_tag.add_argument("--dry-run", action="store_true")
    p_tag.add_argument("--out", required=True)

    p_eval = sub.add_parser("evaluate", help="사람 검수와 일치율 비교")
    p_eval.add_argument("--predictions", required=True)
    p_eval.add_argument("--reviews", required=True)
    p_eval.add_argument("--out-json", required=True)
    p_eval.add_argument("--out-md", required=True)

    p_merge = sub.add_parser("merge", help="검수 완료된 tones/tone_basis를 catalog.json에 병합")
    p_merge.add_argument("--catalog", required=True)
    p_merge.add_argument("--tones", required=True)
    p_merge.add_argument("--out", required=True)
    p_merge.add_argument("--allow-unreviewed", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "sample":
        if args.catalog:
            items = json.load(open(args.catalog, encoding="utf-8")).get("items") or []
        elif args.hub_url:
            items = _fetch_items_from_hub(args.hub_url)
        else:
            raise SystemExit("--catalog 또는 --hub-url 중 하나가 필요합니다.")
        picked = select_spike_sample(items, limit=args.limit)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump({"count": len(picked), "items": picked}, f, ensure_ascii=False, indent=2)
        print(f"샘플 {len(picked)}건 저장: {args.out}")
        return 0

    if args.cmd == "tag":
        raw = json.load(open(args.samples, encoding="utf-8"))
        samples = raw.get("items") if isinstance(raw, dict) else raw
        results = []
        for item in samples:
            item_id = item["id"]
            prompt = build_prompt(item.get("name") or "")
            if args.dry_run:
                results.append({"id": item_id, "name": item.get("name"), "tones": [], "rationale": "dry-run"})
                continue
            if args.image_url_template:
                img = args.image_url_template.format(id=item_id)
            elif item.get("path"):
                path = item["path"]
                if args.library_root and not os.path.isabs(path):
                    path = os.path.join(args.library_root, path)
                img = _image_to_data_url(path)
            else:
                raise SystemExit(f"이미지 경로/URL 없음: {item_id}")

            reply = _call_vision_api(args.api_base, args.model, prompt, img, api_key=args.api_key)
            tones, rationale = parse_tone_response(reply)
            results.append(
                {
                    "id": item_id,
                    "name": item.get("name"),
                    "tones": tones,
                    "rationale": rationale,
                    "tone_basis": build_tone_basis(model=args.model),
                }
            )
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
        print(f"태깅 {len(results)}건 저장: {args.out}")
        return 0

    if args.cmd == "evaluate":
        preds = json.load(open(args.predictions, encoding="utf-8"))
        revs = json.load(open(args.reviews, encoding="utf-8"))
        res = evaluate_agreement(preds, revs)
        with open(args.out_json, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
        with open(args.out_md, "w", encoding="utf-8") as f:
            f.write(format_spike_report_md(res))
        print(f"일치율 {res['top1_rate'] * 100:.1f}% ({'PASS' if res['passed'] else 'FAIL'})")
        return 0 if res["passed"] else 1

    if args.cmd == "merge":
        catalog = json.load(open(args.catalog, encoding="utf-8"))
        tones = json.load(open(args.tones, encoding="utf-8"))
        merged, stats = merge_tones_into_catalog(
            catalog, tones, require_reviewed=not args.allow_unreviewed
        )
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=1)
        print(json.dumps(stats, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
