"""Material tag normalization (ASSET-27): items.tags JSON -> tags / item_tags."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Iterable


def parse_tags_json(raw: object) -> list[str]:
    """Parse items.tags (JSON array or comma-separated fallback) into a deduplicated list."""
    if raw is None:
        return []
    items: Iterable[object]
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            decoded = json.loads(text)
            if isinstance(decoded, list):
                items = decoded
            elif isinstance(decoded, str):
                items = decoded.split(",")
            else:
                items = [str(decoded)]
        except json.JSONDecodeError:
            items = text.split(",")
    else:
        items = [str(raw)]

    seen: set[str] = set()
    result: list[str] = []
    for entry in items:
        tag = str(entry).strip()
        if tag and tag not in seen:
            seen.add(tag)
            result.append(tag)
    return result


def sync_item_tags(conn: sqlite3.Connection, item_id: str, tags_list: Iterable[str], *, update_json: bool = False) -> list[str]:
    """Synchronize tags and item_tags (and optionally items.tags JSON) for a single item."""
    normalized = parse_tags_json(list(tags_list))
    c = conn.cursor()
    if update_json:
        c.execute("UPDATE items SET tags = ? WHERE id = ?", (json.dumps(normalized, ensure_ascii=False), item_id))
    c.execute("DELETE FROM item_tags WHERE item_id = ?", (item_id,))
    for tag in normalized:
        c.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (tag,))
        c.execute("SELECT id FROM tags WHERE name = ?", (tag,))
        row = c.fetchone()
        if row is not None:
            tag_id = row[0] if isinstance(row, tuple) else row["id"]
            c.execute("INSERT OR IGNORE INTO item_tags (item_id, tag_id) VALUES (?, ?)", (item_id, tag_id))
    return normalized


def normalize_all_item_tags(conn: sqlite3.Connection, *, dry_run: bool = False) -> dict[str, int]:
    """Normalize all items.tags JSON rows into tags and item_tags idempotently."""
    c = conn.cursor()
    c.execute("SELECT id, tags FROM items")
    rows = c.fetchall()

    json_unique: set[str] = set()
    total_links = 0
    for row in rows:
        item_id = row[0] if isinstance(row, tuple) else row["id"]
        raw_tags = row[1] if isinstance(row, tuple) else row["tags"]
        parsed = parse_tags_json(raw_tags)
        json_unique.update(parsed)
        total_links += len(parsed)
        if not dry_run:
            sync_item_tags(conn, item_id, parsed, update_json=False)

    if not dry_run:
        # Remove orphan tags that have no item_tags references
        c.execute("DELETE FROM tags WHERE id NOT IN (SELECT DISTINCT tag_id FROM item_tags)")
        conn.commit()
        c.execute("SELECT COUNT(*) FROM tags")
        db_unique = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM item_tags")
        db_links = c.fetchone()[0]
    else:
        db_unique = len(json_unique)
        db_links = total_links

    return {
        "items_scanned": len(rows),
        "unique_tags_json": len(json_unique),
        "unique_tags_db": int(db_unique),
        "item_tags_count": int(db_links),
    }


def query_items(
    conn: sqlite3.Connection,
    *,
    limit: int = 50,
    offset: int = 0,
    search: str = "",
    include_glyphs: bool = False,
    license_scope: str = "",
    tag: str = "",
) -> dict[str, object]:
    """Query material items with exact tag-join filtering and legacy LIKE search compatibility."""
    c = conn.cursor()
    conditions: list[str] = []
    params: list[object] = []

    if not include_glyphs:
        conditions.append("(tags IS NULL OR tags NOT LIKE ?)")
        params.append("%kind:glyph%")

    if license_scope:
        conditions.append("tags LIKE ?")
        params.append(f"%scope:{license_scope}%")

    if tag:
        conditions.append(
            "EXISTS (SELECT 1 FROM item_tags it JOIN tags t ON t.id = it.tag_id WHERE it.item_id = items.id AND t.name = ?)"
        )
        params.append(tag)

    if search:
        conditions.append("(name LIKE ? OR tags LIKE ? OR ext LIKE ?)")
        search_term = f"%{search}%"
        params.extend([search_term, search_term, search_term])

    base_query = "FROM items"
    if conditions:
        base_query += " WHERE " + " AND ".join(conditions)

    c.execute(f"SELECT COUNT(*) {base_query}", params)
    total_count = int(c.fetchone()[0])

    c.execute(f"SELECT * {base_query} ORDER BY created_at DESC LIMIT ? OFFSET ?", params + [limit, offset])
    rows = c.fetchall()

    items = []
    for r in rows:
        raw_tags = r["tags"] if isinstance(r, sqlite3.Row) else r[3]
        items.append(
            {
                "id": r["id"] if isinstance(r, sqlite3.Row) else r[0],
                "name": r["name"] if isinstance(r, sqlite3.Row) else r[1],
                "ext": r["ext"] if isinstance(r, sqlite3.Row) else r[2],
                "tags": parse_tags_json(raw_tags),
                "has_thumbnail": bool(r["thumbnail_path"] if isinstance(r, sqlite3.Row) else r[7]),
            }
        )
    return {"total": total_count, "items": items}


def get_tag_facets(conn: sqlite3.Connection, *, limit: int = 20) -> list[dict[str, object]]:
    """Return top material tags with exact item counts from item_tags."""
    c = conn.cursor()
    c.execute(
        """
        SELECT t.name AS tag, COUNT(it.item_id) AS count
        FROM tags t
        JOIN item_tags it ON t.id = it.tag_id
        GROUP BY t.id
        ORDER BY count DESC, t.name ASC
        LIMIT ?
        """,
        (limit,),
    )
    return [{"tag": row[0], "count": row[1]} for row in c.fetchall()]


def main() -> int:
    parser = argparse.ArgumentParser(description="Normalize items.tags JSON into tags and item_tags tables.")
    parser.add_argument("--db", default="asset_hub.db", help="Path to SQLite database (never run against prod without backup)")
    parser.add_argument("--dry-run", action="store_true", help="Report counts without modifying the database")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        raise SystemExit(f"DB not found: {db_path}")

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.row_factory = sqlite3.Row
    try:
        stats = normalize_all_item_tags(conn, dry_run=args.dry_run)
        print(json.dumps(stats, ensure_ascii=False))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
