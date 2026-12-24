#!/usr/bin/env python3
"""§14 VLM 메타 태깅 배치 실행 스크립트 초안 (드라이런 우선 · 안전 잠금).

- 기본 모드는 `--dry-run` 이며 외부 API 호출은 0건이다.
- `--execute` 는 `--confirm-quota-approved` 와 표준 API 키
  (`GEMINI_API_KEY` 또는 `OPENAI_API_KEY`) 가 모두 있을 때만 열린다(fail-closed).
- 결과는 JSONL 체크포인트에 append하고, 이미 처리된 `asset_id` 는 건너뛰어
  중단 후 멱등 재개가 가능하다.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

try:
    from scripts.vlm_meta_schema import GENRES, MEDIUMS, POLARITIES, SOURCES, WHITESPACE_BANDS, validate_record
except ImportError:  # direct script execution from scripts/
    from vlm_meta_schema import GENRES, MEDIUMS, POLARITIES, SOURCES, WHITESPACE_BANDS, validate_record

PROMPT_VERSION = "vlm-meta-1"
MOCK_MODEL = "mock-fixture-vlm-meta-1"
DEFAULT_MODELS = {"openai": "gpt-4o-mini", "gemini": "gemini-2.5-flash"}
DEFAULT_OPENAI_BASE = "https://api.openai.com"
DEFAULT_GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"

INDUSTRIES = (
    "B2B SaaS · 업무 자동화",
    "D2C 커머스 · 라이프스타일",
    "패키지 인쇄 · 식음료",
    "스튜디오 · 크리에이티브 포트폴리오",
)
MOODS = ("절제된 클리어", "따뜻한 편집", "대담한 대비", "고요한 미니멀")
LAYOUTS = (
    "비대칭 2단 + 여백 중심 히어로",
    "중앙 정렬 카드 그리드",
    "매거진형 3단 컬럼",
    "풀블리드 이미지 + 오버레이 캡션",
)
CLICHES = (
    "보라색 그라디언트 버튼 남발",
    "의미 없는 3D 유리 구체",
    "과장된 네온 글로우",
    "획일적인 아이콘 3열 카드",
)


def map_image_path(path: str, image_root: str | None) -> str:
    if not path:
        return ""
    if image_root and path.startswith("/app/data/"):
        return os.path.join(image_root.rstrip("/"), path[len("/app/data/") :])
    return path


def resolve_payload_image(item: dict, image_root: str | None = None) -> tuple[str, dict]:
    """실제 VLM 페이로드에 넣을 이미지 경로(썸네일 우선)와 존재 확인 결과를 반환한다."""
    original_raw = str(item.get("image_path") or "")
    thumb_raw = str(item.get("thumbnail_path") or "")
    original_resolved = map_image_path(original_raw, image_root)
    thumb_resolved = map_image_path(thumb_raw, image_root)
    original_exists = bool(original_resolved) and os.path.isfile(original_resolved)
    thumb_exists = bool(thumb_resolved) and os.path.isfile(thumb_resolved)
    if thumb_exists:
        payload_path = thumb_resolved
    elif original_exists:
        payload_path = original_resolved
    else:
        payload_path = thumb_resolved or original_resolved
    check = {
        "original_path": original_raw,
        "original_resolved": original_resolved,
        "original_exists": original_exists,
        "thumbnail_path": thumb_raw,
        "thumbnail_resolved": thumb_resolved,
        "thumbnail_exists": thumb_exists,
        "payload_image_path": payload_path,
    }
    return payload_path, check


def build_prompt(item: dict) -> str:
    """§14 스키마와 소스별 분기 규칙을 담은 프롬프트를 생성한다."""
    source = str(item.get("source") or "sonagi-assets")
    lines = [
        "너는 디자인 자산 메타 태깅 교사다. 이미지 1컷을 보고 아래 JSON 객체만 출력하세요.",
        "코드펜스·설명 문장 없이 순수 JSON만 출력합니다.",
        "",
        "필수 공통 필드:",
        f'- asset_id: "{item.get("asset_id") or ""}" (그대로 유지)',
        f'- source: "{source}"',
        f"- genre: {list(GENRES)} 중 하나",
        f"- medium: {list(MEDIUMS)} 중 하나",
        "- license_scope: source='sonagi-assets'이면 반드시 'bundle'",
        "- industry: 업종 자유 서술(non-empty)",
        "- mood: 무드/톤 자유 서술(non-empty)",
        "- layout_structure: 레이아웃 구조 자유 서술(non-empty)",
        f"- whitespace_band: {list(WHITESPACE_BANDS)} 중 하나",
        f"- polarity: {list(POLARITIES)} 중 하나",
        "- cliches_to_avoid: 피해야 할 클리셰 문자열 배열(1개 이상)",
        "",
        "소스별 분기:",
    ]
    if source == "sonagi-assets":
        lines.extend(
            [
                "- best_use_case: 적합 용도(non-empty, 필수)",
                "- winning_rationale: 반드시 null (값을 지어내지 마세요)",
                "- contest_group_id: null",
                "- outcome: null",
            ]
        )
    else:
        lines.extend(
            [
                "- winning_rationale: 선정 근거(non-empty, 필수)",
                "- contest_group_id: 동일 콘테스트 그룹 ID(non-empty, 필수)",
                "- outcome: 'winner' 또는 'non_winner' (필수)",
                "- best_use_case: null 또는 적합 용도 문자열",
            ]
        )
    lines.extend(
        [
            "",
            "참고 메타(추측 보조용, 확정 근거 아님):",
            json.dumps(
                {
                    "name": item.get("name"),
                    "ext": item.get("ext"),
                    "category": item.get("category"),
                    "set": item.get("set"),
                    "style": item.get("style"),
                    "palette": item.get("palette"),
                    "topics": item.get("topics"),
                },
                ensure_ascii=False,
            ),
        ]
    )
    return "\n".join(lines)


def _pick(values: tuple, digest: bytes, offset: int):
    return values[digest[offset] % len(values)]


def build_mock_record(item: dict) -> dict:
    """asset_id 기반 결정론적 mock/fixture 응답(§14 스키마 통과)."""
    asset_id = str(item.get("asset_id") or "")
    source = str(item.get("source") or "sonagi-assets")
    if source not in SOURCES:
        source = "sonagi-assets"
    digest = hashlib.sha256(f"vlm-mock:{asset_id}".encode("utf-8")).digest()
    record: dict = {
        "asset_id": asset_id,
        "source": source,
        "genre": _pick(GENRES, digest, 0),
        "medium": _pick(MEDIUMS, digest, 1),
        "license_scope": str(item.get("license_scope") or "bundle") if source == "sonagi-assets" else str(item.get("license_scope") or "bundle"),
        "industry": _pick(INDUSTRIES, digest, 2),
        "mood": _pick(MOODS, digest, 3),
        "layout_structure": _pick(LAYOUTS, digest, 4),
        "whitespace_band": _pick(WHITESPACE_BANDS, digest, 5),
        "polarity": _pick(POLARITIES, digest, 6),
        "cliches_to_avoid": [_pick(CLICHES, digest, 7)],
    }
    if source == "sonagi-assets":
        record.update(
            {
                "best_use_case": "웹 랜딩·브랜딩 히어로의 보조 일러스트/사진 컷",
                "winning_rationale": None,
                "contest_group_id": None,
                "outcome": None,
            }
        )
    else:
        record.update(
            {
                "best_use_case": item.get("best_use_case"),
                "winning_rationale": item.get("winning_rationale") or "동일 콘테스트 대비 구도·가독성·브랜드 적합도 우세",
                "contest_group_id": item.get("contest_group_id") or f"contest-{asset_id[:12]}",
                "outcome": item.get("outcome") or "winner",
            }
        )
    return record


def parse_model_json(raw: str) -> dict:
    """모델 응답 문자열에서 JSON 객체를 추출한다."""
    text = (raw or "").strip()
    if text.startswith("```"):
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start and not text.startswith("{"):
            text = text[start : end + 1]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("모델 응답이 JSON 객체가 아닙니다.")
    return data


def resolve_execute_config(
    *,
    provider: str,
    model: str,
    confirm_quota_approved: bool,
    environ: dict | None = None,
) -> dict:
    """`--execute` 안전 잠금. 확인 플래그·표준 API 키가 모두 없으면 즉시 거부한다."""
    if not confirm_quota_approved:
        raise SystemExit("--execute 는 --confirm-quota-approved 를 명시해야만 실행됩니다. 쿼터 승인 전에는 기본 --dry-run 만 사용하세요.")
    env = os.environ if environ is None else environ
    openai_key = str(env.get("OPENAI_API_KEY") or "").strip()
    gemini_key = str(env.get("GEMINI_API_KEY") or "").strip()
    resolved_provider = provider
    if resolved_provider == "auto":
        if openai_key:
            resolved_provider = "openai"
        elif gemini_key:
            resolved_provider = "gemini"
        else:
            resolved_provider = ""
    if resolved_provider == "openai" and not openai_key:
        raise SystemExit("OPENAI_API_KEY가 없어 --execute 를 중단합니다(fail-closed).")
    if resolved_provider == "gemini" and not gemini_key:
        raise SystemExit("GEMINI_API_KEY가 없어 --execute 를 중단합니다(fail-closed).")
    if not resolved_provider:
        raise SystemExit("표준 API 키(GEMINI_API_KEY 또는 OPENAI_API_KEY)가 없어 --execute 를 중단합니다(fail-closed).")
    env_model_key = "OPENAI_MODEL" if resolved_provider == "openai" else "GEMINI_MODEL"
    resolved_model = model or str(env.get(env_model_key) or "").strip() or DEFAULT_MODELS[resolved_provider]
    return {
        "provider": resolved_provider,
        "model": resolved_model,
        "api_key": openai_key if resolved_provider == "openai" else gemini_key,
        "api_base": (
            str(env.get("OPENAI_BASE_URL") or "").strip() or DEFAULT_OPENAI_BASE
            if resolved_provider == "openai"
            else str(env.get("GEMINI_BASE_URL") or "").strip() or DEFAULT_GEMINI_BASE
        ),
    }


def _image_to_data_url(path: str) -> str:
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext == "svg":
        mime = "image/svg+xml"
    elif ext in ("jpg", "jpeg"):
        mime = "image/jpeg"
    else:
        mime = f"image/{ext or 'png'}"
    with open(path, "rb") as f:
        encoded = base64.b64encode(f.read()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _post_json(url: str, payload: dict, headers: dict) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode("utf-8"))


def call_model(
    provider: str,
    model: str,
    api_key: str,
    api_base: str,
    prompt: str,
    image_path: str,
) -> str:
    """표준 API(OpenAI Chat Completions / Gemini generateContent) 경로로 1건 호출."""
    data_url = _image_to_data_url(image_path)
    if provider == "openai":
        base = api_base.rstrip("/")
        if not base.endswith("/v1"):
            base += "/v1"
        payload = {
            "model": model,
            "temperature": 0,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            ],
        }
        body = _post_json(
            f"{base}/chat/completions",
            payload,
            {"Authorization": f"Bearer {api_key}"},
        )
        return body["choices"][0]["message"]["content"]
    if provider == "gemini":
        base = api_base.rstrip("/")
        endpoint = f"{base}/models/{model}:generateContent?key={api_key}"
        mime = data_url.split(";", 1)[0].split(":", 1)[1]
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": prompt},
                        {"inline_data": {"mime_type": mime, "data": data_url.split(",", 1)[1]}},
                    ]
                }
            ],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
        }
        body = _post_json(endpoint, payload, {})
        return body["candidates"][0]["content"]["parts"][0]["text"]
    raise ValueError(f"지원하지 않는 provider: {provider}")


def load_manifest(path: str) -> list[dict]:
    records: list[dict] = []
    with open(path, encoding="utf-8") as f:
        for line_no, raw in enumerate(f, 1):
            if not raw.strip():
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(f"manifest {line_no}행 JSON 오류: {exc}") from exc
            if not isinstance(data, dict) or not data.get("asset_id"):
                raise ValueError(f"manifest {line_no}행에 asset_id가 없습니다.")
            records.append(data)
    return records


def load_processed_ids(path: str) -> set[str]:
    if not os.path.isfile(path):
        return set()
    processed: set[str] = set()
    with open(path, encoding="utf-8") as f:
        for line_no, raw in enumerate(f, 1):
            if not raw.strip():
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(f"체크포인트 {line_no}행이 손상되었습니다: {exc}") from exc
            if isinstance(data, dict) and data.get("asset_id"):
                processed.add(str(data["asset_id"]))
    return processed


def append_jsonl(path: str, record: dict) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
        f.flush()


def _call_with_retries(
    call_fn,
    *,
    max_retries: int,
    retry_delay: float,
) -> str:
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return call_fn()
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError, KeyError) as exc:
            last_exc = exc
            if attempt >= max_retries:
                break
            time.sleep(retry_delay * (attempt + 1))
    raise RuntimeError(f"모델 호출 실패: {last_exc}")


def run_batch(
    *,
    manifest_path: str,
    out_path: str,
    limit: int,
    execute: bool,
    confirm_quota_approved: bool,
    provider: str = "auto",
    model: str = "",
    image_root: str | None = None,
    max_retries: int = 2,
    retry_delay: float = 1.0,
    environ: dict | None = None,
) -> dict:
    # 안전 잠금을 파일/네트워크 부작용보다 먼저 통과시킨다(fail-closed).
    config = (
        resolve_execute_config(
            provider=provider,
            model=model,
            confirm_quota_approved=confirm_quota_approved,
            environ=environ,
        )
        if execute
        else None
    )
    manifest = load_manifest(manifest_path)
    processed_ids = load_processed_ids(out_path)
    already_processed = sum(1 for item in manifest if str(item.get("asset_id")) in processed_ids)

    selected: list[dict] = []
    for item in manifest:
        if str(item.get("asset_id")) in processed_ids:
            continue
        if limit > 0 and len(selected) >= limit:
            break
        selected.append(item)

    mode = "execute" if execute else "dry-run"
    effective_model = config["model"] if config else MOCK_MODEL
    processed_asset_ids: list[str] = []
    failed: list[dict] = []
    skipped_missing_image: list[str] = []

    for item in selected:
        asset_id = str(item.get("asset_id"))
        payload_image_path, image_check = resolve_payload_image(item, image_root)
        prompt = build_prompt(item)
        if execute and not os.path.isfile(payload_image_path):
            skipped_missing_image.append(asset_id)
            continue
        try:
            if execute:
                assert config is not None
                raw = _call_with_retries(
                    lambda: call_model(
                        config["provider"],
                        config["model"],
                        config["api_key"],
                        config["api_base"],
                        prompt,
                        payload_image_path,
                    ),
                    max_retries=max_retries,
                    retry_delay=retry_delay,
                )
                record = parse_model_json(raw)
            else:
                record = build_mock_record(item)
            record = dict(record)
            record.setdefault("tagging_meta", {})
            if isinstance(record["tagging_meta"], dict):
                record["tagging_meta"].update(
                    {
                        "mode": mode,
                        "model": effective_model,
                        "prompt_version": PROMPT_VERSION,
                        "image_check": image_check,
                    }
                )
            errors = validate_record(record)
            if errors:
                failed.append({"asset_id": asset_id, "errors": errors})
                continue
            append_jsonl(out_path, record)
            processed_ids.add(asset_id)
            processed_asset_ids.append(asset_id)
        except Exception as exc:  # noqa: BLE001 - 개별 실패는 체크포인트에 남기고 continue
            failed.append({"asset_id": asset_id, "errors": [str(exc)]})

    summary = {
        "mode": mode,
        "manifest": manifest_path,
        "out": out_path,
        "manifest_total": len(manifest),
        "already_processed": already_processed,
        "selected": len(selected),
        "processed": len(processed_asset_ids),
        "processed_asset_ids": processed_asset_ids,
        "failed": failed,
        "skipped_missing_image": skipped_missing_image,
        "provider": config["provider"] if config else None,
        "model": effective_model,
        "prompt_version": PROMPT_VERSION,
        "image_root": image_root,
    }
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="§14 VLM 메타 태깅 배치 러너(드라이런 기본 · --execute 안전 잠금)")
    parser.add_argument("--manifest", required=True, help="매니페스트 JSONL 경로")
    parser.add_argument("--out", required=True, help="체크포인트 JSONL 출력 경로(append/resume)")
    parser.add_argument("--limit", type=int, default=3, help="이번 실행에서 새로 처리할 최대 건수(0=전체, 기본 3)")
    parser.add_argument("--dry-run", action="store_true", help="기본 모드: 외부 API 호출 0건")
    parser.add_argument("--execute", action="store_true", help="실제 실행(--confirm-quota-approved + API 키 필요)")
    parser.add_argument("--confirm-quota-approved", action="store_true", help="소유자 쿼터 승인 확인 플래그")
    parser.add_argument("--provider", choices=("auto", "openai", "gemini"), default="auto")
    parser.add_argument("--model", default="", help="모델명(생략 시 환경변수/기본값)")
    parser.add_argument("--image-root", default=None, help="/app/data 경로를 로컬 미러로 매핑할 루트")
    parser.add_argument("--max-retries", type=int, default=2)
    parser.add_argument("--retry-delay", type=float, default=1.0)
    parser.add_argument("--report-out", default="", help="선택: 실행 요약 JSON 저장 경로")
    args = parser.parse_args(argv)

    if args.dry_run and args.execute:
        parser.error("--dry-run and --execute are mutually exclusive")
    if args.limit < 0:
        parser.error("--limit must be >= 0")
    execute = bool(args.execute) and not args.dry_run

    summary = run_batch(
        manifest_path=args.manifest,
        out_path=args.out,
        limit=args.limit,
        execute=execute,
        confirm_quota_approved=args.confirm_quota_approved,
        provider=args.provider,
        model=args.model,
        image_root=args.image_root,
        max_retries=args.max_retries,
        retry_delay=args.retry_delay,
    )
    if args.report_out:
        Path(args.report_out).parent.mkdir(parents=True, exist_ok=True)
        with open(args.report_out, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
            f.write("\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 1 if summary["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
