#!/usr/bin/env python3
"""sonagi-assets 저유지보수 3단 등급(A / B / X) 판별기 및 generated-approved 편입 가드.

- 별도 데몬·수동 별점 없이 `config/tier_rules.yaml` + `config/tier_overrides.yaml`만으로
  등급을 결정한다. 클릭/사용 빈도는 등급에 영향을 주지 않는다.
- `license_scope != "bundle"`은 최우선으로 강제 `X`이며 오버라이드로도 승격할 수 없다.
- `B` 팩 원본은 오버라이드로도 `A`로 승격되지 않는다.
- `generated-approved/` 편입 레코드는 소유자 승인·재사용 가능·비의뢰처 전용을 강제하고
  `derived_from` 원본의 등급 오버라이드를 `A`로 승격하지 않는다.
"""

from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RULES_PATH = ROOT / "config/tier_rules.yaml"
DEFAULT_OVERRIDES_PATH = ROOT / "config/tier_overrides.yaml"

ALLOWED_TIERS = ("A", "B", "X")
SURFACE_ARTISAN_PRODUCTION = "artisan-production"
SURFACE_DRAW_SKETCH = "draw-sketch"
GENERATED_APPROVED_PREFIX = "generated-approved/"
GENERATED_APPROVED_PACK = "generated-approved"


def _load_yaml(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"YAML root must be a mapping: {path}")
    return data


def load_rules(path: str | Path | None = None) -> dict:
    return _load_yaml(path or DEFAULT_RULES_PATH)


def load_overrides(path: str | Path | None = None) -> dict:
    return _load_yaml(path or DEFAULT_OVERRIDES_PATH)


def _coerce_rules(rules: dict | str | Path | None) -> dict:
    if rules is None:
        return load_rules()
    if isinstance(rules, (str, Path)):
        return load_rules(rules)
    if not isinstance(rules, dict):
        raise ValueError("rules must be a mapping or path")
    return rules


def _coerce_overrides(overrides: dict | str | Path | None) -> dict:
    if overrides is None:
        return load_overrides()
    if isinstance(overrides, (str, Path)):
        return load_overrides(overrides)
    if not isinstance(overrides, dict):
        raise ValueError("overrides must be a mapping or path")
    return overrides


def _iter_pack_entries(rules: dict) -> dict[str, str]:
    """`rules`에서 팩 → 기본 등급 매핑을 평탄화한다."""
    mapping: dict[str, str] = {}
    if "packs" in rules:
        packs = rules["packs"]
        if isinstance(packs, dict):
            for key, value in packs.items():
                if isinstance(value, list):
                    tier = str(key)
                    if tier not in ALLOWED_TIERS:
                        raise ValueError(f"unknown tier key in packs: {tier}")
                    for pack in value:
                        mapping[str(pack)] = tier
                elif isinstance(value, str):
                    if value not in ALLOWED_TIERS:
                        raise ValueError(f"invalid tier for pack {key}: {value}")
                    mapping[str(key)] = value
                else:
                    raise ValueError(f"invalid packs entry for {key}")
        elif isinstance(packs, list):
            for item in packs:
                if not isinstance(item, dict) or "pack" not in item or "tier" not in item:
                    raise ValueError("packs list items must contain pack and tier")
                tier = str(item["tier"])
                if tier not in ALLOWED_TIERS:
                    raise ValueError(f"invalid tier for pack {item['pack']}: {tier}")
                mapping[str(item["pack"])] = tier
        else:
            raise ValueError("rules.packs must be a mapping or list")
    elif "pack_defaults" in rules:
        defaults = rules["pack_defaults"]
        if not isinstance(defaults, dict):
            raise ValueError("rules.pack_defaults must be a mapping")
        for pack, tier in defaults.items():
            tier = str(tier)
            if tier not in ALLOWED_TIERS:
                raise ValueError(f"invalid tier for pack {pack}: {tier}")
            mapping[str(pack)] = tier
    else:
        for tier in ALLOWED_TIERS:
            packs = rules.get(tier)
            if packs is None:
                continue
            if not isinstance(packs, list):
                raise ValueError(f"rules.{tier} must be a list")
            for pack in packs:
                mapping[str(pack)] = tier
    return mapping


