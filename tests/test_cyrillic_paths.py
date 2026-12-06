"""Тесты поддержки кириллических/Unicode путей: cv2, CascadeClassifier, .bocut_data_dir, install.ps1 и bocut.cmd."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import processor, runtime  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestCyrillicPaths(unittest.TestCase):
    def test_cv2_unicode_imread_and_imwrite_with_cyrillic_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            cyr_dir = Path(tmp) / "Нарезки и клипы" / "Проект №1"
            img_path = cyr_dir / "кадр_превью.png"
            img = np.zeros((48, 64, 3), dtype=np.uint8)
            img[:, :, 1] = 200

            self.assertTrue(runtime.cv2_imwrite_unicode(img_path, img))
            self.assertTrue(img_path.is_file())

            loaded = runtime.cv2_imread_unicode(img_path)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.shape, (48, 64, 3))
            self.assertGreater(int(loaded[10, 10, 1]), 150)

    def test_cascade_classifier_loads_from_cyrillic_folder_via_ascii_fallback(self):
        if not hasattr(cv2, "CascadeClassifier"):
            self.skipTest("В установленном OpenCV отсутствует CascadeClassifier")
        xml_src = REPO_ROOT / "assets" / "models" / "haarcascade_frontalface_default.xml"
        if not xml_src.is_file():
            haarcascades = getattr(getattr(cv2, "data", None), "haarcascades", "")
            if haarcascades:
                cand = Path(haarcascades) / "haarcascade_frontalface_default.xml"
                if cand.is_file():
                    xml_src = cand
        if not xml_src.is_file():
            self.skipTest("XML-модель haarcascade_frontalface_default.xml не найдена")

        with tempfile.TemporaryDirectory() as tmp:
            cyr_dir = Path(tmp) / "Модели ИИ" / "Кириллица"
            cyr_dir.mkdir(parents=True)
            cyr_xml = cyr_dir / "haarcascade_frontalface_default.xml"
            shutil.copy2(xml_src, cyr_xml)

            ascii_cache = Path(tmp) / "ascii_cache"
            with mock.patch.object(runtime, "ascii_cache_dir", return_value=ascii_cache):
                safe_xml = runtime.ensure_ascii_model_path(cyr_xml)
                self.assertTrue(runtime.is_ascii_path(safe_xml))
                cascade = cv2.CascadeClassifier(str(safe_xml))
                self.assertFalse(cascade.empty())

    def test_bocut_data_dir_marker_priority_and_ascii_cache_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "app"
            data_dir = Path(tmp) / "custom_data"
            app_dir.mkdir(parents=True)
            (app_dir / ".bocut_data_dir").write_text(str(data_dir), encoding="utf-8")

            with mock.patch.object(runtime, "app_dir", return_value=app_dir), \
                    mock.patch.object(runtime, "is_frozen", return_value=False), \
                    mock.patch.dict(os.environ, {"BOCUT_DATA_DIR": ""}, clear=False):
                self.assertEqual(runtime.user_data_dir(), data_dir)

            cache_dir = runtime.ascii_cache_dir()
            self.assertTrue(runtime.is_ascii_path(cache_dir))

    def test_prepare_ascii_subtitle_copies_cyrillic_ass_to_ascii_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            cyr_ass = Path(tmp) / "Субтитры проекта" / "клип 1.ass"
            cyr_ass.parent.mkdir(parents=True)
            cyr_ass.write_text("[Script Info]\nTitle: Test\n", encoding="utf-8")

            ascii_cache = Path(tmp) / "ascii_cache"
            with mock.patch.object(runtime, "ascii_cache_dir", return_value=ascii_cache):
                safe_sub, cleanup = processor._prepare_ascii_subtitle(cyr_ass)
                try:
                    self.assertIsNotNone(cleanup)
                    self.assertTrue(runtime.is_ascii_path(safe_sub))
                    self.assertTrue(Path(safe_sub).is_file())
                finally:
                    if cleanup is not None:
                        cleanup.unlink(missing_ok=True)
                self.assertFalse(Path(safe_sub).exists())

    def test_install_ps1_utf8_bom_powershell51_parse_and_bocut_cmd_no_bom(self):
        install_ps1 = REPO_ROOT / "install.ps1"
        raw = install_ps1.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "install.ps1 должен быть в UTF-8 with BOM")

        text = raw.decode("utf-8-sig")
        self.assertIn("Test-IsAsciiPath", text)
        self.assertIn(".bocut_data_dir", text)
        self.assertIn("chcp 65001 >nul", text)
        self.assertIn("PYTHONUTF8=1", text)
        self.assertIn("PYTHONIOENCODING=utf-8", text)
        self.assertIn("New-Object System.Text.UTF8Encoding $false", text)

        if sys.platform == "win32":
            ps_cmd = (
                f"$errs = $null; "
                f"[System.Management.Automation.Language.Parser]::ParseFile('{install_ps1}', [ref]$null, [ref]$errs) | Out-Null; "
                f"if ($errs.Count -gt 0) {{ $errs | ForEach-Object {{ Write-Error $_.ToString() }}; exit 1 }}"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=15,
                **runtime.subprocess_hidden_kwargs(),
            )
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
