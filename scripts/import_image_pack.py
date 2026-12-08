#!/usr/bin/env python3
"""래스터 이미지 팩(jpg/png)을 asset_hub 라이브러리에 등록한다.

- 라이브러리 규칙(`<UUID>.info/<file>`)에 복사하고 items 행 생성
- 360px JPEG 썸네일 생성(Pillow 필요)
- 태그: kind/topic/style/palette/set/license/scope + `artwork_type:*`
- 소재 분류: `artwork_classifier.py`가 선화(line_art)와 사진(dense_photo)을
  픽셀 통계로 가른다. `--artwork-type`을 주면 분류기를 건너뛴다.

`artwork_type`은 두 곳에 남는다.

1. 태그 `artwork_type:line_art` / `artwork_type:dense_photo`
2. `annotation` JSON의 `artwork_type` + `material`(분류 근거)

## 생성 자산 provenance 강제

`origin == "generated"`인 래스터는 **출처 계보**가 남지 않으면 등록하지 않는다.
재현·고지·AI 공개 의무를 입증할 수 없는 생성물은 팩에 넣으면 안 되기 때문이다.

필수 칸(annotation `provenance`):

| 칸 | 값 | 왜 |
| --- | --- | --- |
| `origin` | `generated` | 파생 경로 단일 출처 |
| `preset` | 하이브리드 프리셋 이름 | 어떤 레시피로 만들었나 |
| `checkpoint` | 모델 체크포인트 | 같은 모델·버전 재현 |
| `lora` | LoRA 슬롯(없으면 `none`) | 파인튜닝 계보 |
| `control_type` | ControlNet 타입(tile/depth/canny/lineart) | 구조 조건 |
| `seed` | 시드/요청 ID | 결정론 재현 |
| `ai_disclosure` | 고지 문구 | 플랫폼 AI 고지 |

비생성 자산은 지금처럼 `generator` 메타가 선택이다(하위 호환) — 필수 칸 검사는
`origin == "generated"`에만 적용한다.

사용::

    sudo python3 import_image_pack.py --db /srv/sonagi-assets/asset_hub.db \\
        --library-root /srv/sonagi-assets/library --src /tmp/etchings \\
        --set etchings --license cc0 --provider wikimedia \\
        --url https://commons.wikimedia.org/wiki/Category:Etchings \\
        --style etching --palette mono --apply
"""

import argparse
import datetime
import json
import shutil
import sqlite3
import uuid
from pathlib import Path

from artwork_classifier import VALID_TYPES, classify_artwork_type_detail
from PIL import Image

EXTS = (".jpg", ".jpeg", ".png")
THUMB = 360
ARTWORK_PREFIX = "artwork_type:"

# 생성 자산 provenance — 이 칸들이 비면 등록을 거부한다.
PROVENANCE_FIELDS = ("origin", "preset", "checkpoint", "lora", "control_type", "seed", "ai_disclosure")
AI_DISCLOSURE_DEFAULT = "AI 생성 이미지 · 사용 모델·프리셋·시드를 함께 기록합니다."


def load_meta(path):
    if not path:
        return {}
    data = json.loads(Path(path).read_text())
    if not isinstance(data, dict):
        raise SystemExit('--meta-json은 {"파일이름": {...}} 형태여야 합니다')
    return data


def resolve_material(image_path, forced=None, meta_entry=None):
    """이미지의 소재 태그(artwork_type)와 근거를 돌려준다.

    우선순위: meta의 `artwork_type` > `--artwork-type` > 분류기.
    """
    meta_entry = meta_entry or {}
    chosen = meta_entry.get("artwork_type") or forced
    if chosen:
        if chosen not in VALID_TYPES:
            raise SystemExit(f"artwork_type은 {'/'.join(VALID_TYPES)} 중 하나여야 합니다: {chosen}")
        source = "meta" if meta_entry.get("artwork_type") else "override"
        return {"artwork_type": chosen, "source": source, "detail": None}
    detail = classify_artwork_type_detail(image_path)
    return {"artwork_type": detail["artwork_type"], "source": "classifier", "detail": detail}


def resolve_material_for_file(stem, image_path, args, per_file):
    """meta > CLI 순서로 강제값을 찾고, 없으면 분류기로 판정한다."""
    entry = per_file.get(stem) or {}
    material = resolve_material(image_path, args.artwork_type, meta_entry=entry)
    if material["source"] == "override":
        material["source"] = "cli"
    return material


