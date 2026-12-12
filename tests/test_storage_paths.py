"""Тесты хранения на отдельном диске: структура, ass-экранирование, место, staging.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_storage_paths -v
"""
from __future__ import annotations

import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import paths, processor  # noqa: E402


class TestRetentionPathSandbox(unittest.TestCase):
    """Аудит M-7: абсолютный путь залипалки допустим только внутри retentions_dir."""

    def test_absolute_path_outside_retentions_dir_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "retentions"
            base.mkdir()
            inside = base / "ok.mp4"
            inside.write_bytes(b"mp4")
            outside = Path(tmp) / "outside.mp4"
            outside.write_bytes(b"mp4")
            with mock.patch("core.runtime.retentions_dir", return_value=base):
                self.assertEqual(paths.resolve_retention_path(str(inside)), inside.resolve())
                self.assertEqual(paths.resolve_retention_path("ok.mp4"), inside.resolve())
                self.assertIsNone(paths.resolve_retention_path(str(outside)))
                self.assertIsNone(paths.resolve_retention_path("../outside.mp4"))
                self.assertIsNone(paths.resolve_retention_path("random"))


class TestStorageStructure(unittest.TestCase):
    def test_configure_creates_tree_and_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "clips_data"
            with mock.patch.dict(os.environ, {"STORAGE_ROOT": str(root),
                                              "TEMP_DIR": "", "OUTPUT_DIR": "",
                                              "MODELS_CACHE_DIR": ""}):
                paths.configure()
                self.assertTrue(paths.TEMP_DIR.is_dir())
                self.assertTrue(paths.OUTPUT_DIR.is_dir())
                self.assertTrue(paths.MODELS_CACHE_DIR.is_dir())
                self.assertEqual(paths.TEMP_DIR, root / "temp")
                self.assertEqual(paths.OUTPUT_DIR, root / "output")
                self.assertEqual(paths.MODELS_CACHE_DIR, root / "models_cache")
                self.assertEqual(os.environ["HF_HOME"], str(root / "models_cache"))
                self.assertEqual(os.environ["HUGGINGFACE_HUB_CACHE"], str(root / "models_cache"))
                self.assertEqual(os.environ["TEMP"], str(root / "temp"))
                self.assertEqual(os.environ["TMP"], str(root / "temp"))

    def test_overrides_and_fallback_to_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            custom = Path(tmp) / "elsewhere"
            with mock.patch.dict(os.environ, {"STORAGE_ROOT": str(root),
                                              "TEMP_DIR": str(custom)}):
                paths.configure()
                self.assertEqual(paths.TEMP_DIR, custom)
                self.assertEqual(paths.OUTPUT_DIR, root / "output")
            with mock.patch.dict(os.environ, {"STORAGE_ROOT": "", "TEMP_DIR": "",
                                              "OUTPUT_DIR": "", "MODELS_CACHE_DIR": ""}):
                paths.configure()
                self.assertEqual(paths.STORAGE_ROOT, paths.PROJECT_ROOT)
                self.assertEqual(paths.TEMP_DIR, paths.PROJECT_ROOT / "temp")

    def test_unavailable_drive_raises_clear_error(self):
        with mock.patch.dict(os.environ, {"STORAGE_ROOT": "Q:/clips_data"}):
            with mock.patch.object(paths.Path, "exists", return_value=False):
                with self.assertRaises(paths.StorageError) as ctx:
                    paths.configure()
        self.assertIn("Q:", str(ctx.exception))

    def tearDown(self):
        # возвращаем конфиг проекта, чтобы не влиять на соседние тесты
        with mock.patch.dict(os.environ, {"STORAGE_ROOT": "", "TEMP_DIR": "",
                                          "OUTPUT_DIR": "", "MODELS_CACHE_DIR": ""}):
            paths.configure()


class TestAssEscapeOtherDrive(unittest.TestCase):
    def test_d_drive_ass_path(self):
        escaped = processor._escape_filter_path(Path("D:/clips_data/temp/sub.ass"))
        self.assertEqual(escaped, "D\\\\:/clips_data/temp/sub.ass")
        graph = processor.build_filter_complex(
            "center", None, subtitles=Path("D:/clips_data/temp/sub.ass"))
        self.assertIn("ass=D\\\\:/clips_data/temp/sub.ass", graph)

    def test_windows_backslashes_normalized(self):
        escaped = processor._escape_filter_path("D:\\clips_data\\temp\\sub.ass")
        self.assertEqual(escaped, "D\\\\:/clips_data/temp/sub.ass")


class TestFreeSpaceGate(unittest.TestCase):
    def test_blocks_when_low(self):
        low = SimpleNamespace(free=1 * 1024 ** 3, total=100, used=99)
        with mock.patch.object(paths.shutil, "disk_usage", return_value=low):
            problems = paths.check_free_space(min_gb=3)
        self.assertEqual(len(problems), 2)
        self.assertIn("TEMP_DIR", problems[0])
        self.assertIn("OUTPUT_DIR", problems[1])

    def test_passes_when_enough(self):
        ok = SimpleNamespace(free=10 * 1024 ** 3, total=100, used=90)
        with mock.patch.object(paths.shutil, "disk_usage", return_value=ok):
            self.assertEqual(paths.check_free_space(min_gb=3), [])

    def test_min_free_gb_from_env(self):
        with mock.patch.dict(os.environ, {"MIN_FREE_GB": "7"}):
            paths._refresh()
            self.assertEqual(paths.MIN_FREE_GB, 7.0)
        with mock.patch.dict(os.environ, {"MIN_FREE_GB": ""}):
            paths._refresh()
            self.assertEqual(paths.MIN_FREE_GB, 3.0)


class TestStagingFinalize(unittest.TestCase):
    def test_same_drive_replace(self):
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp) / ".staged_001.mp4"
            final = Path(tmp) / "clip_001.mp4"
            staged.write_bytes(b"0" * 20000)
            processor.finalize_clip(staged, final)
            self.assertTrue(final.is_file())
            self.assertFalse(staged.exists())
            self.assertEqual(final.stat().st_size, 20000)

    def test_cross_drive_fallback_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp) / ".staged_001.mp4"
            final = Path(tmp) / "clip_001.mp4"
            staged.write_bytes(b"0" * 20000)
            cross = OSError("cross-drive")
            cross.winerror = 17
            with mock.patch("core.fs_utils.os.replace", side_effect=cross), \
                    mock.patch("core.fs_utils.time.sleep"):
                processor.finalize_clip(staged, final)
            self.assertTrue(final.is_file())
            self.assertEqual(final.stat().st_size, 20000)
            self.assertFalse(staged.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