def _pack_from_asset(asset: dict) -> str:
    for key in ("pack", "source_pack", "set"):
        value = asset.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    meta = asset.get("tagging_meta")
    if isinstance(meta, dict):
        value = meta.get("pack")
        if isinstance(value, str) and value.strip():
            return value.strip()
    storage_prefix = asset.get("storage_prefix")
    if isinstance(storage_prefix, str) and storage_prefix.strip().startswith(GENERATED_APPROVED_PREFIX):
        return GENERATED_APPROVED_PACK
    tags = asset.get("tags")
    if isinstance(tags, list):
        for prefix in ("set:", "src:", "pack:"):
            for tag in tags:
                if isinstance(tag, str) and tag.startswith(prefix) and tag[len(prefix) :].strip():
                    return tag[len(prefix) :].strip()
    return "(unregistered)"


def _base_tier(asset: dict, rules: dict) -> str:
    pack_map = _iter_pack_entries(rules)
    pack = _pack_from_asset(asset)
    default = str(rules.get("unregistered_pack_default") or "B")
    if default not in ALLOWED_TIERS:
        default = "B"
    return pack_map.get(pack, default)


def _lookup_override(overrides: dict, asset_id: str | None) -> str | None:
    if not asset_id:
        return None
    source = overrides.get("overrides", overrides) if isinstance(overrides, dict) else overrides
    if isinstance(source, dict):
        value = source.get(asset_id)
        if value is None:
            return None
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            tier = value.get("tier")
            return str(tier) if tier is not None else None
        return None
    if isinstance(source, list):
        for item in source:
            if isinstance(item, dict) and str(item.get("asset_id") or item.get("id")) == asset_id:
                tier = item.get("tier")
                return str(tier) if tier is not None else None
    return None


def resolve_tier(asset: dict, rules: dict | str | Path | None = None, overrides: dict | str | Path | None = None) -> str:
    """에셋의 최종 등급(`A` | `B` | `X`)을 반환한다.

    우선순위:
    1. `license_scope != "bundle"` → 무조건 `X` (오버라이드로도 승격 불가)
    2. `tier_overrides`에 `asset_id`가 있으면 강등 적용(단, `B`/비-`A` 원본의 `A` 승격은 금지)
    3. `tier_rules`의 팩 기본값(미등록 팩은 `B`)
    """
    if not isinstance(asset, dict):
        raise ValueError("asset must be a mapping")
    # 1. 최우선 라이선스 가드 — 오버라이드보다 앞서며 어떤 경우에도 승격 불가.
    if asset.get("license_scope") != "bundle":
        return "X"

    rules_map = _coerce_rules(rules)
    overrides_map = _coerce_overrides(overrides)
    base = _base_tier(asset, rules_map)

    # 2. asset_id 예외/강등.
    override = _lookup_override(overrides_map, asset.get("asset_id") if isinstance(asset.get("asset_id"), str) else None)
    if override is None:
        return base
    if override not in ALLOWED_TIERS:
        raise ValueError(f"invalid override tier: {override}")
    if override == "A" and base != "A":
        # B(또는 X) 원본을 오버라이드로 A 승격하는 규칙 위반 방지.
        return base
    return override


def _allowed_tiers_for_surface(rules: dict, surface: str) -> set[str]:
    policy = rules.get("policy") if isinstance(rules.get("policy"), dict) else {}
    if surface == SURFACE_ARTISAN_PRODUCTION:
        allowed = policy.get("artisan_production_allowed", ["A"])
    elif surface == SURFACE_DRAW_SKETCH:
        allowed = policy.get("draw_sketch_allowed", ["A", "B"])
    else:
        raise ValueError(f"unknown surface: {surface}")
    allowed_set = {str(t) for t in allowed} if isinstance(allowed, list) else set()
    allowed_set.discard("X")
    return allowed_set


def filter_for_surface(
    assets: list[dict],
    surface: str = SURFACE_ARTISAN_PRODUCTION,
    rules: dict | str | Path | None = None,
    overrides: dict | str | Path | None = None,
) -> list[dict]:
    """표면별 등급 필터. `artisan-production`은 A만, `draw-sketch`는 A·B만 반환한다."""
    if surface not in (SURFACE_ARTISAN_PRODUCTION, SURFACE_DRAW_SKETCH):
        raise ValueError(f"unknown surface: {surface}")
    rules_map = _coerce_rules(rules)
    overrides_map = _coerce_overrides(overrides)
    allowed = _allowed_tiers_for_surface(rules_map, surface)
    result: list[dict] = []
    for asset in assets:
        tier = resolve_tier(asset, rules_map, overrides_map)
        if tier == "X":
            continue
        if tier in allowed:
            result.append(asset)
    return result