def build_annotation(stem, args, per_file, material=None):
    """items.annotation JSON — 생성 메타데이터와 소재 태그를 함께 남긴다.

    `origin:generated`가 아니어도 artwork_type은 항상 기록한다. 그래야
    레이아웃 매칭(린트)이 소재를 근거로 판정할 수 있다.

    생성물이면 `provenance` 블록을 함께 넣는다. 필수 칸이 비면
    `resolve_provenance`가 먼저 SystemExit로 멈춘다(여기 오지 않는다).
    """
    entry = per_file.get(stem) or {}
    payload = {}
    if args.origin == "generated":
        payload["generator"] = {
            "model": entry.get("model") or args.model,
            "prompt": entry.get("prompt") or args.prompt,
            "seed": entry.get("seed") or args.seed,
            # Python 3.10 호환: `datetime.UTC`는 3.11+ 전용. `timezone.utc`로 고정.
            "generated_at": entry.get("generated_at")
            or args.generated_at
            or datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        }
        payload["provenance"] = resolve_provenance(entry, args)
    if material:
        payload["artwork_type"] = material["artwork_type"]
        payload["artwork_type_source"] = material["source"]
        if material.get("detail"):
            detail = material["detail"]
            payload["material"] = {
                "dense_score": detail["dense_score"],
                "signals": detail["signals"],
                "metrics": detail["metrics"],
            }
    return json.dumps(payload, ensure_ascii=False) if payload else None


def artwork_tag(material):
    return f"{ARTWORK_PREFIX}{material['artwork_type']}"


class ProvenanceError(SystemExit):
    """생성 자산 provenance가 불완전할 때. argparse 오류처럼 즉시 멈춘다."""


def missing_provenance(provenance, origin):
    """비어 있는 필수 provenance 칸을 돌려준다(비생성 자산은 빈 목록)."""
    if origin != "generated":
        return []
    return [field for field in PROVENANCE_FIELDS if not (provenance or {}).get(field)]


def resolve_provenance(entry, args):
    """생성 자산 계보를 meta > CLI 순서로 모아 검증한다.

    필수 칸이 하나라도 비면 `ProvenanceError`로 멈춘다 — 조용히 빠진 계보를
    만들지 않는다. `lora`/`control_type`은 '없음'을 뜻하는 명시값(`none`)을
    허용하되 빈 문자열은 빈 칸으로 본다(실수로 빠뜨린 것과 구분).
    """
    entry = entry or {}
    meta = entry.get("provenance") if isinstance(entry.get("provenance"), dict) else {}

    def pick(*keys, default=None):
        for key in keys:
            for source in (meta, entry, vars(args)):
                if isinstance(source, dict) and source.get(key) not in (None, ""):
                    return source.get(key)
        return default

    provenance = {
        "origin": "generated",
        "preset": pick("preset"),
        "checkpoint": pick("checkpoint"),
        "lora": pick("lora", default="none"),
        "control_type": pick("control_type"),
        "seed": pick("seed"),
        "ai_disclosure": pick("ai_disclosure", default=AI_DISCLOSURE_DEFAULT),
    }
    missing = missing_provenance(provenance, args.origin)
    if missing:
        raise ProvenanceError(
            "생성 자산 provenance가 불완전합니다: "
            f"{', '.join(missing)} — --preset/--checkpoint/--control-type(=tile|depth|canny|lineart)와 "
            "--seed, --meta-json의 provenance를 채우세요"
        )
    return provenance


