"""Unit tests for scripts/vectorize_monoline.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import vectorize_monoline as vm  # noqa: E402


def _make_line_art(path: Path, size: tuple[int, int] = (120, 80)) -> Path:
    img = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 18, 100, 62], outline=(10, 10, 10), width=4)
    draw.line([(20, 40), (100, 40)], fill=(10, 10, 10), width=3)
    img.save(path)
    return path


class VectorizeMonolineTests(unittest.TestCase):
    def test_check_backends_reports_contour_available(self) -> None:
        info = vm.check_backends()
        self.assertIn(info["preferred_backend"], ("vtracer", "potrace", "contour"))
        self.assertTrue(info["backends"]["contour"]["available"])

    def test_contour_backend_produces_valid_normalized_svg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = _make_line_art(Path(tmp) / "art.png")
            out_a = Path(tmp) / "a.svg"
            out_b = Path(tmp) / "b.svg"

            res_a = vm.vectorize_image(src, out_a, backend="contour", accent="#9e5a03", stroke_width=0.5)
            vm.vectorize_image(src, out_b, backend="contour", accent="#9e5a03", stroke_width=0.5)

            self.assertEqual(res_a["backend"], "contour")
            self.assertEqual(res_a["ink"], "#18181b")
            self.assertEqual(res_a["background"], "transparent")
            self.assertEqual(res_a["accent"], "#9e5a03")

            svg_a = out_a.read_text(encoding="utf-8")
            svg_b = out_b.read_text(encoding="utf-8")
            self.assertEqual(svg_a, svg_b, "contour vectorization must be deterministic")

            root = ET.fromstring(svg_a)
            self.assertEqual(root.attrib["viewBox"], "0 0 120 80")
            self.assertEqual(root.attrib["data-ink"], "#18181b")
            self.assertEqual(root.attrib["data-accent"], "#9e5a03")
            groups = [el for el in root if el.tag.endswith("g")]
            self.assertEqual(len(groups), 1)
            self.assertEqual(groups[0].attrib["fill"], "#18181b")
            self.assertEqual(groups[0].attrib["stroke"], "#18181b")
            paths = [el for el in groups[0] if el.tag.endswith("path")]
            self.assertGreaterEqual(len(paths), 1)
            self.assertIn("M", paths[0].attrib["d"])
            self.assertIn("Z", paths[0].attrib["d"])

    def test_background_rect_included_when_requested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = _make_line_art(Path(tmp) / "art.png")
            out_svg = Path(tmp) / "paper.svg"
            vm.vectorize_image(src, out_svg, backend="contour", background="#fbfbfa")
            root = ET.fromstring(out_svg.read_text(encoding="utf-8"))
            rects = [el for el in root if el.tag.endswith("rect")]
            self.assertEqual(len(rects), 1)
            self.assertEqual(rects[0].attrib["fill"], "#fbfbfa")

    def test_mocked_potrace_backend_normalizes_svg(self) -> None:
        fake_potrace_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 80">'
            '<g transform="translate(0,80) scale(0.1,-0.1)" fill="#000000">'
            '<path fill="#ffffff" d="M0 0L10 0L10 10Z"/>'
            '<path d="M10 10L50 10L50 50Z"/>'
            "</g></svg>"
        )

        def fake_run(cmd, **_kwargs):
            out_idx = cmd.index("-o") + 1
            Path(cmd[out_idx]).write_text(fake_potrace_svg, encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            src = _make_line_art(Path(tmp) / "art.png")
            out_svg = Path(tmp) / "potrace.svg"
            with (
                mock.patch.object(vm.shutil, "which", return_value="/usr/bin/potrace"),
                mock.patch.object(vm.subprocess, "run", side_effect=fake_run),
            ):
                res = vm.vectorize_image(src, out_svg, backend="potrace", ink="#18181b")

            self.assertEqual(res["backend"], "potrace")
            text = out_svg.read_text(encoding="utf-8")
            self.assertIn('fill="#18181b"', text)
            self.assertIn("M10 10L50 10L50 50Z", text)
            self.assertNotIn("M0 0L10 0L10 10Z", text)

    def test_validate_svg_with_vectorcraft_mocked_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svg_path = Path(tmp) / "sample.svg"
            svg_path.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")

            with mock.patch.object(vm.shutil, "which", return_value=None):
                missing = vm.validate_svg_with_vectorcraft(svg_path)
                self.assertFalse(missing["available"])
                self.assertFalse(missing["validated"])

            fake_info = json.dumps({"warnings": [], "kinds": {"Path": 1}})
            with (
                mock.patch.object(vm.shutil, "which", return_value="/usr/local/bin/vectorcraft-cli"),
                mock.patch.object(
                    vm.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess(["vectorcraft-cli"], 0, stdout=fake_info, stderr=""),
                ),
            ):
                ok = vm.validate_svg_with_vectorcraft(svg_path)
                self.assertTrue(ok["available"])
                self.assertTrue(ok["validated"])
                self.assertEqual(ok["info"]["warnings"], [])

    def test_cli_check_deps_and_convert(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = _make_line_art(Path(tmp) / "in.png")
            out_svg = Path(tmp) / "out.svg"
            proc_deps = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "vectorize_monoline.py"), "--check-deps"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_deps.returncode, 0, msg=proc_deps.stderr)
            parsed = json.loads(proc_deps.stdout)
            self.assertIn("backends", parsed)

            rc = vm.main([str(src), "--out", str(out_svg), "--backend", "contour", "--json"])
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.isfile(out_svg))


if __name__ == "__main__":
    unittest.main()
