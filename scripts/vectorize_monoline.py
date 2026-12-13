#!/usr/bin/env python3
"""Convert monochrome / line-art raster images into normalized monoline SVGs.

Supported backends (in ``auto`` priority order):
1. ``vtracer`` Python package (if installed)
2. ``potrace`` CLI binary (if installed)
3. ``contour`` pure-Python/Pillow boundary-contour tracer with collinear merging
   and Ramer-Douglas-Peucker simplification (always available)

All backends normalize output ink to ``#18181b`` (configurable via ``--ink``),
support transparent or paper backgrounds, optional ``--accent`` metadata/stroke
styling (e.g. ``#9e5a03``), and optional validation via ``vectorcraft-cli``.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import Any

try:
    from PIL import Image
except ImportError as exc:  # pragma: no cover - CI installs pillow
    raise SystemExit("vectorize_monoline.py requires Pillow: pip install pillow") from exc

DEFAULT_INK = "#18181b"
DEFAULT_ACCENT = "#9e5a03"
SVG_NS = "http://www.w3.org/2000/svg"


def check_backends() -> dict[str, Any]:
    """Inspect available vectorization and validation tools on this host."""
    has_vtracer = importlib.util.find_spec("vtracer") is not None
    potrace_path = shutil.which("potrace")
    vectorcraft_path = shutil.which("vectorcraft-cli")
    preferred = "vtracer" if has_vtracer else ("potrace" if potrace_path else "contour")
    return {
        "preferred_backend": preferred,
        "backends": {
            "vtracer": {
                "available": has_vtracer,
                "install_hint": "pip install vtracer",
            },
            "potrace": {
                "available": potrace_path is not None,
                "path": potrace_path,
                "install_hint": "sudo apt-get install potrace",
            },
            "contour": {
                "available": True,
                "description": "Pure-Python/Pillow boundary contour fallback",
            },
        },
        "validators": {
            "vectorcraft-cli": {
                "available": vectorcraft_path is not None,
                "path": vectorcraft_path,
            }
        },
    }


def _normalize_hex(color: str) -> str:
    raw = color.strip()
    if raw.lower() in ("none", "transparent"):
        return "transparent"
    stripped = raw.lstrip("#")
    if len(stripped) == 3:
        stripped = "".join(ch * 2 for ch in stripped)
    if len(stripped) != 6:
        raise ValueError(f"Invalid hex color: {color!r}")
    int(stripped, 16)  # validate hex digits
    return f"#{stripped.lower()}"


def _prepare_grayscale(image: Image.Image) -> Image.Image:
    """Composite alpha over white paper and convert to 8-bit grayscale."""
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        canvas.alpha_composite(rgba)
        return canvas.convert("L")
    return image.convert("L")


def _binarize_mask(gray: Image.Image, threshold: int = 160, invert: bool = False) -> tuple[list[list[bool]], int, int]:
    """Return 2D boolean mask where True denotes ink pixels."""
    if not 0 <= threshold <= 255:
        raise ValueError("threshold must be between 0 and 255")
    width, height = gray.size
    getter = getattr(gray, "get_flattened_data", None)
    flat = list(getter()) if getter is not None else list(gray.getdata())
    mask: list[list[bool]] = []
    for y in range(height):
        row_slice = flat[y * width : (y + 1) * width]
        if invert:
            mask.append([px >= threshold for px in row_slice])
        else:
            mask.append([px < threshold for px in row_slice])
    return mask, width, height


def _simplify_collinear(points: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Remove intermediate collinear vertices from a closed polygon loop."""
    if len(points) < 3:
        return points
    out: list[tuple[int, int]] = []
    n = len(points)
    for i in range(n):
        prev_pt = points[(i - 1) % n]
        curr_pt = points[i]
        next_pt = points[(i + 1) % n]
        dx1, dy1 = curr_pt[0] - prev_pt[0], curr_pt[1] - prev_pt[1]
        dx2, dy2 = next_pt[0] - curr_pt[0], next_pt[1] - curr_pt[1]
        if dx1 * dy2 != dy1 * dx2:
            out.append(curr_pt)
    return out if len(out) >= 3 else points


