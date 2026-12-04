"""Smoke test for Reference Hub schema & rights inheritance (ASSET-17)."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import reference_hub  # noqa: E402


def run_smoke(db_path: Path | str | None = None) -> dict[str, object]:
    tmp_dir = None
    if db_path is None:
        tmp_dir = tempfile.TemporaryDirectory()
        db_path = Path(tmp_dir.name) / "smoke_reference.db"

    conn = sqlite3.connect(str(db_path), timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            reference_hub.init_reference_schema(conn)
            # Re-run to verify idempotency
            reference_hub.init_reference_schema(conn)

            work_id, _ = reference_hub.upsert_work(
                conn,
                work_id="smoke-work-1",
                kind="course",
                title="타이포그래피 기초 교안",
                creator="소나기 스튜디오",
                source_platform="smoke",
                external_id="smoke-1",
                rights="internal-only",
                rights_basis="유료 강의 교안",
                tags=["ref:topic:typography"],
                body_for_search="타이포그래피와 자간 기초",
            )
            # Excerpt 1: rights=None -> inherits 'internal-only' from work
            ex1 = reference_hub.upsert_excerpt(
                conn,
                excerpt_id="smoke-ex-1",
                work_id=work_id,
                kind="page",
                locator={"page": 1},
                title="1장 자간과 행간",
                body_text="한글 타이포그래피에서 자간 조정은 가독성의 핵심입니다.",
                rights=None,
                tags=["ref:topic:kerning"],
            )
            # Excerpt 2: explicit rights override
            ex2 = reference_hub.upsert_excerpt(
                conn,
                excerpt_id="smoke-ex-2",
                work_id=work_id,
                kind="page",
                locator={"page": 2},
                title="2장 공개 예시",
                body_text="공개 가능한 그리드 시스템 예시입니다.",
                rights="public-domain",
            )
            study_id = reference_hub.upsert_study(
                conn,
                study_id="smoke-study-1",
                work_id=work_id,
                title="자간 메모",
                body_md="본문 **가독성** 요약",
                status="draft",
                excerpt_ids=[ex1, ex2],
            )
            diag_id = reference_hub.upsert_diagram(
                conn,
                diagram_id="smoke-diag-1",
                study_id=study_id,
                work_id=work_id,
                title="그리드 도해",
                format="svg",
                content='<svg viewBox="0 0 100 40"><rect width="100" height="40"/></svg>',
            )

        detail = reference_hub.get_work_detail(conn, work_id)
        assert detail is not None
        assert len(detail["excerpts"]) == 2
        assert detail["excerpts"][0]["rights"] == "internal-only"
        assert detail["excerpts"][1]["rights"] == "public-domain"
        assert len(detail["studies"]) == 1
        assert len(detail["diagrams"]) == 1
        assert reference_hub.count_orphan_fts_rows(conn) == 0
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok"

        return {
            "status": "ok",
            "work_id": work_id,
            "excerpts": [ex1, ex2],
            "study_id": study_id,
            "diagram_id": diag_id,
            "inherited_rights": detail["excerpts"][0]["rights"],
            "integrity_check": integrity,
        }
    finally:
        conn.close()
        if tmp_dir is not None:
            tmp_dir.cleanup()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Reference Hub smoke test.")
    parser.add_argument("--db", default="", help="Optional DB path (defaults to temp DB)")
    args = parser.parse_args()
    res = run_smoke(args.db or None)
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
