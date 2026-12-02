"""Тесты подготовки к релизу: .env-обновление, шрифты субтитров, ассеты и чистые импорты."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import pipeline, transcriber  # noqa: E402
from utils import env_file  # noqa: E402
from utils.system_check import PROJECT_ROOT  # noqa: E402


class TestEnvFile(unittest.TestCase):
    def test_update_preserves_comments_and_other_vars(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "# комментарий\n"
                "KEEP_ME=hello\n"
                "DASHSCOPE_API_KEY=\n"
                "TG_BOT_TOKEN=old_tok\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {}, clear=False):
                env_file.update_env_file(
                    {
                        "DASHSCOPE_API_KEY": "sk-test-123",
                        "TG_BOT_TOKEN": "",
                        "STORAGE_ROOT": r"D:\My Clips\data",
                    },
                    env_path=env_path,
                    sync_environ=True,
                )
                self.assertEqual(os.environ.get("DASHSCOPE_API_KEY"), "sk-test-123")
                self.assertNotIn("TG_BOT_TOKEN", os.environ)
                self.assertEqual(os.environ.get("STORAGE_ROOT"), r"D:\My Clips\data")
                os.environ.pop("DASHSCOPE_API_KEY", None)
                os.environ.pop("STORAGE_ROOT", None)

            text = env_path.read_text(encoding="utf-8")
            self.assertIn("# комментарий", text)
            self.assertIn("KEEP_ME=hello", text)
            parsed = env_file.load_env_map(env_path)
            self.assertEqual(parsed["KEEP_ME"], "hello")
            self.assertEqual(parsed["DASHSCOPE_API_KEY"], "sk-test-123")
            self.assertEqual(parsed["TG_BOT_TOKEN"], "")
            self.assertEqual(parsed["STORAGE_ROOT"], r"D:\My Clips\data")

    def test_creates_from_example_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            example = Path(tmp) / ".env.example"
            env_path = Path(tmp) / ".env"
            example.write_text("# заголовок\nDASHSCOPE_MODEL=\n", encoding="utf-8")
            env_file.update_env_file(
                {"DASHSCOPE_MODEL": "qwen3.8-flash"},
                env_path=env_path,
                example_path=example,
                sync_environ=False,
            )
            text = env_path.read_text(encoding="utf-8")
            self.assertIn("# заголовок", text)
            self.assertEqual(env_file.load_env_map(env_path)["DASHSCOPE_MODEL"], "qwen3.8-flash")


class TestSubtitleFontAndAssets(unittest.TestCase):
    def test_custom_font_written_to_ass(self):
        words = [transcriber.Word(0.0, 0.5, "привет"), transcriber.Word(0.6, 1.0, "мир")]
        cues = transcriber.build_karaoke_cues(words, 0.0, 2.0)
        with tempfile.TemporaryDirectory() as tmp:
            plain = transcriber.write_ass(words, 0.0, 2.0, Path(tmp) / "p.ass", font_name="Impact")
            kar = transcriber.write_ass_karaoke(cues, Path(tmp) / "k.ass", font_name="Arial")
            self.assertIn("Style: Shorts,Impact,72,", plain.read_text(encoding="utf-8"))
            self.assertIn("Style: Karaoke,Arial,96,", kar.read_text(encoding="utf-8"))

    def test_job_config_has_sub_font_default(self):
        cfg = pipeline.JobConfig(src="video.mp4")
        self.assertIsNone(cfg.sub_font)

    def test_release_assets_and_env_example_clean(self):
        self.assertTrue((PROJECT_ROOT / "assets" / "banners" / "demo_banner.png").is_file())
        self.assertTrue((PROJECT_ROOT / "assets" / "icon.ico").is_file())
        self.assertFalse((PROJECT_ROOT / "LICENSE").exists())
        self.assertTrue((PROJECT_ROOT / ".gitignore").is_file())
        for bat in ("install.bat", "start_app.bat", "start_bot.bat", "start_studio.bat"):
            self.assertTrue((PROJECT_ROOT / bat).is_file(), bat)
        self.assertFalse((PROJECT_ROOT / "run.bat").exists())

        for line in (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                self.assertEqual(s.split("=", 1)[1], "", f"В .env.example непустое значение: {line}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
