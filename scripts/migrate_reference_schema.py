"""Idempotent Reference Hub schema migration (ASSET-17).

Applies Reference Hub DDL (works, excerpts, studies, study_excerpts, diagrams,
ref_tags, ref_doc, ref_fts) without modifying the legacy `items` table.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import reference_hub  # noqa: E402


def migrate_db(db_path: Path | str) -> dict[str, object]:
    conn = sqlite3.connect(str(db_path), timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        before_items = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='items'"
        ).fetchone()
        with conn:
            reference_hub.init_reference_schema(conn)
        after_items = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='items'"
        ).fetchone()
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        return {
            "db": str(db_path),
            "integrity_check": integrity,
            "items_schema_unchanged": (before_items[0] if before_items else None) == (after_items[0] if after_items else None),
        }
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply idempotent Reference Hub schema migration.")
    parser.add_argument("--db", default="asset_hub.db", help="Path to SQLite database")
    args = parser.parse_args()
    result = migrate_db(args.db)
    print(json.dumps(result, ensure_ascii=False))
    if result["integrity_check"] != "ok" or not result["items_schema_unchanged"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
