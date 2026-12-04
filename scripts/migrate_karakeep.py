"""Karakeep backup migration into Reference Hub (ASSET-24).

Migrates bookmarks.json -> works(kind='web', source_platform='karakeep', external_id=karakeep_id),
previews/ -> covers, lists -> ref:collection:*, tags -> ref:tag:*, and human notes -> studies
with byte-for-byte identical body_md. Idempotent across re-runs.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import reference_hub  # noqa: E402

DEFAULT_BACKUP_DIR = Path("/home/ubuntu/backups/karakeep/2026-12-02")


def _slug(value: str) -> str:
    cleaned = re.sub(r"\s+", "-", value.strip().lower())
    return re.sub(r"[^a-z0-9가-힣_-]", "", cleaned) or "item"


def _find_preview(previews_dir: Path, karakeep_id: str, dest_dir: Path) -> str:
    if not previews_dir.is_dir():
        return ""
    for candidate in sorted(previews_dir.glob(f"{karakeep_id}.*")):
        if candidate.is_file():
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / f"karakeep-{candidate.name}"
            if not dest.exists():
                shutil.copy2(candidate, dest)
            return str(dest)
    return ""


def _load_bookmarks(src_dir: Path) -> list[dict[str, Any]]:
    bookmarks_file = src_dir / "bookmarks.json"
    if not bookmarks_file.is_file():
        raise FileNotFoundError(f"bookmarks.json not found in {src_dir}")
    data = json.loads(bookmarks_file.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return list(data.get("bookmarks") or data.get("items") or [])
    return list(data)


def _load_notes(src_dir: Path, bookmarks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    notes: list[dict[str, Any]] = []
    notes_json = src_dir / "notes.json"
    if notes_json.is_file():
        raw = json.loads(notes_json.read_text(encoding="utf-8"))
        entries = raw.get("notes", raw) if isinstance(raw, dict) else raw
        for n in entries:
            notes.append(
                {
                    "id": str(n.get("id") or n.get("karakeep_id") or reference_hub.deterministic_id(n.get("body", ""))),
                    "bookmark_id": str(n.get("bookmark_id") or n.get("bookmarkId") or ""),
                    "title": n.get("title") or "Karakeep Note",
                    "body": n.get("body") if "body" in n else (n.get("note") or ""),
                }
            )
    notes_dir = src_dir / "notes"
    if notes_dir.is_dir():
        for md_file in sorted(notes_dir.glob("*.md")):
            notes.append(
                {
                    "id": f"karakeep-note-{md_file.stem}",
                    "bookmark_id": md_file.stem,
                    "title": md_file.stem,
                    "body": md_file.read_text(encoding="utf-8"),
                }
            )
    if not notes:
        for bm in bookmarks:
            note_body = bm.get("note")
            if isinstance(note_body, str) and note_body != "":
                bm_id = str(bm.get("id") or "")
                notes.append(
                    {
                        "id": f"karakeep-note-{bm_id}",
                        "bookmark_id": bm_id,
                        "title": bm.get("title") or f"Note {bm_id}",
                        "body": note_body,
                    }
                )
    return notes


def migrate_karakeep(conn: sqlite3.Connection, src_dir: Path, ref_dir: Path) -> dict[str, int]:
    reference_hub.init_reference_schema(conn)
    bookmarks = _load_bookmarks(src_dir)
    previews_dir = src_dir / "previews"
    covers_dir = ref_dir / "covers"

    works_created = 0
    works_existing = 0
    covers_copied = 0
    studies_upserted = 0

    bookmark_work_map: dict[str, str] = {}

    for bm in bookmarks:
        kid = str(bm.get("id") or bm.get("karakeep_id") or "").strip()
        if not kid:
            continue
        content = bm.get("content") or {}
        url = bm.get("url") or (content.get("url") if isinstance(content, dict) else "") or ""
        title = bm.get("title") or (content.get("title") if isinstance(content, dict) else "") or url or kid
        summary = bm.get("summary") or (content.get("description") if isinstance(content, dict) else "") or ""

        raw_lists = bm.get("lists") or bm.get("collections") or []
        raw_tags = bm.get("tags") or []
        tags: list[str] = ["ref:source:karakeep"]
        for lst in raw_lists:
            name = lst.get("name") if isinstance(lst, dict) else str(lst)
            if name:
                tags.append(f"ref:collection:{_slug(name)}")
        for t in raw_tags:
            name = t.get("name") if isinstance(t, dict) else str(t)
            if name:
                tags.append(f"ref:tag:{_slug(name)}")

        cover_path = _find_preview(previews_dir, kid, covers_dir)
        if cover_path:
            covers_copied += 1

        work_id, created = reference_hub.upsert_work(
            conn,
            kind="web",
            title=title,
            source_platform="karakeep",
            external_id=kid,
            source_url=url,
            cover_path=cover_path,
            rights="link-only",
            rights_basis="Karakeep web bookmark backup (link-only)",
            rights_url=url,
            meta={"karakeep_id": kid},
            tags=tags,
            body_for_search=f"{title} {summary}".strip(),
        )
        bookmark_work_map[kid] = work_id
        if created:
            works_created += 1
        else:
            works_existing += 1

    for note in _load_notes(src_dir, bookmarks):
        bm_id = note.get("bookmark_id", "")
        work_id = bookmark_work_map.get(bm_id)
        reference_hub.upsert_study(
            conn,
            study_id=note["id"],
            work_id=work_id,
            title=note["title"],
            body_md=note["body"],  # Preserved byte-for-byte
            status="draft",
            rights="link-only",
            tags=["ref:source:karakeep-note"],
        )
        studies_upserted += 1

    conn.commit()
    return {
        "works_created": works_created,
        "works_existing": works_existing,
        "covers_linked": covers_copied,
        "studies_upserted": studies_upserted,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate Karakeep backup into Reference Hub.")
    parser.add_argument("--src", default=str(DEFAULT_BACKUP_DIR), help="Karakeep backup directory")
    parser.add_argument("--db", default=os.environ.get("DB_PATH", "asset_hub.db"), help="SQLite DB path")
    parser.add_argument("--ref-dir", default=str(reference_hub.REFERENCES_DIR), help="Cover storage dir")
    args = parser.parse_args()

    conn = sqlite3.connect(args.db, timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        stats = migrate_karakeep(conn, Path(args.src), Path(args.ref_dir))
        print(json.dumps(stats, ensure_ascii=False))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
