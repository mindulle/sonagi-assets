"""Host- and Docker-safe data directory resolution for Sonagi Assets."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path


def resolve_data_dir(
    env: Mapping[str, str] | None = None,
    *,
    repo_root: Path | None = None,
    docker_app_dir: Path | None = None,
) -> Path:
    """Resolve the writable data root without creating directories on import.

    Precedence:
    1. ``SONAGI_ASSETS_DATA_DIR`` environment variable (explicit override)
    2. ``GALLERY_LIBRARY_PATH`` environment variable (Docker Compose / legacy)
    3. ``/app/data`` when ``/app`` exists and is writable (Docker container)
    4. ``<repo_root>/data`` when the repository root is writable
    5. ``~/.local/share/sonagi-assets`` fallback
    """
    env_map = os.environ if env is None else env
    for key in ("SONAGI_ASSETS_DATA_DIR", "GALLERY_LIBRARY_PATH"):
        raw = env_map.get(key, "").strip()
        if raw:
            return Path(raw).expanduser()

    app_dir = Path("/app") if docker_app_dir is None else docker_app_dir
    if app_dir.is_dir() and os.access(app_dir, os.W_OK):
        return app_dir / "data"

    root = Path(__file__).resolve().parents[1] if repo_root is None else repo_root
    if root.is_dir() and os.access(root, os.W_OK):
        return root / "data"

    return Path.home() / ".local" / "share" / "sonagi-assets"
