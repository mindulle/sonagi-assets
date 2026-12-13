#!/usr/bin/env python3
"""Single-command host-side editorial asset production wrapper for gp66 ComfyUI.

Lifecycle:
1. Start ComfyUI on ``mindulle-gp66-windows`` via ``ondemand.sh start``
2. Submit deterministic ComfyUI workflow & fetch generated PNG
3. Guaranteed ``ondemand.sh stop`` inside ``try...finally`` so GPU VRAM is always returned
4. Run ``scripts/image_postprocess.py`` (``grain`` + ``tone-match``)
5. Optionally vectorize with ``scripts/vectorize_monoline.py`` (monoline mode / ``--vectorize``)
6. Optionally upload artifacts to MinIO via ``cdn_uploader.py`` (``~/.config/sonagi/minio.env``)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
IMAGE_POSTPROCESS_SCRIPT = SCRIPTS_DIR / "image_postprocess.py"
VECTORIZE_MONOLINE_SCRIPT = SCRIPTS_DIR / "vectorize_monoline.py"

DEFAULT_SSH_HOST = "mindulle-gp66-windows"
DEFAULT_WSL_DISTRO = "Ubuntu"
DEFAULT_ONDEMAND_SCRIPT = "/home/mindulle/comfyui-ondemand/ondemand.sh"
DEFAULT_COMFYUI_URL = os.environ.get("COMFYUI_URL", "http://100.81.26.66:8188")
DEFAULT_CHECKPOINT = os.environ.get("COMFYUI_CHECKPOINT", "sd_xl_base_1.0.safetensors")
DEFAULT_NEGATIVE_RASTER = "blurry, watermark, signature, text, oversaturated, neon, lowres, jpeg artifacts"
DEFAULT_NEGATIVE_MONOLINE = "photorealistic, 3d render, gradient shading, color photo, watermark, text, blurry"


@dataclass
class ProductionConfig:
    mode: str
    prompt: str
    negative: str
    width: int = 832
    height: int = 512
    steps: int = 20
    seed: int = 7
    grain: float = 0.06
    tone_match: str = "mds-core-light"
    vectorize: bool = False
    upload_minio: bool = False
    minio_bucket: str | None = None
    out_dir: Path = Path("out/editorial")
    name: str | None = None
    dry_run: bool = False
    ssh_host: str = DEFAULT_SSH_HOST
    wsl_distro: str = DEFAULT_WSL_DISTRO
    ondemand_script: str = DEFAULT_ONDEMAND_SCRIPT
    comfyui_url: str = DEFAULT_COMFYUI_URL
    checkpoint: str = DEFAULT_CHECKPOINT
    lora: str | None = None
    lora_strength: float = 0.85
    ssh_tunnel_port: int | None = None
    ink: str = "#18181b"
    accent: str | None = None
    validate_svg: bool = False
    startup_timeout: float = 120.0
    generation_timeout: float = 300.0
    poll_interval: float = 2.0


def slugify(text: str, max_len: int = 40) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return cleaned[:max_len].strip("-") or "editorial-asset"


def build_ondemand_ssh_cmd(
    action: str,
    *,
    ssh_host: str = DEFAULT_SSH_HOST,
    wsl_distro: str = DEFAULT_WSL_DISTRO,
    script_path: str = DEFAULT_ONDEMAND_SCRIPT,
) -> list[str]:
    if action not in ("start", "stop", "status"):
        raise ValueError(f"Unsupported ondemand action: {action!r}")
    return ["ssh", ssh_host, f"wsl -d {wsl_distro} -- {script_path} {action}"]


def run_ondemand(
    action: str,
    *,
    ssh_host: str = DEFAULT_SSH_HOST,
    wsl_distro: str = DEFAULT_WSL_DISTRO,
    script_path: str = DEFAULT_ONDEMAND_SCRIPT,
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    cmd = build_ondemand_ssh_cmd(
        action,
        ssh_host=ssh_host,
        wsl_distro=wsl_distro,
        script_path=script_path,
    )
    return subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=timeout)


def build_comfyui_workflow(
    *,
    prompt: str,
    negative: str,
    width: int,
    height: int,
    steps: int,
    seed: int,
    checkpoint: str,
    mode: str,
    lora: str | None = None,
    lora_strength: float = 0.85,
) -> dict[str, Any]:
    effective_prompt = prompt
    if mode == "monoline" and "monoline" not in prompt.lower() and "line art" not in prompt.lower():
        effective_prompt = f"minimalist black monoline ink illustration on pure white background, {prompt}"
    model_ref = ["10", 0] if lora else ["4", 0]
    clip_ref = ["10", 1] if lora else ["4", 1]
    workflow: dict[str, Any] = {
        "3": {
            "class_type": "KSampler",
            "inputs": {
                "seed": int(seed),
                "steps": int(steps),
                "cfg": 7.0 if mode == "monoline" else 6.5,
                "sampler_name": "dpmpp_2m",
                "scheduler": "karras",
                "denoise": 1.0,
                "model": model_ref,
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["5", 0],
            },
        },
        "4": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": checkpoint},
        },
        "5": {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": int(width), "height": int(height), "batch_size": 1},
        },
        "6": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": effective_prompt, "clip": clip_ref},
        },
        "7": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": negative, "clip": clip_ref},
        },
        "8": {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["3", 0], "vae": ["4", 2]},
        },
        "9": {
            "class_type": "SaveImage",
            "inputs": {"filename_prefix": f"sonagi_{mode}", "images": ["8", 0]},
        },
    }
    if lora:
        workflow["10"] = {
            "class_type": "LoraLoader",
            "inputs": {
                "lora_name": lora,
                "strength_model": float(lora_strength),
                "strength_clip": float(lora_strength),
                "model": ["4", 0],
                "clip": ["4", 1],
            },
        }
    return workflow


def _http_json(url: str, *, payload: dict[str, Any] | None = None, timeout: float = 30.0) -> dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def wait_for_comfyui(base_url: str, *, timeout: float = 120.0, poll_interval: float = 2.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    url = f"{base_url.rstrip('/')}/system_stats"
    last_err: Exception | None = None
    while time.monotonic() <= deadline:
        try:
            return _http_json(url, timeout=10.0)
        except Exception as exc:
            last_err = exc
            time.sleep(poll_interval)
    raise TimeoutError(f"ComfyUI at {base_url} did not become ready within {timeout}s: {last_err}")


def submit_comfyui_workflow(base_url: str, workflow: dict[str, Any], *, client_id: str | None = None) -> str:
    cid = client_id or str(uuid.uuid4())
    url = f"{base_url.rstrip('/')}/prompt"
    resp = _http_json(url, payload={"prompt": workflow, "client_id": cid}, timeout=30.0)
    prompt_id = resp.get("prompt_id")
    if not prompt_id:
        raise RuntimeError(f"ComfyUI /prompt response missing prompt_id: {resp}")
    return str(prompt_id)


def poll_comfyui_output(
    base_url: str,
    prompt_id: str,
    *,
    timeout: float = 300.0,
    poll_interval: float = 2.0,
) -> dict[str, str]:
    deadline = time.monotonic() + timeout
    url = f"{base_url.rstrip('/')}/history/{urllib.parse.quote(prompt_id)}"
    while time.monotonic() <= deadline:
        history = _http_json(url, timeout=15.0)
        entry = history.get(prompt_id)
        if isinstance(entry, dict):
            outputs = entry.get("outputs", {})
            for node_output in outputs.values():
                images = node_output.get("images") if isinstance(node_output, dict) else None
                if images:
                    first = images[0]
                    return {
                        "filename": str(first["filename"]),
                        "subfolder": str(first.get("subfolder", "")),
                        "type": str(first.get("type", "output")),
                    }
        time.sleep(poll_interval)
    raise TimeoutError(f"ComfyUI prompt {prompt_id} did not finish within {timeout}s")


def fetch_comfyui_image(base_url: str, image_meta: dict[str, str], dest_path: Path) -> Path:
    query = urllib.parse.urlencode(
        {
            "filename": image_meta["filename"],
            "subfolder": image_meta.get("subfolder", ""),
            "type": image_meta.get("type", "output"),
        }
    )
    url = f"{base_url.rstrip('/')}/view?{query}"
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=60.0) as resp:
        dest_path.write_bytes(resp.read())
    return dest_path


def _postprocess_commands(config: ProductionConfig, raw_png: Path, stem: str) -> tuple[list[list[str]], Path]:
    """Return ordered image_postprocess.py CLI commands and final PNG path."""
    cmds: list[list[str]] = []
    current = raw_png
    out_dir = config.out_dir

    if config.grain > 0:
        grain_out = out_dir / f"{stem}.grain.png"
        cmds.append(
            [
                sys.executable,
                str(IMAGE_POSTPROCESS_SCRIPT),
                str(current),
                "--out",
                str(grain_out),
                "--op",
                "grain",
                "--strength",
                str(config.grain),
                "--seed",
                str(config.seed),
            ]
        )
        current = grain_out

    if config.tone_match and config.tone_match.lower() != "none":
        toned_out = out_dir / f"{stem}.png"
        cmds.append(
            [
                sys.executable,
                str(IMAGE_POSTPROCESS_SCRIPT),
                str(current),
                "--out",
                str(toned_out),
                "--op",
                "tone-match",
                "--palette",
                config.tone_match,
            ]
        )
        current = toned_out

    return cmds, current


def _vectorize_command(config: ProductionConfig, source_png: Path, out_svg: Path) -> list[str]:
    cmd = [
        sys.executable,
        str(VECTORIZE_MONOLINE_SCRIPT),
        str(source_png),
        "--out",
        str(out_svg),
        "--ink",
        config.ink,
    ]
    if config.accent:
        cmd.extend(["--accent", config.accent])
    if config.validate_svg:
        cmd.append("--validate")
    return cmd


def upload_artifacts_to_minio(paths: list[Path], bucket: str | None = None) -> list[str]:
    """Upload produced artifacts using cdn_uploader.py (~/.config/sonagi/minio.env)."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    import cdn_uploader  # type: ignore[import-not-found]

    cfg = cdn_uploader.load_minio_config()
    target_bucket = bucket or cfg.get("MINIO_BUCKET") or "references"
    urls: list[str] = []
    for path in paths:
        urls.append(cdn_uploader.upload_to_cdn(str(path), bucket=target_bucket, object_name=path.name))
    return urls


