"""Public-domain painting harvester for Reference Hub (ASSET-22).

Collects public-domain works + commentary from The Met, Cleveland Museum of Art (CMA),
and Wikipedia summaries, recording mandatory rights_basis & rights_url and saving
only cover thumbnails under REFERENCES_DIR/covers.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import reference_hub  # noqa: E402

MET_SEARCH_URL = "https://collectionapi.metmuseum.org/public/collection/v1/search"
MET_OBJECT_URL = "https://collectionapi.metmuseum.org/public/collection/v1/objects/"
CMA_SEARCH_URL = "https://openaccess-api.clevelandart.org/api/artworks/"


def _fetch_json(url: str) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": "SonagiReferenceHub/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _download_cover(url: str, dest_path: Path) -> str:
    if not url:
        return ""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "SonagiReferenceHub/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = resp.read()
    dest_path.write_bytes(data)
    return str(dest_path)


def fetch_met_paintings(
    query: str,
    limit: int = 10,
    *,
    fetch_json: Callable[[str], dict[str, Any]] = _fetch_json,
) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({"isPublicDomain": "true", "hasImages": "true", "q": query})
    search_data = fetch_json(f"{MET_SEARCH_URL}?{params}")
    object_ids = (search_data.get("objectIDs") or [])[:limit]
    items: list[dict[str, Any]] = []
    for oid in object_ids:
        obj = fetch_json(f"{MET_OBJECT_URL}{oid}")
        if not obj.get("isPublicDomain"):
            continue
        rights_url = obj.get("objectURL") or ""
        cover_url = obj.get("primaryImageSmall") or obj.get("primaryImage") or ""
        if not rights_url or not cover_url:
            continue
        items.append(
            {
                "source_platform": "met",
                "external_id": str(oid),
                "title": obj.get("title") or f"Met #{oid}",
                "creator": obj.get("artistDisplayName") or "",
                "year": obj.get("objectDate") or "",
                "source_url": rights_url,
                "cover_url": cover_url,
                "rights": "public-domain",
                "rights_basis": "The Met Open Access (CC0 Public Domain)",
                "rights_url": rights_url,
                "commentary": "\n\n".join(
                    p for p in [obj.get("creditLine") or "", obj.get("medium") or "", obj.get("department") or ""] if p
                ),
            }
        )
    return items


def fetch_cma_paintings(
    query: str,
    limit: int = 10,
    *,
    fetch_json: Callable[[str], dict[str, Any]] = _fetch_json,
) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({"q": query, "has_image": 1, "cc0": 1, "limit": limit})
    data = fetch_json(f"{CMA_SEARCH_URL}?{params}")
    items: list[dict[str, Any]] = []
    for art in data.get("data") or []:
        art_id = str(art.get("id") or "")
        rights_url = art.get("url") or ""
        images = art.get("images") or {}
        cover_url = (images.get("web") or {}).get("url") or ""
        if not art_id or not rights_url or not cover_url:
            continue
        creators = ", ".join(c.get("description", "") for c in (art.get("creators") or []) if c.get("description"))
        items.append(
            {
                "source_platform": "cma",
                "external_id": art_id,
                "title": art.get("title") or f"CMA #{art_id}",
                "creator": creators,
                "year": art.get("creation_date") or "",
                "source_url": rights_url,
                "cover_url": cover_url,
                "rights": "public-domain",
                "rights_basis": "Cleveland Museum of Art Open Access (CC0)",
                "rights_url": rights_url,
                "commentary": art.get("wall_description") or art.get("fun_fact") or "",
            }
        )
    return items


def ingest_paintings(
    conn: sqlite3.Connection,
    paintings: list[dict[str, Any]],
    ref_dir: Path,
    *,
    download_fn: Callable[[str, Path], str] = _download_cover,
) -> dict[str, int]:
    """Store public-domain paintings idempotently with draft study commentary."""
    reference_hub.init_reference_schema(conn)
    covers_dir = ref_dir / "covers"
    inserted = 0
    skipped = 0
    studies_created = 0

    for item in paintings:
        rights_url = (item.get("rights_url") or "").strip()
        rights_basis = (item.get("rights_basis") or "").strip()
        if not rights_url or not rights_basis:
            skipped += 1
            continue

        platform = item["source_platform"]
        ext_id = str(item["external_id"])
        cover_dest = covers_dir / f"{platform}-{ext_id}.jpg"
        cover_path = str(cover_dest) if cover_dest.is_file() else download_fn(item.get("cover_url", ""), cover_dest)

        work_id, created = reference_hub.upsert_work(
            conn,
            kind="painting",
            title=item["title"],
            creator=item.get("creator", ""),
            year=item.get("year", ""),
            source_platform=platform,
            external_id=ext_id,
            source_url=item.get("source_url", rights_url),
            cover_path=cover_path,
            rights="public-domain",
            rights_basis=rights_basis,
            rights_url=rights_url,
            tags=["ref:kind:painting", f"ref:source:{platform}"],
            body_for_search=f"{item['title']} {item.get('creator', '')} {item.get('commentary', '')}".strip(),
        )
        if created:
            inserted += 1
        else:
            skipped += 1

        commentary = (item.get("commentary") or "").strip()
        if commentary:
            study_id = f"study-{platform}-{ext_id}"
            reference_hub.upsert_study(
                conn,
                study_id=study_id,
                work_id=work_id,
                title=f"{item['title']} — 공개 해설",
                body_md=commentary,
                status="draft",
                rights="public-domain",
                tags=["ref:source:public-commentary"],
            )
            studies_created += 1

    conn.commit()
    return {"inserted": inserted, "skipped": skipped, "studies_upserted": studies_created}


def main() -> int:
    parser = argparse.ArgumentParser(description="Harvest public-domain paintings into Reference Hub.")
    parser.add_argument("--query", default="landscape", help="Search query")
    parser.add_argument("--limit", type=int, default=12, help="Per-source limit")
    parser.add_argument("--db", default=os.environ.get("DB_PATH", "asset_hub.db"), help="SQLite DB path")
    parser.add_argument("--ref-dir", default=str(reference_hub.REFERENCES_DIR), help="Cover storage dir")
    args = parser.parse_args()

    paintings = fetch_met_paintings(args.query, args.limit) + fetch_cma_paintings(args.query, args.limit)
    conn = sqlite3.connect(args.db, timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        stats = ingest_paintings(conn, paintings, Path(args.ref_dir))
        print(json.dumps(stats, ensure_ascii=False))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
