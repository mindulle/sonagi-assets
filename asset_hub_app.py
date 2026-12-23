import argparse
import asyncio
import hmac
import json
import os
import shutil
import sqlite3
import time
import urllib.parse
import urllib.request
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Optional, Union

import sentry_sdk
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.fastmcp import FastMCP
from mcp.server.sse import SseServerTransport
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse
from starlette.requests import Request

from scripts import asset_prefs, normalize_material_tags, reference_hub
from scripts.data_paths import resolve_data_dir

try:
    from PIL import Image

    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# New Flat Cloud-Native Directory Structure
LIBRARY_PATH = str(resolve_data_dir())
ORIGINALS_PATH = Path(LIBRARY_PATH) / "originals"
THUMBNAILS_PATH = Path(LIBRARY_PATH) / "thumbnails"
DB_PATH = os.environ.get("DB_PATH", "asset_hub.db")
PREFS_JSONL_PATH = os.environ.get("ASSET_PREFS_JSONL_PATH", str(Path(LIBRARY_PATH) / "asset_prefs.jsonl"))

_initialized_dbs: set[str] = set()


def ensure_dirs():
    ORIGINALS_PATH.mkdir(parents=True, exist_ok=True)
    THUMBNAILS_PATH.mkdir(parents=True, exist_ok=True)


THUMBNAIL_SIZE = (256, 256)

# Font license allow-list (bundle / output / blocked). 생성: scripts/build_font_allowlist.py
ALLOWLIST_PATH = os.environ.get("ASSET_ALLOWLIST_PATH", "/app/catalog/font-allowlist.json")
_allowlist_cache = {"mtime": None, "data": None}


def load_allowlist():
    """allow-list JSON을 mtime 기준으로 캐시해 읽는다. 없으면 None."""
    path = Path(ALLOWLIST_PATH)
    if not path.is_file():
        return None
    mtime = path.stat().st_mtime
    if _allowlist_cache["mtime"] != mtime:
        with open(path) as f:
            _allowlist_cache["data"] = json.load(f)
        _allowlist_cache["mtime"] = mtime
    return _allowlist_cache["data"]


class ImportUrlRequest(BaseModel):
    imageUrl: str
    author: Optional[str] = ""
    content: Optional[str] = ""
    messageUrl: Optional[str] = ""
    tags: List[str] = []


class UpdateItemRequest(BaseModel):
    name: Optional[str] = None
    tags: Optional[List[str]] = None
    annotation: Optional[str] = None


def generate_id():
    return str(uuid.uuid4()).upper()


def make_thumbnail(src_path: Path, dest_path: Path):
    if not HAS_PIL:
        shutil.copy2(src_path, dest_path)
        return
    try:
        with Image.open(src_path) as img:
            img.thumbnail(THUMBNAIL_SIZE)
            if dest_path.suffix.lower() in [".jpg", ".jpeg"]:
                img = img.convert("RGB")
            img.save(dest_path)
    except Exception:
        shutil.copy2(src_path, dest_path)