def produce_editorial_asset(config: ProductionConfig) -> dict[str, Any]:
    """Execute (or dry-run) the end-to-end editorial asset production pipeline."""
    stem = config.name or f"{slugify(config.prompt)}-{config.mode}-s{config.seed}"
    raw_png = config.out_dir / f"{stem}.raw.png"
    should_vectorize = config.vectorize or config.mode == "monoline"
    svg_out = config.out_dir / f"{stem}.svg" if should_vectorize else None

    workflow = build_comfyui_workflow(
        prompt=config.prompt,
        negative=config.negative,
        width=config.width,
        height=config.height,
        steps=config.steps,
        seed=config.seed,
        checkpoint=config.checkpoint,
        mode=config.mode,
        lora=config.lora,
        lora_strength=config.lora_strength,
    )
    start_cmd = build_ondemand_ssh_cmd(
        "start",
        ssh_host=config.ssh_host,
        wsl_distro=config.wsl_distro,
        script_path=config.ondemand_script,
    )
    stop_cmd = build_ondemand_ssh_cmd(
        "stop",
        ssh_host=config.ssh_host,
        wsl_distro=config.wsl_distro,
        script_path=config.ondemand_script,
    )
    post_cmds, final_png = _postprocess_commands(config, raw_png, stem)
    # Vectorize from clean raw PNG so paper grain never introduces tracing speckles.
    vec_cmd = _vectorize_command(config, raw_png, svg_out) if svg_out is not None else None

    if config.dry_run:
        return {
            "dry_run": True,
            "mode": config.mode,
            "stem": stem,
            "start_cmd": start_cmd,
            "stop_cmd": stop_cmd,
            "comfyui_url": config.comfyui_url,
            "workflow": workflow,
            "raw_png": str(raw_png),
            "postprocess_cmds": post_cmds,
            "final_png": str(final_png),
            "vectorize_cmd": vec_cmd,
            "svg": str(svg_out) if svg_out else None,
            "upload_minio": config.upload_minio,
        }

    config.out_dir.mkdir(parents=True, exist_ok=True)

    started = False
    tunnel_proc: subprocess.Popen[str] | None = None
    prompt_id = ""
    effective_url = f"http://127.0.0.1:{config.ssh_tunnel_port}" if config.ssh_tunnel_port else config.comfyui_url
    try:
        run_ondemand(
            "start",
            ssh_host=config.ssh_host,
            wsl_distro=config.wsl_distro,
            script_path=config.ondemand_script,
            timeout=config.startup_timeout,
        )
        started = True
        if config.ssh_tunnel_port:
            tunnel_proc = subprocess.Popen(
                [
                    "ssh",
                    "-N",
                    "-o",
                    "ExitOnForwardFailure=yes",
                    "-L",
                    f"{config.ssh_tunnel_port}:127.0.0.1:8188",
                    config.ssh_host,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
            time.sleep(1.0)
        wait_for_comfyui(
            effective_url,
            timeout=config.startup_timeout,
            poll_interval=config.poll_interval,
        )
        prompt_id = submit_comfyui_workflow(effective_url, workflow)
        image_meta = poll_comfyui_output(
            effective_url,
            prompt_id,
            timeout=config.generation_timeout,
            poll_interval=config.poll_interval,
        )
        fetch_comfyui_image(effective_url, image_meta, raw_png)
    finally:
        if tunnel_proc is not None:
            tunnel_proc.terminate()
            try:
                tunnel_proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                tunnel_proc.kill()
        if started:
            try:
                run_ondemand(
                    "stop",
                    ssh_host=config.ssh_host,
                    wsl_distro=config.wsl_distro,
                    script_path=config.ondemand_script,
                    timeout=60.0,
                )
            except Exception as stop_exc:
                if sys.exc_info()[0] is None:
                    raise
                print(f"[warn] failed to stop gp66 ComfyUI during teardown: {stop_exc}", file=sys.stderr)

    for cmd in post_cmds:
        subprocess.run(cmd, check=True, capture_output=True, text=True)

    # Ensure final_png exists at expected path when no postprocess steps ran.
    if not post_cmds:
        target_png = config.out_dir / f"{stem}.png"
        if target_png != raw_png:
            shutil.copy2(raw_png, target_png)
            final_png = target_png

    if vec_cmd is not None:
        subprocess.run(vec_cmd, check=True, capture_output=True, text=True)

    uploaded_urls: list[str] = []
    if config.upload_minio:
        upload_targets = [final_png]
        if svg_out is not None and svg_out.exists():
            upload_targets.append(svg_out)
        uploaded_urls = upload_artifacts_to_minio(upload_targets, bucket=config.minio_bucket)

    manifest = {
        "dry_run": False,
        "mode": config.mode,
        "stem": stem,
        "prompt": config.prompt,
        "negative": config.negative,
        "width": config.width,
        "height": config.height,
        "steps": config.steps,
        "seed": config.seed,
        "prompt_id": prompt_id,
        "raw_png": str(raw_png),
        "final_png": str(final_png),
        "svg": str(svg_out) if svg_out else None,
        "uploaded_urls": uploaded_urls,
    }
    manifest_path = config.out_dir / f"{stem}.manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    manifest["manifest"] = str(manifest_path)
    return manifest


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Unified editorial asset production wrapper (gp66 ComfyUI -> postprocess -> vectorize -> MinIO).")
    ap.add_argument("--mode", choices=("raster", "monoline"), default="raster")
    ap.add_argument("--prompt", required=True, help="Positive generation prompt.")
    ap.add_argument("--negative", default=None, help="Negative generation prompt (defaults by mode).")
    ap.add_argument("--width", type=int, default=832)
    ap.add_argument("--height", type=int, default=512)
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--grain", type=float, default=0.06, help="Paper grain strength (0 to skip).")
    ap.add_argument("--tone-match", default="mds-core-light", help="Tone-match palette name or 'none' to skip.")
    ap.add_argument("--vectorize", action="store_true", help="Vectorize PNG to SVG (auto-enabled in monoline mode).")
    ap.add_argument("--upload-minio", action="store_true", help="Upload output artifacts to MinIO via cdn_uploader.py.")
    ap.add_argument("--minio-bucket", default=None, help="Override MinIO bucket name.")
    ap.add_argument("--out-dir", type=Path, default=Path("out/editorial"))
    ap.add_argument("--name", default=None, help="Optional output filename stem.")
    ap.add_argument("--ssh-host", default=DEFAULT_SSH_HOST)
    ap.add_argument("--wsl-distro", default=DEFAULT_WSL_DISTRO)
    ap.add_argument("--ondemand-script", default=DEFAULT_ONDEMAND_SCRIPT)
    ap.add_argument("--comfyui-url", default=DEFAULT_COMFYUI_URL)
    ap.add_argument("--checkpoint", default=DEFAULT_CHECKPOINT)
    ap.add_argument("--lora", default=None, help="Optional LoRA filename in ComfyUI models/loras/.")
    ap.add_argument("--lora-strength", type=float, default=0.85, help="LoRA model and CLIP strength (default 0.85).")
    ap.add_argument("--ssh-tunnel-port", type=int, default=None, help="Optional local port for SSH tunnel to gp66 :8188.")
    ap.add_argument("--ink", default="#18181b", help="Monoline SVG ink hex color.")
    ap.add_argument("--accent", default=None, help="Optional monoline SVG accent hex color.")
    ap.add_argument("--validate-svg", action="store_true", help="Validate generated SVG with vectorcraft-cli.")
    ap.add_argument("--dry-run", action="store_true", help="Print planned commands and workflow JSON without executing.")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    default_neg = DEFAULT_NEGATIVE_MONOLINE if args.mode == "monoline" else DEFAULT_NEGATIVE_RASTER
    config = ProductionConfig(
        mode=args.mode,
        prompt=args.prompt,
        negative=default_neg if args.negative is None else args.negative,
        width=args.width,
        height=args.height,
        steps=args.steps,
        seed=args.seed,
        grain=args.grain,
        tone_match=args.tone_match,
        vectorize=args.vectorize,
        upload_minio=args.upload_minio,
        minio_bucket=args.minio_bucket,
        out_dir=args.out_dir,
        name=args.name,
        dry_run=args.dry_run,
        ssh_host=args.ssh_host,
        wsl_distro=args.wsl_distro,
        ondemand_script=args.ondemand_script,
        comfyui_url=args.comfyui_url,
        checkpoint=args.checkpoint,
        lora=args.lora,
        lora_strength=args.lora_strength,
        ssh_tunnel_port=args.ssh_tunnel_port,
        ink=args.ink,
        accent=args.accent,
        validate_svg=args.validate_svg,
    )
    result = produce_editorial_asset(config)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
