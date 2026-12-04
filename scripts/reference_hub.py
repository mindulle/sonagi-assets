"""Reference Hub core schema, FTS5 trigram search, CRUD, and safe rendering (ASSET-17..24)."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

REFERENCES_DIR = Path(os.environ.get("REFERENCES_DIR", "/srv/sonagi-assets/references"))

VALID_RIGHTS = ("public-domain", "link-only", "internal-only", "open-source", "restricted")
VALID_KINDS = ("painting", "web", "mobile", "course", "video", "clip", "document")

_SAFE_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_CODE_SPAN_RE = re.compile(r"`([^`]+)`")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC_RE = re.compile(r"\*([^*]+)\*")
_SVG_SCRIPT_RE = re.compile(r"<\s*script\b[^>]*>.*?<\s*/\s*script\s*>", re.IGNORECASE | re.DOTALL)
_SVG_FOREIGN_RE = re.compile(r"<\s*foreignObject\b[^>]*>.*?<\s*/\s*foreignObject\s*>", re.IGNORECASE | re.DOTALL)
_SVG_EVENT_RE = re.compile(r"""\s+on[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)
_SVG_HREF_ATTR_RE = re.compile(r"""\s+(?:href|xlink:href)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.IGNORECASE)


def now_ms() -> int:
    return int(time.time() * 1000)


def make_id(prefix: str = "ref") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def deterministic_id(key: str, prefix: str = "") -> str:
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    return f"{prefix}{digest}" if prefix else digest


def init_reference_schema(conn: sqlite3.Connection) -> None:
    """Create Reference Hub tables, indexes, triggers, and FTS5 trigram index idempotently.

    Never touches the legacy `items` table.
    """
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA recursive_triggers = ON;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS works (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            creator TEXT NOT NULL DEFAULT '',
            year TEXT NOT NULL DEFAULT '',
            source_platform TEXT NOT NULL DEFAULT '',
            external_id TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            cover_path TEXT NOT NULL DEFAULT '',
            rights TEXT NOT NULL DEFAULT 'internal-only',
            rights_basis TEXT NOT NULL DEFAULT '',
            rights_url TEXT NOT NULL DEFAULT '',
            meta_json TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );

        CREATE UNIQUE INDEX IF NOT EXISTS idx_works_source_external
            ON works(source_platform, external_id)
            WHERE external_id != '';
        CREATE INDEX IF NOT EXISTS idx_works_kind ON works(kind);
        CREATE INDEX IF NOT EXISTS idx_works_rights ON works(rights);

        CREATE TABLE IF NOT EXISTS excerpts (
            id TEXT PRIMARY KEY,
            work_id TEXT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
            kind TEXT NOT NULL DEFAULT 'page',
            locator_json TEXT NOT NULL DEFAULT '{}',
            title TEXT NOT NULL DEFAULT '',
            body_text TEXT NOT NULL DEFAULT '',
            image_path TEXT NOT NULL DEFAULT '',
            rights TEXT,
            created_at INTEGER NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_excerpts_work_id ON excerpts(work_id);

        CREATE TABLE IF NOT EXISTS studies (
            id TEXT PRIMARY KEY,
            work_id TEXT REFERENCES works(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            body_md TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'draft',
            wiki_path TEXT NOT NULL DEFAULT '',
            rights TEXT,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_studies_work_id ON studies(work_id);

        CREATE TABLE IF NOT EXISTS study_excerpts (
            study_id TEXT NOT NULL REFERENCES studies(id) ON DELETE CASCADE,
            excerpt_id TEXT NOT NULL REFERENCES excerpts(id) ON DELETE CASCADE,
            sort_order INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (study_id, excerpt_id)
        );

        CREATE TABLE IF NOT EXISTS diagrams (
            id TEXT PRIMARY KEY,
            study_id TEXT REFERENCES studies(id) ON DELETE CASCADE,
            work_id TEXT REFERENCES works(id) ON DELETE CASCADE,
            title TEXT NOT NULL DEFAULT '',
            format TEXT NOT NULL DEFAULT 'svg',
            content TEXT NOT NULL DEFAULT '',
            external_url TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_diagrams_study_id ON diagrams(study_id);
        CREATE INDEX IF NOT EXISTS idx_diagrams_work_id ON diagrams(work_id);

        CREATE TABLE IF NOT EXISTS ref_tags (
            ref_type TEXT NOT NULL CHECK (ref_type IN ('work', 'excerpt', 'study')),
            ref_id TEXT NOT NULL,
            tag TEXT NOT NULL,
            PRIMARY KEY (ref_type, ref_id, tag)
        );

        CREATE INDEX IF NOT EXISTS idx_ref_tags_tag ON ref_tags(tag);
        CREATE INDEX IF NOT EXISTS idx_ref_tags_ref ON ref_tags(ref_type, ref_id);

        CREATE TABLE IF NOT EXISTS ref_doc (
            rowid INTEGER PRIMARY KEY AUTOINCREMENT,
            ref_type TEXT NOT NULL CHECK (ref_type IN ('work', 'excerpt', 'study')),
            ref_id TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            tags TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            rights TEXT NOT NULL DEFAULT 'internal-only',
            UNIQUE (ref_type, ref_id)
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS ref_fts USING fts5(
            title,
            body,
            tags,
            source,
            content='ref_doc',
            content_rowid='rowid',
            tokenize='trigram'
        );

        CREATE TRIGGER IF NOT EXISTS trg_works_delete_tags
        AFTER DELETE ON works
        BEGIN
            DELETE FROM ref_tags WHERE ref_type = 'work' AND ref_id = OLD.id;
            INSERT INTO ref_fts(ref_fts, rowid, title, body, tags, source)
            SELECT 'delete', rowid, title, body, tags, source FROM ref_doc WHERE ref_type = 'work' AND ref_id = OLD.id;
            DELETE FROM ref_doc WHERE ref_type = 'work' AND ref_id = OLD.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_excerpts_delete_tags
        AFTER DELETE ON excerpts
        BEGIN
            DELETE FROM ref_tags WHERE ref_type = 'excerpt' AND ref_id = OLD.id;
            INSERT INTO ref_fts(ref_fts, rowid, title, body, tags, source)
            SELECT 'delete', rowid, title, body, tags, source FROM ref_doc WHERE ref_type = 'excerpt' AND ref_id = OLD.id;
            DELETE FROM ref_doc WHERE ref_type = 'excerpt' AND ref_id = OLD.id;
        END;

        CREATE TRIGGER IF NOT EXISTS trg_studies_delete_tags
        AFTER DELETE ON studies
        BEGIN
            DELETE FROM ref_tags WHERE ref_type = 'study' AND ref_id = OLD.id;
            INSERT INTO ref_fts(ref_fts, rowid, title, body, tags, source)
            SELECT 'delete', rowid, title, body, tags, source FROM ref_doc WHERE ref_type = 'study' AND ref_id = OLD.id;
            DELETE FROM ref_doc WHERE ref_type = 'study' AND ref_id = OLD.id;
        END;
        """
    )