def _derived_from_ids(value: Any) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    if isinstance(value, str):
        if not value.strip():
            errors.append("derived_from: must be a non-empty asset_id string")
            return [], errors
        return [value], errors
    if isinstance(value, dict):
        asset_id = value.get("asset_id") or value.get("id")
        if not isinstance(asset_id, str) or not asset_id.strip():
            errors.append("derived_from: object must contain non-empty asset_id")
            return [], errors
        return [asset_id], errors
    if isinstance(value, list):
        if not value:
            errors.append("derived_from: list must not be empty")
        ids: list[str] = []
        for idx, item in enumerate(value):
            if isinstance(item, str) and item.strip():
                ids.append(item)
            elif isinstance(item, dict):
                sub_ids, sub_errors = _derived_from_ids(item)
                ids.extend(sub_ids)
                errors.extend(f"derived_from[{idx}] {err}" for err in sub_errors)
            else:
                errors.append(f"derived_from[{idx}]: must be non-empty asset_id string or object")
        return ids, errors
    errors.append("derived_from: must be an asset_id string, object, or non-empty list")
    return [], errors


def validate_generated_approved_entry(
    record: dict,
    rules: dict | str | Path | None = None,
    overrides: dict | str | Path | None = None,
) -> list[str]:
    """`generated-approved/` 편입 레코드의 가드 오류 목록을 반환한다(빈 리스트 = PASS)."""
    if not isinstance(record, dict):
        return ["record must be a JSON object"]

    errors: list[str] = []
    if record.get("owner_approved") is not True:
        errors.append("owner_approved: must be true")
    if record.get("reusable") is not True:
        errors.append("reusable: must be true")
    if record.get("client_specific") is not False:
        errors.append("client_specific: must be false")

    storage_prefix = record.get("storage_prefix")
    if not isinstance(storage_prefix, str) or not storage_prefix.startswith(GENERATED_APPROVED_PREFIX):
        errors.append(f"storage_prefix: must start with {GENERATED_APPROVED_PREFIX!r}")
    if record.get("tier") != "A":
        errors.append("tier: must be 'A'")

    if "derived_from" in record and record.get("derived_from") is not None:
        rules_map = _coerce_rules(rules)
        overrides_map = _coerce_overrides(overrides)
        ids, derived_errors = _derived_from_ids(record.get("derived_from"))
        errors.extend(derived_errors)
        pack_map = _iter_pack_entries(rules_map)
        raw_derived = record.get("derived_from")
        items = raw_derived if isinstance(raw_derived, list) else [raw_derived]
        for item in items:
            if not isinstance(item, dict):
                continue
            declared_tier = item.get("tier")
            declared_pack = item.get("pack")
            if declared_tier is not None and declared_tier not in ALLOWED_TIERS:
                errors.append(f"derived_from: invalid original tier {declared_tier!r}")
            if declared_pack and declared_tier == "A" and pack_map.get(str(declared_pack), "B") != "A":
                errors.append(f"derived_from: original pack {declared_pack!r} cannot be tier 'A'")
        for original_id in ids:
            original_override = _lookup_override(overrides_map, original_id)
            if original_override == "A":
                errors.append(f"derived_from: original {original_id!r} must not be promoted to 'A' in tier_overrides")
    return errors