def material_tags_for(path, args, material):
    """items.tags 배열 — 기존 태그에 `artwork_type:*`를 더한다."""
    origin_tags = []
    base_scope = ["scope:bundle"]
    if args.origin:
        origin_tags = [f"origin:{args.origin}"]
        if args.origin == "generated":
            # 생성물은 재배포 금지(output)다. bundle 태그가 함께 붙으면
            # 카탈로그가 알파벳 순으로 scope:bundle을 먼저 집어 잘못 승격된다.
            origin_tags.append("scope:output")
            base_scope = []
    tags = {
        "category:ui-component",
        "topic:illustration",
        "kind:illustration",
        f"style:{args.style}",
        f"palette:{args.palette}",
        f"set:{args.pack}",
        f"license:{args.license}",
        "license_src:provider",
        f"license_provider:{args.provider}",
        f"license_url:{args.url}",
        artwork_tag(material),
        *base_scope,
        "src:asset-pack",
        *origin_tags,
    }
    return sorted(tags)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--library-root", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--set", required=True, dest="pack")
    ap.add_argument("--license", required=True)
    ap.add_argument("--provider", required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("--style", required=True)
    ap.add_argument("--palette", default="mono")
    ap.add_argument("--origin", default=None, help="open-source|public-domain|freeware|commercial|generated|in-house")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--model", default=None, help="생성 모델(예: gemini-3.1-flash-image)")
    ap.add_argument("--prompt", default=None, help="생성 프롬프트")
    ap.add_argument("--seed", default=None, help="생성 시드/요청 ID")
    ap.add_argument("--generated-at", default=None, help="생성 시각(ISO). 없으면 현재 시각")
    ap.add_argument("--meta-json", default=None, help='파일별 생성 메타데이터 JSON ({"이름": {...}})')
    # 생성 자산 provenance — origin=generated일 때 필수.
    ap.add_argument("--preset", default=None, help="생성 프리셋(예: b2b-tech-object)")
    ap.add_argument("--checkpoint", default=None, help="모델 체크포인트(예: ZavyChromaXL v8.0)")
    ap.add_argument("--lora", default=None, help="LoRA 슬롯(없으면 none)")
    ap.add_argument(
        "--control-type",
        default=None,
        choices=("tile", "depth", "canny", "lineart", "none"),
        help="ControlNet 구조 조건",
    )
    ap.add_argument("--ai-disclosure", default=None, help="AI 고지 문구(기본값 사용 가능)")
    ap.add_argument(
        "--artwork-type",
        default=None,
        choices=VALID_TYPES,
        help="소재를 강제한다(line_art|dense_photo). 없으면 픽셀 통계로 분류한다",
    )
    ap.add_argument("--refresh-meta", action="store_true", help="이미 등록된 자산의 생성 메타데이터만 갱신")
    args = ap.parse_args()

    src = Path(args.src)
    library = Path(args.library_root)
    images = library / "Design.library" / "images"
    thumbs = library / "thumbnails"

    files = sorted(p for p in src.iterdir() if p.suffix.lower() in EXTS)
    per_file = load_meta(args.meta_json)
    # 생성물은 쓰기 전에 계보를 먼저 검증한다 — 백업·복사 후에 멈추면 반쯤 등록된다.
    if args.origin == "generated":
        problems = []
        for path in files:
            entry = per_file.get(path.stem) or {}
            try:
                resolve_provenance(entry, args)
            except ProvenanceError as exc:
                problems.append(f"{path.stem}: {exc}")
        if problems:
            raise ProvenanceError("\n".join(problems))

    images.mkdir(parents=True, exist_ok=True)
    thumbs.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    existing = {r[0] for r in conn.execute("select name from items where tags like ?", (f"%set:{args.pack}%",))}
    conn.close()
    todo = [p for p in files if p.stem not in existing]

    print(json.dumps({"pack": args.pack, "found": len(files), "already": len(files) - len(todo), "to_add": len(todo), "apply": args.apply}))
    if not args.apply:
        return 0

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = f"{args.db}.bak-imgpack-{stamp}"
    ro = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    dst = sqlite3.connect(backup)
    ro.backup(dst)
    dst.close()
    ro.close()

    conn = sqlite3.connect(args.db, timeout=60)
    conn.execute("PRAGMA busy_timeout=60000")
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if args.refresh_meta:
        updated = 0
        for path in files:
            if path.stem not in existing:
                continue
            material = resolve_material_for_file(path.stem, path, args, per_file)
            conn.execute(
                "update items set annotation=?, tags=? where name=?",
                (
                    build_annotation(path.stem, args, per_file, material),
                    json.dumps(material_tags_for(path, args, material), ensure_ascii=False),
                    path.stem,
                ),
            )
            updated += 1
        conn.commit()
        conn.close()
        print(json.dumps({"updated": updated, "backup": backup}, ensure_ascii=False))
        return 0
    created = 0
    materials = {}
    for path in todo:
        item_id = str(uuid.uuid4()).upper()
        dest_dir = images / f"{item_id}.info"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / path.name
        shutil.copy2(path, dest)

        thumb_file = thumbs / f"{item_id}.png"
        try:
            im = Image.open(dest).convert("RGB")
            im.thumbnail((THUMB, THUMB), Image.LANCZOS)
            im.save(thumb_file, "PNG")
            thumb_path = f"/app/data/thumbnails/{item_id}.png"
        except Exception:
            thumb_path = ""

        material = resolve_material_for_file(path.stem, dest, args, per_file)
        materials[path.stem] = material
        tags = material_tags_for(path, args, material)
        annotation = build_annotation(path.stem, args, per_file, material)
        conn.execute(
            "insert into items (id, name, ext, tags, annotation, url, thumbnail_path, original_path, created_at) values (?,?,?,?,?,?,?,?,?)",
            (
                item_id,
                path.stem,
                path.suffix.lstrip(".").lower(),
                json.dumps(tags, ensure_ascii=False),
                annotation,
                args.url,
                thumb_path,
                f"/app/data/Design.library/images/{item_id}.info/{path.name}",
                now,
            ),
        )
        created += 1
    conn.commit()
    conn.close()
    summary = {
        "created": created,
        "backup": backup,
        "artwork_types": {stem: material["artwork_type"] for stem, material in sorted(materials.items())},
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
