"""Юнит-тесты build_ytdlp_opts, выбора формата стоп-кадра и обработки антибота YouTube.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_ytdlp_opts -v
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import downloader, youtube_auth  # noqa: E402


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

        with mock.patch.dict(sys.modules, {"yt_dlp": types.SimpleNamespace(YoutubeDL=BotCheckYDL)}), \
                mock.patch.object(downloader, "detect_installed_browsers", return_value=[]):
            with self.assertRaises(downloader.YouTubeAuthRequiredError) as ctx:
                downloader._probe_video_source("https://youtu.be/x", lambda _m: None)
        self.assertEqual(ctx.exception.code, "youtube_auth_required")
        self.assertIn("проверку на бота", str(ctx.exception))


class TestYoutubeBypassAndCookies(unittest.TestCase):
    def test_netscape_cookies_formatting_and_auth_detection(self):
        from yt_dlp.cookies import YoutubeDLCookieJar

        cookies = [
            {
                "name": "LOGIN_INFO",
                "value": "secret_login",
                "domain": ".youtube.com",
                "path": "/",
                "secure": True,
                "httponly": True,
                "expires": 1893456000,
            },
            {
                "name": "SAPISID",
                "value": "sapi_val",
                "domain": ".google.com",
                "path": "/",
                "secure": True,
                "httponly": False,
                "expires": 1893456000,
            },
            {
                "name": "SID",
                "value": "host_sid",
                "domain": "accounts.google.com",
                "path": "/ServiceLogin",
                "secure": False,
                "httponly": True,
                "expires": 0,
            },
            {
                "name": "OTHER",
                "value": "skip_me",
                "domain": ".example.org",
                "path": "/",
                "secure": False,
                "httponly": False,
                "expires": 1893456000,
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "youtube_cookies.txt"
            path, cnt, has_auth = youtube_auth.write_netscape_cookies(cookies, out)
            self.assertTrue(has_auth)
            self.assertEqual(cnt, 3)
            raw = path.read_text(encoding="utf-8")
            self.assertIn("#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1893456000\tLOGIN_INFO\tsecret_login", raw)
            self.assertIn(".google.com\tTRUE\t/\tTRUE\t1893456000\tSAPISID\tsapi_val", raw)
            self.assertIn("#HttpOnly_accounts.google.com\tFALSE\t/ServiceLogin\tFALSE\t0\tSID\thost_sid", raw)
            self.assertNotIn("example.org", raw)

            jar = YoutubeDLCookieJar(str(out))
            jar.load(ignore_discard=True, ignore_expires=True)
            names = {c.name for c in jar}
            self.assertTrue({"LOGIN_INFO", "SAPISID", "SID"}.issubset(names))
            self.assertTrue(youtube_auth.has_youtube_auth_cookies(out))

    def test_3level_bypass_level1_tv_android_vr_succeeds(self):
        attempts = []

        class Level1YDL:
            def __init__(self, opts):
                attempts.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=False):
                clients = ((attempts[-1].get("extractor_args") or {}).get("youtube") or {}).get("player_client")
                if clients == ["tv", "android_vr"]:
                    return {
                        "duration": 90,
                        "formats": [{"format_id": "22", "vcodec": "avc1", "height": 720, "protocol": "https", "url": "https://ok/720.mp4"}],
                    }
                raise RuntimeError("Sign in to confirm you're not a bot")

        with mock.patch.dict(sys.modules, {"yt_dlp": types.SimpleNamespace(YoutubeDL=Level1YDL)}), \
                mock.patch.object(downloader, "detect_installed_browsers", return_value=[]):
            probe = downloader._probe_video_source("https://www.youtube.com/watch?v=abc", lambda _m: None)
        self.assertEqual(probe["url"], "https://ok/720.mp4")
        self.assertTrue(any(
            ((o.get("extractor_args") or {}).get("youtube") or {}).get("player_client") == ["tv", "android_vr"]
            for o in attempts
        ))

    def test_3level_bypass_level2_browser_fallback_persists_browser(self):
        attempts = []

        class Level2YDL:
            def __init__(self, opts):
                attempts.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download=False):
                if attempts[-1].get("cookiesfrombrowser") == ("firefox",):
                    return {
                        "duration": 60,
                        "formats": [{"format_id": "22", "vcodec": "avc1", "height": 720, "protocol": "https", "url": "https://ff/720.mp4"}],
                    }
                raise RuntimeError("Sign in to confirm you're not a bot")

        with mock.patch.dict(sys.modules, {"yt_dlp": types.SimpleNamespace(YoutubeDL=Level2YDL)}), \
                mock.patch.object(downloader, "detect_installed_browsers", return_value=["firefox", "edge"]), \
                mock.patch.object(downloader, "_persist_working_browser") as m_persist:
            probe = downloader._probe_video_source("https://youtu.be/xyz", lambda _m: None)
        self.assertEqual(probe["url"], "https://ff/720.mp4")
        m_persist.assert_called_once_with("firefox")

    def test_cli_args_and_real_ytdlp_exe_twitch_vod(self):
        opts = downloader.build_ytdlp_opts({
            "format": "bv*+ba/b",
            "outtmpl": "C:/tmp/%(id)s.%(ext)s",
            "paths": {"home": "C:/tmp", "temp": "C:/tmp"},
            "merge_output_format": "mp4",
            "concurrent_fragment_downloads": 4,
        })
        args = downloader._build_cli_args(opts)
        self.assertNotIn("--sleep-interval-requests", args)
        self.assertIn("--sleep-requests", args)

        probe_args = downloader._build_cli_args(opts, is_probe=True)
        self.assertNotIn("--sleep-requests", probe_args)
        self.assertNotIn("--sleep-interval-requests", probe_args)

        vendor_ytdlp = Path(r"E:\narezka_data\release_build\vendor\bin\yt-dlp.exe")
        if vendor_ytdlp.is_file():
            with mock.patch("core.runtime.find_deno", return_value=r"E:\narezka_data\release_build\vendor\bin\deno.exe"):
                real_args = downloader._build_cli_args(
                    downloader.build_ytdlp_opts(),
                    clients=None,
                )
            proc = subprocess.run(
                [str(vendor_ytdlp), *real_args, "--simulate", "--skip-download", "https://www.twitch.tv/videos/2945322772"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
                env=downloader._cli_subprocess_env(),
            )
            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            self.assertNotIn("no such option", combined.lower(), combined)
            self.assertEqual(proc.returncode, 0, f"yt-dlp.exe завершился с ошибкой:\n{combined}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