def normalize_tag_list(tags: Iterable[str] | None) -> list[str]:
    if not tags:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for raw in tags:
        tag = str(raw).strip()
        if tag and tag not in seen:
            seen.add(tag)
            out.append(tag)
    return out


def set_ref_tags(conn: sqlite3.Connection, ref_type: str, ref_id: str, tags: Iterable[str]) -> list[str]:
    cleaned = normalize_tag_list(tags)
    conn.execute("DELETE FROM ref_tags WHERE ref_type = ? AND ref_id = ?", (ref_type, ref_id))
    for tag in cleaned:
        conn.execute(
            "INSERT OR IGNORE INTO ref_tags (ref_type, ref_id, tag) VALUES (?, ?, ?)",
            (ref_type, ref_id, tag),
        )
    return cleaned


def get_ref_tags(conn: sqlite3.Connection, ref_type: str, ref_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT tag FROM ref_tags WHERE ref_type = ? AND ref_id = ? ORDER BY tag ASC",
        (ref_type, ref_id),
    ).fetchall()
    return [r[0] for r in rows]


def _resolve_rights_for_ref(conn: sqlite3.Connection, ref_type: str, ref_id: str) -> str:
    if ref_type == "work":
        row = conn.execute("SELECT rights FROM works WHERE id = ?", (ref_id,)).fetchone()
        return row[0] if row else "internal-only"
    if ref_type == "excerpt":
        row = conn.execute(
            """SELECT COALESCE(e.rights, w.rights, 'internal-only')
               FROM excerpts e LEFT JOIN works w ON e.work_id = w.id
               WHERE e.id = ?""",
            (ref_id,),
        ).fetchone()
        return row[0] if row else "internal-only"
    if ref_type == "study":
        row = conn.execute(
            """SELECT COALESCE(s.rights, w.rights, 'internal-only')
               FROM studies s LEFT JOIN works w ON s.work_id = w.id
               WHERE s.id = ?""",
            (ref_id,),
        ).fetchone()
        return row[0] if row else "internal-only"
    return "internal-only"