def _connect_db():
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = _connect_db()
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS items
                 (id TEXT PRIMARY KEY, name TEXT, ext TEXT, tags TEXT,
                  annotation TEXT, url TEXT, created_at INTEGER,
                  thumbnail_path TEXT, original_path TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS tags
                 (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE)""")
    c.execute("""CREATE TABLE IF NOT EXISTS item_tags
                 (item_id TEXT NOT NULL, tag_id INTEGER NOT NULL,
                  PRIMARY KEY (item_id, tag_id),
                  FOREIGN KEY (item_id) REFERENCES items(id) ON DELETE CASCADE,
                  FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE)""")
    asset_prefs.init_prefs_table(conn)
    reference_hub.init_reference_schema(conn)
    conn.commit()
    conn.close()
    _initialized_dbs.add(str(DB_PATH))


def get_db():
    if str(DB_PATH) not in _initialized_dbs:
        init_db()
    return _connect_db()


def ensure_runtime_ready():
    ensure_dirs()
    init_db()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_runtime_ready()
    yield


sentry_dsn = os.environ.get("SENTRY_DSN")
if sentry_dsn:
    sentry_sdk.init(
        dsn=sentry_dsn,
        traces_sample_rate=1.0,
        profiles_sample_rate=1.0,
    )

app = FastAPI(lifespan=lifespan)

ASSETS_API_KEY = os.environ.get("ASSETS_API_KEY", "")
SESSION_COOKIE = "asset_hub_session"
QUERY_TOKEN_PATHS = ("/api/image/", "/api/ref/image/")


def _valid_api_key(candidate: Optional[str]) -> bool:
    return bool(ASSETS_API_KEY) and bool(candidate) and hmac.compare_digest(candidate, ASSETS_API_KEY)


@app.middleware("http")
async def require_auth(request: Request, call_next):
    """Protect the hub; only browser assets, healthz, and the login form are public."""
    path = request.url.path
    is_public = path in ("/login", "/healthz") or path.startswith("/static/")
    if is_public:
        return await call_next(request)

    candidate = request.headers.get("x-api-key")
    if not _valid_api_key(candidate):
        candidate = request.cookies.get(SESSION_COOKIE)

    if not _valid_api_key(candidate) and (path in ("/canvas-stream",) or any(path.startswith(prefix) for prefix in QUERY_TOKEN_PATHS)):
        candidate = request.query_params.get("token")

    if _valid_api_key(candidate):
        return await call_next(request)

    if path == "/" or path.startswith("/gallery"):
        return RedirectResponse("/login", status_code=303)
    return JSONResponse(status_code=401, content={"detail": "Authentication required"})


Instrumentator().instrument(app).expose(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://draw.sonagi.space",
        "https://assets.sonagi.space",
        "https://assets.lab.sonagi.space",
        "https://lab.sonagi.space",
        "http://127.0.0.1",
        "http://localhost",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # Chrome classifies assets.sonagi.space as a private/local address space
    # (it resolves via Tailscale split-DNS to an internal host), while pages
    # like draw.sonagi.space are a public origin. The Private Network Access
    # (PNA) preflight spec requires this explicit opt-in on top of standard
    # CORS, or the browser silently blocks every request - which is exactly
    # what was breaking AgentReceiver's EventSource connection to
    # /canvas-stream. Starlette's CORSMiddleware has supported this natively
    # since it was simply never turned on here.
    # https://developer.chrome.com/blog/private-network-access-preflight
    allow_private_network=True,
)


LOGIN_HTML = """<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Asset Hub 로그인</title>
<style>
body { font: 16px system-ui; max-width: 360px; margin: 12vh auto; padding: 24px; color: #222 }
form { display: grid; gap: 12px }
input, button { font: inherit; padding: 12px }
button { cursor: pointer }
</style>
</head>
<body>
<h1>Asset Hub</h1>
<form method="post" action="/login">
<label for="key">API 키</label>
<input id="key" name="api_key" type="password" autocomplete="current-password" required>
<button type="submit">로그인</button>
</form>
</body>
</html>"""


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/login", response_class=HTMLResponse)
def login_page():
    return HTMLResponse(LOGIN_HTML)


@app.post("/login")
def login(api_key: str = Form(...)):
    if not _valid_api_key(api_key):
        raise HTTPException(status_code=401, detail="Invalid API key")
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        api_key,
        httponly=True,
        secure=True,
        samesite="strict",
        max_age=60 * 60 * 12,
        path="/",
    )
    return response


@app.post("/logout")
def logout():
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response


@app.get("/api/items")
def get_items(
    limit: int = Query(50, le=100),
    offset: int = Query(0, ge=0),
    search: str = "",
    include_glyphs: bool = False,
    license_scope: str = "",
    tag: str = "",
):
    conn = get_db()
    try:
        return normalize_material_tags.query_items(
            conn,
            limit=limit,
            offset=offset,
            search=search,
            include_glyphs=include_glyphs,
            license_scope=license_scope,
            tag=tag,
        )
    finally:
        conn.close()


@app.get("/api/fonts/allowlist")
def get_font_allowlist(
    scope: str = Query("bundle", pattern="^(bundle|output|blocked|all)$"),
    search: str = "",
    limit: int = Query(100, le=1000),
    offset: int = Query(0, ge=0),
):
    """폰트 라이선스 allow-list. 기본값은 파일 재배포까지 가능한 bundle만."""
    data = load_allowlist()
    if not data:
        raise HTTPException(status_code=503, detail=f"allow-list not found: {ALLOWLIST_PATH}")

    entries = data.get("entries", [])
    if scope != "all":
        entries = [e for e in entries if e.get("scope") == scope]

    if search:
        needle = search.lower()

        def hit(e):
            if needle in (e.get("family") or "").lower():
                return True
            return any(needle in (f.get("name") or "").lower() for f in e.get("files", []))

        entries = [e for e in entries if hit(e)]

    return {
        "generated_at": data.get("generated_at"),
        "policy": data.get("policy", {}),
        "counts": data.get("counts", {}),
        "total": len(entries),
        "limit": limit,
        "offset": offset,
        "items": entries[offset : offset + limit],
    }


@app.get("/api/items/{item_id}")
def get_item_detail(item_id: str):
    conn = get_db()
    try:
        c = conn.cursor()
        c.execute("SELECT * FROM items WHERE id = ?", (item_id,))
        row = c.fetchone()

        if not row:
            raise HTTPException(status_code=404, detail="Item not found")

        return {
            "id": row["id"],
            "name": row["name"],
            "ext": row["ext"],
            "tags": json.loads(row["tags"]) if row["tags"] else [],
            "annotation": row["annotation"],
            "url": row["url"],
            "has_thumbnail": bool(row["thumbnail_path"]),
            "created_at": row["created_at"],
        }
    finally:
        conn.close()


@app.put("/api/items/{item_id}")
def update_item(item_id: str, req: UpdateItemRequest):
    conn = get_db()
    try:
        c = conn.cursor()
        c.execute("SELECT * FROM items WHERE id = ?", (item_id,))
        row = c.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Item not found")

        name = req.name if req.name is not None else row["name"]
        annotation = req.annotation if req.annotation is not None else row["annotation"]
        tags_str = row["tags"]

        if req.tags is not None:
            normalized_tags = normalize_material_tags.sync_item_tags(conn, item_id, req.tags, update_json=False)
            tags_str = json.dumps(normalized_tags, ensure_ascii=False)

        c.execute("UPDATE items SET name = ?, tags = ?, annotation = ? WHERE id = ?", (name, tags_str, annotation, item_id))
        conn.commit()
        return {"success": True}
    finally:
        conn.close()


@app.delete("/api/items/{item_id}")
def delete_item(item_id: str):
    conn = get_db()
    try:
        c = conn.cursor()
        c.execute("SELECT original_path, thumbnail_path FROM items WHERE id = ?", (item_id,))
        row = c.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Item not found")

        # 1. Delete DB records
        c.execute("DELETE FROM items WHERE id = ?", (item_id,))
        # cascading deletes item_tags
        conn.commit()

        # 2. Delete physical files
        if row["original_path"] and os.path.exists(row["original_path"]):
            os.remove(row["original_path"])
        if row["thumbnail_path"] and os.path.exists(row["thumbnail_path"]):
            os.remove(row["thumbnail_path"])

        return {"success": True}
    finally:
        conn.close()


@app.get("/api/tags")
def get_tags(limit: int = Query(20, le=100)):
    conn = get_db()
    try:
        c = conn.cursor()
        c.execute(
            """
            SELECT t.name as tag, count(it.item_id) as count
            FROM tags t
            JOIN item_tags it ON t.id = it.tag_id
            GROUP BY t.id
            ORDER BY count DESC
            LIMIT ?
        """,
            (limit,),
        )
        tags = [{"tag": row["tag"], "count": row["count"]} for row in c.fetchall()]
        return tags
    finally:
        conn.close()


@app.get("/api/exts")
def get_exts(limit: int = Query(20, le=100)):
    conn = get_db()
    try:
        c = conn.cursor()
        c.execute(
            """
            SELECT ext, count(*) as count
            FROM items
            WHERE ext != '' AND ext IS NOT NULL
            GROUP BY ext
            ORDER BY count DESC
            LIMIT ?
        """,
            (limit,),
        )
        exts = [{"ext": row["ext"], "count": row["count"]} for row in c.fetchall()]
        return exts
    finally:
        conn.close()


FONT_MIME_TYPES = {
    "ttf": "font/ttf",
    "otf": "font/otf",
    "woff": "font/woff",
    "woff2": "font/woff2",
}


LEGACY_K3S_PREFIX = "/var/lib/rancher/k3s/storage/"
LEGACY_K3S_SUBDIRS = ("originals", "thumbnails", "Design.library")


def _resolve_asset_path(raw_path: Optional[str]) -> Optional[str]:
    """Return an existing file path, safely remapping legacy k3s PVC paths under /app/data."""
    if not raw_path:
        return None
    if os.path.exists(raw_path):
        return raw_path
    if not raw_path.startswith(LEGACY_K3S_PREFIX):
        return None

    rel: Optional[Path] = None
    for subdir in LEGACY_K3S_SUBDIRS:
        marker = f"/{subdir}/"
        if marker in raw_path:
            tail = raw_path.split(marker, 1)[1]
            candidate_rel = Path(subdir) / tail
            if ".." in candidate_rel.parts or candidate_rel.is_absolute():
                return None
            rel = candidate_rel
            break
    if rel is None:
        return None

    roots: List[Path] = [Path("/app/data"), Path(LIBRARY_PATH)]
    lib_path = Path(LIBRARY_PATH)
    if "Design.library" in lib_path.parts:
        idx = lib_path.parts.index("Design.library")
        if idx > 0:
            roots.append(Path(*lib_path.parts[:idx]))

    for root in roots:
        try:
            root_resolved = root.resolve()
            candidate = (root / rel).resolve()
            if not candidate.is_relative_to(root_resolved):
                continue
        except OSError:
            continue
        if candidate.exists():
            return str(candidate)
    return None


@app.get("/api/image/{item_id}/{type}")
def get_image(item_id: str, type: str):
    if type not in ["thumbnail", "original"]:
        raise HTTPException(status_code=400, detail="Invalid image type")

    conn = get_db()
    try:
        c = conn.cursor()
        c.execute("SELECT thumbnail_path, original_path, name, ext FROM items WHERE id = ?", (item_id,))
        row = c.fetchone()

        if not row:
            return HTMLResponse(status_code=404, content="Not found")

        raw_path = row["thumbnail_path"] if type == "thumbnail" else row["original_path"]
        path = _resolve_asset_path(raw_path)
        if path:
            if type == "original":
                filename = f"{row['name']}.{row['ext']}" if row["ext"] else row["name"]
                ext_lower = (row["ext"] or "").lower()
                media_type = FONT_MIME_TYPES.get(ext_lower)
                if not media_type:
                    import mimetypes

                    media_type, _ = mimetypes.guess_type(path)
                # 폰트 파일은 브라우저가 직접 렌더링할 수 있도록 inline, 나머지는 attachment
                if media_type:
                    return FileResponse(
                        path,
                        media_type=media_type,
                        headers={"Content-Disposition": f'inline; filename="{filename}"'},
                    )
                return FileResponse(
                    path,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'},
                )
            return FileResponse(path)
        return HTMLResponse(status_code=404, content="File not found")
    finally:
        conn.close()


def process_import(asset_id: str, asset_name: str, ext: str, src_file_path: Path, req_tags: List[str], req_annotation: str, req_url: str):
    ensure_dirs()
    dest_original = ORIGINALS_PATH / f"{asset_id}.{ext}"
    shutil.copy2(src_file_path, dest_original)

    thumb_ext = "jpg" if ext not in ("png", "gif", "webp", "svg") else ext
    dest_thumbnail = THUMBNAILS_PATH / f"{asset_id}_thumb.{thumb_ext}"
    make_thumbnail(dest_original, dest_thumbnail)

    created_at = int(time.time() * 1000)

    conn = get_db()
    try:
        c = conn.cursor()
        c.execute(
            "INSERT OR REPLACE INTO items VALUES (?,?,?,?,?,?,?,?,?)",
            (
                asset_id,
                asset_name,
                ext,
                json.dumps(req_tags),
                req_annotation,
                req_url,
                created_at,
                str(dest_thumbnail),
                str(dest_original),
            ),
        )

        normalize_material_tags.sync_item_tags(conn, asset_id, req_tags, update_json=True)

        conn.commit()
    finally:
        conn.close()

    return {"success": True, "id": asset_id}


@app.post("/api/import-url")
def import_url(req: ImportUrlRequest):
    asset_id = generate_id()
    path = urllib.parse.urlparse(req.imageUrl).path
    ext = path.split(".")[-1].lower()
    if ext not in ["jpg", "jpeg", "png", "gif", "webp", "svg"]:
        ext = "png"

    asset_name = f"imported_{asset_id[:8]}"
    tmp_path = Path("/tmp") / f"{asset_id}.{ext}"

    try:
        req_obj = urllib.request.Request(req.imageUrl, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req_obj) as response, open(tmp_path, "wb") as out_file:
            shutil.copyfileobj(response, out_file)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to download image: {str(e)}")

    annotation_parts = []
    if req.content:
        annotation_parts.append(req.content)
    if req.author:
        annotation_parts.append(f"Author: {req.author}")
    if req.messageUrl:
        annotation_parts.append(f"Message: {req.messageUrl}")
    annotation = "\n".join(annotation_parts)

    res = process_import(asset_id, asset_name, ext, tmp_path, req.tags, annotation, req.messageUrl)
    os.remove(tmp_path)
    return res


@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...), tags: str = Form(""), annotation: str = Form("")):
    asset_id = generate_id()
    ext = file.filename.split(".")[-1].lower() if "." in file.filename else "png"
    asset_name = file.filename.rsplit(".", 1)[0] if "." in file.filename else file.filename

    tmp_path = Path("/tmp") / f"{asset_id}.{ext}"
    with open(tmp_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    tag_list = [t.strip() for t in tags.split(",")] if tags else []

    res = process_import(asset_id, asset_name, ext, tmp_path, tag_list, annotation, "")
    os.remove(tmp_path)
    return res


class RefStudyRequest(BaseModel):
    id: Optional[str] = None
    work_id: Optional[str] = None
    title: str
    body_md: str = ""
    status: str = "draft"
    wiki_path: str = ""
    rights: Optional[str] = None
    excerpt_ids: Optional[List[str]] = None
    tags: Optional[List[str]] = None


class RefDiagramRequest(BaseModel):
    id: Optional[str] = None
    study_id: Optional[str] = None
    work_id: Optional[str] = None
    title: str = ""
    format: str = "svg"
    content: str = ""
    external_url: str = ""


class RefIngestRequest(BaseModel):
    message_id: str
    title: str = ""
    content: str = ""
    url: str = ""
    author: str = ""
    channel_id: str = ""
    tags: List[str] = []
    screenshot_path: str = ""


@app.get("/api/ref/search")
def ref_search(
    q: str = "",
    kind: str = "",
    rights: str = "",
    tag: str = "",
    ref_type: str = "",
    include_internal: bool = True,
    limit: int = Query(50, le=100),
    offset: int = Query(0, ge=0),
):
    conn = get_db()
    try:
        return reference_hub.search_references(
            conn,
            q,
            kind=kind,
            rights=rights,
            tag=tag,
            ref_type=ref_type,
            include_internal=include_internal,
            limit=limit,
            offset=offset,
        )
    finally:
        conn.close()


@app.get("/api/ref/works")
def ref_works(
    kind: str = "",
    rights: str = "",
    tag: str = "",
    limit: int = Query(50, le=100),
    offset: int = Query(0, ge=0),
):
    conn = get_db()
    try:
        return reference_hub.list_works(conn, kind=kind, rights=rights, tag=tag, limit=limit, offset=offset)
    finally:
        conn.close()


@app.get("/api/ref/works/{work_id}")
def ref_work_detail(work_id: str):
    conn = get_db()
    try:
        detail = reference_hub.get_work_detail(conn, work_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="Reference work not found")
        return detail
    finally:
        conn.close()


@app.delete("/api/ref/works/{work_id}")
def ref_delete_work(work_id: str):
    conn = get_db()
    try:
        with conn:
            deleted = reference_hub.delete_work(conn, work_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Reference work not found")
        return {"success": True}
    finally:
        conn.close()


@app.get("/api/ref/image/{kind}/{ref_id}")
def ref_image(kind: str, ref_id: str):
    if kind not in ("work", "excerpt"):
        raise HTTPException(status_code=400, detail="Invalid reference image kind")
    conn = get_db()
    try:
        if kind == "work":
            row = conn.execute("SELECT cover_path FROM works WHERE id = ?", (ref_id,)).fetchone()
            path = row["cover_path"] if row else ""
        else:
            row = conn.execute("SELECT image_path FROM excerpts WHERE id = ?", (ref_id,)).fetchone()
            path = row["image_path"] if row else ""
        if path and os.path.exists(path):
            return FileResponse(path)
        return HTMLResponse(status_code=404, content="Not found")
    finally:
        conn.close()


@app.post("/api/ref/study")
def ref_upsert_study(req: RefStudyRequest):
    conn = get_db()
    try:
        with conn:
            study_id = reference_hub.upsert_study(
                conn,
                study_id=req.id,
                work_id=req.work_id,
                title=req.title,
                body_md=req.body_md,
                status=req.status,
                wiki_path=req.wiki_path,
                rights=req.rights,
                excerpt_ids=req.excerpt_ids,
                tags=req.tags,
            )
        return {"success": True, "id": study_id}
    finally:
        conn.close()


@app.post("/api/ref/diagram")
def ref_upsert_diagram(req: RefDiagramRequest):
    conn = get_db()
    try:
        with conn:
            diagram_id = reference_hub.upsert_diagram(
                conn,
                diagram_id=req.id,
                study_id=req.study_id,
                work_id=req.work_id,
                title=req.title,
                format=req.format,
                content=req.content,
                external_url=req.external_url,
            )
        return {"success": True, "id": diagram_id}
    finally:
        conn.close()


@app.post("/api/ref/ingest")
def ref_ingest_clip(req: RefIngestRequest):
    conn = get_db()
    try:
        with conn:
            return reference_hub.ingest_clip(
                conn,
                message_id=req.message_id,
                title=req.title,
                content=req.content,
                url=req.url,
                author=req.author,
                channel_id=req.channel_id,
                tags=req.tags,
                screenshot_path=req.screenshot_path,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


@app.get("/")
def index():
    return FileResponse("static/index.html")


class PrefEventRequest(BaseModel):
    asset_id: str
    brand: str = ""
    event: str
    context: str = ""
    reason_tags: List[str] = []
    run_id: str = ""
    ts: str = ""


@app.get("/api/prefs")
def get_prefs(
    brand: str = "",
    asset_id: str = "",
    event: str = "",
    month: str = "",
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    conn = get_db()
    try:
        events = asset_prefs.query_pref_events(
            conn,
            brand=brand,
            asset_id=asset_id,
            event=event,
            month=month,
            limit=limit,
            offset=offset,
        )
        all_events = asset_prefs.query_pref_events(conn, brand=brand, month=month, limit=5000, offset=0)
        summary = asset_prefs.summarize_prefs(all_events, brand=brand)
        return {"events": events, "summary": summary, "total": len(all_events)}
    finally:
        conn.close()


@app.post("/api/prefs")
def post_pref(req: PrefEventRequest):
    conn = get_db()
    try:
        try:
            record = asset_prefs.record_pref_event(
                req.model_dump() if hasattr(req, "model_dump") else req.dict(),
                conn=conn,
                jsonl_path=PREFS_JSONL_PATH,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "ok", "event": record}
    finally:
        conn.close()


@app.get("/gallery", response_class=HTMLResponse)
def gallery_view(month: str = "", brand: str = ""):
    conn = get_db()
    try:
        events = asset_prefs.query_pref_events(conn, brand=brand, limit=2000, offset=0)
        rows = conn.execute("SELECT id, name, ext, tags FROM items").fetchall()
        items_by_id = {}
        for row in rows:
            raw_tags = json.loads(row["tags"]) if row["tags"] else []
            lic = ""
            for t in raw_tags:
                if isinstance(t, str) and t.startswith("license:"):
                    lic = t.split(":", 1)[1]
                    break
            items_by_id[row["id"]] = {"name": row["name"], "ext": row["ext"], "license": lic}
        return HTMLResponse(asset_prefs.render_gallery_html(events, month=month, brand=brand, items_by_id=items_by_id))
    finally:
        conn.close()


# ==========================================
# MCP (Model Context Protocol) Integration
# ==========================================

fast_mcp = FastMCP("sonagi-assets-mcp")
mcp = fast_mcp._mcp_server


@fast_mcp.tool()
async def assets_search(search: str = "") -> str:
    """Search assets by keyword (name, tags, or extension). Returns JSON array of assets."""
    conn = get_db()
    try:
        c = conn.cursor()
        query = "SELECT id, name, ext, tags, annotation FROM items WHERE name LIKE ? OR tags LIKE ? OR ext LIKE ? LIMIT 50"
        st = f"%{search}%"
        c.execute(query, (st, st, st))
        rows = c.fetchall()
        res = [
            {
                "id": r["id"],
                "name": r["name"],
                "ext": r["ext"],
                "tags": json.loads(r["tags"]) if r["tags"] else [],
                "annotation": r["annotation"],
            }
            for r in rows
        ]
        return json.dumps(res, ensure_ascii=False)
    finally:
        conn.close()


@fast_mcp.tool()
async def assets_update_tags(item_id: str, tags: list[str]) -> str:
    """Update (overwrite) the tags of a specific asset."""
    conn = get_db()
    try:
        c = conn.cursor()
        c.execute("SELECT * FROM items WHERE id = ?", (item_id,))
        row = c.fetchone()
        if not row:
            return f"Error: Item {item_id} not found."

        tags_str = json.dumps(tags)
        c.execute("DELETE FROM item_tags WHERE item_id = ?", (item_id,))
        for tag in tags:
            c.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (tag,))
            c.execute("SELECT id FROM tags WHERE name = ?", (tag,))
            tag_id_row = c.fetchone()
            if tag_id_row:
                c.execute("INSERT OR IGNORE INTO item_tags (item_id, tag_id) VALUES (?, ?)", (item_id, tag_id_row[0]))

        c.execute("UPDATE items SET tags = ? WHERE id = ?", (tags_str, item_id))
        conn.commit()
        return f"Successfully updated tags for {item_id} to {tags}"
    finally:
        conn.close()


@fast_mcp.tool()
async def assets_delete(item_id: str) -> str:
    """Delete an asset permanently."""
    conn = get_db()
    try:
        c = conn.cursor()
        c.execute("SELECT original_path, thumbnail_path FROM items WHERE id = ?", (item_id,))
        row = c.fetchone()
        if not row:
            return f"Error: Item {item_id} not found."

        c.execute("DELETE FROM items WHERE id = ?", (item_id,))
        conn.commit()

        if row["original_path"] and os.path.exists(row["original_path"]):
            os.remove(row["original_path"])
        if row["thumbnail_path"] and os.path.exists(row["thumbnail_path"]):
            os.remove(row["thumbnail_path"])

        return f"Successfully deleted item {item_id}"
    finally:
        conn.close()


# --- Agent Canvas Stream ---
class CanvasBroadcaster:
    def __init__(self):
        self.queues_by_room = {}

    def add_queue(self, room_id: str, q: asyncio.Queue):
        if room_id not in self.queues_by_room:
            self.queues_by_room[room_id] = set()
        self.queues_by_room[room_id].add(q)

    def remove_queue(self, room_id: str, q: asyncio.Queue):
        if room_id in self.queues_by_room and q in self.queues_by_room[room_id]:
            self.queues_by_room[room_id].discard(q)
            if not self.queues_by_room[room_id]:
                del self.queues_by_room[room_id]

    async def broadcast(self, payload: str, target_room_id: str = None):
        if target_room_id:
            queues = self.queues_by_room.get(target_room_id, set())
            for q in list(queues):
                await q.put(payload)
        else:
            for queues in self.queues_by_room.values():
                for q in list(queues):
                    await q.put(payload)


canvas_broadcaster = CanvasBroadcaster()


@app.get("/canvas-stream")
async def canvas_stream(request: Request, room_id: str = "default"):
    q = asyncio.Queue()
    canvas_broadcaster.add_queue(room_id, q)

    async def event_generator():
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    # Wait for next payload from agent
                    payload = await asyncio.wait_for(q.get(), timeout=5.0)
                    yield {"data": payload}
                except asyncio.TimeoutError:
                    yield {"data": '{"ping": true}'}
        finally:
            canvas_broadcaster.remove_queue(room_id, q)

    return EventSourceResponse(
        event_generator(),
        # CORSMiddleware's allow_private_network only annotates the OPTIONS
        # preflight response. In practice Chrome's Private Network Access
        # check for this EventSource connection (verified via CDP network
        # inspection - no OPTIONS preflight is even visible to Playwright,
        # the actual GET request itself is aborted with net::ERR_FAILED)
        # also requires this header on the real response, so it's set
        # explicitly here too.
        headers={"Access-Control-Allow-Private-Network": "true"},
    )


@fast_mcp.tool()
async def push_to_canvas(shapes_json: Union[str, list, dict], target_room_id: str = None) -> str:
    """Push an array of shapes (JSON) to the active canvas instantly. Optionally specify target_room_id to push to a specific room.

    IMPORTANT RULES FOR SHAPES:
    - Never use Tldraw standard shapes ('geo', 'text') to prevent schema validation crashes.
    - ALWAYS use custom components (e.g. 'wired-button', 'wired-card', 'wired-progress', 'wired-asset-card').
    - A bare shape array (e.g. [{"type": "wired-...", ...}]) or a single bare shape object is also
      accepted and will be normalized to {"shapes": [...]} automatically before broadcasting.
    """
    if isinstance(shapes_json, str):
        try:
            parsed = json.loads(shapes_json)
        except json.JSONDecodeError:
            parsed = shapes_json
    else:
        parsed = shapes_json

    if isinstance(parsed, (list, dict)):
        migrated_types = {"geo", "text", "arrow", "note"}

        def patch_shape(shape):
            if not isinstance(shape, dict):
                return
            stype = shape.get("type")
            props = shape.get("props", {})
            if stype in migrated_types and isinstance(props, dict) and "text" in props:
                text_content = props.pop("text")
                if isinstance(text_content, str):
                    paragraphs = []
                    for line in text_content.split("\n"):
                        if line:
                            paragraphs.append({"type": "paragraph", "content": [{"type": "text", "text": line}]})
                        else:
                            paragraphs.append({"type": "paragraph"})
                    props["richText"] = {"type": "doc", "content": paragraphs}

        if isinstance(parsed, list):
            for s in parsed:
                patch_shape(s)
            # AgentReceiver (apps/web/src/App.tsx) only reads `data.shapes`,
            # never a bare array - normalize so callers can pass either form.
            parsed = {"shapes": parsed}
        elif isinstance(parsed, dict):
            if "type" in parsed:
                patch_shape(parsed)
                # Same normalization for a single bare shape object.
                parsed = {"shapes": [parsed]}
            elif "shapes" in parsed and isinstance(parsed["shapes"], list):
                for s in parsed["shapes"]:
                    patch_shape(s)

        shapes_json = json.dumps(parsed)
    elif not isinstance(shapes_json, str):
        shapes_json = json.dumps(shapes_json)

    await canvas_broadcaster.broadcast(shapes_json, target_room_id)
    if target_room_id:
        return f"Successfully pushed shapes to room {target_room_id}."
    return "Successfully pushed shapes to all active canvases."


sse = SseServerTransport("/mcp/messages")


@app.get("/mcp/sse")
async def handle_sse(request: Request):
    async with sse.connect_sse(request.scope, request.receive, request._send) as streams:
        await mcp.run(streams[0], streams[1], mcp.create_initialization_options())


@app.post("/mcp/messages")
async def handle_messages(request: Request):
    await sse.handle_post_message(request.scope, request.receive, request._send)


STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR), check_dir=False), name="static")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the Sonagi Asset Hub FastAPI server.")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host address.")
    parser.add_argument("--port", type=int, default=34920, help="Bind port.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    import uvicorn

    ensure_runtime_ready()
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
