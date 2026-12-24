#!/usr/bin/env python3
"""§14 VLM 메타 태깅 대상 선별 — 읽기 전용 SQLite 매니페스트 빌더.

`asset_hub.db`를 `mode=ro` URI로만 열어 필터링 규칙을 적용하고,
JSONL 매니페스트와 제외 사유별 통계 JSON을 결정론적으로 출력한다.
프로덕션 DB에는 어떤 쓰기도 하지 않는다.
"""

from __future__ import annotations

import argparse
import collections
import glob
import hashlib
import json
import os
import sqlite3
import statistics
from pathlib import Path
from urllib.parse import quote

FONT_EXTS = {"ttf", "otf", "woff", "woff2"}
RENDERABLE_IMAGE_EXTS = {"svg", "png", "jpg", "jpeg", "webp"}
TIER1_PER_PACK = 10
TIER1_SALT = "vlm-meta-tag:"

EXCLUDE_REASON_NON_BUNDLE = "excluded_non_bundle_license"
EXCLUDE_REASON_MONO_ICON = "excluded_monochrome_icon"
EXCLUDE_REASON_AUX_NON_VISUAL = "excluded_auxiliary_non_visual"
EXCLUDE_REASON_AUX_FONT = "excluded_auxiliary_font"
EXCLUDE_REASON_AUX_MISSING_PATH = "excluded_auxiliary_missing_path"
EXCLUDE_REASON_AUX_MISSING_FILE = "excluded_auxiliary_missing_file"


def parse_tags(raw: object) -> list[str]:
    if isinstance(raw, list):
        return [str(t) for t in raw if isinstance(t, str)]
    try:
        data = json.loads(raw or "[]")
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    return [str(t) for t in data if isinstance(t, str)]


def scope_from_tags(tags: list[str]) -> str:
    scopes = sorted(t.split(":", 1)[1] for t in tags if t.startswith("scope:"))
    if not scopes:
        return "(missing)"
    return "+".join(scopes)


def tag_value(tags: list[str], prefix: str) -> str:
    values = sorted(t[len(prefix) + 1 :] for t in tags if t.startswith(f"{prefix}:"))
    return values[0] if values else ""


def tag_values(tags: list[str], prefix: str) -> list[str]:
    return sorted({t[len(prefix) + 1 :] for t in tags if t.startswith(f"{prefix}:")})


def is_monochrome_icon(tags: list[str]) -> bool:
    """단순 단색(모노크롬) 아이콘 판별.

    DB 실측 근거: bundle 9,413건 모두 `src:icon-pack` + `kind:icon` + `topic:icon`
    + `palette:mono` + `form:line` 조합이다. 태그 없는 유사 아이콘을 위해
    `category:ui-component & palette:mono & form:line` 폴백도 둔다.
    """
    tset = set(tags)
    if tset & {"kind:icon", "topic:icon", "src:icon-pack", "kind:glyph"}:
        return True
    return {"category:ui-component", "palette:mono", "form:line"}.issubset(tset)


def is_typography(tags: list[str]) -> bool:
    tset = set(tags)
    return "category:typography" in tset or "typography" in tset


def map_library_path(path: str, library_root: str | None) -> str:
    if not library_root:
        return path
    if path.startswith("/app/data/"):
        return os.path.join(library_root.rstrip("/"), path[len("/app/data/") :])
    return path


def classify_item(
    item: dict,
    *,
    library_root: str | None = None,
    verify_files: bool = False,
) -> tuple[bool, str | None]:
    """선별 규칙을 결정론적으로 적용해 (포함 여부, 제외 사유 코드)를 반환한다."""
    tags = parse_tags(item.get("tags"))
    ext = str(item.get("ext") or "").lower()
    original_path = str(item.get("original_path") or "").strip()
    thumbnail_path = str(item.get("thumbnail_path") or "").strip()

    # 제외 1: 비상업/차단분 및 bundle 비호환 라이선스
    if scope_from_tags(tags) != "bundle":
        return False, EXCLUDE_REASON_NON_BUNDLE

    # 제외 2: 단순 단색(모노크롬) 아이콘
    if is_monochrome_icon(tags):
        return False, EXCLUDE_REASON_MONO_ICON

    # 제외 3: 보조/비시각 파일
    if is_typography(tags) or ext in FONT_EXTS:
        return False, EXCLUDE_REASON_AUX_FONT
    if ext not in RENDERABLE_IMAGE_EXTS:
        return False, EXCLUDE_REASON_AUX_NON_VISUAL
    if not original_path or not thumbnail_path:
        return False, EXCLUDE_REASON_AUX_MISSING_PATH
    if verify_files:
        if not os.path.isfile(map_library_path(original_path, library_root)) or not os.path.isfile(map_library_path(thumbnail_path, library_root)):
            return False, EXCLUDE_REASON_AUX_MISSING_FILE

    return True, None


