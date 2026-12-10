"""Тесты подготовки к релизу: .env-обновление, шрифты субтитров, ассеты и чистые импорты."""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import pipeline, runtime, transcriber  # noqa: E402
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
        self.assertTrue((PROJECT_ROOT / "LICENSE").exists())
        self.assertIn("GNU GENERAL PUBLIC LICENSE", (PROJECT_ROOT / "LICENSE").read_text(encoding="utf-8"))
        self.assertTrue((PROJECT_ROOT / ".gitignore").is_file())
        for bat in ("install.bat", "start.bat", "start_app.bat", "start_bot.bat", "start_studio.bat"):
            self.assertTrue((PROJECT_ROOT / bat).is_file(), bat)
        self.assertFalse((PROJECT_ROOT / "run.bat").exists())

        for line in (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s and not s.startswith("#") and "=" in s:
                key, val = s.split("=", 1)
                if any(t in key.upper() for t in ("KEY", "TOKEN", "SECRET", "PASSWORD")):
                    self.assertEqual(val, "", f"Секрет в .env.example непустой: {line}")


class TestSubprocessNoConsole(unittest.TestCase):
    def test_subprocess_hidden_kwargs_windows_flags(self):
        with mock.patch.object(runtime.sys, "platform", "win32"):
            kw_norm = runtime.subprocess_hidden_kwargs(below_normal=False)
            self.assertEqual(kw_norm["creationflags"], subprocess.CREATE_NO_WINDOW)
            self.assertEqual(kw_norm["startupinfo"].wShowWindow, subprocess.SW_HIDE)
            self.assertTrue(kw_norm["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW)

            kw_low = runtime.subprocess_hidden_kwargs(below_normal=True)
            expected = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
            self.assertEqual(kw_low["creationflags"], expected)
            self.assertEqual(kw_low["startupinfo"].wShowWindow, subprocess.SW_HIDE)

        with mock.patch.object(runtime.sys, "platform", "linux"):
            self.assertEqual(runtime.subprocess_hidden_kwargs(below_normal=True), {})

    def test_all_subprocess_calls_in_core_studio_utils_hide_console(self):
        scan_dirs = (PROJECT_ROOT / "core", PROJECT_ROOT / "studio", PROJECT_ROOT / "utils")
        violations: list[str] = []
        for folder in scan_dirs:
            for py_path in folder.rglob("*.py"):
                src = py_path.read_text(encoding="utf-8")
                tree = ast.parse(src, filename=str(py_path))
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    func = node.func
                    if not (
                        isinstance(func, ast.Attribute)
                        and isinstance(func.value, ast.Name)
                        and func.value.id == "subprocess"
                        and func.attr in ("run", "Popen", "check_output", "check_call", "call")
                    ):
                        continue
                    # Разрешённые способы: **subprocess_hidden_kwargs(...) или creationflags=...
                    has_hidden_unpack = any(
                        kw.arg is None and "subprocess_hidden_kwargs" in (ast.unparse(kw.value) or "")
                        for kw in node.keywords
                    )
                    has_creationflags = any(kw.arg == "creationflags" for kw in node.keywords)
                    # Допускаем pass-through **opts в run_hidden, где subprocess_hidden_kwargs подмешивается строкой выше
                    has_opts_unpack = py_path.name == "system_check.py" and any(kw.arg is None for kw in node.keywords)
                    # Для POSIX-ветки xdg-open разрешаем явный вызов вне Windows
                    line_txt = src.splitlines()[node.lineno - 1]
                    if "xdg-open" in line_txt:
                        continue
                    if not (has_hidden_unpack or has_creationflags or has_opts_unpack):
                        violations.append(f"{py_path.relative_to(PROJECT_ROOT)}:{node.lineno}: {line_txt.strip()}")

        self.assertEqual(violations, [], f"Найдены вызовы subprocess без скрытия консоли:\n" + "\n".join(violations))

    def test_youtube_login_subprocess_shows_gui_without_console(self):
        from studio import desktop as desktop_mod

        with mock.patch.object(desktop_mod.sys, "platform", "win32"):
            kw = desktop_mod._youtube_login_subprocess_kwargs()
            self.assertEqual(kw["creationflags"], subprocess.CREATE_NO_WINDOW)
            self.assertEqual(kw["startupinfo"].wShowWindow, 1)

        with (
            mock.patch.object(desktop_mod.runtime, "is_frozen", return_value=False),
            mock.patch.object(desktop_mod.runtime, "ensure_user_data_ready"),
            mock.patch.object(desktop_mod.subprocess, "run") as m_run,
        ):
            m_run.return_value = mock.MagicMock(returncode=1, stdout="", stderr="err")
            res = desktop_mod.launch_youtube_login_process()
        cmd = m_run.call_args.args[0]
        self.assertEqual(cmd[1:4], ["-m", "studio.desktop", "--youtube-login"])
        self.assertFalse(res["logged_in"])
        self.assertTrue(res["error"])


class TestWhisperMirrorFallback(unittest.TestCase):
    def test_incomplete_snapshot_ignored_and_hf_mirror_fallback_succeeds(self):
        import types
        from core import paths

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "models_cache"
            snap_incomplete = cache_dir / "models--Systran--faster-whisper-small" / "snapshots" / "rev_incomplete"
            snap_incomplete.mkdir(parents=True)
            # Недокачанный кэш без model.bin
            (snap_incomplete / "config.json").write_text("{}", encoding="utf-8")

            self.assertIsNone(transcriber._find_valid_cached_snapshot("small", cache_dir))

            snap_complete = cache_dir / "models--Systran--faster-whisper-small" / "snapshots" / "rev_ok"
            endpoints_tried: list[str | None] = []

            def mirror_download(repo_id, **kw):
                ep = kw.get("endpoint")
                endpoints_tried.append(ep)
                if ep != transcriber.HF_MIRROR_ENDPOINT:
                    raise TimeoutError("SSL handshake timed out")
                snap_complete.mkdir(parents=True, exist_ok=True)
                (snap_complete / "config.json").write_text("{}", encoding="utf-8")
                (snap_complete / "tokenizer.json").write_text("{}", encoding="utf-8")
                (snap_complete / "model.bin").write_bytes(b"\0" * (transcriber._MIN_MODEL_BIN_BYTES + 1))
                return str(snap_complete)

            def fake_whisper_ctor(size_or_path, **kw):
                self.assertTrue(kw.get("local_files_only", False))
                self.assertEqual(Path(size_or_path), snap_complete)
                return "OK_MODEL"

            fake_const = types.SimpleNamespace(
                ENDPOINT="https://huggingface.co",
                HF_HUB_DOWNLOAD_TIMEOUT=10,
                HF_HUB_ETAG_TIMEOUT=10,
            )
            fake_hf = types.SimpleNamespace(snapshot_download=mirror_download, constants=fake_const)

            with (
                mock.patch.object(paths, "MODELS_CACHE_DIR", cache_dir),
                mock.patch.object(transcriber.network, "resolve_active_proxy", return_value=None),
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.dict(
                    sys.modules,
                    {"huggingface_hub": fake_hf, "huggingface_hub.constants": fake_const},
                ),
            ):
                os.environ.pop("HF_ENDPOINT", None)
                mdl = transcriber._load_whisper_model(fake_whisper_ctor, "small", "cpu", "int8", 4, lambda _m: None)
                self.assertEqual(mdl, "OK_MODEL")
                self.assertEqual(
                    endpoints_tried,
                    [transcriber.HF_PRIMARY_ENDPOINT, transcriber.HF_MIRROR_ENDPOINT],
                )
                os.environ.pop("HF_ENDPOINT", None)

    def test_both_primary_and_mirror_fail_raises_russian_message(self):
        import types
        from core import paths

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "models_cache"
            cache_dir.mkdir(parents=True)

            def always_fail(repo_id, **kw):
                raise TimeoutError("SSL handshake timed out")

            def fake_whisper_fail(size_or_path, **kw):
                raise TimeoutError("_ssl.c: The handshake operation timed out")

            fake_const = types.SimpleNamespace(
                ENDPOINT="https://huggingface.co",
                HF_HUB_DOWNLOAD_TIMEOUT=10,
                HF_HUB_ETAG_TIMEOUT=10,
            )
            fake_hf = types.SimpleNamespace(snapshot_download=always_fail, constants=fake_const)

            with (
                mock.patch.object(paths, "MODELS_CACHE_DIR", cache_dir),
                mock.patch.object(transcriber.network, "resolve_active_proxy", return_value=None),
                mock.patch.dict(os.environ, {}, clear=False),
                mock.patch.dict(
                    sys.modules,
                    {"huggingface_hub": fake_hf, "huggingface_hub.constants": fake_const},
                ),
            ):
                os.environ.pop("HF_ENDPOINT", None)
                with self.assertRaises(transcriber.WhisperDownloadError) as ctx:
                    transcriber._load_whisper_model(fake_whisper_fail, "small", "cpu", "int8", 4, lambda _m: None)
                os.environ.pop("HF_ENDPOINT", None)
            self.assertIn("VPN", str(ctx.exception))
            self.assertIn("Hugging Face", str(ctx.exception))


class TestPackagingAndSubprocessEncoding(unittest.TestCase):
    def test_release_workflow_downloads_and_verifies_deno(self):
        wf = (PROJECT_ROOT / ".github" / "workflows" / "release-win.yml").read_text(encoding="utf-8")
        self.assertIn("deno-x86_64-pc-windows-msvc.zip", wf)
        self.assertIn("packaging/bin/deno.exe", wf)
        self.assertIn("$internal/bin/deno.exe", wf)

    def test_bocut_spec_bundles_bot_and_aiogram(self):
        spec = (PROJECT_ROOT / "packaging" / "bocut.spec").read_text(encoding="utf-8")
        self.assertIn('"bot"', spec)
        self.assertIn('"aiogram"', spec)
        self.assertIn('"deno.exe"', spec)

    def test_subprocess_text_defaults_to_utf8_replace(self):
        from utils import system_check

        with mock.patch("subprocess.run") as m_run:
            m_run.return_value = mock.MagicMock(returncode=0, stdout="", stderr="")
            system_check.run_hidden(["echo", "hi"], capture_output=True, text=True)
        self.assertEqual(m_run.call_args.kwargs.get("encoding"), "utf-8")
        self.assertEqual(m_run.call_args.kwargs.get("errors"), "replace")

        proc = mock.MagicMock()
        proc.poll.return_value = None
        proc.pid = 99999
        with mock.patch.object(runtime.sys, "platform", "win32"), mock.patch("core.runtime.subprocess.run") as m_tk:
            runtime.kill_process_tree(proc)
        self.assertEqual(m_tk.call_args.kwargs.get("errors"), "replace")


if __name__ == "__main__":
    unittest.main(verbosity=2)
