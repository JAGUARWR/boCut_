"""Юнит-тесты build_ytdlp_opts, выбора формата стоп-кадра и обработки антибота YouTube.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_ytdlp_opts -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import downloader  # noqa: E402


class TestBuildYtdlpOpts(unittest.TestCase):
    def test_cookiefile_priority_over_browser(self):
        with tempfile.TemporaryDirectory() as tmp:
            cookie_file = Path(tmp) / "cookies.txt"
            cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {
                "YTDLP_COOKIES_FILE": str(cookie_file),
                "YTDLP_COOKIES_BROWSER": "firefox",
            }):
                opts = downloader.build_ytdlp_opts()
            self.assertEqual(opts.get("cookiefile"), str(cookie_file))
            self.assertNotIn("cookiesfrombrowser", opts)

    def test_cookies_from_browser_when_no_file(self):
        with mock.patch.dict(os.environ, {
            "YTDLP_COOKIES_FILE": "",
            "YTDLP_COOKIES_BROWSER": "firefox",
        }):
            opts = downloader.build_ytdlp_opts()
        self.assertEqual(opts.get("cookiesfrombrowser"), ("firefox",))
        self.assertNotIn("cookiefile", opts)

        with mock.patch.dict(os.environ, {
            "YTDLP_COOKIES_FILE": "",
            "YTDLP_COOKIES_BROWSER": "Выкл",
        }):
            opts_off = downloader.build_ytdlp_opts()
        self.assertNotIn("cookiesfrombrowser", opts_off)

    def test_js_runtimes_node_when_no_deno(self):
        def only_node(name: str):
            return "C:/node/node.exe" if name == "node" else None

        with mock.patch.object(downloader.shutil, "which", side_effect=only_node):
            opts = downloader.build_ytdlp_opts()
        self.assertEqual(opts.get("js_runtimes"), {"node": {}})
        self.assertEqual(opts.get("sleep_interval_requests"), 1)

        with mock.patch.object(downloader.shutil, "which", return_value="C:/deno/deno.exe"):
            opts_deno = downloader.build_ytdlp_opts()
        self.assertNotIn("js_runtimes", opts_deno)


class TestProbeFormatSelection(unittest.TestCase):
    def test_selects_720p_http_video_ignores_storyboard_and_audio(self):
        info = {
            "formats": [
                {"format_id": "sb0", "ext": "mhtml", "protocol": "mhtml",
                 "vcodec": "none", "format_note": "storyboard", "url": "https://sb"},
                {"format_id": "aud", "ext": "m4a", "protocol": "m3u8_native",
                 "vcodec": "none", "acodec": "mp4a", "url": "https://aud"},
                {"format_id": "480", "ext": "mp4", "protocol": "https",
                 "vcodec": "avc1", "height": 480, "url": "https://v480"},
                {"format_id": "720_m3u8", "ext": "mp4", "protocol": "m3u8_native",
                 "vcodec": "avc1", "height": 720, "url": "https://v720m"},
                {"format_id": "720_http", "ext": "mp4", "protocol": "https",
                 "vcodec": "avc1", "height": 720, "url": "https://v720h"},
                {"format_id": "1080", "ext": "mp4", "protocol": "https",
                 "vcodec": "avc1", "height": 1080, "url": "https://v1080"},
            ]
        }
        pick = downloader.select_probe_format(info)
        self.assertIsNotNone(pick)
        self.assertEqual(pick["url"], "https://v720h")

    def test_probe_source_extract_without_hard_format_and_bot_error(self):
        seen_opts = []

        class FakeYDL:
            def __init__(self, opts):
                seen_opts.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=False):
                return {
                    "duration": 125,
                    "thumbnail": "https://img/thumb.jpg",
                    "formats": [
                        {"format_id": "22", "ext": "mp4", "protocol": "https",
                         "vcodec": "avc1", "height": 720, "url": "https://video/720.mp4"}
                    ],
                }

        fake_mod = types.SimpleNamespace(YoutubeDL=FakeYDL)
        with mock.patch.dict(sys.modules, {"yt_dlp": fake_mod}):
            probe = downloader._probe_video_source("https://youtu.be/test", lambda _m: None)
        self.assertEqual(probe["url"], "https://video/720.mp4")
        self.assertEqual(probe["duration"], 125.0)
        self.assertNotIn("format", seen_opts[0])
        self.assertTrue(seen_opts[0].get("ignore_no_formats_error"))

        class BotCheckYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=False):
                raise RuntimeError("ERROR: [youtube] x: Sign in to confirm you're not a bot.")

        with mock.patch.dict(sys.modules, {"yt_dlp": types.SimpleNamespace(YoutubeDL=BotCheckYDL)}):
            with self.assertRaises(downloader.YouTubeBotCheckError) as ctx:
                downloader._probe_video_source("https://youtu.be/x", lambda _m: None)
        self.assertIn("cookies.txt", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