def pack_of(tags: list[str]) -> str:
    """팩/카테고리 층위 식별자: set → src → category 순."""
    for prefix in ("set", "src", "category"):
        value = tag_value(tags, prefix)
        if value:
            return value
    return "(unpacked)"


def hash_key(asset_id: str) -> str:
    return hashlib.sha256(f"{TIER1_SALT}{asset_id}".encode("utf-8")).hexdigest()


def select_tier1(records: list[dict], per_pack: int = TIER1_PER_PACK) -> set[str]:
    """팩별 sha256(asset_id) 상위 per_pack건을 Tier 1 대표 컷으로 결정론적 선정."""
    by_pack: dict[str, list[dict]] = collections.defaultdict(list)
    for record in records:
        by_pack[record["pack"]].append(record)
    picked: set[str] = set()
    for records_in_pack in by_pack.values():
        ordered = sorted(records_in_pack, key=lambda r: hash_key(r["asset_id"]))
        picked.update(r["asset_id"] for r in ordered[:per_pack])
    return picked


def read_items_readonly(db_path: str) -> list[dict]:
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"SQLite DB를 찾을 수 없습니다: {db_path}")
    uri = f"file:{quote(str(path.resolve()), safe='/')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON")
        rows = conn.execute("SELECT * FROM items").fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _counter_dict(items: list[dict], getter) -> dict[str, int]:
    counter = collections.Counter(getter(item) for item in items)
    return dict(sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0]))))


def _distributions(items: list[dict]) -> dict:
    return {
        "by_ext": _counter_dict(items, lambda i: str(i.get("ext") or "").lower() or "(none)"),
        "by_license_scope": _counter_dict(items, lambda i: scope_from_tags(i["_tags"])),
        "by_src": _counter_dict(items, lambda i: tag_value(i["_tags"], "src") or "(none)"),
        "by_category": _counter_dict(items, lambda i: tag_value(i["_tags"], "category") or "(none)"),
        "by_kind": _counter_dict(items, lambda i: tag_value(i["_tags"], "kind") or "(none)"),
        "by_form": _counter_dict(items, lambda i: tag_value(i["_tags"], "form") or "(none)"),
        "by_palette": _counter_dict(items, lambda i: tag_value(i["_tags"], "palette") or "(none)"),
        "by_style": _counter_dict(items, lambda i: tag_value(i["_tags"], "style") or "(none)"),
        "by_origin": _counter_dict(items, lambda i: tag_value(i["_tags"], "origin") or "(none)"),
        "by_license": _counter_dict(items, lambda i: tag_value(i["_tags"], "license") or "(none)"),
        "by_set": _counter_dict(items, lambda i: tag_value(i["_tags"], "set") or "(none)"),
        "by_pack": _counter_dict(items, lambda i: pack_of(i["_tags"])),
    }


