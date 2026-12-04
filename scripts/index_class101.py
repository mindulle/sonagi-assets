"""Class101 course PDF indexer (ASSET-19).

Indexes course folders as works(kind='course', rights='internal-only') and PDF pages
as excerpts(id=sha1(rel_path)[:12] + '-p' + page, kind='page'). Never copies 4GB
originals; writes 480px thumbnails only under REFERENCES_DIR.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import reference_hub  # noqa: E402

DEFAULT_CACHE_DIR = Path(os.environ.get("CLASS101_CACHE_DIR", "/home/ubuntu/llm-wiki/_class101_cache"))
THUMB_WIDTH = 480


def page_excerpt_id(rel_pdf_path: str, page_num: int) -> str:
    digest = hashlib.sha1(rel_pdf_path.encode("utf-8")).hexdigest()[:12]
    return f"{digest}-p{page_num}"


def _default_extract_pdf(pdf_path: Path, thumb_dir: Path, rel_pdf_path: str) -> list[dict[str, object]]:
    """Extract text and render 480px thumbnails for each page using PDFium."""
    import pypdfium2 as pdfium

    thumb_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(rel_pdf_path.encode("utf-8")).hexdigest()[:12]
    pages: list[dict[str, object]] = []
    with pdfium.PdfDocument(str(pdf_path)) as doc:
        for idx, page_index in enumerate(range(len(doc)), start=1):
            page = doc[page_index]
            try:
                width, _ = page.get_size()
                scale = THUMB_WIDTH / max(width, 1.0)
                text_page = page.get_textpage()
                try:
                    text = text_page.get_text_bounded().strip()
                finally:
                    text_page.close()
                bitmap = page.render(scale=scale, fill_color=(255, 255, 255, 255), rev_byteorder=True)
                try:
                    image = bitmap.to_pil().convert("RGB")
                finally:
                    bitmap.close()
            finally:
                page.close()
            thumb_path = thumb_dir / f"{digest}-p{idx}.png"
            image.save(thumb_path, format="PNG")
            pages.append({"page": idx, "text": text, "thumb_path": str(thumb_path)})
    return pages


def index_class101(
    conn: sqlite3.Connection,
    src_dir: Path,
    ref_dir: Path,
    *,
    extractor: Callable[[Path, Path, str], list[dict[str, object]]] | None = None,
) -> dict[str, int]:
    """Index all Class101 course folders and PDFs idempotently."""
    reference_hub.init_reference_schema(conn)
    extract_fn = extractor or _default_extract_pdf
    thumb_root = ref_dir / "class101"

    if not src_dir.is_dir():
        raise FileNotFoundError(f"Class101 cache directory not found: {src_dir}")

    works_count = 0
    pdfs_processed = 0
    pdfs_skipped = 0
    excerpts_count = 0

    for course_dir in sorted(p for p in src_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
        pdfs = sorted(course_dir.rglob("*.pdf"))
        if not pdfs:
            continue

        course_rel = course_dir.relative_to(src_dir).as_posix()
        work_id, _ = reference_hub.upsert_work(
            conn,
            work_id=f"class101-{reference_hub.deterministic_id(course_rel)}",
            kind="course",
            title=course_dir.name,
            source_platform="class101",
            external_id=course_rel,
            rights="internal-only",
            rights_basis="유료 강의 교안",
            tags=["ref:source:class101", "ref:kind:course"],
            body_for_search=course_dir.name,
        )
        works_count += 1

        first_thumb = ""
        for pdf_path in pdfs:
            rel_pdf = pdf_path.relative_to(src_dir).as_posix()
            first_ex_id = page_excerpt_id(rel_pdf, 1)
            already = conn.execute("SELECT 1 FROM excerpts WHERE id = ?", (first_ex_id,)).fetchone()
            if already is not None:
                pdfs_skipped += 1
                continue

            pages = extract_fn(pdf_path, thumb_root / course_rel, rel_pdf)
            for page_info in pages:
                page_num = int(page_info["page"])
                ex_id = page_excerpt_id(rel_pdf, page_num)
                thumb_path = str(page_info.get("thumb_path", ""))
                if not first_thumb and thumb_path:
                    first_thumb = thumb_path
                reference_hub.upsert_excerpt(
                    conn,
                    excerpt_id=ex_id,
                    work_id=work_id,
                    kind="page",
                    locator={"page": page_num, "pdf": rel_pdf},
                    title=f"{pdf_path.stem} p.{page_num}",
                    body_text=str(page_info.get("text", "")),
                    image_path=thumb_path,
                    rights=None,  # Inherits internal-only from parent work
                    tags=["ref:source:class101"],
                )
                excerpts_count += 1
            pdfs_processed += 1

        if first_thumb:
            conn.execute(
                "UPDATE works SET cover_path = COALESCE(NULLIF(cover_path, ''), ?) WHERE id = ?",
                (first_thumb, work_id),
            )

    conn.commit()
    return {
        "works": works_count,
        "pdfs_processed": pdfs_processed,
        "pdfs_skipped": pdfs_skipped,
        "excerpts_indexed": excerpts_count,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Index Class101 course PDFs into Reference Hub.")
    parser.add_argument("--src", default=str(DEFAULT_CACHE_DIR), help="Class101 cache directory")
    parser.add_argument("--db", default=os.environ.get("DB_PATH", "asset_hub.db"), help="SQLite DB path")
    parser.add_argument("--ref-dir", default=str(reference_hub.REFERENCES_DIR), help="Thumbnails output dir")
    args = parser.parse_args()

    conn = sqlite3.connect(args.db, timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        stats = index_class101(conn, Path(args.src), Path(args.ref_dir))
        print(json.dumps(stats, ensure_ascii=False))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
