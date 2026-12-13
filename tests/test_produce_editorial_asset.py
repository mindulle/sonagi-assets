"""Unit tests for scripts/produce_editorial_asset.py (all gp66 SSH/HTTP mocked)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import produce_editorial_asset as pea  # noqa: E402


def _png_bytes(size: tuple[int, int] = (96, 64)) -> bytes:
    img = Image.new("RGB", size, (250, 250, 248))
    draw = ImageDraw.Draw(img)
    draw.rectangle([16, 12, 80, 52], outline=(20, 20, 20), width=4)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class ProduceEditorialAssetTests(unittest.TestCase):
    def test_dry_run_raster_and_monoline_never_run_ssh_or_http(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(pea.subprocess, "run") as mock_run,
            mock.patch.object(pea.urllib.request, "urlopen") as mock_open,
        ):
            cfg_raster = pea.ProductionConfig(
                mode="raster",
                prompt="warm editorial desk lamp on linen",
                negative=pea.DEFAULT_NEGATIVE_RASTER,
                out_dir=Path(tmp),
                dry_run=True,
            )
            plan_r = pea.produce_editorial_asset(cfg_raster)
            self.assertTrue(plan_r["dry_run"])
            self.assertEqual(
                plan_r["start_cmd"],
                ["ssh", "mindulle-gp66-windows", "wsl -d Ubuntu -- /home/mindulle/comfyui-ondemand/ondemand.sh start"],
            )
            self.assertEqual(
                plan_r["stop_cmd"],
                ["ssh", "mindulle-gp66-windows", "wsl -d Ubuntu -- /home/mindulle/comfyui-ondemand/ondemand.sh stop"],
            )
            self.assertIsNone(plan_r["vectorize_cmd"])
            self.assertEqual(len(plan_r["postprocess_cmds"]), 2)

            cfg_mono = pea.ProductionConfig(
                mode="monoline",
                prompt="botanical olive branch",
                negative=pea.DEFAULT_NEGATIVE_MONOLINE,
                out_dir=Path(tmp),
                dry_run=True,
            )
            plan_m = pea.produce_editorial_asset(cfg_mono)
            self.assertIsNotNone(plan_m["vectorize_cmd"])
            self.assertTrue(plan_m["svg"].endswith(".svg"))
            mock_run.assert_not_called()
            mock_open.assert_not_called()

    def test_monoline_pipeline_end_to_end_with_mocked_gp66_and_minio(self) -> None:
        real_subprocess_run = subprocess.run
        ondemand_actions: list[str] = []

        def fake_run_ondemand(action: str, **_kwargs):
            ondemand_actions.append(action)
            return subprocess.CompletedProcess(["ssh"], 0, stdout="ok", stderr="")

        def fake_fetch(_base_url: str, _meta: dict[str, str], dest: Path) -> Path:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(_png_bytes())
            return dest

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(pea, "run_ondemand", side_effect=fake_run_ondemand),
            mock.patch.object(pea, "wait_for_comfyui", return_value={"system": {"ok": True}}),
            mock.patch.object(pea, "submit_comfyui_workflow", return_value="prompt-123"),
            mock.patch.object(
                pea,
                "poll_comfyui_output",
                return_value={"filename": "sonagi_monoline_0001.png", "subfolder": "", "type": "output"},
            ),
            mock.patch.object(pea, "fetch_comfyui_image", side_effect=fake_fetch),
            mock.patch.object(pea, "upload_artifacts_to_minio", return_value=["https://cdn.sonagi.space/references/hero.png"]) as mock_upload,
            mock.patch.object(pea.subprocess, "run", side_effect=real_subprocess_run),
        ):
            cfg = pea.ProductionConfig(
                mode="monoline",
                prompt="botanical leaf sketch",
                negative=pea.DEFAULT_NEGATIVE_MONOLINE,
                name="hero-leaf",
                out_dir=Path(tmp),
                upload_minio=True,
                poll_interval=0.0,
            )
            result = pea.produce_editorial_asset(cfg)

            self.assertEqual(ondemand_actions, ["start", "stop"])
            self.assertEqual(result["prompt_id"], "prompt-123")
            self.assertTrue(Path(result["raw_png"]).is_file())
            self.assertTrue(Path(result["final_png"]).is_file())
            self.assertTrue(Path(result["svg"]).is_file())
            self.assertTrue(Path(result["manifest"]).is_file())
            self.assertEqual(result["uploaded_urls"], ["https://cdn.sonagi.space/references/hero.png"])
            mock_upload.assert_called_once()

            svg_text = Path(result["svg"]).read_text(encoding="utf-8")
            self.assertIn('fill="#18181b"', svg_text)

    def test_finally_always_stops_gp66_on_generation_errors(self) -> None:
        failure_points = [
            ("wait_for_comfyui", TimeoutError("comfyui timeout")),
            ("submit_comfyui_workflow", RuntimeError("submit failed")),
            ("poll_comfyui_output", TimeoutError("poll timeout")),
            ("fetch_comfyui_image", OSError("download failed")),
        ]
        for target_fn, exc in failure_points:
            with self.subTest(failure_at=target_fn), tempfile.TemporaryDirectory() as tmp:
                actions: list[str] = []

                def fake_ondemand(action: str, **_kwargs):
                    actions.append(action)
                    return subprocess.CompletedProcess(["ssh"], 0, stdout="", stderr="")

                patches = {
                    "wait_for_comfyui": mock.Mock(return_value={"ok": True}),
                    "submit_comfyui_workflow": mock.Mock(return_value="pid-1"),
                    "poll_comfyui_output": mock.Mock(return_value={"filename": "a.png", "subfolder": "", "type": "output"}),
                    "fetch_comfyui_image": mock.Mock(return_value=Path(tmp) / "raw.png"),
                }
                patches[target_fn] = mock.Mock(side_effect=exc)

                with (
                    mock.patch.object(pea, "run_ondemand", side_effect=fake_ondemand),
                    mock.patch.object(pea, "wait_for_comfyui", patches["wait_for_comfyui"]),
                    mock.patch.object(pea, "submit_comfyui_workflow", patches["submit_comfyui_workflow"]),
                    mock.patch.object(pea, "poll_comfyui_output", patches["poll_comfyui_output"]),
                    mock.patch.object(pea, "fetch_comfyui_image", patches["fetch_comfyui_image"]),
                ):
                    cfg = pea.ProductionConfig(
                        mode="raster",
                        prompt="ceramic vessel",
                        negative=pea.DEFAULT_NEGATIVE_RASTER,
                        out_dir=Path(tmp),
                    )
                    with self.assertRaises(type(exc)):
                        pea.produce_editorial_asset(cfg)

                self.assertEqual(actions, ["start", "stop"], f"ondemand.sh stop must run when {target_fn} fails")

    def test_start_failure_does_not_call_stop(self) -> None:
        actions: list[str] = []

        def failing_start(action: str, **_kwargs):
            actions.append(action)
            raise subprocess.CalledProcessError(255, ["ssh"])

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pea, "run_ondemand", side_effect=failing_start):
            cfg = pea.ProductionConfig(
                mode="raster",
                prompt="studio daylight",
                negative=pea.DEFAULT_NEGATIVE_RASTER,
                out_dir=Path(tmp),
            )
            with self.assertRaises(subprocess.CalledProcessError):
                pea.produce_editorial_asset(cfg)
        self.assertEqual(actions, ["start"])

    def test_workflow_inserts_lora_loader_when_specified(self) -> None:
        wf = pea.build_comfyui_workflow(
            prompt="minimalist botanical line art",
            negative=pea.DEFAULT_NEGATIVE_MONOLINE,
            width=832,
            height=512,
            steps=20,
            seed=42,
            checkpoint="sd_xl_base_1.0.safetensors",
            mode="monoline",
            lora="ColoringBookRedmond-ColoringBook-ColoringBookAF.safetensors",
            lora_strength=0.9,
        )
        self.assertIn("10", wf)
        self.assertEqual(wf["10"]["class_type"], "LoraLoader")
        self.assertEqual(wf["10"]["inputs"]["lora_name"], "ColoringBookRedmond-ColoringBook-ColoringBookAF.safetensors")
        self.assertEqual(wf["10"]["inputs"]["strength_model"], 0.9)
        self.assertEqual(wf["3"]["inputs"]["model"], ["10", 0])
        self.assertEqual(wf["6"]["inputs"]["clip"], ["10", 1])
        self.assertEqual(wf["7"]["inputs"]["clip"], ["10", 1])

    def test_cli_dry_run_outputs_json(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS_DIR / "produce_editorial_asset.py"),
                "--mode",
                "raster",
                "--prompt",
                "editorial still life",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["mode"], "raster")


if __name__ == "__main__":
    unittest.main()