def _rdp(points: list[tuple[int, int]], epsilon: float) -> list[tuple[int, int]]:
    """Ramer-Douglas-Peucker simplification for an open polyline."""
    if len(points) <= 2 or epsilon <= 0.0:
        return points
    start = points[0]
    end = points[-1]
    sx, sy = start
    ex, ey = end
    dx, dy = ex - sx, ey - sy
    denom = math.hypot(dx, dy)
    max_dist = -1.0
    max_idx = 0
    for i in range(1, len(points) - 1):
        px, py = points[i]
        if denom == 0.0:
            dist = math.hypot(px - sx, py - sy)
        else:
            dist = abs(dy * px - dx * py + ex * sy - ey * sx) / denom
        if dist > max_dist:
            max_dist = dist
            max_idx = i
    if max_dist > epsilon:
        left = _rdp(points[: max_idx + 1], epsilon)
        right = _rdp(points[max_idx:], epsilon)
        return left[:-1] + right
    return [start, end]


def _simplify_closed_polygon(points: list[tuple[int, int]], simplify: float) -> list[tuple[int, int]]:
    pts = _simplify_collinear(points)
    if simplify <= 0.0 or len(pts) <= 4:
        return pts
    # Split closed loop at the two most distant vertices for deterministic RDP.
    pivot = max(range(len(pts)), key=lambda idx: (pts[idx][0] - pts[0][0]) ** 2 + (pts[idx][1] - pts[0][1]) ** 2)
    if pivot == 0:
        return pts
    arc1 = _rdp(pts[: pivot + 1], simplify)
    arc2 = _rdp(pts[pivot:] + [pts[0]], simplify)
    merged = arc1[:-1] + arc2[:-1]
    return merged if len(merged) >= 3 else pts


def _trace_contours(mask: list[list[bool]], width: int, height: int, simplify: float = 0.75) -> list[str]:
    """Trace closed boundary contours of ink regions into SVG path commands."""
    # Directed edges around each ink pixel (clockwise around ink in screen coords).
    adjacency: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    for y in range(height):
        row = mask[y]
        for x in range(width):
            if not row[x]:
                continue
            if y == 0 or not mask[y - 1][x]:
                adjacency[(x, y)].append((x + 1, y))
            if x == width - 1 or not row[x + 1]:
                adjacency[(x + 1, y)].append((x + 1, y + 1))
            if y == height - 1 or not mask[y + 1][x]:
                adjacency[(x + 1, y + 1)].append((x, y + 1))
            if x == 0 or not row[x - 1]:
                adjacency[(x, y + 1)].append((x, y))

    # Deterministic edge ordering for reproducible SVG output.
    for key in adjacency:
        adjacency[key].sort()

    loops: list[list[tuple[int, int]]] = []
    for start in sorted(adjacency.keys()):
        while adjacency[start]:
            nxt = adjacency[start].pop(0)
            loop = [start]
            curr = nxt
            while curr != start and adjacency.get(curr):
                loop.append(curr)
                curr = adjacency[curr].pop(0)
            if curr == start and len(loop) >= 3:
                loops.append(loop)

    subpaths: list[str] = []
    for loop in loops:
        pts = _simplify_closed_polygon(loop, simplify)
        if len(pts) < 3:
            continue
        cmds = [f"M{pts[0][0]} {pts[0][1]}"]
        cmds.extend(f"L{x} {y}" for x, y in pts[1:])
        cmds.append("Z")
        subpaths.append("".join(cmds))
    return subpaths


