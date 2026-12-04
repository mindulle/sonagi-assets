"""Offline tests for ASSET-27: material tag normalization (items.tags JSON -> item_tags)."""

from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import normalize_material_tags  # noqa: E402


def _make_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE items
           (id TEXT PRIMARY KEY, name TEXT, ext TEXT, tags TEXT,
            annotation TEXT, url TEXT, created_at INTEGER,
            thumbnail_path TEXT, original_path TEXT)"""
    )
    conn.execute("CREATE TABLE tags (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE)")
    conn.execute(
        """CREATE TABLE item_tags
           (item_id TEXT NOT NULL, tag_id INTEGER NOT NULL,
            PRIMARY KEY (item_id, tag_id),
            FOREIGN KEY (item_id) REFERENCES items(id) ON DELETE CASCADE,
            FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE)"""
    )
    return conn


class MaterialTagNormalizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = _make_db()
        rows = [
            ("IT-1", "Button", "svg", json.dumps(["category:ui-component", "scope:bundle", "style:minimal"]), "", "", 100, "/t/1.png", "/o/1.svg"),
            ("IT-2", "Card", "svg", json.dumps(["category:ui-component", "scope:bundle"]), "", "", 200, "/t/2.png", "/o/2.svg"),
            ("IT-3", "Modal", "png", json.dumps(["category:ui-component-extra", "scope:output"]), "", "", 300, "/t/3.png", "/o/3.png"),
            ("IT-4", "Glyph A", "svg", json.dumps(["kind:glyph", "category:ui-component"]), "", "", 400, "/t/4.png", "/o/4.svg"),
            ("IT-5", "DuplicateTag", "png", json.dumps([" style:minimal ", "style:minimal", ""]), "", "", 500, "", ""),
        ]
        self.conn.executemany("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?)", rows)
        # Simulate stale/partial item_tags before normalization
        self.conn.execute("INSERT INTO tags (name) VALUES ('stale:orphan')")
        self.conn.commit()

    def tearDown(self) -> None:
        self.conn.close()

    def test_normalize_idempotent_and_unique_tag_count_matches_json(self) -> None:
        stats1 = normalize_material_tags.normalize_all_item_tags(self.conn)
        self.assertEqual(stats1["items_scanned"], 5)
        self.assertEqual(stats1["unique_tags_json"], stats1["unique_tags_db"])
        self.assertEqual(stats1["unique_tags_db"], 6)
        self.assertEqual(stats1["item_tags_count"], 10)

        # Second run is completely idempotent
        stats2 = normalize_material_tags.normalize_all_item_tags(self.conn)
        self.assertEqual(stats1, stats2)

    def test_exact_tag_join_filter_and_facets(self) -> None:
        normalize_material_tags.normalize_all_item_tags(self.conn)

        # Exact tag=category:ui-component must match IT-1 and IT-2 (IT-4 excluded as glyph, IT-3 is ui-component-extra)
        res = normalize_material_tags.query_items(self.conn, tag="category:ui-component")
        self.assertEqual(res["total"], 2)
        self.assertEqual([item["id"] for item in res["items"]], ["IT-2", "IT-1"])

        # Including glyphs yields 3
        res_all = normalize_material_tags.query_items(self.conn, tag="category:ui-component", include_glyphs=True)
        self.assertEqual(res_all["total"], 3)

        facets = {f["tag"]: f["count"] for f in normalize_material_tags.get_tag_facets(self.conn, limit=20)}
        self.assertEqual(facets["category:ui-component"], 3)
        self.assertEqual(facets["category:ui-component-extra"], 1)

    def test_legacy_like_search_zero_regression(self) -> None:
        normalize_material_tags.normalize_all_item_tags(self.conn)

        # Legacy LIKE search by name, tags substring, or ext
        by_name = normalize_material_tags.query_items(self.conn, search="Card")
        self.assertEqual([i["id"] for i in by_name["items"]], ["IT-2"])

        by_tag_substr = normalize_material_tags.query_items(self.conn, search="ui-component")
        self.assertEqual(by_tag_substr["total"], 3)

        by_ext = normalize_material_tags.query_items(self.conn, search="svg")
        self.assertEqual([i["id"] for i in by_ext["items"]], ["IT-2", "IT-1"])

        by_scope = normalize_material_tags.query_items(self.conn, license_scope="output")
        self.assertEqual([i["id"] for i in by_scope["items"]], ["IT-3"])

    def test_sync_item_tags_updates_both_json_and_junction(self) -> None:
        normalize_material_tags.normalize_all_item_tags(self.conn)
        synced = normalize_material_tags.sync_item_tags(
            self.conn,
            "IT-2",
            ["category:layout", " scope:bundle ", "category:layout"],
            update_json=True,
        )
        self.conn.commit()
        self.assertEqual(synced, ["category:layout", "scope:bundle"])

        row = self.conn.execute("SELECT tags FROM items WHERE id = 'IT-2'").fetchone()
        self.assertEqual(json.loads(row["tags"]), ["category:layout", "scope:bundle"])

        res_old = normalize_material_tags.query_items(self.conn, tag="category:ui-component")
        self.assertEqual(res_old["total"], 1)
        res_new = normalize_material_tags.query_items(self.conn, tag="category:layout")
        self.assertEqual([i["id"] for i in res_new["items"]], ["IT-2"])


if __name__ == "__main__":
    unittest.main()
