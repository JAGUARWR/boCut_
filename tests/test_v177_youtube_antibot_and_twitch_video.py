"""Офлайн-тесты v1.7.7: YouTube anti-bot ladder/cookies.txt и защита от audio-only (Twitch)."""
from __future__ import annotations

import io
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import downloader, paths, pipeline, processor, runtime, youtube_auth  # noqa: E402
from core.processor import Segment  # noqa: E402
from studio.server.app import create_app  # noqa: E402
from studio.server.db import StudioDB  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"


class _DummyJobs:
    def __init__(self) -> None:
        self.enqueued: list[str] = []

    def enqueue_project(self, project_id: str) -> None:
        self.enqueued.append(project_id)

    def is_busy(self) -> bool:
        return False

    def get_logs(self, project_id: str) -> list[str]:
        return []


class TestYoutubeAntibotLadder(unittest.TestCase):
    def setUp(self) -> None:
        downloader._clear_youtube_client_cache()

    def tearDown(self) -> None:
        downloader._clear_youtube_client_cache()

    def _run(
        self,
        url: str,
        base_opts: dict,
        runner,
        *,
        cookies_file: Path | None = None,
    ):
        logs: list[str] = []
        with (
            mock.patch.object(downloader, "detect_installed_browsers", return_value=[]),
            mock.patch.object(downloader, "_find_local_cookies_txt", return_value=cookies_file),
            mock.patch.object(downloader, "_persist_working_browser") as persist,
        ):
            res = downloader._run_with_youtube_bypass(
                url, base_opts, runner, logs.append
            )
        return res, logs, persist

    def test_ladder_bot_check_falls_through_android_vr_tv_embedded_mweb(self) -> None:
        for target in (
            ["android_vr"],
            ["tv_embedded", "tv"],
            ["mweb", "ios"],
        ):
            with self.subTest(target=target):
                downloader._clear_youtube_client_cache()
                calls: list[dict] = []

                def runner(opts: dict, target=target, calls=calls):
                    calls.append(dict(opts))
                    clients = downloader._extract_youtube_clients(opts)
                    if clients == target:
                        return f"ok:{','.join(target)}"
                    raise RuntimeError("ERROR: Sign in to confirm you're not a bot")

                res, logs, _ = self._run(
                    f"https://www.youtube.com/watch?v=ladder{len(target)}", {}, runner
                )
                self.assertEqual(res, f"ok:{','.join(target)}")
                seen_clients = [downloader._extract_youtube_clients(o) for o in calls]
                self.assertEqual(seen_clients[0], [])
                self.assertIn(target, seen_clients)
                self.assertTrue(any("YouTube запросил проверку" in m for m in logs))
                # Все профили лестницы до цели идут в заданном порядке.
                expected_order = [
                    [],
                    ["android_vr"],
                    ["tv_embedded", "tv"],
                    ["mweb", "ios"],
                ]
                idx = expected_order.index(target)
                self.assertEqual(seen_clients[: idx + 1], expected_order[: idx + 1])

    def test_cookie_profile1_uses_cookies_and_tv_web(self) -> None:
        calls: list[dict] = []
        cookie_path = "C:/tmp/cookies.txt"

        def runner(opts: dict):
            calls.append(dict(opts))
            if opts.get("cookiefile") == cookie_path and downloader._extract_youtube_clients(opts) == ["tv", "web"]:
                return "ok-cookies"
            raise RuntimeError("ERROR: Sign in to confirm you're not a bot")

        res, logs, _ = self._run(
            "https://www.youtube.com/watch?v=cookie01",
            {"cookiefile": cookie_path},
            runner,
        )
        self.assertEqual(res, "ok-cookies")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1].get("cookiefile"), cookie_path)
        self.assertEqual(downloader._extract_youtube_clients(calls[1]), ["tv", "web"])
        self.assertTrue(any("профиль 1" in m or "cookies + tv,web" in m for m in logs))

    def test_dpapi_locked_cookie_database_does_not_abort_ladder(self) -> None:
        calls: list[dict] = []

        def runner(opts: dict):
            calls.append(dict(opts))
            if opts.get("cookiesfrombrowser"):
                raise RuntimeError("ERROR: Could not copy Chrome cookie database (App-Bound locked)")
            clients = downloader._extract_youtube_clients(opts)
            if not clients:
                raise RuntimeError("ERROR: Sign in to confirm you're not a bot")
            if clients == ["android_vr"]:
                raise RuntimeError("ERROR: Sign in to confirm you're not a bot")
            if clients == ["tv_embedded", "tv"]:
                return "ok-after-dpapi"
            raise RuntimeError("ERROR: Requested format is not available")

        res, logs, _ = self._run(
            "https://www.youtube.com/watch?v=dpapi777",
            {"cookiesfrombrowser": ("chrome",)},
            runner,
        )
        self.assertEqual(res, "ok-after-dpapi")
        self.assertTrue(any("DPAPI" in m or "без куки браузера" in m for m in logs))
        self.assertTrue(any("YouTube запросил проверку" in m for m in logs))
        no_browser = [o for o in calls if not o.get("cookiesfrombrowser")]
        self.assertTrue(no_browser)
        self.assertEqual(downloader._extract_youtube_clients(no_browser[0]), [])

    def test_step5_falls_back_to_local_cookies_txt_when_not_used_in_step1(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cookie_file = tmp / "cookies.txt"
            cookie_file.write_text(
                "# Netscape HTTP Cookie File\n"
                ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tSID\tabcdef123456\n",
                encoding="utf-8",
            )
            calls: list[dict] = []

            def runner(opts: dict):
                calls.append(dict(opts))
                if opts.get("cookiefile") == str(cookie_file) and downloader._extract_youtube_clients(opts) == ["tv", "web"]:
                    return "ok-step5"
                raise RuntimeError("ERROR: Sign in to confirm you're not a bot")

            res, logs, _ = self._run(
                "https://www.youtube.com/watch?v=step5001",
                {},
                runner,
                cookies_file=cookie_file,
            )
            self.assertEqual(res, "ok-step5")
            self.assertEqual(calls[-1].get("cookiefile"), str(cookie_file))
            self.assertEqual(downloader._extract_youtube_clients(calls[-1]), ["tv", "web"])
            self.assertTrue(any("профиль 5" in m or "cookies.txt" in m for m in logs))

    def test_working_client_is_cached_for_same_video_with_ttl(self) -> None:
        url = "https://youtu.be/cache77777"

        def first_runner(opts: dict):
            if downloader._extract_youtube_clients(opts) == ["android_vr"]:
                return "first-ok"
            raise RuntimeError("ERROR: Sign in to confirm you're not a bot")

        res1, _, _ = self._run(url, {}, first_runner)
        self.assertEqual(res1, "first-ok")

        second_calls: list[dict] = []

        def second_runner(opts: dict):
            second_calls.append(dict(opts))
            if downloader._extract_youtube_clients(opts) == ["android_vr"]:
                return "second-ok"
            raise RuntimeError("ERROR: Sign in to confirm you're not a bot")

        res2, logs2, _ = self._run("https://www.youtube.com/watch?v=cache77777", {}, second_runner)
        self.assertEqual(res2, "second-ok")
        self.assertEqual(len(second_calls), 1, "кэшированный клиент должен использоваться с первой попытки")
        self.assertTrue(any("из кэша" in m for m in logs2))

        downloader._clear_youtube_client_cache(url)
        self.assertIsNone(downloader._cached_youtube_clients(url))

    def test_deno_js_runtime_passed_to_ytdlp(self) -> None:
        deno_path = r"C:\boCut\tools\deno.exe"
        with (
            mock.patch.object(runtime, "find_deno", return_value=deno_path),
            mock.patch.object(downloader, "_ensure_ffmpeg_path"),
        ):
            opts = downloader.build_ytdlp_opts()
            args = downloader._build_cli_args(opts)
        idx = args.index("--js-runtimes")
        self.assertEqual(args[idx + 1], f"deno:{deno_path}")


class TestCookiesFileApi(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self._old_env = {
            key: os.environ.get(key)
            for key in (
                "STORAGE_ROOT", "OUTPUT_DIR", "TEMP_DIR", "MIN_FREE_GB",
                "BOCUT_DATA_DIR", "YTDLP_COOKIES_FILE", "YTDLP_COOKIES_BROWSER",
            )
        }
        os.environ["STORAGE_ROOT"] = str(self.root / "storage")
        os.environ["OUTPUT_DIR"] = str(self.root / "output")
        os.environ["TEMP_DIR"] = str(self.root / "temp")
        os.environ["MIN_FREE_GB"] = "0"
        os.environ["BOCUT_DATA_DIR"] = str(self.data_dir)
        os.environ["YTDLP_COOKIES_FILE"] = ""
        os.environ["YTDLP_COOKIES_BROWSER"] = ""
        paths.configure()
        self.db = StudioDB(self.root / "studio.db")
        self.jobs = _DummyJobs()
        app = create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=self.root / "no_dist",
            api_token="tok-v177",
        )
        self.client = TestClient(app, headers={"X-API-Token": "tok-v177"})

    def tearDown(self) -> None:
        self.client.close()
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        paths.configure()
        self._tmp.cleanup()

    def test_upload_validate_delete_cookies_txt_without_logging_secret(self) -> None:
        self.assertFalse(self.client.get("/api/settings").json()["settings"]["cookies_file_exists"])

        bad = self.client.post(
            "/api/settings/cookies-file",
            files={"file": ("cookies.txt", b"<html>not a cookies file</html>", "text/plain")},
        )
        self.assertEqual(bad.status_code, 400, bad.text)
        empty = self.client.post(
            "/api/settings/cookies-file",
            files={"file": ("cookies.txt", b"", "text/plain")},
        )
        self.assertEqual(empty.status_code, 400, empty.text)

        cookie_secret = "cookie_value_that_must_never_be_logged_98765"
        valid = (
            "# Netscape HTTP Cookie File\n"
            f".youtube.com\tTRUE\t/\tTRUE\t1999999999\tSID\t{cookie_secret}\n"
            ".youtube.com\tTRUE\t/\tTRUE\t1999999999\tLOGIN_INFO\tlogin_value_1\n"
        ).encode()

        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        root_logger = logging.getLogger()
        old_level = root_logger.level
        root_logger.addHandler(handler)
        root_logger.setLevel(logging.DEBUG)
        try:
            ok = self.client.post(
                "/api/settings/cookies-file",
                files={"file": ("cookies.txt", valid, "text/plain")},
            )
            self.assertEqual(ok.status_code, 200, ok.text)
            data = ok.json()
            self.assertTrue(data["ok"])
            self.assertTrue(data["cookies_file_exists"])
            self.assertEqual(data["cookies_count"], 2)
            settings = self.client.get("/api/settings").json()["settings"]
            self.assertTrue(settings["cookies_file_exists"])
        finally:
            root_logger.removeHandler(handler)
            root_logger.setLevel(old_level)

        saved = self.data_dir / "cookies.txt"
        self.assertTrue(saved.is_file())
        self.assertIn(cookie_secret, saved.read_text(encoding="utf-8"))
        self.assertNotIn(cookie_secret, buf.getvalue())
        self.assertNotIn("login_value_1", buf.getvalue())
        active = youtube_auth.active_youtube_cookies_file()
        self.assertEqual(active, saved)
        self.assertEqual(downloader.build_ytdlp_opts().get("cookiefile"), str(saved))

        deleted = self.client.delete("/api/settings/cookies-file")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertFalse(deleted.json()["cookies_file_exists"])
        self.assertFalse(saved.exists())
        self.assertFalse(self.client.get("/api/settings").json()["settings"]["cookies_file_exists"])


class TestTwitchVideoGuardAndAudioOnly(unittest.TestCase):
    def test_video_selectors_require_vcodec_none(self) -> None:
        for quality in ("720p", "1080p", "max"):
            fmt = downloader.format_for_quality(quality)
            self.assertIn("vcodec!=none", fmt, quality)
        self.assertIn("vcodec!=none", downloader.VIDEO_ONLY_FORMAT)

    def test_download_sections_passes_hard_video_selector(self) -> None:
        captured: list[dict] = []
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)

            def fake_extract(url, options, log, cancel_event, *args, **kwargs):
                captured.append(dict(options))
                target_dir = Path((options.get("paths") or {}).get("home") or tmp)
                target_dir.mkdir(parents=True, exist_ok=True)
                (target_dir / "section_000.mp4").write_bytes(b"v" * 20000)
                return {}

            with (
                mock.patch.object(downloader, "_extract_with_retries", side_effect=fake_extract),
                mock.patch.object(downloader, "_probe_section_valid", return_value=True),
                mock.patch.object(downloader, "_section_range_py", return_value=(0.0, 10.0)),
            ):
                paths_list = downloader.download_sections(
                    "https://www.twitch.tv/videos/123456",
                    tmp,
                    tmp,
                    [(0.0, 10.0)],
                    max_quality="720p",
                )
            self.assertEqual(len(paths_list), 1)
            self.assertIn("vcodec!=none", captured[0]["format"])
            self.assertIn("height<=720", captured[0]["format"])

            captured.clear()
            with (
                mock.patch.object(downloader, "_extract_with_retries", side_effect=fake_extract),
                mock.patch.object(downloader, "_probe_section_valid", return_value=True),
                mock.patch.object(downloader, "_section_range_py", return_value=(0.0, 10.0)),
            ):
                downloader.download_sections(
                    "https://www.twitch.tv/videos/123456",
                    tmp / "retry",
                    tmp,
                    [(0.0, 10.0)],
                    max_quality="1080p",
                    force_video_selector=True,
                )
            self.assertEqual(captured[0]["format"], downloader.VIDEO_ONLY_FORMAT)
            self.assertIn("vcodec!=none", captured[0]["format"])

    def test_pipeline_retries_once_then_reports_clear_missing_video_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            first = tmp / "first.m4a"
            second = tmp / "second.mp4"
            first.write_bytes(b"audio")
            second.write_bytes(b"video")
            retries: list[int] = []

            with mock.patch.object(
                processor, "has_video_stream", side_effect=[False, True]
            ):
                result = pipeline._ensure_downloaded_video(
                    first,
                    ffprobe="ffprobe",
                    log=lambda _m: None,
                    redownload_once=lambda: (retries.append(1), second)[1],
                )
            self.assertEqual(result, second)
            self.assertEqual(len(retries), 1)

            with mock.patch.object(
                processor, "has_video_stream", side_effect=[False, False]
            ):
                with self.assertRaises(pipeline.VideoStreamMissingError) as ctx:
                    pipeline._ensure_downloaded_video(
                        first,
                        ffprobe="ffprobe",
                        log=lambda _m: None,
                        redownload_once=lambda: second,
                    )
            self.assertIn("не содержит видеодорожки", str(ctx.exception))
            self.assertIn("Twitch", str(ctx.exception))

    def test_real_ffprobe_distinguishes_audio_only_and_video_files(self) -> None:
        ffmpeg = TOOLS / "ffmpeg.exe"
        ffprobe = TOOLS / "ffprobe.exe"
        if not (ffmpeg.is_file() and ffprobe.is_file()):
            self.skipTest("tools/ffmpeg.exe или tools/ffprobe.exe отсутствуют")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            audio = tmp / "only_audio.m4a"
            video = tmp / "with_video.mp4"
            subprocess.run(
                [str(ffmpeg), "-y", "-nostdin", "-v", "error", "-f", "lavfi",
                 "-i", "sine=frequency=440:duration=1", "-c:a", "aac", "-b:a", "64k", str(audio)],
                check=True, capture_output=True, timeout=60,
            )
            subprocess.run(
                [str(ffmpeg), "-y", "-nostdin", "-v", "error", "-f", "lavfi",
                 "-i", "color=c=black:s=160x90:r=30:d=1", "-c:v", "libx264",
                 "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(video)],
                check=True, capture_output=True, timeout=60,
            )
            self.assertFalse(processor.has_video_stream(str(ffprobe), audio))
            self.assertTrue(processor.has_video_stream(str(ffprobe), video))

            out_dir = tmp / "out"
            with self.assertRaises(RuntimeError) as ctx:
                processor.render_clips(
                    str(ffmpeg), audio, [Segment(0.0, 1.0)], out_dir, "center", "libx264"
                )
            msg = str(ctx.exception)
            self.assertIn("Скачанный файл не содержит видеодорожки", msg)
            self.assertIn("Twitch/сайт отдал только аудио", msg)
            self.assertIn("Попробуйте другой формат или перекачайте источник", msg)
            self.assertNotIn("Stream specifier", msg)
            self.assertNotIn("4294967274", msg)


class TestV177UiContracts(unittest.TestCase):
    def test_cookies_ui_and_instructions_present(self) -> None:
        settings = (ROOT / "studio/web/src/components/SettingsView.tsx").read_text(encoding="utf-8")
        clips = (ROOT / "studio/web/src/components/ClipsGrid.tsx").read_text(encoding="utf-8")
        api_ts = (ROOT / "studio/web/src/api.ts").read_text(encoding="utf-8")
        for text in (settings, clips):
            self.assertIn("Подключить cookies.txt (обход YouTube)", text)
            self.assertIn("Get cookies.txt LOCALLY", text)
            self.assertIn("Firefox", text)
            self.assertIn("Chrome/Edge", text)
        self.assertIn("uploadCookiesFile", clips)
        self.assertIn("isYoutubeAuthError", clips)
        self.assertIn("/api/settings/cookies-file", api_ts)
        self.assertIn("deleteCookiesFile", settings)


if __name__ == "__main__":
    unittest.main()