def summarize_styles(styles_dir: str | None, eligible_by_pack: dict[str, int]) -> dict:
    if not styles_dir or not os.path.isdir(styles_dir):
        return {"styles_dir": styles_dir, "styles": [], "by_illustration_set": {}}
    styles: list[dict] = []
    by_set: collections.Counter[str] = collections.Counter()
    for path in sorted(glob.glob(os.path.join(styles_dir, "*.json"))):
        try:
            data = json.load(open(path, encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        is_style = "illustration" in data or "illustration_set" in data or "theme" in data or "palette" in data
        if not is_style:
            continue
        illustration_set = data.get("illustration_set")
        if illustration_set:
            by_set[str(illustration_set)] += 1
        styles.append(
            {
                "file": os.path.basename(path),
                "name": data.get("name") or os.path.splitext(os.path.basename(path))[0],
                "theme": data.get("theme"),
                "layout": data.get("layout") if isinstance(data.get("layout"), str) else None,
                "illustration": data.get("illustration"),
                "illustration_set": illustration_set,
                "eligible_pool": eligible_by_pack.get(str(illustration_set), 0) if illustration_set else 0,
            }
        )
    return {
        "styles_dir": styles_dir,
        "style_file_count": len(glob.glob(os.path.join(styles_dir, "*.json"))),
        "style_definition_count": len(styles),
        "by_illustration_set": dict(sorted(by_set.items())),
        "styles": styles,
        "unreferenced_eligible_packs": sorted(pack for pack in eligible_by_pack if pack not in set(by_set)),
    }


def summarize_file_stats(stats: list[dict]) -> dict:
    """원격/로컬 파일 실측(크기·해상도) 요약을 계산한다."""
    if not stats:
        return {"count": 0}
    by_ext: dict[str, dict] = {}
    for ext in sorted({str(s.get("ext") or "").lower() for s in stats}):
        subset = [s for s in stats if str(s.get("ext") or "").lower() == ext]
        sizes = [int(s["original_size"]) for s in subset if s.get("original_size") is not None]
        dims = collections.Counter(
            (str(s.get("width")), str(s.get("height"))) for s in subset if s.get("width") is not None or s.get("height") is not None
        )
        by_ext[ext] = {
            "count": len(subset),
            "missing_original": sum(1 for s in subset if not s.get("original_exists", True)),
            "missing_thumbnail": sum(1 for s in subset if not s.get("thumb_exists", True)),
            "bytes_min": min(sizes) if sizes else None,
            "bytes_median": int(statistics.median(sizes)) if sizes else None,
            "bytes_max": max(sizes) if sizes else None,
            "top_dimensions": [{"width": k[0], "height": k[1], "count": v} for k, v in dims.most_common(10)],
        }
    return {"count": len(stats), "by_ext": by_ext}


def build_manifest(
    db_path: str,
    *,
    out_path: str,
    summary_path: str,
    tier: str = "full",
    library_root: str | None = None,
    verify_files: bool = False,
    styles_dir: str | None = None,
    file_stats_path: str | None = None,
    tier1_per_pack: int = TIER1_PER_PACK,
) -> dict:
    items_raw = read_items_readonly(db_path)
    items: list[dict] = []
    for item in items_raw:
        item["_tags"] = parse_tags(item.get("tags"))
        items.append(item)

    scope_counts = collections.Counter(scope_from_tags(i["_tags"]) for i in items)
    exclusion_counts: collections.Counter[str] = collections.Counter()
    eligible: list[dict] = []

    for item in items:
        included, reason = classify_item(item, library_root=library_root, verify_files=verify_files)
        if not included:
            exclusion_counts[reason or "unknown"] += 1
            continue
        tags = item["_tags"]
        eligible.append(
            {
                "asset_id": str(item.get("id") or ""),
                "source": "sonagi-assets",
                "name": item.get("name") or "",
                "ext": str(item.get("ext") or "").lower(),
                "license_scope": "bundle",
                "license": tag_value(tags, "license"),
                "origin": tag_value(tags, "origin"),
                "src": tag_value(tags, "src"),
                "set": tag_value(tags, "set"),
                "category": tag_value(tags, "category"),
                "kind": tag_value(tags, "kind"),
                "style": tag_value(tags, "style"),
                "palette": tag_value(tags, "palette"),
                "topics": tag_values(tags, "topic"),
                "tags": sorted(set(tags)),
                "pack": pack_of(tags),
                "annotation": item.get("annotation") or "",
                "image_path": item.get("original_path") or "",
                "thumbnail_path": item.get("thumbnail_path") or "",
                **{
                    "image_rel_path": str(item.get("original_path") or "").removeprefix("/app/data/"),
                    "thumbnail_rel_path": str(item.get("thumbnail_path") or "").removeprefix("/app/data/"),
                },
            }
        )

    tier1_ids = select_tier1(eligible, per_pack=tier1_per_pack)
    for record in eligible:
        record["tier1"] = record["asset_id"] in tier1_ids

    # Tier 1을 우선 배치하고, 그 안/밖은 sha256으로 결정론적 정렬한다.
    eligible.sort(key=lambda r: (0 if r["tier1"] else 1, hash_key(r["asset_id"])))
    selected_records = [r for r in eligible if tier == "full" or r["tier1"]]

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        for record in selected_records:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    eligible_by_pack: dict[str, int] = dict(sorted(collections.Counter(r["pack"] for r in eligible).items()))
    tier1_by_pack = dict(sorted(collections.Counter(r["pack"] for r in eligible if r["tier1"]).items()))
    non_bundle_breakdown = {scope: count for scope, count in scope_counts.items() if scope != "bundle"}

    included_items = [i for i in items if classify_item(i, library_root=library_root, verify_files=verify_files)[0]]
    # 분포 계산을 위해 필터 통과 항목의 태그를 그대로 사용한다.
    for item in items:
        item["_included"] = classify_item(item, library_root=library_root, verify_files=verify_files)[0]

    summary: dict = {
        "schema": "vlm-manifest-audit-v1",
        "source_db": {
            "path": str(Path(db_path)),
            "sha256": file_sha256(db_path),
            "items_table_count": len(items),
            "read_only": True,
        },
        "total_items": len(items),
        "by_license_scope": dict(sorted(scope_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "excluded": {
            "non_bundle_license": sum(non_bundle_breakdown.values()),
            "non_bundle_license_breakdown": non_bundle_breakdown,
            "monochrome_icon": exclusion_counts.get(EXCLUDE_REASON_MONO_ICON, 0),
            "auxiliary_non_visual": (
                exclusion_counts.get(EXCLUDE_REASON_AUX_FONT, 0)
                + exclusion_counts.get(EXCLUDE_REASON_AUX_NON_VISUAL, 0)
                + exclusion_counts.get(EXCLUDE_REASON_AUX_MISSING_PATH, 0)
                + exclusion_counts.get(EXCLUDE_REASON_AUX_MISSING_FILE, 0)
            ),
            "auxiliary_breakdown": {
                "font_or_typography": exclusion_counts.get(EXCLUDE_REASON_AUX_FONT, 0),
                "non_visual_ext": exclusion_counts.get(EXCLUDE_REASON_AUX_NON_VISUAL, 0),
                "missing_path": exclusion_counts.get(EXCLUDE_REASON_AUX_MISSING_PATH, 0),
                "missing_file": exclusion_counts.get(EXCLUDE_REASON_AUX_MISSING_FILE, 0),
            },
            "total_excluded": len(items) - len(eligible),
        },
        "included": {
            "full_curated": len(eligible),
            "tier1_representative": len(tier1_ids),
            "tier1_rule": (
                f"pack(=set||src||category)별 sha256('{TIER1_SALT}'+asset_id) 상위 {tier1_per_pack}건; 매니페스트는 tier1 우선 + sha256 정렬"
            ),
            "tier1_per_pack": tier1_per_pack,
            "tier1_by_pack": tier1_by_pack,
            "manifest_written": len(selected_records),
            "manifest_tier": tier,
        },
        "exclusion_reasons": dict(sorted(exclusion_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "eligible_by_pack": eligible_by_pack,
        "distributions_all": _distributions(items),
        "distributions_included": _distributions(included_items),
        "styles_json": summarize_styles(styles_dir, eligible_by_pack),
    }
    if file_stats_path:
        raw_stats = json.load(open(file_stats_path, encoding="utf-8"))
        summary["size_resolution"] = summarize_file_stats(raw_stats)
    else:
        summary["size_resolution"] = {
            "note": "DB items 테이블에는 bytes/width/height가 없다. --file-stats 로 실측 요약을 병합할 수 있다.",
        }

    Path(summary_path).parent.mkdir(parents=True, exist_ok=True)
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return summary


def main(argv: list[str] | None = None) -> int:
    default_styles = str(Path(__file__).resolve().parents[1] / "styles")
    parser = argparse.ArgumentParser(description="§14 VLM 태깅 매니페스트 읽기 전용 빌더")
    parser.add_argument("--db", required=True, help="asset_hub.db 경로 (mode=ro로만 열림)")
    parser.add_argument("--out", required=True, help="JSONL 매니페스트 출력 경로")
    parser.add_argument("--summary-out", required=True, help="제외 사유 통계 JSON 출력 경로")
    parser.add_argument("--tier", choices=("full", "tier1"), default="full", help="full=전체 적격, tier1=대표 50컷")
    parser.add_argument("--library-root", default=None, help="/app/data 경로를 로컬 미러로 매핑할 루트")
    parser.add_argument("--verify-files", action="store_true", help="매핑된 파일 존재까지 검증(--library-root 필요)")
    parser.add_argument("--styles-dir", default=default_styles, help="styles/*.json 디렉터리")
    parser.add_argument("--file-stats", default=None, help="선택: 파일 크기·해상도 실측 JSON 경로")
    parser.add_argument("--tier1-per-pack", type=int, default=TIER1_PER_PACK)
    args = parser.parse_args(argv)

    if args.verify_files and not args.library_root:
        parser.error("--verify-files requires --library-root")

    summary = build_manifest(
        args.db,
        out_path=args.out,
        summary_path=args.summary_out,
        tier=args.tier,
        library_root=args.library_root,
        verify_files=args.verify_files,
        styles_dir=args.styles_dir,
        file_stats_path=args.file_stats,
        tier1_per_pack=args.tier1_per_pack,
    )
    print(
        json.dumps(
            {
                "total_items": summary["total_items"],
                "excluded": summary["excluded"],
                "included": summary["included"],
                "manifest": args.out,
                "summary": args.summary_out,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
