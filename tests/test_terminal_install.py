"""Тесты терминальной установки: разделение кода/данных и подготовка бинарников."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from build import prepare_vendor  # noqa: E402
from core import runtime  # noqa: E402


class TestInstalledMode(unittest.TestCase):
    def test_installed_marker_separates_data_from_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "app"
            data_dir = Path(tmp) / "data"
            app_dir.mkdir(parents=True)
            (app_dir / ".bocut_install.json").write_text(
                json.dumps({"data_dir": str(data_dir)}), encoding="utf-8")
            with mock.patch.object(runtime, "app_dir", return_value=app_dir), \
                    mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("BOCUT_DATA_DIR", None)
                self.assertTrue(runtime.is_installed())
                self.assertFalse(runtime.is_frozen())
                self.assertEqual(runtime.user_data_dir(), data_dir)
                self.assertEqual(runtime.env_path(), data_dir / ".env")
                self.assertEqual(runtime.config_local_path(), data_dir / "config.local.json")

    def test_dev_mode_without_marker_uses_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "app"
            app_dir.mkdir(parents=True)
            with mock.patch.object(runtime, "app_dir", return_value=app_dir), \
                    mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("BOCUT_DATA_DIR", None)
                self.assertFalse(runtime.is_installed())
                self.assertEqual(runtime.user_data_dir(), runtime._REPO_ROOT)

    def test_data_dir_env_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            override = Path(tmp) / "custom_data"
            with mock.patch.dict(os.environ, {"BOCUT_DATA_DIR": str(override)}):
                self.assertEqual(runtime.user_data_dir(), override)


class TestEnsureBinaries(unittest.TestCase):
    def test_skips_already_downloaded_binaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir(parents=True)
            for name in ("ffmpeg.exe", "ffprobe.exe", "yt-dlp.exe", "deno.exe"):
                (bin_dir / name).write_bytes(b"\0" * (2 * 1024 * 1024))
            with mock.patch.object(prepare_vendor, "_download_file",
                                   side_effect=AssertionError("не должен скачивать существующие")):
                prepare_vendor.ensure_binaries(bin_dir, models_dir=None)
            for name in ("ffmpeg.exe", "ffprobe.exe", "yt-dlp.exe", "deno.exe"):
                self.assertTrue((bin_dir / name).is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
