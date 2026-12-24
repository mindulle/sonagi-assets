#!/usr/bin/env python3
"""§14 VLM 메타 태깅 JSON 스키마 검증기.

정본: `Sonagi-Design-Pipeline-Roadmap.md` §14 (2026-12-23).
소스별 분기(`research-winner` / `sonagi-assets`)와 고정 enum을 엄격 검증하고,
결정론적 CIELAB 색 추출 같은 후처리 필드는 선택 슬롯(`cielab_palette`)으로 분리한다.
"""

from __future__ import annotations

import json
from typing import Any

SOURCES = ("research-winner", "sonagi-assets")
GENRES = ("b2b-saas", "d2c-commerce", "package-print", "studio-creative")
MEDIUMS = ("product-ui", "editorial-web", "motion-video", "game-vfx")
WHITESPACE_BANDS = ("tight", "balanced", "airy")
POLARITIES = ("light", "dark", "mixed")
OUTCOMES = ("winner", "non_winner")

COMMON_REQUIRED_FIELDS = (
    "asset_id",
    "source",
    "genre",
    "medium",
    "license_scope",
    "industry",
    "mood",
    "layout_structure",
    "whitespace_band",
    "polarity",
    "cliches_to_avoid",
)

# VLM 태그와 분리해 둘 수 있는 선택 확장 슬롯(결정론적 CIELAB 등).
OPTIONAL_EXTENSION_FIELDS = ("cielab_palette", "tagging_meta")


class SchemaError(ValueError):
    """레코드가 §14 스키마를 위반했을 때 사용하는 예외."""

    def __init__(self, errors: list[str]):
        self.errors = errors
        super().__init__("; ".join(errors))


def _is_non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def normalize_record(record: dict) -> dict:
    """생략 가능한 nullable 필드를 None으로 정규화한 사본을 반환한다."""
    if not isinstance(record, dict):
        return record
    out = dict(record)
    source = out.get("source")
    if source == "sonagi-assets":
        # §14: contest_group_id/outcome은 생략 시 None으로 정규화한다.
        out.setdefault("contest_group_id", None)
        out.setdefault("outcome", None)
    elif source == "research-winner":
        # §14: best_use_case는 null 또는 선택 문자열이다.
        out.setdefault("best_use_case", None)
    return out


def validate_record(record: dict, *, normalize: bool = True) -> list[str]:
    """레코드의 스키마 오류 목록을 반환한다(빈 리스트 = PASS)."""
    if not isinstance(record, dict):
        return ["record must be a JSON object"]

    original = record
    rec = normalize_record(record) if normalize else record
    errors: list[str] = []

    for field in COMMON_REQUIRED_FIELDS:
        if field not in rec:
            errors.append(f"{field}: required field is missing")

    if "asset_id" in rec and not _is_non_empty_str(rec.get("asset_id")):
        errors.append("asset_id: must be a non-empty string")

    source = rec.get("source")
    if "source" in rec and source not in SOURCES:
        errors.append(f"source: must be one of {list(SOURCES)}")

    if "genre" in rec and rec.get("genre") not in GENRES:
        errors.append(f"genre: must be one of {list(GENRES)}")

    if "medium" in rec and rec.get("medium") not in MEDIUMS:
        errors.append(f"medium: must be one of {list(MEDIUMS)}")

    if "license_scope" in rec:
        license_scope = rec.get("license_scope")
        if not _is_non_empty_str(license_scope):
            errors.append("license_scope: must be a non-empty string")
        elif source == "sonagi-assets" and license_scope != "bundle":
            errors.append("license_scope: must be 'bundle' when source is 'sonagi-assets'")

    for field in ("industry", "mood", "layout_structure"):
        if field in rec and not _is_non_empty_str(rec.get(field)):
            errors.append(f"{field}: must be a non-empty string")

    if "whitespace_band" in rec and rec.get("whitespace_band") not in WHITESPACE_BANDS:
        errors.append(f"whitespace_band: must be one of {list(WHITESPACE_BANDS)}")

    if "polarity" in rec and rec.get("polarity") not in POLARITIES:
        errors.append(f"polarity: must be one of {list(POLARITIES)}")

    if "cliches_to_avoid" in rec:
        cliches = rec.get("cliches_to_avoid")
        if not isinstance(cliches, list) or not cliches:
            errors.append("cliches_to_avoid: must be a non-empty list")
        else:
            for idx, item in enumerate(cliches):
                if not _is_non_empty_str(item):
                    errors.append(f"cliches_to_avoid[{idx}]: must be a non-empty string")

    if source == "research-winner":
        if not _is_non_empty_str(rec.get("winning_rationale")):
            errors.append("winning_rationale: required non-empty string for source='research-winner'")
        if not _is_non_empty_str(rec.get("contest_group_id")):
            errors.append("contest_group_id: required non-empty string for source='research-winner'")
        if rec.get("outcome") not in OUTCOMES:
            errors.append(f"outcome: must be one of {list(OUTCOMES)} for source='research-winner'")
        best_use_case = rec.get("best_use_case")
        if best_use_case is not None and not _is_non_empty_str(best_use_case):
            errors.append("best_use_case: must be null or a non-empty string for source='research-winner'")
    elif source == "sonagi-assets":
        # VLM 환각 방지 가드: winning_rationale은 키가 존재하고 반드시 null이어야 한다.
        if "winning_rationale" not in original:
            errors.append("winning_rationale: must be explicitly null for source='sonagi-assets'")
        elif rec.get("winning_rationale") is not None:
            errors.append("winning_rationale: must be null for source='sonagi-assets'")
        if not _is_non_empty_str(rec.get("best_use_case")):
            errors.append("best_use_case: required non-empty string for source='sonagi-assets'")
        if rec.get("contest_group_id") is not None:
            errors.append("contest_group_id: must be null for source='sonagi-assets'")
        if rec.get("outcome") is not None:
            errors.append("outcome: must be null for source='sonagi-assets'")

    if "cielab_palette" in rec and rec["cielab_palette"] is not None:
        palette = rec["cielab_palette"]
        if not isinstance(palette, (dict, list)):
            errors.append("cielab_palette: must be null, an object, or a list when present")

    return errors


def is_valid_record(record: dict) -> bool:
    return not validate_record(record)


def assert_valid_record(record: dict) -> dict:
    """검증 실패 시 SchemaError를 던지고, 성공 시 정규화된 레코드를 반환한다."""
    normalized = normalize_record(record)
    errors = validate_record(normalized, normalize=False)
    if errors:
        raise SchemaError(errors)
    return normalized


def validate_jsonl_file(path: str) -> dict:
    """JSONL 파일을 한 줄씩 검증해 요약을 반환한다."""
    total = 0
    valid = 0
    invalid: list[dict] = []
    with open(path, encoding="utf-8") as f:
        for line_no, raw in enumerate(f, 1):
            if not raw.strip():
                continue
            total += 1
            try:
                record = json.loads(raw)
            except json.JSONDecodeError as exc:
                invalid.append({"line": line_no, "asset_id": None, "errors": [f"json: {exc}"]})
                continue
            errors = validate_record(record)
            if errors:
                asset_id = record.get("asset_id") if isinstance(record, dict) else None
                invalid.append({"line": line_no, "asset_id": asset_id, "errors": errors})
            else:
                valid += 1
    return {"total": total, "valid": valid, "invalid": invalid, "all_valid": total > 0 and valid == total}


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="§14 VLM 메타 태깅 JSONL 스키마 검증기")
    parser.add_argument("path", help="검증할 JSONL 경로")
    args = parser.parse_args(argv)
    result = validate_jsonl_file(args.path)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["all_valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