def upsert_ref_doc(
    conn: sqlite3.Connection,
    ref_type: str,
    ref_id: str,
    title: str,
    body: str,
    tags: Iterable[str] | str | None = None,
    source: str = "",
    rights: str | None = None,
) -> int:
    """Upsert ref_doc and ref_fts together atomically.

    If `tags` is an iterable of strings, syncs `ref_tags` first and derives FTS tags from `ref_tags`.
    If `tags` is None, derives FTS tags directly from existing `ref_tags`.
    """
    if isinstance(tags, str):
        tag_list = normalize_tag_list(tags.split())
        set_ref_tags(conn, ref_type, ref_id, tag_list)
    elif tags is not None:
        tag_list = set_ref_tags(conn, ref_type, ref_id, tags)
    else:
        tag_list = get_ref_tags(conn, ref_type, ref_id)

    tags_str = " ".join(tag_list)
    resolved_rights = rights if rights is not None else _resolve_rights_for_ref(conn, ref_type, ref_id)
    title_s = title or ""
    body_s = body or ""
    source_s = source or ""

    existing = conn.execute(
        "SELECT rowid, title, body, tags, source FROM ref_doc WHERE ref_type = ? AND ref_id = ?",
        (ref_type, ref_id),
    ).fetchone()

    if existing is not None:
        rowid, old_title, old_body, old_tags, old_source = existing[0], existing[1], existing[2], existing[3], existing[4]
        conn.execute(
            "INSERT INTO ref_fts(ref_fts, rowid, title, body, tags, source) VALUES ('delete', ?, ?, ?, ?, ?)",
            (rowid, old_title, old_body, old_tags, old_source),
        )
        conn.execute(
            """UPDATE ref_doc
               SET title = ?, body = ?, tags = ?, source = ?, rights = ?
               WHERE rowid = ?""",
            (title_s, body_s, tags_str, source_s, resolved_rights, rowid),
        )
        conn.execute(
            "INSERT INTO ref_fts(rowid, title, body, tags, source) VALUES (?, ?, ?, ?, ?)",
            (rowid, title_s, body_s, tags_str, source_s),
        )
        return int(rowid)

    cur = conn.execute(
        """INSERT INTO ref_doc (ref_type, ref_id, title, body, tags, source, rights)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (ref_type, ref_id, title_s, body_s, tags_str, source_s, resolved_rights),
    )
    rowid = int(cur.lastrowid)
    conn.execute(
        "INSERT INTO ref_fts(rowid, title, body, tags, source) VALUES (?, ?, ?, ?, ?)",
        (rowid, title_s, body_s, tags_str, source_s),
    )
    return rowid


def delete_ref_doc(conn: sqlite3.Connection, ref_type: str, ref_id: str, *, clear_tags: bool = True) -> bool:
    """Delete ref_doc, its ref_fts entry, and optionally its ref_tags."""
    existing = conn.execute(
        "SELECT rowid, title, body, tags, source FROM ref_doc WHERE ref_type = ? AND ref_id = ?",
        (ref_type, ref_id),
    ).fetchone()
    if existing is not None:
        rowid, old_title, old_body, old_tags, old_source = existing[0], existing[1], existing[2], existing[3], existing[4]
        conn.execute(
            "INSERT INTO ref_fts(ref_fts, rowid, title, body, tags, source) VALUES ('delete', ?, ?, ?, ?, ?)",
            (rowid, old_title, old_body, old_tags, old_source),
        )
        conn.execute("DELETE FROM ref_doc WHERE rowid = ?", (rowid,))
    if clear_tags:
        conn.execute("DELETE FROM ref_tags WHERE ref_type = ? AND ref_id = ?", (ref_type, ref_id))
    return existing is not None


def count_orphan_fts_rows(conn: sqlite3.Connection) -> int:
    """Return count of FTS5 docsize rows whose rowid is missing from ref_doc."""
    row = conn.execute("SELECT COUNT(*) FROM ref_fts_docsize WHERE id NOT IN (SELECT rowid FROM ref_doc)").fetchone()
    return int(row[0]) if row else 0


def _fts_phrase(query: str) -> str:
    escaped = query.replace('"', '""')
    return f'"{escaped}"'


def search_references(
    conn: sqlite3.Connection,
    query: str = "",
    *,
    kind: str = "",
    rights: str = "",
    tag: str = "",
    ref_type: str = "",
    include_internal: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Search Reference Hub using FTS5 trigram (>=3 chars) or LIKE fallback (<=2 chars)."""
    q = (query or "").strip()
    conditions: list[str] = []
    params: list[Any] = []

    if not include_internal:
        conditions.append("d.rights != 'internal-only'")

    if rights:
        conditions.append("d.rights = ?")
        params.append(rights)

    if ref_type:
        conditions.append("d.ref_type = ?")
        params.append(ref_type)

    if tag:
        conditions.append("EXISTS (SELECT 1 FROM ref_tags rt WHERE rt.ref_type = d.ref_type AND rt.ref_id = d.ref_id AND rt.tag = ?)")
        params.append(tag)

    if kind:
        conditions.append(
            """(
                (d.ref_type = 'work' AND EXISTS (SELECT 1 FROM works w WHERE w.id = d.ref_id AND w.kind = ?))
                OR (d.ref_type = 'excerpt' AND EXISTS (
                    SELECT 1 FROM excerpts e JOIN works w ON w.id = e.work_id WHERE e.id = d.ref_id AND w.kind = ?
                ))
                OR (d.ref_type = 'study' AND EXISTS (
                    SELECT 1 FROM studies s JOIN works w ON w.id = s.work_id WHERE s.id = d.ref_id AND w.kind = ?
                ))
            )"""
        )
        params.extend([kind, kind, kind])

    if len(q) >= 3:
        from_clause = "FROM ref_fts JOIN ref_doc d ON d.rowid = ref_fts.rowid"
        conditions.insert(0, "ref_fts MATCH ?")
        params.insert(0, _fts_phrase(q))
        order_clause = "ORDER BY ref_fts.rank"
        mode = "fts5_trigram"
    elif len(q) > 0:
        from_clause = "FROM ref_doc d"
        like_term = f"%{q}%"
        conditions.insert(0, "(d.title LIKE ? OR d.body LIKE ? OR d.tags LIKE ? OR d.source LIKE ?)")
        params = [like_term, like_term, like_term, like_term] + params
        order_clause = "ORDER BY d.rowid DESC"
        mode = "like_fallback"
    else:
        from_clause = "FROM ref_doc d"
        order_clause = "ORDER BY d.rowid DESC"
        mode = "filter"

    where_clause = (" WHERE " + " AND ".join(conditions)) if conditions else ""

    total_row = conn.execute(f"SELECT COUNT(*) {from_clause}{where_clause}", params).fetchone()
    total = int(total_row[0]) if total_row else 0

    rows = conn.execute(
        f"""SELECT d.ref_type, d.ref_id, d.title, d.body, d.tags, d.source, d.rights
            {from_clause}{where_clause}
            {order_clause}
            LIMIT ? OFFSET ?""",
        params + [limit, offset],
    ).fetchall()

    results = []
    for r in rows:
        body_text = r[3] or ""
        snippet = body_text[:180] + ("..." if len(body_text) > 180 else "")
        results.append(
            {
                "ref_type": r[0],
                "ref_id": r[1],
                "title": r[2],
                "snippet": snippet,
                "tags": r[4].split() if r[4] else [],
                "source": r[5],
                "rights": r[6],
            }
        )

    return {"total": total, "mode": mode, "results": results}


def upsert_work(
    conn: sqlite3.Connection,
    *,
    work_id: str | None = None,
    kind: str,
    title: str,
    creator: str = "",
    year: str = "",
    source_platform: str = "",
    external_id: str = "",
    source_url: str = "",
    cover_path: str = "",
    rights: str = "internal-only",
    rights_basis: str = "",
    rights_url: str = "",
    meta: dict[str, Any] | None = None,
    tags: Iterable[str] | None = None,
    body_for_search: str = "",
) -> tuple[str, bool]:
    """Insert or update a work idempotently by (source_platform, external_id) or work_id.

    Returns (work_id, created).
    """
    ts = now_ms()
    meta_json = json.dumps(meta or {}, ensure_ascii=False)
    existing_id = None
    if source_platform and external_id:
        row = conn.execute(
            "SELECT id FROM works WHERE source_platform = ? AND external_id = ?",
            (source_platform, external_id),
        ).fetchone()
        if row:
            existing_id = row[0]
    if existing_id is None and work_id:
        row = conn.execute("SELECT id FROM works WHERE id = ?", (work_id,)).fetchone()
        if row:
            existing_id = row[0]

    created = existing_id is None
    final_id = existing_id or work_id or make_id("work")

    if created:
        conn.execute(
            """INSERT INTO works
               (id, kind, title, creator, year, source_platform, external_id, source_url,
                cover_path, rights, rights_basis, rights_url, meta_json, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                final_id,
                kind,
                title,
                creator,
                year,
                source_platform,
                external_id,
                source_url,
                cover_path,
                rights,
                rights_basis,
                rights_url,
                meta_json,
                ts,
                ts,
            ),
        )
    else:
        conn.execute(
            """UPDATE works
               SET kind = ?, title = ?, creator = ?, year = ?, source_url = ?,
                   cover_path = COALESCE(NULLIF(?, ''), cover_path),
                   rights = ?, rights_basis = ?, rights_url = ?, meta_json = ?, updated_at = ?
               WHERE id = ?""",
            (
                kind,
                title,
                creator,
                year,
                source_url,
                cover_path,
                rights,
                rights_basis,
                rights_url,
                meta_json,
                ts,
                final_id,
            ),
        )

    if not created:
        conn.execute(
            "UPDATE ref_doc SET rights = ? WHERE ref_type = 'excerpt' AND ref_id IN (SELECT id FROM excerpts WHERE work_id = ? AND rights IS NULL)",
            (rights, final_id),
        )
        conn.execute(
            "UPDATE ref_doc SET rights = ? WHERE ref_type = 'study' AND ref_id IN (SELECT id FROM studies WHERE work_id = ? AND rights IS NULL)",
            (rights, final_id),
        )

    upsert_ref_doc(
        conn,
        "work",
        final_id,
        title=title,
        body=body_for_search or f"{creator} {year}".strip(),
        tags=tags,
        source=source_platform or source_url,
        rights=rights,
    )
    return final_id, created


def upsert_excerpt(
    conn: sqlite3.Connection,
    *,
    excerpt_id: str,
    work_id: str,
    kind: str = "page",
    locator: dict[str, Any] | None = None,
    title: str = "",
    body_text: str = "",
    image_path: str = "",
    rights: str | None = None,
    tags: Iterable[str] | None = None,
) -> str:
    ts = now_ms()
    locator_json = json.dumps(locator or {}, ensure_ascii=False)
    conn.execute(
        """INSERT INTO excerpts (id, work_id, kind, locator_json, title, body_text, image_path, rights, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET
               work_id = excluded.work_id,
               kind = excluded.kind,
               locator_json = excluded.locator_json,
               title = excluded.title,
               body_text = excluded.body_text,
               image_path = excluded.image_path,
               rights = excluded.rights""",
        (excerpt_id, work_id, kind, locator_json, title, body_text, image_path, rights, ts),
    )
    work_row = conn.execute("SELECT title, source_platform, rights FROM works WHERE id = ?", (work_id,)).fetchone()
    work_title = work_row[0] if work_row else ""
    source_platform = work_row[1] if work_row else ""
    effective_rights = rights if rights is not None else (work_row[2] if work_row else "internal-only")

    upsert_ref_doc(
        conn,
        "excerpt",
        excerpt_id,
        title=title or work_title,
        body=body_text,
        tags=tags,
        source=source_platform,
        rights=effective_rights,
    )
    return excerpt_id


def upsert_study(
    conn: sqlite3.Connection,
    *,
    study_id: str | None = None,
    work_id: str | None = None,
    title: str,
    body_md: str = "",
    status: str = "draft",
    wiki_path: str = "",
    rights: str | None = None,
    excerpt_ids: Iterable[str] | None = None,
    tags: Iterable[str] | None = None,
) -> str:
    ts = now_ms()
    final_id = study_id or make_id("study")
    existing = conn.execute("SELECT id FROM studies WHERE id = ?", (final_id,)).fetchone()
    if existing:
        conn.execute(
            """UPDATE studies
               SET work_id = ?, title = ?, body_md = ?, status = ?, wiki_path = ?, rights = ?, updated_at = ?
               WHERE id = ?""",
            (work_id, title, body_md, status, wiki_path, rights, ts, final_id),
        )
    else:
        conn.execute(
            """INSERT INTO studies (id, work_id, title, body_md, status, wiki_path, rights, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (final_id, work_id, title, body_md, status, wiki_path, rights, ts, ts),
        )

    if excerpt_ids is not None:
        conn.execute("DELETE FROM study_excerpts WHERE study_id = ?", (final_id,))
        for idx, ex_id in enumerate(excerpt_ids):
            conn.execute(
                "INSERT OR IGNORE INTO study_excerpts (study_id, excerpt_id, sort_order) VALUES (?, ?, ?)",
                (final_id, ex_id, idx),
            )

    effective_rights = _resolve_rights_for_ref(conn, "study", final_id)
    upsert_ref_doc(
        conn,
        "study",
        final_id,
        title=title,
        body=body_md,
        tags=tags,
        source=wiki_path or "study",
        rights=effective_rights,
    )
    return final_id


def upsert_diagram(
    conn: sqlite3.Connection,
    *,
    diagram_id: str | None = None,
    study_id: str | None = None,
    work_id: str | None = None,
    title: str = "",
    format: str = "svg",
    content: str = "",
    external_url: str = "",
) -> str:
    ts = now_ms()
    final_id = diagram_id or make_id("diag")
    safe_content = sanitize_svg(content) if format == "svg" else content
    conn.execute(
        """INSERT INTO diagrams (id, study_id, work_id, title, format, content, external_url, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET
               study_id = excluded.study_id,
               work_id = excluded.work_id,
               title = excluded.title,
               format = excluded.format,
               content = excluded.content,
               external_url = excluded.external_url""",
        (final_id, study_id, work_id, title, format, safe_content, external_url, ts),
    )
    return final_id


def render_safe_markdown(md_text: str) -> str:
    """Whitelist Markdown renderer: raw HTML and <script> tags are always escaped."""
    if not md_text:
        return ""
    lines = md_text.replace("\r\n", "\n").split("\n")
    html_parts: list[str] = []
    in_list = False

    def _inline(raw: str) -> str:
        escaped = html.escape(raw, quote=True)
        escaped = _CODE_SPAN_RE.sub(r"<code>\1</code>", escaped)
        escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
        escaped = _ITALIC_RE.sub(r"<em>\1</em>", escaped)
        escaped = _SAFE_LINK_RE.sub(r'<a href="\2" target="_blank" rel="noopener noreferrer">\1</a>', escaped)
        return escaped

    for line in lines:
        stripped = line.strip()
        if not stripped:
            if in_list:
                html_parts.append("</ul>")
                in_list = False
            continue
        if stripped.startswith("- ") or stripped.startswith("* "):
            if not in_list:
                html_parts.append("<ul>")
                in_list = True
            html_parts.append(f"<li>{_inline(stripped[2:])}</li>")
            continue
        if in_list:
            html_parts.append("</ul>")
            in_list = False
        if stripped.startswith("### "):
            html_parts.append(f"<h3>{_inline(stripped[4:])}</h3>")
        elif stripped.startswith("## "):
            html_parts.append(f"<h2>{_inline(stripped[3:])}</h2>")
        elif stripped.startswith("# "):
            html_parts.append(f"<h1>{_inline(stripped[2:])}</h1>")
        else:
            html_parts.append(f"<p>{_inline(stripped)}</p>")

    if in_list:
        html_parts.append("</ul>")
    return "\n".join(html_parts)


def _clean_svg_href(match: re.Match[str]) -> str:
    val = match.group(1) if match.group(1) is not None else (match.group(2) if match.group(2) is not None else match.group(3) or "")
    decoded = html.unescape(val)
    normalized = re.sub(r"[\s\x00-\x1f\x7f]+", "", decoded).lower()
    if normalized.startswith(("javascript:", "vbscript:", "data:text/html")):
        return ""
    return match.group(0)


def sanitize_svg(svg_text: str) -> str:
    """Strip script, foreignObject, inline event handlers, and dangerous hrefs from SVG."""
    if not svg_text:
        return ""
    cleaned = _SVG_SCRIPT_RE.sub("", svg_text)
    cleaned = _SVG_FOREIGN_RE.sub("", cleaned)
    cleaned = _SVG_EVENT_RE.sub("", cleaned)
    cleaned = _SVG_HREF_ATTR_RE.sub(_clean_svg_href, cleaned)
    return cleaned


def delete_work(conn: sqlite3.Connection, work_id: str) -> bool:
    """Delete a work and clean up all ref_doc, ref_fts, and ref_tags entries."""
    ex_ids = [r[0] for r in conn.execute("SELECT id FROM excerpts WHERE work_id = ?", (work_id,)).fetchall()]
    st_ids = [r[0] for r in conn.execute("SELECT id FROM studies WHERE work_id = ?", (work_id,)).fetchall()]
    for ex_id in ex_ids:
        delete_ref_doc(conn, "excerpt", ex_id)
    for st_id in st_ids:
        delete_ref_doc(conn, "study", st_id)
    delete_ref_doc(conn, "work", work_id)
    cur = conn.execute("DELETE FROM works WHERE id = ?", (work_id,))
    return cur.rowcount > 0


def list_works(
    conn: sqlite3.Connection,
    *,
    kind: str = "",
    rights: str = "",
    tag: str = "",
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    conditions: list[str] = []
    params: list[Any] = []
    if kind:
        conditions.append("w.kind = ?")
        params.append(kind)
    if rights:
        conditions.append("w.rights = ?")
        params.append(rights)
    if tag:
        conditions.append("EXISTS (SELECT 1 FROM ref_tags rt WHERE rt.ref_type = 'work' AND rt.ref_id = w.id AND rt.tag = ?)")
        params.append(tag)

    where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
    total = int(conn.execute(f"SELECT COUNT(*) FROM works w{where}", params).fetchone()[0])

    rows = conn.execute(
        f"""SELECT w.*,
                   (SELECT COUNT(*) FROM excerpts e WHERE e.work_id = w.id) AS excerpt_count,
                   (SELECT COUNT(*) FROM studies s WHERE s.work_id = w.id) AS study_count
            FROM works w{where}
            ORDER BY w.updated_at DESC, w.created_at DESC
            LIMIT ? OFFSET ?""",
        params + [limit, offset],
    ).fetchall()

    items = []
    for r in rows:
        work_id = r["id"] if isinstance(r, sqlite3.Row) else r[0]
        items.append(
            {
                "id": work_id,
                "kind": r["kind"],
                "title": r["title"],
                "creator": r["creator"],
                "year": r["year"],
                "source_platform": r["source_platform"],
                "source_url": r["source_url"],
                "has_cover": bool(r["cover_path"]),
                "rights": r["rights"],
                "rights_basis": r["rights_basis"],
                "rights_url": r["rights_url"],
                "excerpt_count": r["excerpt_count"],
                "study_count": r["study_count"],
                "tags": get_ref_tags(conn, "work", work_id),
            }
        )
    return {"total": total, "items": items}


def get_work_detail(conn: sqlite3.Connection, work_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM works WHERE id = ?", (work_id,)).fetchone()
    if row is None:
        return None

    excerpts_rows = conn.execute(
        """SELECT e.*, COALESCE(e.rights, w.rights) AS effective_rights
           FROM excerpts e
           JOIN works w ON w.id = e.work_id
           WHERE e.work_id = ?
           ORDER BY e.created_at ASC, e.id ASC""",
        (work_id,),
    ).fetchall()
    excerpts = []
    for er in excerpts_rows:
        excerpts.append(
            {
                "id": er["id"],
                "kind": er["kind"],
                "locator": json.loads(er["locator_json"] or "{}"),
                "title": er["title"],
                "body_text": er["body_text"],
                "has_image": bool(er["image_path"]),
                "rights": er["effective_rights"],
            }
        )

    studies_rows = conn.execute(
        """SELECT s.*, COALESCE(s.rights, w.rights) AS effective_rights
           FROM studies s
           LEFT JOIN works w ON w.id = s.work_id
           WHERE s.work_id = ?
           ORDER BY s.updated_at DESC""",
        (work_id,),
    ).fetchall()
    studies = []
    for sr in studies_rows:
        studies.append(
            {
                "id": sr["id"],
                "title": sr["title"],
                "body_md": sr["body_md"],
                "body_html": render_safe_markdown(sr["body_md"]),
                "status": sr["status"],
                "wiki_path": sr["wiki_path"],
                "rights": sr["effective_rights"],
                "tags": get_ref_tags(conn, "study", sr["id"]),
            }
        )

    diagrams_rows = conn.execute(
        """SELECT d.* FROM diagrams d
           WHERE d.work_id = ?
              OR d.study_id IN (SELECT id FROM studies WHERE work_id = ?)
           ORDER BY d.created_at ASC""",
        (work_id, work_id),
    ).fetchall()
    diagrams = []
    for dr in diagrams_rows:
        content = sanitize_svg(dr["content"]) if dr["format"] == "svg" else dr["content"]
        diagrams.append(
            {
                "id": dr["id"],
                "study_id": dr["study_id"],
                "title": dr["title"],
                "format": dr["format"],
                "content": content,
                "external_url": dr["external_url"],
            }
        )

    return {
        "id": row["id"],
        "kind": row["kind"],
        "title": row["title"],
        "creator": row["creator"],
        "year": row["year"],
        "source_platform": row["source_platform"],
        "external_id": row["external_id"],
        "source_url": row["source_url"],
        "has_cover": bool(row["cover_path"]),
        "rights": row["rights"],
        "rights_basis": row["rights_basis"],
        "rights_url": row["rights_url"],
        "meta": json.loads(row["meta_json"] or "{}"),
        "tags": get_ref_tags(conn, "work", work_id),
        "excerpts": excerpts,
        "studies": studies,
        "diagrams": diagrams,
    }


def ingest_clip(
    conn: sqlite3.Connection,
    *,
    message_id: str,
    title: str = "",
    content: str = "",
    url: str = "",
    author: str = "",
    channel_id: str = "",
    tags: Iterable[str] | None = None,
    screenshot_path: str = "",
) -> dict[str, Any]:
    """Idempotent ingestion for Discord/n8n clips (ASSET-23). Always link-only."""
    if not message_id or not str(message_id).strip():
        raise ValueError("message_id is required for idempotent clip ingestion")

    clean_tags = normalize_tag_list(list(tags or []) + ["ref:source:discord-clip"])
    work_id, created = upsert_work(
        conn,
        kind="clip",
        title=title or (url or f"Discord Clip {message_id}"),
        creator=author,
        source_platform="discord",
        external_id=str(message_id).strip(),
        source_url=url,
        cover_path=screenshot_path,
        rights="link-only",
        rights_basis="Discord clip link-only (screenshot internal only)",
        rights_url=url,
        meta={"channel_id": channel_id, "message_id": str(message_id).strip()},
        tags=clean_tags,
        body_for_search=content,
    )
    return {"success": True, "created": created, "work_id": work_id}