def validate_tier_config(rules: dict | None = None, overrides: dict | None = None) -> list[str]:
    """설정 파일의 정책 상수와 승격 금지 불변식을 검증한다."""
    rules_map = _coerce_rules(rules)
    overrides_map = _coerce_overrides(overrides)
    errors: list[str] = []
    policy = rules_map.get("policy")
    if not isinstance(policy, dict):
        return ["policy: must be a mapping"]
    if policy.get("allowed_tiers") != list(ALLOWED_TIERS):
        errors.append(f"policy.allowed_tiers: must be {list(ALLOWED_TIERS)}")
    if policy.get("usage_frequency_affects_tier") is not False:
        errors.append("policy.usage_frequency_affects_tier: must be false")
    if policy.get("artisan_production_allowed") != ["A"]:
        errors.append("policy.artisan_production_allowed: must be ['A']")
    if policy.get("draw_sketch_allowed") != ["A", "B"]:
        errors.append("policy.draw_sketch_allowed: must be ['A', 'B']")
    pack_map = _iter_pack_entries(rules_map)
    source = overrides_map.get("overrides", overrides_map)
    if isinstance(source, dict):
        iterable = [(asset_id, value.get("tier") if isinstance(value, dict) else value) for asset_id, value in source.items()]
    elif isinstance(source, list):
        iterable = [(item.get("asset_id") or item.get("id"), item.get("tier")) for item in source if isinstance(item, dict)]
    else:
        iterable = []
        errors.append("overrides: must be a mapping or list")
    for asset_id, tier in iterable:
        tier = str(tier)
        if tier not in ALLOWED_TIERS:
            errors.append(f"overrides[{asset_id}]: invalid tier {tier!r}")
            continue
        if tier == "A":
            entry = source.get(asset_id) if isinstance(source, dict) else {}
            pack = entry.get("pack") if isinstance(entry, dict) else None
            if pack and pack_map.get(str(pack), "B") != "A":
                errors.append(f"overrides[{asset_id}]: B pack {pack!r} cannot be promoted to 'A'")
    return errors


def audit_jsonl(
    path: str | Path,
    rules: dict | str | Path | None = None,
    overrides: dict | str | Path | None = None,
) -> dict:
    """JSONL의 모든 레코드를 등급 판별해 A/B/X 분포 JSON을 반환한다."""
    rules_map = _coerce_rules(rules)
    overrides_map = _coerce_overrides(overrides)
    tier_counts: collections.Counter[str] = collections.Counter({tier: 0 for tier in ALLOWED_TIERS})
    by_pack: dict[str, collections.Counter[str]] = collections.defaultdict(lambda: collections.Counter({tier: 0 for tier in ALLOWED_TIERS}))
    records: list[dict] = []
    total = 0
    with open(path, encoding="utf-8") as f:
        for raw in f:
            if not raw.strip():
                continue
            record = json.loads(raw)
            records.append(record)
            total += 1
            tier = resolve_tier(record, rules_map, overrides_map)
            tier_counts[tier] += 1
            by_pack[_pack_from_asset(record)][tier] += 1

    artisan_ids = {id(a) for a in filter_for_surface(records, SURFACE_ARTISAN_PRODUCTION, rules_map, overrides_map)}
    sketch_ids = {id(a) for a in filter_for_surface(records, SURFACE_DRAW_SKETCH, rules_map, overrides_map)}
    override_count = sum(1 for r in records if _lookup_override(overrides_map, r.get("asset_id")) is not None)
    return {
        "path": str(path),
        "total": total,
        "tiers": {tier: tier_counts[tier] for tier in ALLOWED_TIERS},
        "by_pack": {pack: {tier: counts[tier] for tier in ALLOWED_TIERS} for pack, counts in sorted(by_pack.items())},
        "overrides_applied": override_count,
        "surface_counts": {
            SURFACE_ARTISAN_PRODUCTION: len(artisan_ids),
            SURFACE_DRAW_SKETCH: len(sketch_ids),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="sonagi-assets A/B/X 3단 등급 판별기 · generated-approved 편입 가드")
    parser.add_argument("--rules", default=str(DEFAULT_RULES_PATH), help="tier_rules.yaml 경로")
    parser.add_argument("--overrides", default=str(DEFAULT_OVERRIDES_PATH), help="tier_overrides.yaml 경로")
    parser.add_argument("--audit-jsonl", help="등급 분포를 감사할 JSONL 경로")
    parser.add_argument("--check-config", action="store_true", help="등급 설정 불변식 검사")
    args = parser.parse_args(argv)

    rules = load_rules(args.rules)
    overrides = load_overrides(args.overrides)

    if args.check_config:
        errors = validate_tier_config(rules, overrides)
        print(json.dumps({"valid": not errors, "errors": errors}, ensure_ascii=False, indent=2))
        if not errors and not args.audit_jsonl:
            return 0
        if errors:
            return 1

    if args.audit_jsonl:
        result = audit_jsonl(args.audit_jsonl, rules, overrides)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
