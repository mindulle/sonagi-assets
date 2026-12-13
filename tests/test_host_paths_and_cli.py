"""Tests for host-safe data directory resolution, lazy imports, and --help CLIs."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.data_paths import resolve_data_dir  # noqa: E402


class ResolveDataDirTests(unittest.TestCase):
    def test_sonagi_assets_data_dir_takes_precedence(self) -> None:
        env = {
            "SONAGI_ASSETS_DATA_DIR": "/tmp/custom-sonagi",
            "GALLERY_LIBRARY_PATH": "/tmp/legacy-gallery",
        }
        self.assertEqual(resolve_data_dir(env), Path("/tmp/custom-sonagi"))

    def test_gallery_library_path_fallback(self) -> None:
        env = {"GALLERY_LIBRARY_PATH": "/tmp/legacy-gallery"}
        self.assertEqual(resolve_data_dir(env), Path("/tmp/legacy-gallery"))

    def test_docker_app_dir_used_when_writable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_app = Path(tmp) / "app"
            fake_app.mkdir()
            result = resolve_data_dir({}, docker_app_dir=fake_app)
            self.assertEqual(result, fake_app / "data")

    def test_repo_root_data_used_when_no_docker_app(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_app = Path(tmp) / "no-such-app"
            fake_repo = Path(tmp) / "repo"
            fake_repo.mkdir()
            result = resolve_data_dir({}, repo_root=fake_repo, docker_app_dir=missing_app)
            self.assertEqual(result, fake_repo / "data")

    def test_home_fallback_when_repo_unwritable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing_app = Path(tmp) / "no-such-app"
            missing_repo = Path(tmp) / "no-such-repo"
            result = resolve_data_dir({}, repo_root=missing_repo, docker_app_dir=missing_app)
            self.assertEqual(result, Path.home() / ".local" / "share" / "sonagi-assets")


class HostImportAndHelpTests(unittest.TestCase):
    def _clean_env(self, data_dir: Path, db_path: Path) -> dict[str, str]:
        env = os.environ.copy()
        env["SONAGI_ASSETS_DATA_DIR"] = str(data_dir)
        env["DB_PATH"] = str(db_path)
        env.pop("GALLERY_LIBRARY_PATH", None)
        return env

    def test_harvesters_help_and_import_do_not_create_dirs(self) -> None:
        for script_name in ("harvest_the_met.py", "harvest_aic.py", "harvest_cma.py"):
            with self.subTest(script=script_name), tempfile.TemporaryDirectory() as tmp:
                data_dir = Path(tmp) / "uncreated-data"
                db_path = Path(tmp) / "uncreated.db"
                env = self._clean_env(data_dir, db_path)

                help_proc = subprocess.run(
                    [sys.executable, str(ROOT / script_name), "--help"],
                    cwd=str(ROOT),
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(help_proc.returncode, 0, msg=help_proc.stderr)
                self.assertIn("--limit", help_proc.stdout)
                self.assertFalse(data_dir.exists(), f"{script_name} --help should not create data dir")

                mod_name = script_name[:-3]
                imp_proc = subprocess.run(
                    [sys.executable, "-c", f"import {mod_name}; print({mod_name}.LIBRARY_PATH)"],
                    cwd=str(ROOT),
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(imp_proc.returncode, 0, msg=imp_proc.stderr)
                self.assertEqual(imp_proc.stdout.strip(), str(data_dir))
                self.assertFalse(data_dir.exists(), f"importing {mod_name} should not create data dir")
                self.assertFalse(db_path.exists(), f"importing {mod_name} should not create db")

    def test_asset_hub_app_help_and_import_are_side_effect_free(self) -> None:
        try:
            import fastapi  # noqa: F401
        except ImportError:
            self.skipTest("fastapi not installed in minimal environment")

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "uncreated-hub-data"
            db_path = Path(tmp) / "uncreated-hub.db"
            env = self._clean_env(data_dir, db_path)

            help_proc = subprocess.run(
                [sys.executable, str(ROOT / "asset_hub_app.py"), "--help"],
                cwd=tmp,  # also verify importing outside repo root works
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(help_proc.returncode, 0, msg=help_proc.stderr)
            self.assertIn("--port", help_proc.stdout)
            self.assertFalse(data_dir.exists(), "asset_hub_app.py --help should not create data dir")
            self.assertFalse(db_path.exists(), "asset_hub_app.py --help should not create db")


if __name__ == "__main__":
    unittest.main()