def _render_normalized_svg(
    width: int,
    height: int,
    path_entries: list[str | tuple[str, str | None]],
    *,
    ink: str = DEFAULT_INK,
    background: str = "transparent",
    accent: str | None = None,
    stroke_width: float = 0.0,
    transform: str | None = None,
) -> str:
    """Build a clean, normalized standalone SVG document."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            f'<svg xmlns="{SVG_NS}" viewBox="0 0 {width} {height}" '
            f'width="{width}" height="{height}" data-ink="{ink}"' + (f' data-accent="{accent}"' if accent else "") + ">"
        ),
    ]
    if background != "transparent":
        lines.append(f'  <rect width="{width}" height="{height}" fill="{background}"/>')

    if path_entries:
        stroke_attrs = ""
        if stroke_width > 0:
            stroke_attrs = f' stroke="{ink}" stroke-width="{stroke_width:g}" stroke-linecap="round" stroke-linejoin="round"'
        group_open = f'  <g fill="{ink}" fill-rule="evenodd"{stroke_attrs}'
        if transform:
            group_open += f' transform="{transform}"'
        group_open += ">"
        lines.append(group_open)
        for entry in path_entries:
            if isinstance(entry, tuple):
                d, path_tf = entry
            else:
                d, path_tf = entry, None
            tf_attr = f' transform="{path_tf}"' if path_tf else ""
            lines.append(f'    <path d="{d}"{tf_attr}/>')
        lines.append("  </g>")
    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def _is_white_fill(fill: str | None) -> bool:
    if not fill:
        return False
    val = fill.strip().lower()
    return val in ("#fff", "#ffffff", "white", "rgb(255,255,255)", "rgb(255, 255, 255)")


def _extract_paths_from_svg(svg_text: str) -> tuple[list[tuple[str, str | None]], str | None]:
    """Extract non-background (<path d=...>, path_transform) entries and optional group transform."""
    root = ET.fromstring(svg_text)
    paths: list[tuple[str, str | None]] = []
    group_transform: str | None = None
    for elem in root.iter():
        tag = elem.tag.split("}")[-1]
        if tag == "g" and group_transform is None and elem.attrib.get("transform"):
            group_transform = elem.attrib["transform"]
        if tag == "path":
            d = elem.attrib.get("d", "").strip()
            if not d:
                continue
            if _is_white_fill(elem.attrib.get("fill")):
                continue
            paths.append((d, elem.attrib.get("transform")))
    return paths, group_transform


def _vectorize_with_vtracer(
    binary_img: Image.Image,
    width: int,
    height: int,
    *,
    ink: str,
    background: str,
    accent: str | None,
    stroke_width: float,
) -> str:
    import vtracer  # type: ignore[import-not-found]

    with tempfile.TemporaryDirectory() as tmp:
        in_png = Path(tmp) / "binary.png"
        out_svg = Path(tmp) / "traced.svg"
        binary_img.convert("RGB").save(in_png)
        if hasattr(vtracer, "convert_file") and hasattr(vtracer, "Config"):
            cfg = vtracer.Config(
                clustering="binary",
                mode="spline",
                filter_speckle=2,
                path_precision=2,
            )
            vtracer.convert_file(str(in_png), str(out_svg), config=cfg)
        else:
            vtracer.convert_image_to_svg_py(
                str(in_png),
                str(out_svg),
                colormode="binary",
                mode="spline",
                filter_speckle=2,
                path_precision=2,
            )
        raw_svg = out_svg.read_text(encoding="utf-8")
    paths, transform = _extract_paths_from_svg(raw_svg)
    return _render_normalized_svg(
        width,
        height,
        paths,
        ink=ink,
        background=background,
        accent=accent,
        stroke_width=stroke_width,
        transform=transform,
    )


def _vectorize_with_potrace(
    binary_img: Image.Image,
    width: int,
    height: int,
    *,
    ink: str,
    background: str,
    accent: str | None,
    stroke_width: float,
) -> str:
    potrace_bin = shutil.which("potrace")
    if not potrace_bin:
        raise RuntimeError("potrace binary not found on PATH (install with: sudo apt-get install potrace)")
    with tempfile.TemporaryDirectory() as tmp:
        in_pbm = Path(tmp) / "binary.pbm"
        out_svg = Path(tmp) / "traced.svg"
        binary_img.convert("1").save(in_pbm)
        subprocess.run(
            [potrace_bin, "-s", "--flat", "-o", str(out_svg), str(in_pbm)],
            check=True,
            capture_output=True,
            text=True,
        )
        raw_svg = out_svg.read_text(encoding="utf-8")
    paths, transform = _extract_paths_from_svg(raw_svg)
    return _render_normalized_svg(
        width,
        height,
        paths,
        ink=ink,
        background=background,
        accent=accent,
        stroke_width=stroke_width,
        transform=transform,
    )


def validate_svg_with_vectorcraft(svg_path: Path) -> dict[str, Any]:
    """Validate an SVG file using vectorcraft-cli when installed."""
    cli = shutil.which("vectorcraft-cli")
    if not cli:
        return {"available": False, "validated": False, "reason": "vectorcraft-cli not found on PATH"}
    proc = subprocess.run(
        [cli, "info", str(svg_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return {
            "available": True,
            "validated": False,
            "returncode": proc.returncode,
            "stderr": proc.stderr.strip(),
        }
    try:
        info = json.loads(proc.stdout)
    except json.JSONDecodeError:
        info = {"raw": proc.stdout.strip()}
    return {
        "available": True,
        "validated": True,
        "info": info,
    }


def vectorize_image(
    input_path: Path | str,
    output_path: Path | str,
    *,
    backend: str = "auto",
    threshold: int = 160,
    invert: bool = False,
    ink: str = DEFAULT_INK,
    background: str = "transparent",
    accent: str | None = None,
    stroke_width: float = 0.0,
    simplify: float = 0.75,
    validate: bool = False,
) -> dict[str, Any]:
    """Vectorize a monochrome / line-art raster image to a normalized SVG file."""
    in_path = Path(input_path)
    out_path = Path(output_path)
    ink_norm = _normalize_hex(ink)
    if ink_norm == "transparent":
        raise ValueError("ink color cannot be transparent")
    bg_norm = _normalize_hex(background)
    accent_norm = _normalize_hex(accent) if accent else None

    if backend not in ("auto", "vtracer", "potrace", "contour"):
        raise ValueError(f"Unsupported backend: {backend!r}")

    deps = check_backends()
    chosen = deps["preferred_backend"] if backend == "auto" else backend
    if chosen == "vtracer" and not deps["backends"]["vtracer"]["available"]:
        raise RuntimeError("vtracer backend requested but not installed (pip install vtracer)")
    if chosen == "potrace" and not deps["backends"]["potrace"]["available"]:
        raise RuntimeError("potrace backend requested but not found (sudo apt-get install potrace)")

    with Image.open(in_path) as raw_img:
        gray = _prepare_grayscale(raw_img)
        mask, width, height = _binarize_mask(gray, threshold=threshold, invert=invert)

    # Build clean binary Pillow image (0=ink, 255=paper) for external tracers.
    binary_bytes = bytes(0 if cell else 255 for row in mask for cell in row)
    binary_img = Image.frombytes("L", (width, height), binary_bytes)

    if chosen == "vtracer":
        svg_text = _vectorize_with_vtracer(
            binary_img,
            width,
            height,
            ink=ink_norm,
            background=bg_norm,
            accent=accent_norm,
            stroke_width=stroke_width,
        )
    elif chosen == "potrace":
        svg_text = _vectorize_with_potrace(
            binary_img,
            width,
            height,
            ink=ink_norm,
            background=bg_norm,
            accent=accent_norm,
            stroke_width=stroke_width,
        )
    else:
        subpaths = _trace_contours(mask, width, height, simplify=simplify)
        combined = [" ".join(subpaths)] if subpaths else []
        svg_text = _render_normalized_svg(
            width,
            height,
            combined,
            ink=ink_norm,
            background=bg_norm,
            accent=accent_norm,
            stroke_width=stroke_width,
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(svg_text, encoding="utf-8")

    result: dict[str, Any] = {
        "input": str(in_path),
        "output": str(out_path),
        "backend": chosen,
        "width": width,
        "height": height,
        "ink": ink_norm,
        "background": bg_norm,
        "accent": accent_norm,
    }
    if validate:
        result["validation"] = validate_svg_with_vectorcraft(out_path)
    return result


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Convert monochrome / line-art raster PNGs into normalized monoline SVGs.")
    ap.add_argument("input", nargs="?", help="Input raster image path (PNG/JPG/WebP).")
    ap.add_argument("--out", help="Output SVG path.")
    ap.add_argument("--backend", choices=("auto", "vtracer", "potrace", "contour"), default="auto")
    ap.add_argument("--threshold", type=int, default=160, help="Grayscale ink threshold (0-255, default 160).")
    ap.add_argument("--invert", action="store_true", help="Treat light pixels as ink instead of dark pixels.")
    ap.add_argument("--ink", default=DEFAULT_INK, help=f"Normalized ink hex color (default {DEFAULT_INK}).")
    ap.add_argument("--background", default="transparent", help="Background color hex or 'transparent' (default).")
    ap.add_argument("--accent", default=None, help=f"Optional accent hex metadata (e.g. {DEFAULT_ACCENT}).")
    ap.add_argument("--stroke-width", type=float, default=0.0, help="Optional SVG stroke width on traced paths.")
    ap.add_argument("--simplify", type=float, default=0.75, help="Contour RDP simplification epsilon (contour backend).")
    ap.add_argument("--validate", action="store_true", help="Validate resulting SVG with vectorcraft-cli if installed.")
    ap.add_argument("--check-deps", action="store_true", help="Print available backends/validators as JSON and exit.")
    ap.add_argument("--json", action="store_true", help="Print machine-readable JSON summary.")
    return ap


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.check_deps:
        print(json.dumps(check_backends(), indent=2, ensure_ascii=False))
        return 0
    if not args.input or not args.out:
        parser.error("input and --out are required unless --check-deps is specified")

    result = vectorize_image(
        args.input,
        args.out,
        backend=args.backend,
        threshold=args.threshold,
        invert=args.invert,
        ink=args.ink,
        background=args.background,
        accent=args.accent,
        stroke_width=args.stroke_width,
        simplify=args.simplify,
        validate=args.validate,
    )
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(f"{result['output']} ({result['backend']}, {result['width']}x{result['height']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
