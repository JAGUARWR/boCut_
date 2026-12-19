"""Юнит-тесты build_ytdlp_opts, выбора формата стоп-кадра и обработки антибота YouTube.

Запуск из корня проекта:
    .venv\\Scripts\\python.exe -m unittest tests.test_ytdlp_opts -v
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import downloader, youtube_auth  # noqa: E402


def _resolve_real_ytdlp_exe() -> Path | None:
    """yt-dlp.exe для сетевого теста: BOCUT_YTDLP_EXE -> packaging/bin -> PATH.

    Никаких абсолютных путей конкретной машины разработчика: раньше тест
    молча пропускался везде, кроме одного компьютера, где путь существовал.
    """
    candidates: list[Path] = []
    env_exe = (os.environ.get("BOCUT_YTDLP_EXE") or "").strip()
    if env_exe:
        candidates.append(Path(env_exe))
    candidates.append(Path(__file__).resolve().parent.parent / "packaging" / "bin" / "yt-dlp.exe")
    for cand in candidates:
        if cand.is_file():
            return cand
    found = shutil.which("yt-dlp")
    return Path(found) if found else None


def _real_twitch_vod_urls() -> list[str]:
    """Кандидаты Twitch VOD для сетевого теста (первый успешный завершает тест).

    Встроены только те VOD, что уже фигурируют в тестах проекта. VOD протухают,
    поэтому список можно расширить/заменить через BOCUT_TEST_TWITCH_VOD_URLS
    (URL через запятую) без правки кода.
    """
    env_urls = (os.environ.get("BOCUT_TEST_TWITCH_VOD_URLS") or "").strip()
    if env_urls:
        return [u.strip() for u in env_urls.split(",") if u.strip()]
    return [
        "https://www.twitch.tv/videos/2950185089",
        "https://www.twitch.tv/videos/2945322772",
    ]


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
        with mock.patch.object(downloader.youtube_auth, "active_youtube_cookies_file", return_value=None):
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

        # find_deno ищет tools/deno.exe и bin/ приложения, а не только PATH:
        # без явного патча тест зависел от того, скачан ли денo на машине.
        with mock.patch.object(downloader.runtime, "find_deno", return_value=None), \
                mock.patch.object(downloader.shutil, "which", side_effect=only_node):
            opts = downloader.build_ytdlp_opts()
        self.assertEqual(opts.get("js_runtimes"), {"node": {}})
        self.assertNotIn("sleep_interval_requests", opts)

        with mock.patch.object(downloader.runtime, "find_deno", return_value="C:/deno/deno.exe"), \
                mock.patch.object(downloader.shutil, "which", return_value="C:/deno/deno.exe"):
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
        self.assertIn("ограничил загрузку", str(ctx.exception))
        self.assertIn("прокси", str(ctx.exception))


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
                if clients == ["android_vr"]:
                    return {
                        "duration": 90,
                        "formats": [{"format_id": "22", "vcodec": "avc1", "height": 720, "protocol": "https", "url": "https://ok/720.mp4"}],
                    }
                raise RuntimeError("Sign in to confirm you're not a bot")

        with mock.patch.dict(sys.modules, {"yt_dlp": types.SimpleNamespace(YoutubeDL=Level1YDL)}), \
                mock.patch.object(downloader, "detect_installed_browsers", return_value=[]), \
                mock.patch.object(downloader, "_find_local_cookies_txt", return_value=None):
            probe = downloader._probe_video_source("https://www.youtube.com/watch?v=abc", lambda _m: None)
        self.assertEqual(probe["url"], "https://ok/720.mp4")
        self.assertTrue(any(
            ((o.get("extractor_args") or {}).get("youtube") or {}).get("player_client") == ["android_vr"]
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
                mock.patch.object(downloader, "_find_local_cookies_txt", return_value=None), \
                mock.patch.object(downloader, "_persist_working_browser") as m_persist:
            probe = downloader._probe_video_source("https://youtu.be/xyz", lambda _m: None)
        self.assertEqual(probe["url"], "https://ff/720.mp4")
        m_persist.assert_called_once_with("firefox")

    def test_cli_args_for_ytdlp_exe_offline(self):
        """Офлайн-проверка CLI-аргументов yt-dlp: не требует ни сети, ни yt-dlp.exe."""
        opts = downloader.build_ytdlp_opts({
            "format": "bv*+ba/b",
            "outtmpl": "C:/tmp/%(id)s.%(ext)s",
            "paths": {"home": "C:/tmp", "temp": "C:/tmp"},
            "merge_output_format": "mp4",
            "concurrent_fragment_downloads": 4,
        })
        args = downloader._build_cli_args(opts)
        self.assertNotIn("--sleep-interval-requests", args)
        self.assertNotIn("--sleep-requests", args)
        self.assertNotIn("--limit-rate", args)
        self.assertIn("--force-ipv4", args)
        self.assertIn("--http-chunk-size", args)
        self.assertIn("10M", args)
        self.assertIn("--continue", args)
        self.assertTrue(opts.get("continuedl"))

        probe_args = downloader._build_cli_args(opts, is_probe=True)
        self.assertNotIn("--sleep-requests", probe_args)
        self.assertNotIn("--sleep-interval-requests", probe_args)

    @unittest.skipUnless(
        os.environ.get("BOCUT_REAL_YTDLP") == "1",
        "сетевой тест: запускается только при BOCUT_REAL_YTDLP=1",
    )
    def test_cli_args_and_real_ytdlp_exe_twitch_vod(self):
        """Реальный yt-dlp.exe против Twitch VOD. Только по запросу (BOCUT_REAL_YTDLP=1).

        VOD у Twitch удаляются/уходят в архив, поэтому:
          - кандидаты перебираются по списку (_real_twitch_vod_urls), его можно
            переопределить через BOCUT_TEST_TWITCH_VOD_URLS (через запятую);
          - если недоступны ВСЕ кандидаты, тест помечается skipped, а не failed.
        Ошибка "no such option" остаётся FAIL: это дефект наших CLI-аргументов,
        а не проблема доступности VOD.
        """
        exe = _resolve_real_ytdlp_exe()
        if exe is None:
            self.skipTest("yt-dlp.exe не найден: packaging/bin, PATH или BOCUT_YTDLP_EXE")

        real_args = downloader._build_cli_args(downloader.build_ytdlp_opts(), clients=None)
        failures: list[str] = []
        for url in _real_twitch_vod_urls():
            try:
                proc = subprocess.run(
                    [str(exe), *real_args, "--simulate", "--skip-download", url],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
                    env=downloader._cli_subprocess_env(),
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                failures.append(f"{url}\n{exc}")
                continue
            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            self.assertNotIn("no such option", combined.lower(), combined)
            if proc.returncode == 0:
                return
            failures.append(f"{url}\n{combined.strip()[-500:]}")

        self.skipTest(
            "Ни один Twitch VOD не доступен (удалён/архив/сеть). "
            "Задайте свежие VOD через BOCUT_TEST_TWITCH_VOD_URLS:\n" + "\n\n".join(failures)
        )

    def test_dpapi_error_retries_without_browser_cookies_and_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_file = tmp_dir / "abc.mp4"
            seen_args: list[list[str]] = []
            logs: list[str] = []

            class FakeProc:
                def __init__(self, args_list):
                    self._args = args_list
                    if "--cookies-from-browser" in args_list:
                        self.stdout = iter([
                            "ERROR: Failed to decrypt with DPAPI. See https://github.com/yt-dlp/yt-dlp/issues/10927 for more info\n",
                            "ERROR: Failed to decrypt with DPAPI. See https://github.com/yt-dlp/yt-dlp/issues/10927 for more info\n",
                        ])
                        self._rc = 1
                    else:
                        out_file.write_bytes(b"mp4data")
                        self.stdout = iter([f"{out_file}\n"])
                        self._rc = 0

                def poll(self):
                    return self._rc

                def wait(self):
                    return self._rc

            def fake_popen(cmd, **kwargs):
                seen_args.append(list(cmd[1:]))
                return FakeProc(cmd[1:])

            with (
                mock.patch.dict(os.environ, {"YTDLP_COOKIES_FILE": "", "YTDLP_COOKIES_BROWSER": "chrome"}, clear=False),
                mock.patch.object(downloader.youtube_auth, "active_youtube_cookies_file", return_value=None),
                mock.patch.object(downloader.runtime, "is_frozen", return_value=True),
                mock.patch.object(downloader, "_require_ytdlp_exe", return_value="C:/bin/yt-dlp.exe"),
                mock.patch.object(downloader.subprocess, "Popen", side_effect=fake_popen),
                # Тест про DPAPI, а не про качество: фиксируем «нормальную» высоту,
                # иначе проверка качества зависит от наличия ffprobe на раннере.
                mock.patch.object(downloader, "_video_height", return_value=1080),
            ):
                res = downloader.download_video(
                    "https://www.youtube.com/watch?v=dpapi123",
                    tmp_dir,
                    tmp_dir,
                    log=logs.append,
                )

            self.assertEqual(res, out_file)
            self.assertEqual(len(seen_args), 2)
            self.assertIn("--cookies-from-browser", seen_args[0])
            self.assertNotIn("--cookies-from-browser", seen_args[1])
            self.assertTrue(any("DPAPI" in m for m in logs))

    def test_dpapi_fallback_hitting_bot_check_raises_russian_login_hint_without_chrome_bypass(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            seen_opts: list[dict] = []

            class BotAfterDpapiYDL:
                def __init__(self, opts):
                    seen_opts.append(opts)

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def extract_info(self, url, download=False):
                    if opts := seen_opts[-1]:
                        if opts.get("cookiesfrombrowser"):
                            raise RuntimeError("ERROR: Could not copy Chrome cookie database")
                    raise RuntimeError("ERROR: Sign in to confirm you're not a bot")

            with (
                mock.patch.dict(sys.modules, {"yt_dlp": types.SimpleNamespace(YoutubeDL=BotAfterDpapiYDL)}),
                mock.patch.dict(os.environ, {"YTDLP_COOKIES_FILE": "", "YTDLP_COOKIES_BROWSER": "edge"}, clear=False),
                mock.patch.object(downloader.youtube_auth, "active_youtube_cookies_file", return_value=None),
                mock.patch.object(downloader.runtime, "is_frozen", return_value=False),
                mock.patch.object(downloader.sys, "platform", "win32"),
                mock.patch.object(downloader, "detect_installed_browsers", return_value=["chrome", "edge", "brave"]),
                mock.patch.object(downloader, "_find_local_cookies_txt", return_value=None),
            ):
                with self.assertRaises(downloader.YouTubeAuthRequiredError) as ctx:
                    downloader.download_video("https://www.youtube.com/watch?v=bot456", tmp_dir, tmp_dir)

            self.assertIn("ограничил загрузку", str(ctx.exception))
            self.assertIn("прокси", str(ctx.exception))
            # Chrome/Edge/Brave не должны подставляться в Level 2 на Windows:
            # initial(edge) -> no_browser -> android_vr -> tv_embedded/tv -> mweb/ios
            self.assertEqual(len(seen_opts), 5)

    def test_dedup_duplicate_error_lines_and_cookie_file_no_browser_flag(self):
        raw_dup = (
            "[youtube] abc: Downloading webpage\n"
            "ERROR: Failed to decrypt with DPAPI.\n"
            "ERROR: Failed to decrypt with DPAPI.\n"
            "WARNING: Something else\n"
            "ERROR: Failed to decrypt with DPAPI.\n"
        )
        cleaned = downloader._clean_ytdlp_error(raw_dup)
        self.assertEqual(cleaned.count("ERROR: Failed to decrypt with DPAPI."), 1)

        with tempfile.TemporaryDirectory() as tmp:
            yt_cookies = Path(tmp) / "youtube_cookies.txt"
            yt_cookies.write_text(
                "# Netscape HTTP Cookie File\n"
                ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tSAPISID\tabcdef12345\n",
                encoding="utf-8",
            )
            with (
                mock.patch.object(downloader.youtube_auth.runtime, "youtube_cookies_path", return_value=yt_cookies),
                mock.patch.dict(os.environ, {"YTDLP_COOKIES_FILE": "", "YTDLP_COOKIES_BROWSER": "chrome"}, clear=False),
            ):
                opts = downloader.build_ytdlp_opts()
                cli_args = downloader._build_cli_args(opts)
            self.assertEqual(opts.get("cookiefile"), str(yt_cookies))
            self.assertNotIn("cookiesfrombrowser", opts)
            self.assertIn("--cookies", cli_args)
            self.assertNotIn("--cookies-from-browser", cli_args)

    def test_speed_flags_quality_presets_and_speed_eta_parser(self):
        opts = downloader.build_ytdlp_opts()
        args = downloader._build_cli_args(opts)
        idx_cf = args.index("--concurrent-fragments")
        self.assertEqual(args[idx_cf + 1], "8")
        idx_ch = args.index("--http-chunk-size")
        self.assertEqual(args[idx_ch + 1], "10M")
        self.assertIn("--force-ipv4", args)
        self.assertNotIn("--sleep-requests", args)
        self.assertNotIn("--limit-rate", args)

        self.assertIn("height<=720", downloader.format_for_quality("720p"))
        self.assertIn("height<=1080", downloader.format_for_quality("1080p"))
        self.assertIn("bestvideo+bestaudio", downloader.format_for_quality("max"))

        m = downloader._CLI_PROGRESS_RE.search("[download]  42.5% of ~  120.50MiB at    4.80MiB/s ETA 00:18")
        self.assertIsNotNone(m)
        assert m is not None
        status_text, pct, bps = downloader._format_cli_progress(m, label="Скачивание:")
        self.assertAlmostEqual(pct, 0.425, places=3)
        self.assertGreater(bps, 4 * 1024 * 1024)
        self.assertIn("4.8 МБ/с", status_text)
        self.assertIn("ETA 00:18", status_text)

        tracker = downloader._LowSpeedTracker(threshold_bps=300 * 1024, min_seconds=20.0)
        self.assertFalse(tracker.update(180 * 1024, now=100.0))
        self.assertFalse(tracker.update(200 * 1024, now=115.0))
        self.assertTrue(tracker.update(190 * 1024, now=121.0))
        # При восстановлении скорости сбрасывается
        self.assertFalse(tracker.update(900 * 1024, now=122.0))
        self.assertFalse(tracker.update(150 * 1024, now=125.0))

    def test_auto_vod_mode_enabled_for_long_videos_over_25_minutes(self):
        from core import pipeline, splitter

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio_file = root / "audio.webm"
            audio_file.write_bytes(b"audio")
            sec_file = root / "section_000.mp4"
            sec_file.write_bytes(b"mp4")

            logs: list[str] = []

            with (
                mock.patch.object(pipeline, "probe_media_metadata", return_value={"duration": 26 * 60 + 15}),
                mock.patch.object(pipeline, "download_video", side_effect=AssertionError("Не должен качать всё видео")),
                mock.patch.object(pipeline, "download_audio", return_value=audio_file) as m_aud,
                mock.patch.object(pipeline, "download_sections", return_value=[sec_file]) as m_sec,
                mock.patch.object(splitter, "probe_duration", return_value=1575.0),
                mock.patch.object(pipeline, "render_clips", return_value=[root / "clip_1.mp4"]),
                mock.patch.object(splitter, "equal_segments", return_value=[splitter.Segment(0.5, 5.0)]),
            ):
                cfg = pipeline.JobConfig(
                    src="https://www.youtube.com/watch?v=longvideo",
                    mode="duration",
                    source_mode="video",
                    auto_vod_minutes=25,
                    max_quality="720p",
                    out_dir=root / "out",
                    ffmpeg="ffmpeg",
                    ffprobe="ffprobe",
                )
                pipeline.run_job(cfg, log=logs.append, work_dir=root / "work")

            m_aud.assert_called_once()
            m_sec.assert_called_once()
            self.assertEqual(m_sec.call_args.kwargs.get("max_quality"), "720p")
            self.assertTrue(any("длиннее 25 мин" in m for m in logs), logs)

    def test_paths_find_ytdlp_prefers_user_data_bin_and_updater_endpoint(self):
        from fastapi.testclient import TestClient
        from core import paths, runtime
        from studio.server.app import create_app
        from studio.server.db import StudioDB
        from studio.server.jobs import JobManager

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            udir = root / "user_data"
            adir = root / "app_dir"
            (udir / "bin").mkdir(parents=True)
            (adir / "bin").mkdir(parents=True)
            exe_name = "yt-dlp.exe" if os.name == "nt" else "yt-dlp"
            u_exe = udir / "bin" / exe_name
            a_exe = adir / "bin" / exe_name
            u_exe.write_bytes(b"user")
            a_exe.write_bytes(b"app")

            with (
                mock.patch.object(runtime, "user_data_dir", return_value=udir),
                mock.patch.object(runtime, "app_dir", return_value=adir),
            ):
                self.assertEqual(paths.find_ytdlp(), str(u_exe))
                u_exe.unlink()
                self.assertEqual(paths.find_ytdlp(), str(a_exe))

            db = StudioDB(root / "studio.db")
            app = create_app(db=db, job_manager=mock.MagicMock(spec=JobManager), web_dist=root / "no_dist")
            client = TestClient(app, headers={"X-API-Token": app.state.api_token})
            with mock.patch.object(downloader, "update_ytdlp_binary", return_value="2026.12.01") as m_upd:
                resp = client.post("/api/tools/update-ytdlp")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json(), {"ok": True, "version": "2026.12.01"})
            m_upd.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
