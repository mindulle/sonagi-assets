#!/usr/bin/env python3
"""content.md ↔ catalog.json 정합성 — 없는 일러스트 ID를 참조하지 않게 한다.

`sonagi-graph#47`의 원인: content 파일이 카탈로그에 없는 illustration ID를
참조해 `craft_node`가 임포트 단계에서 죽었다. 렌더 전에 잡을 수 있었는데,
`import_content.py --catalog`를 그래프가 항상 돌리지는 않았기 때문이다.

이 검사기는 **저장소 안에서 결정론으로** 돈다.

1. `content/*.md`를 파싱해 래스터 슬롯(`hero.illustration`·`gallery.items`)과
   아이콘 슬롯(`features.icon`·`ctaIcon`) 참조를 모은다.
2. 카탈로그(또는 커밋된 스냅숏)의 `kind:*` 이름과 대조한다.
3. 없는 이름은 **오류**, `scope=output|blocked`는 **경고**다(임포터와 같은 규칙).

두 모드:

- `--catalog <live>`: devops·CI에서 실제 카탈로그로 검사한다.
- `--catalog <snapshot>`: 카탈로그를 못 쓰는 CI는 커밋된 스냅숏으로 막는다.
  스냅숏이 실제 카탈로그와 벌어지면 `--update-snapshot`으로 다시 뜬다.

사용::

    # 실제 카탈로그로 검사
    python3 scripts/check_content_catalog.py --content content \\
        --catalog /srv/sonagi-assets/catalog/catalog.json

    # 스냅숏 갱신(내용이 바뀐 카탈로그를 반영)
    python3 scripts/check_content_catalog.py --content content \\
        --catalog /srv/sonagi-assets/catalog/catalog.json \\
        --update-snapshot test_data/content/catalog-snapshot.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import import_content  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT = ROOT / "test_data/content/catalog-snapshot.json"
SNAPSHOT_SCHEMA = 1


def local(tag):
    return tag.split("}")[-1]


def catalog_index(catalog: dict) -> dict:
    """catalog → {kind: {name: item}}. 여러 kind 태그가 있으면 모두 색인한다."""
    index: dict[str, dict] = {}
    for item in catalog.get("items", []):
        kinds = {tag.split(":", 1)[1] for tag in item.get("tags", []) if tag.startswith("kind:")}
        kind = item.get("kind")
        if kind:
            kinds.add(kind)
        for name in kinds:
            index.setdefault(name, {})[item["name"]] = item
    return index


def content_references(path: Path) -> dict:
    """한 content 파일이 참조하는 (래스터, 아이콘) 이름 집합."""
    report = import_content.Report()
    _, blocks = import_content.parse(str(path), report)
    raster, icons = set(), set()
    for block in blocks:
        kind = block["type"]
        if kind == "hero":
            raster.update(block.get("illustration") or [])
        if kind == "gallery":
            raster.update(block.get("items") or [])
        if kind == "features":
            for item in block.get("items", []):
                if item.get("icon"):
                    icons.add(item["icon"])
        for key in ("ctaIcon",):
            if block.get(key):
                icons.add(block[key])
    return {"raster": raster, "icons": icons}


def scan_content(content_dir: Path) -> dict:
    """디렉터리의 모든 content.md 참조를 파일별로 모은다."""
    out = {}
    for path in sorted(content_dir.glob("*.md")):
        out[path.name] = content_references(path)
    return out


def check_parity(references: dict, index: dict, raster_kinds=None) -> tuple[list, list]:
    """참조 ↔ 카탈로그 대조. (errors, warnings)를 돌려준다."""
    raster_kinds = raster_kinds or import_content.RASTER_SLOT_KINDS
    errors, warnings = [], []
    for filename, refs in sorted(references.items()):
        for name in sorted(refs.get("raster", ())):
            matches = [index[kind][name] for kind in raster_kinds if name in index.get(kind, {})]
            if not matches:
                errors.append(f"{filename}: illustration `{name}`이 카탈로그에 없습니다")
                continue
            for item in matches:
                scope = item.get("license_scope") or item.get("scope")
                if scope == "blocked":
                    warnings.append(f"{filename}: `{name}`은 scope=blocked — 사용할 수 없습니다")
                elif scope == "output":
                    warnings.append(f"{filename}: `{name}`은 scope=output — 결과물 전용(재배포 불가)")
        for name in sorted(refs.get("icons", ())):
            if name not in index.get("icon", {}):
                errors.append(f"{filename}: icon `{name}`이 카탈로그에 없습니다")
    return errors, warnings


def snapshot_payload(references: dict, catalog: dict, source: str | None = None) -> dict:
    """참조된 이름만 남긴 슬림 스냅숏. 커밋해 CI가 실제 카탈로그 없이 검사한다.

    참조되지 않는 자산은 넣지 않는다 — 스냅숏이 커지면 "이 이름이 왜 있나"를
    다시 캐야 한다. 이름·kind·scope·origin만 남겨 대조에 필요한 것만 보존한다.
    """
    index = catalog_index(catalog)
    wanted = set()
    for refs in references.values():
        wanted.update(refs.get("raster", ()))
        wanted.update(refs.get("icons", ()))
    items, seen = [], set()
    for name in sorted(wanted):
        for table in index.values():
            item = table.get(name)
            if item is None or name in seen:
                continue
            seen.add(name)
            kinds = sorted({tag.split(":", 1)[1] for tag in item.get("tags", []) if tag.startswith("kind:")})
            items.append(
                {
                    "name": name,
                    "kind": kinds[0] if kinds else item.get("kind") or "",
                    "kinds": kinds,
                    "license": item.get("license"),
                    "license_scope": item.get("license_scope"),
                    "origin": item.get("origin"),
                    "tags": [f"kind:{kind}" for kind in kinds],
                }
            )
    return {
        "schema": SNAPSHOT_SCHEMA,
        "source": source or catalog.get("source_db") or "catalog.json",
        "note": "check_content_catalog.py --update-snapshot 로 생성. 손으로 고치지 않는다.",
        "items": items,
    }


def load_catalog(path: Path) -> dict:
    catalog = json.loads(Path(path).read_text())
    if not isinstance(catalog, dict) or not isinstance(catalog.get("items"), list):
        raise SystemExit(f"카탈로그 형식이 아닙니다({{'items': [...]}} 필요): {path}")
    return catalog


def main() -> int:
    ap = argparse.ArgumentParser(description="content.md ↔ catalog.json 정합성")
    ap.add_argument("--content", default=str(ROOT / "content"))
    ap.add_argument("--catalog", default=str(SNAPSHOT))
    ap.add_argument("--update-snapshot", default=None, metavar="PATH", help="참조된 이름만 남긴 스냅숏을 다시 쓴다")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="경고도 실패로 본다")
    args = ap.parse_args()

    catalog = load_catalog(Path(args.catalog))
    references = scan_content(Path(args.content))

    if args.update_snapshot:
        payload = snapshot_payload(references, catalog, source=catalog.get("source_db"))
        out = Path(args.update_snapshot)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, indent=4, ensure_ascii=False) + "\n")
        print(json.dumps({"snapshot": str(out), "items": len(payload["items"])}, ensure_ascii=False))
        return 0

    errors, warnings = check_parity(references, catalog_index(catalog))
    if args.json:
        print(json.dumps({"errors": errors, "warnings": warnings}, indent=4, ensure_ascii=False))
    else:
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        files = len(references)
        named = sum(len(r["raster"]) + len(r["icons"]) for r in references.values())
        print(
            json.dumps(
                {"files": files, "references": named, "errors": len(errors), "warnings": len(warnings)},
                ensure_ascii=False,
            )
        )
    if errors or (args.strict and warnings):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
