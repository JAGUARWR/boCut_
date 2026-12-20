"""Офлайн-тесты v1.7.9: кэш 16:9, баннеры в горизонтальной нарезке, VK Video и Kick."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from core import downloader, horizontal_cutter as cutter
from core import paths, runtime
from studio.server import media_loader
from studio.server.app import create_app
from studio.server.db import StudioDB

PROBE = {
    "streams": [
        {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p",
         "width": 1920, "height": 1080},
        {"codec_type": "audio", "codec_name": "aac"},
    ],
    "format": {"duration": "2.0", "format_name": "mov,mp4,m4a,3gp,3g2,mj2"},
}
URL = "https://www.twitch.tv/videos/7770001?utm_source=test&t=12"


class TestHorizontalPersistentCache(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.projects = self.root / "projects"
        self.cache_dir = self.root / "horizontal_cache"
        self.enterContext(patch.object(paths, "projects_root_dir", return_value=self.projects))
        self.enterContext(patch.object(paths, "horizontal_cache_dir", return_value=self.cache_dir))
        self.enterContext(patch.object(cutter.Operation, "probe", return_value=json.loads(json.dumps(PROBE))))
        self.enterContext(patch.object(cutter, "_ffmpeg", return_value="ffmpeg"))
        self.download = self.enterContext(patch.object(cutter.downloader, "download_video"))
        self.download.side_effect = self._fake_download
        self.download_calls = 0
        self._start_app()

    def _fake_download(self, url, work, binary, **kwargs):
        self.download_calls += 1
        dest = Path(work) / "vod.mp4"
        dest.write_bytes(b"V" * 24000)
        return dest

    def _start_app(self):
        self.app = create_app(
            db=StudioDB(self.root / "studio.db"),
            job_manager=Mock(is_busy=lambda: False),
            web_dist=self.root, api_token="cache-test",
        )
        self.manager = self.app.state.horizontal
        self.client = TestClient(self.app, headers={"X-API-Token": "cache-test"})

    def _shutdown(self):
        self.client.close()
        self.app.state.shutdown_services()

    def tearDown(self) -> None:
        try:
            self.client.close()
        except Exception:
            pass
        try:
            self.manager.shutdown()
        except Exception:
            pass

    def _wait(self, client, job_id, status="done"):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            state = client.get(f"/api/horizontal/jobs/{job_id}").json()
            job = state.get("job") or {}
            if job.get("status") not in ("running", "cancelling"):
                self.assertEqual(job.get("status"), status, state)
                return state
            time.sleep(0.02)
        self.fail("horizontal job timeout")

    def _entry(self, cache_id):
        index = self.cache_dir / "cache_index.json"
        self.assertTrue(index.is_file())
        data = json.loads(index.read_text(encoding="utf-8"))
        return next(item for item in data if item["cache_id"] == cache_id)

    def test_cache_persists_reopens_instantly_draft_select_and_delete_conflict(self):
        started = self.client.post("/api/horizontal/source", json={"source": URL})
        self.assertEqual(started.status_code, 202, started.text)
        state = self._wait(self.client, started.json()["job"]["job_id"])
        source = state["source"]
        self.assertFalse(source["cached"])
        self.assertTrue(source["cache_id"])
        self.assertEqual(self.download_calls, 1)

        entry = self._entry(source["cache_id"])
        for key in (
            "cache_key", "source_url", "title", "video_path", "preview_path", "duration",
            "has_audio", "video_copy_ok", "size_bytes", "created_at", "last_used_at", "segments",
        ):
            self.assertIn(key, entry)
        self.assertNotIn("utm_source", entry["cache_key"])
        self.assertTrue(Path(entry["video_path"]).is_file())
        self.assertTrue(Path(entry["preview_path"]).is_file())
        self.assertEqual(entry["size_bytes"], 24000)
        self.assertEqual(entry["duration"], 2.0)
        self.assertTrue(entry["has_audio"])

        draft = {"segments": [
            {"start": 0.1, "end": 0.6, "title": "Первый"},
            {"start": 0.8, "end": 1.5, "title": "Второй"},
        ]}
        saved = self.client.post(f"/api/horizontal/cache/{source['cache_id']}/draft", json=draft)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["segments"], draft["segments"])
        self.assertEqual(self._entry(source["cache_id"])["segments"], draft["segments"])

        listed = self.client.get("/api/horizontal/cache")
        self.assertEqual(listed.status_code, 200, listed.text)
        items = listed.json()["cache"]
        self.assertEqual(listed.json()["items"], items)
        item = next(x for x in items if x["cache_id"] == source["cache_id"])
        self.assertEqual(item["segments_count"], 2)
        self.assertEqual(item["size_bytes"], 24000)
        self.assertTrue(item["video_exists"])

        cached_video = Path(entry["video_path"])
        self._shutdown()
        self.assertTrue(cached_video.is_file(), "кэш не должен удаляться при shutdown")
        self.assertFalse(list(self.root.rglob("*.part")))
        stale_part = self.cache_dir / "interrupted.part"
        stale_tmp = self.cache_dir / "entries" / "left.tmp"
        stale_tmp.parent.mkdir(parents=True, exist_ok=True)
        stale_part.write_bytes(b"incomplete")
        stale_tmp.write_bytes(b"temp")

        # Второй запуск приложения: моментальное открытие по нормализованному URL без yt-dlp.
        self.download.side_effect = AssertionError("yt-dlp не должен вызываться для кэша")
        self._start_app()
        reopened = self.client.post("/api/horizontal/source", json={"source": "https://www.twitch.tv/videos/7770001"})
        self.assertFalse(stale_part.exists())
        self.assertFalse(stale_tmp.exists())
        self.assertTrue(cached_video.is_file())
        self.assertEqual(reopened.status_code, 202, reopened.text)
        body = reopened.json()
        self.assertEqual(body["job"]["status"], "done")
        self.assertEqual(body["source"]["id"], self.manager.status()["source"]["id"])
        self.assertTrue(body["source"]["cached"])
        self.assertTrue(body["cached"])
        self.assertEqual(body["segments"], draft["segments"])
        self.assertEqual(self.download_calls, 1)
        self.assertEqual(self.client.get(body["source"]["url"]).content, b"V" * 24000)

        # Открытие локального файла меняет источник; select из кэша возвращает сохранённые отрезки.
        local = self.root / "local.mp4"
        local.write_bytes(b"L" * 100)
        local_job = self.client.post("/api/horizontal/source", json={"source": str(local)}).json()["job"]["job_id"]
        self._wait(self.client, local_job)
        selected = self.client.post(f"/api/horizontal/cache/{source['cache_id']}/select")
        self.assertEqual(selected.status_code, 200, selected.text)
        self.assertTrue(selected.json()["source"]["cached"])
        self.assertEqual(selected.json()["segments"], draft["segments"])

        # Активный экспорт занятого кэша блокирует удаление (409), затем удаление проходит.
        import threading
        entered = threading.Event()

        def blocking_export(operation, src, segments, work, **kwargs):
            entered.set()
            operation.cancelled.wait(5)
            return []

        with patch.object(cutter.Operation, "export", blocking_export):
            exported = self.client.post("/api/horizontal/export", json={
                "source_id": selected.json()["source"]["id"],
                "segments": draft["segments"], "merge": False,
            })
            self.assertEqual(exported.status_code, 202, exported.text)
            export_id = exported.json()["job"]["job_id"]
            for _ in range(100):
                if entered.is_set():
                    break
                time.sleep(0.02)
            self.assertTrue(entered.is_set())
            conflict = self.client.delete(f"/api/horizontal/cache/{source['cache_id']}")
            self.assertEqual(conflict.status_code, 409, conflict.text)
            self.client.post(f"/api/horizontal/jobs/{export_id}/cancel")
            self._wait(self.client, export_id, "cancelled")
        missing = self.client.post("/api/horizontal/cache/bad-id/select")
        self.assertEqual(missing.status_code, 404)

        deleted = self.client.delete(f"/api/horizontal/cache/{source['cache_id']}")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertFalse(cached_video.exists())
        self.assertEqual(self.client.get("/api/horizontal/cache").json()["cache"], [])

    def test_force_redownload_bypasses_cache_and_preserves_draft(self):
        first = self.client.post("/api/horizontal/source", json={"source": URL})
        state = self._wait(self.client, first.json()["job"]["job_id"])
        cid = state["source"]["cache_id"]
        segs = [{"start": 0.2, "end": 0.9, "title": "Черновик"}]
        self.assertEqual(self.client.post(f"/api/horizontal/cache/{cid}/draft", json={"segments": segs}).status_code, 200)

        again = self.client.post("/api/horizontal/source", json={"source": URL, "force_redownload": True})
        self.assertEqual(again.status_code, 202, again.text)
        redownload_state = self._wait(self.client, again.json()["job"]["job_id"])
        self.assertEqual(self.download_calls, 2)
        self.assertEqual(redownload_state["segments"], segs)
        self.assertEqual(self._entry(cid)["segments"], segs)

    def test_vk_kick_urls_normalized_and_cached(self):
        started = self.client.post(
            "/api/horizontal/source",
            json={"source": "https://m.vk.com/video-123_456?t=5"},
        )
        self.assertEqual(started.status_code, 202, started.text)
        state = self._wait(self.client, started.json()["job"]["job_id"])
        vk_entry = self._entry(state["source"]["cache_id"])
        self.assertEqual(vk_entry["cache_key"], "https://vk.com/video-123_456")
        self.assertEqual(self.download.call_args_list[0].args[0], "https://vk.com/video-123_456")

        # Другой вариант той же VK-ссылки (z=...) открывается из кэша без повторного yt-dlp.
        again = self.client.post(
            "/api/horizontal/source",
            json={"source": "https://vk.com/video?z=video-123_456"},
        )
        self.assertEqual(again.status_code, 202, again.text)
        self.assertTrue(again.json()["source"]["cached"])
        self.assertEqual(self.download_calls, 1)

        kick_uuid = "abcdef12-1234-5678-9abc-def012345678"
        kick = self.client.post(
            "/api/horizontal/source",
            json={"source": f"https://kick.com/Channel/videos/{kick_uuid.upper()}?utm_source=x"},
        )
        self.assertEqual(kick.status_code, 202, kick.text)
        kick_state = self._wait(self.client, kick.json()["job"]["job_id"])
        kick_entry = self._entry(kick_state["source"]["cache_id"])
        self.assertEqual(
            kick_entry["cache_key"],
            f"https://kick.com/channel/videos/{kick_uuid}",
        )
        self.assertEqual(self.download_calls, 2)

        invalid = self.client.post("/api/horizontal/source", json={"source": "https://vk.com/feed"})
        self.assertEqual(invalid.status_code, 400, invalid.text)
        invalid_kick = self.client.post(
            "/api/horizontal/source", json={"source": "https://kick.com/channel/videos/not-a-uuid"}
        )
        self.assertEqual(invalid_kick.status_code, 400, invalid_kick.text)


def _ffprobe_json(path: Path) -> dict:
    proc = subprocess.run(
        [
            runtime.find_ffprobe(), "-v", "error", "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height", "-of", "json", str(path),
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr)
    return json.loads(proc.stdout)


def _run_ffmpeg(args: list[str]) -> None:
    proc = subprocess.run(
        [runtime.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr)


class TestHorizontalBanners(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not runtime.find_ffmpeg() or not runtime.find_ffprobe():
            raise unittest.SkipTest("FFmpeg/FFprobe не найдены")
        cls._temp = tempfile.TemporaryDirectory()
        cls.assets = Path(cls._temp.name).resolve()
        cls.base_av = cls.assets / "base_av.mp4"
        cls.base_silent = cls.assets / "base_silent.mp4"
        cls.banner_mp4 = cls.assets / "banner_green.mp4"
        cls.banner_png = cls.assets / "banner_green.png"
        _run_ffmpeg([
            "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=2",
            "-f", "lavfi", "-i", "sine=f=440:r=48000:d=2",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(cls.base_av),
        ])
        _run_ffmpeg([
            "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=2",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-an",
            str(cls.base_silent),
        ])
        _run_ffmpeg([
            "-f", "lavfi", "-i", "color=c=0x00ff00:s=640x360:d=1:r=30",
            "-f", "lavfi", "-i", "sine=f=880:r=48000:d=1",
            "-vf", "drawbox=x=160:y=90:w=320:h=180:color=red:t=fill",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(cls.banner_mp4),
        ])
        _run_ffmpeg([
            "-f", "lavfi", "-i", "color=c=0x00ff00:s=640x360:d=0.1",
            "-vf", "drawbox=x=160:y=90:w=320:h=180:color=red:t=fill",
            "-frames:v", "1", str(cls.banner_png),
        ])

    @classmethod
    def tearDownClass(cls) -> None:
        cls._temp.cleanup()

    def test_real_ffmpeg_banner_overlay_chromakey_audio_and_no_audio(self) -> None:
        exe = runtime.find_ffmpeg()
        ffprobe = runtime.find_ffprobe()
        spec = cutter.BannerSpec(
            path=self.banner_mp4, mode="overlay", timing="middle", duration_sec=1.0,
            scale=0.35, position="bottom_right", chromakey=True, audio=True,
        )
        banner_duration, banner_has_audio = cutter.resolve_banner_runtime(spec, ffprobe)
        self.assertEqual(banner_duration, 1.0)
        self.assertTrue(banner_has_audio)
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            # 1) Обычное видео + chromakey + звук баннера.
            out1 = work / "overlay_chroma_audio.mp4"
            cmd = cutter.banner_command(
                exe, self.base_av, out1, spec, 2.0, has_audio=True,
                banner_duration=banner_duration, banner_has_audio=banner_has_audio,
            )
            cmd_text = " ".join(cmd)
            self.assertIn("colorkey=", cmd_text)
            self.assertIn("overlay=", cmd_text)
            cutter.Operation().encode(cmd, 2.0, lambda _p: None)
            info1 = _ffprobe_json(out1)
            self.assertAlmostEqual(float(info1["format"]["duration"]), 2.0, delta=0.25)
            video1 = next(s for s in info1["streams"] if s["codec_type"] == "video")
            self.assertEqual((video1["width"], video1["height"]), (1920, 1080))
            self.assertTrue(any(s["codec_type"] == "audio" for s in info1["streams"]))

            # 2) Немое видео + звук баннера: основная дорожка создаётся через anullsrc.
            out2 = work / "overlay_silent_with_audio.mp4"
            cmd2 = cutter.banner_command(
                exe, self.base_silent, out2, spec, 2.0, has_audio=False,
                banner_duration=banner_duration, banner_has_audio=banner_has_audio,
            )
            self.assertIn("anullsrc", " ".join(cmd2))
            cutter.Operation().encode(cmd2, 2.0, lambda _p: None)
            info2 = _ffprobe_json(out2)
            self.assertAlmostEqual(float(info2["format"]["duration"]), 2.0, delta=0.25)
            self.assertTrue(any(s["codec_type"] == "audio" for s in info2["streams"]))

            # 3) Немое видео + PNG-баннер без звука: на выходе только видеодорожка.
            silent_spec = cutter.BannerSpec(
                path=self.banner_png, mode="overlay", timing="start", duration_sec=1.0,
                scale=0.4, position="top", chromakey=True, audio=False,
            )
            out3 = work / "overlay_silent_no_audio.mp4"
            cmd3 = cutter.banner_command(
                exe, self.base_silent, out3, silent_spec, 2.0, has_audio=False,
                banner_duration=1.0, banner_has_audio=False,
            )
            cutter.Operation().encode(cmd3, 2.0, lambda _p: None)
            info3 = _ffprobe_json(out3)
            self.assertAlmostEqual(float(info3["format"]["duration"]), 2.0, delta=0.25)
            self.assertFalse(any(s["codec_type"] == "audio" for s in info3["streams"]))
            video3 = next(s for s in info3["streams"] if s["codec_type"] == "video")
            self.assertEqual((video3["width"], video3["height"]), (1920, 1080))

    def test_real_ffmpeg_midroll_pause_merged_banner_via_api_forces_exact(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            projects = root / "projects"
            banners = root / "banners"
            banners.mkdir()
            shutil.copy2(self.banner_mp4, banners / "banner.mp4")
            self.enterContext(patch.object(paths, "projects_root_dir", return_value=projects))
            self.enterContext(patch.object(paths, "horizontal_cache_dir", return_value=root / "horizontal_cache"))
            self.enterContext(patch.object(paths, "banner_search_dirs", return_value=[banners]))
            app = create_app(
                db=StudioDB(root / "studio.db"),
                job_manager=Mock(is_busy=lambda: False),
                web_dist=root, api_token="banner-test",
            )
            manager = app.state.horizontal
            client = TestClient(app, headers={"X-API-Token": "banner-test"})
            try:
                started = client.post("/api/horizontal/source", json={"source": str(self.base_av)})
                self.assertEqual(started.status_code, 202, started.text)
                source_state = self._wait_job(client, started.json()["job"]["job_id"])
                self.assertIsNotNone(source_state["source"])
                source_id = source_state["source"]["id"]

                # stream_copy=True намеренно: при баннере сервер обязан включить точный рендер.
                exported = client.post("/api/horizontal/export", json={
                    "source_id": source_id,
                    "segments": [{"start": 0.0, "end": 2.0, "title": "Баннер"}],
                    "merge": True, "stream_copy": True,
                    "banner_file": "banner.mp4", "banner_mode": "midroll_pause",
                    "banner_timing": "middle", "banner_duration_sec": 1.0,
                    "banner_scale": 0.35, "banner_position": "bottom",
                    "banner_chromakey": False, "banner_audio": True,
                })
                self.assertEqual(exported.status_code, 202, exported.text)
                finished = self._wait_job(client, exported.json()["job"]["job_id"], timeout=90)
                job = finished["job"]
                self.assertEqual(job["files"], ["Монтаж 16-9.mp4"], finished)
                folder = Path(job["folder"])
                movie = folder / "Монтаж 16-9.mp4"
                self.assertTrue(movie.is_file(), movie)
                info = _ffprobe_json(movie)
                # 2 с исходника + 1 с пауза-баннера = 3 с; баннер вставлен один раз.
                self.assertAlmostEqual(float(info["format"]["duration"]), 3.0, delta=0.3)
                video = next(s for s in info["streams"] if s["codec_type"] == "video")
                self.assertEqual((video["width"], video["height"]), (1920, 1080))
                self.assertTrue(any(s["codec_type"] == "audio" for s in info["streams"]))

                # Path traversal и несуществующий баннер отклоняются до запуска рендера.
                bad = client.post("/api/horizontal/export", json={
                    "source_id": source_id,
                    "segments": [{"start": 0.0, "end": 2.0, "title": "x"}],
                    "banner_file": "../banner.mp4",
                })
                self.assertEqual(bad.status_code, 400, bad.text)
            finally:
                client.close()
                manager.shutdown()

    def test_real_ffmpeg_censor_beep_merge_with_banner_stays_synced(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            work = Path(td).resolve()
            op = cutter.Operation()
            source = op.prepare(self.base_av, work, lambda _stage, _pct: None)
            banner = cutter.BannerSpec(
                path=self.banner_mp4, mode="midroll_pause", timing="middle",
                duration_sec=1.0, scale=0.35, position="bottom", audio=False,
            )
            with patch.object(op, "_analyze", return_value=[[(0.5, 0.9)]]):
                files = op.export(
                    source, [cutter.Segment(0.0, 2.0, "Цензура")], work,
                    merge=True, copy=False, update=lambda _stage, _pct: None,
                    censor_profanity=True, censor_mode="beep", banner=banner,
                )
            self.assertEqual(files, ["Монтаж 16-9.mp4"])
            movie = work / "output" / files[0]
            self.assertTrue(movie.is_file())
            info = _ffprobe_json(movie)
            self.assertAlmostEqual(float(info["format"]["duration"]), 3.0, delta=0.3)
            self.assertTrue(any(s["codec_type"] == "audio" for s in info["streams"]))
            video = next(s for s in info["streams"] if s["codec_type"] == "video")
            self.assertEqual((video["width"], video["height"]), (1920, 1080))
            self.assertEqual(op.censored_count, 1)

    def _wait_job(self, client: TestClient, job_id: str, timeout: float = 45.0) -> dict:
        deadline = time.monotonic() + timeout
        last: dict = {}
        while time.monotonic() < deadline:
            last = client.get(f"/api/horizontal/jobs/{job_id}").json()
            job = last.get("job") or {}
            if job.get("status") not in ("running", "cancelling"):
                self.assertEqual(job.get("status"), "done", last)
                return last
            time.sleep(0.05)
        self.fail(f"horizontal job timeout: {last}")


class TestVkKickUrlsAndDownloader(unittest.TestCase):
    def test_vk_url_normalization_matrix(self) -> None:
        expected = "https://vk.com/video-123_456"
        for raw in (
            "https://vk.com/video-123_456",
            "https://vk.com/video-123_456?t=12",
            "https://m.vk.com/video-123_456",
            "https://vk.ru/video-123_456",
            "https://vkvideo.ru/video-123_456?list=abc",
            "https://www.vkvideo.ru/video-123_456/",
            "https://vk.com/feed?z=video-123_456%2Fabcdef",
            "https://vk.com/wall-10_20?z=video-123_456",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(downloader.normalize_vk_url(raw), expected)
                self.assertEqual(downloader.normalize_platform_url(raw), expected)
                self.assertEqual(cutter.validate_source(raw), expected)
                self.assertEqual(cutter.normalize_source_url(raw), expected)
                self.assertEqual(media_loader.validate_media_url(raw), expected)
        self.assertEqual(downloader.normalize_vk_url("https://vk.com/video123_456"), "https://vk.com/video123_456")
        self.assertEqual(downloader.normalize_vk_url("https://vk.com/clip-123_456"), "https://vk.com/clip-123_456")
        self.assertEqual(
            downloader.normalize_vk_url("https://vkvideo.ru/clip123_456?from=feed"),
            "https://vk.com/clip123_456",
        )
        for bad in ("https://vk.com/feed", "https://vk.com/video", "https://vk.com/video-123"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                downloader.normalize_platform_url(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                media_loader.validate_media_url(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cutter.validate_source(bad)

    def test_kick_url_normalization_matrix(self) -> None:
        uid = "abcdef12-1234-5678-9abc-def012345678"
        self.assertEqual(
            downloader.normalize_kick_url(f"https://kick.com/Streamer/videos/{uid.upper()}?foo=1"),
            f"https://kick.com/streamer/videos/{uid}",
        )
        self.assertEqual(
            downloader.normalize_kick_url("https://kick.com/Streamer/clips/clip_ABC123/?x=1"),
            "https://kick.com/streamer/clips/clip_ABC123",
        )
        self.assertEqual(
            downloader.normalize_kick_url("https://kick.com/Streamer/?clip=clip_XYZ"),
            "https://kick.com/streamer/clips/clip_XYZ",
        )
        self.assertEqual(
            downloader.normalize_kick_url("https://www.kick.com/Streamer"),
            "https://kick.com/streamer",
        )
        for raw in (
            f"https://kick.com/Streamer/videos/{uid}",
            "https://kick.com/Streamer/clips/clip_ABC123",
            "https://kick.com/Streamer",
        ):
            with self.subTest(raw=raw):
                normalized = downloader.normalize_platform_url(raw)
                self.assertEqual(cutter.validate_source(raw), normalized)
                self.assertEqual(cutter.normalize_source_url(raw), normalized)
                self.assertEqual(media_loader.validate_media_url(raw), normalized)
        for bad in (
            "https://kick.com/Streamer/videos/not-a-uuid",
            "https://kick.com/Streamer/clips/not-clip",
            "https://kick.com/",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                downloader.normalize_platform_url(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cutter.validate_source(bad)
        self.assertEqual(
            downloader.normalize_platform_url("https://example.com/video.mp4?x=1"),
            "https://example.com/video.mp4?x=1",
        )

    def test_vk_video_format_requires_vcodec_filter_for_all_qualities(self) -> None:
        for quality in ("max", "1080p", "720p"):
            fmt = downloader.vk_format_for_quality(quality)
            self.assertIn("vcodec!=none", fmt, quality)
            for alt in fmt.split("/"):
                self.assertNotIn("bestvideo+bestaudio", alt, quality)
                if alt.startswith(("bestvideo", "best[")) and "+" not in alt.split("[")[0]:
                    # Каждый видео-вариант явно отсекает аудио-only потоки.
                    self.assertIn("[vcodec!=none]", alt, (quality, alt))
        self.assertEqual(downloader.format_for_source("https://www.youtube.com/watch?v=x", "max"),
                         downloader.format_for_quality("max"))
        self.assertIn("[vcodec!=none]", downloader.format_for_source("https://vk.com/video-1_2", "720p"))
        self.assertIn("height<=720", downloader.format_for_source("https://vk.com/video-1_2", "720p"))
        cli = downloader._build_cli_args({"impersonate": "chrome"})
        self.assertIn("--impersonate", cli)
        self.assertEqual(cli[cli.index("--impersonate") + 1], "chrome")
        self.assertNotIn("--impersonate", downloader._build_cli_args({}))

    def test_vk_download_video_audio_sections_and_metadata_use_cookies_and_canonical_url(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            cookie = tmp / "cookies.txt"
            cookie.write_text(
                "# Netscape HTTP Cookie File\n.vk.com\tTRUE\t/\tFALSE\t0\tvk_session\ttest\n",
                encoding="utf-8",
            )
            env = {"YTDLP_COOKIES_FILE": str(cookie)}
            vk_raw = "https://m.vk.com/video-123_456?t=7"
            vk = "https://vk.com/video-123_456"
            with patch.dict(os.environ, env):
                captured: list[dict] = []

                def fake_bypass(url, options, runner, log, *, cancel_event=None):
                    captured.append({"url": url, "options": dict(options)})
                    out = Path(options["paths"]["home"]) / "video.mp4"
                    out.write_bytes(b"V" * 2048)
                    return out

                with patch.object(downloader, "_run_with_youtube_bypass", side_effect=fake_bypass):
                    video = downloader.download_video(vk_raw, tmp / "video", tmp / "ffbin", use_cache=False)
                self.assertEqual(video.name, "video.mp4")
                self.assertEqual(captured[0]["url"], vk)
                self.assertEqual(captured[0]["options"].get("cookiefile"), str(cookie))
                self.assertIn("[vcodec!=none]", captured[0]["options"]["format"])

                # download_audio: URL нормализуется, cookies передаются, аудио-формат сохраняется.
                audio_seen: dict = {}

                def fake_extract(url, options, log, cancel_event, *args, **kwargs):
                    audio_seen["url"] = url
                    audio_seen["options"] = dict(options)
                    target = Path((options.get("paths") or {}).get("home") or tmp)
                    target.mkdir(parents=True, exist_ok=True)
                    (target / "audio.m4a").write_bytes(b"A" * 2048)
                    return {}

                with patch.object(downloader, "_extract_with_retries", side_effect=fake_extract):
                    audio_dir = tmp / "audio"
                    audio_dir.mkdir()
                    audio = downloader.download_audio(vk_raw, audio_dir, tmp / "ffbin")
                self.assertEqual(audio.name, "audio.m4a")
                self.assertEqual(audio_seen["url"], vk)
                self.assertEqual(audio_seen["options"].get("cookiefile"), str(cookie))
                self.assertIn("bestaudio", audio_seen["options"]["format"])

                # download_sections: жёсткий видео-селектор VK и канонический URL.
                sections_seen: dict = {}

                def fake_sections_extract(url, options, log, cancel_event, *args, **kwargs):
                    sections_seen["url"] = url
                    sections_seen["options"] = dict(options)
                    target = Path((options.get("paths") or {}).get("home") or tmp)
                    target.mkdir(parents=True, exist_ok=True)
                    (target / "section_000.mp4").write_bytes(b"S" * 24000)
                    return {}

                with (
                    patch.object(downloader, "_extract_with_retries", side_effect=fake_sections_extract),
                    patch.object(downloader, "_probe_section_valid", return_value=True),
                ):
                    sections = downloader.download_sections(
                        vk_raw, tmp / "sections", tmp / "ffbin", [(0.0, 2.0)], max_quality="720p"
                    )
                self.assertEqual(len(sections), 1)
                self.assertEqual(sections_seen["url"], vk)
                self.assertEqual(sections_seen["options"].get("cookiefile"), str(cookie))
                fmt = sections_seen["options"]["format"]
                self.assertIn("vcodec!=none", fmt)
                self.assertIn("height<=720", fmt)

                # probe_media_metadata: нормализация и cookies без скачивания.
                meta_seen: dict = {}
                downloader._probe_meta_cache.clear()

                def fake_meta_bypass(url, options, runner, log, *, cancel_event=None):
                    meta_seen["url"] = url
                    meta_seen["options"] = dict(options)
                    return {"title": "VK ролик", "uploader": "Канал", "duration": 12.5}

                with patch.object(downloader, "_run_with_youtube_bypass", side_effect=fake_meta_bypass):
                    meta = downloader.probe_media_metadata(vk_raw)
                self.assertEqual(meta["title"], "VK ролик")
                self.assertEqual(meta["duration"], 12.5)
                self.assertEqual(meta_seen["url"], vk)
                self.assertEqual(meta_seen["options"].get("cookiefile"), str(cookie))
                self.assertTrue(meta_seen["options"].get("skip_download"))
                downloader._probe_meta_cache.clear()

    def test_vk_auth_error_is_friendly_russian(self) -> None:
        def runner(_opts):
            raise RuntimeError("ERROR: This video is available only for registered users. Login required (403)")

        with self.assertRaises(RuntimeError) as ctx:
            downloader._run_with_youtube_bypass(
                "https://vk.com/video-123_456", {"cookiefile": "cookies.txt"}, runner, lambda _m: None
            )
        message = str(ctx.exception)
        self.assertIn("VK Video", message)
        self.assertIn("cookies.txt", message)
        self.assertIn("авторизац", message)

    def test_kick_cloudflare_impersonate_fallback_only_if_supported(self) -> None:
        kick_url = "https://kick.com/Channel/videos/abcdef12-1234-5678-9abc-def012345678"
        seen: list[dict] = []

        def runner(opts):
            seen.append(dict(opts))
            if len(seen) == 1:
                raise RuntimeError("ERROR: Unable to download webpage: HTTP Error 403: Forbidden (Cloudflare)")
            return "ok"

        logs: list[str] = []
        with patch.object(downloader, "ytdlp_impersonate_target", return_value="chrome"):
            result = downloader._run_with_youtube_bypass(kick_url, {"format": "best"}, runner, logs.append)
        self.assertEqual(result, "ok")
        self.assertNotIn("impersonate", seen[0])
        self.assertEqual(seen[1]["impersonate"], "chrome")
        self.assertTrue(any("impersonate" in line or "Cloudflare" in line for line in logs))

        seen.clear()
        with patch.object(downloader, "ytdlp_impersonate_target", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                downloader._run_with_youtube_bypass(kick_url, {"format": "best"}, runner, lambda _m: None)
        self.assertEqual(len(seen), 1)
        message = str(ctx.exception)
        self.assertIn("Kick", message)
        self.assertIn("VPN", message)
        self.assertIn("прокси", message)
        self.assertIn("yt-dlp", message)

    def test_media_loader_cli_fallbacks_vk_auth_and_kick_cloudflare(self) -> None:
        vk_url = "https://vk.com/video-123_456"

        def vk_call(_opts):
            raise RuntimeError("ERROR: Sign in required to view this video")

        with self.assertRaises(RuntimeError) as ctx:
            media_loader._run_with_cli_fallbacks(vk_url, {"format": "best"}, vk_call, log=lambda _m: None)
        self.assertIn("VK Video", str(ctx.exception))
        self.assertIn("cookies.txt", str(ctx.exception))

        kick_url = "https://kick.com/streamer/videos/abcdef12-1234-5678-9abc-def012345678"
        calls: list[dict] = []

        def kick_call(opts):
            calls.append(dict(opts))
            if len(calls) == 1:
                raise RuntimeError("ERROR: HTTP Error 403: Forbidden (Cloudflare)")
            return {"title": "Kick VOD"}

        logs: list[str] = []
        with patch.object(downloader, "ytdlp_impersonate_target", return_value="firefox"):
            result = media_loader._run_with_cli_fallbacks(kick_url, {"format": "best"}, kick_call, log=logs.append)
        self.assertEqual(result["title"], "Kick VOD")
        self.assertNotIn("impersonate", calls[0])
        self.assertEqual(calls[1]["impersonate"], "firefox")
        self.assertTrue(any("impersonate" in line for line in logs))

        calls.clear()
        with patch.object(downloader, "ytdlp_impersonate_target", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                media_loader._run_with_cli_fallbacks(kick_url, {"format": "best"}, kick_call, log=lambda _m: None)
        self.assertIn("Kick ограничил загрузку", str(ctx.exception))

    def test_media_loader_vk_args_and_metadata_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td).resolve()
            args = media_loader.build_download_args(
                "https://m.vk.com/video-123_456?t=1", tmp, mode="video", quality="720p"
            )
            fmt = args[args.index("-f") + 1]
            self.assertIn("[vcodec!=none]", fmt)
            self.assertIn("height<=720", fmt)
            self.assertIn("https://vk.com/video-123_456", args[-1])

            audio_args = media_loader.build_download_args(
                "https://kick.com/Channel/videos/abcdef12-1234-5678-9abc-def012345678",
                tmp, mode="audio",
            )
            self.assertIn("-x", audio_args)
            self.assertEqual(audio_args[-1], "https://kick.com/channel/videos/abcdef12-1234-5678-9abc-def012345678")

    def test_bot_extracts_and_normalizes_vk_and_kick_links(self) -> None:
        from bot import handlers as bot_handlers

        variants = [
            ("https://vk.com/video-123_456", "https://vk.com/video-123_456"),
            ("vk.com/video123_456?t=3", "https://vk.com/video123_456"),
            ("https://m.vk.com/clip-123_456", "https://vk.com/clip-123_456"),
            ("https://vkvideo.ru/feed?z=video-123_456%2Fabc", "https://vk.com/video-123_456"),
            (
                "https://kick.com/Streamer/videos/ABCDEF12-1234-5678-9ABC-DEF012345678",
                "https://kick.com/streamer/videos/abcdef12-1234-5678-9abc-def012345678",
            ),
            ("kick.com/Streamer/clips/clip_ABC123", "https://kick.com/streamer/clips/clip_ABC123"),
            ("https://kick.com/Streamer", "https://kick.com/streamer"),
        ]
        for raw, expected in variants:
            with self.subTest(raw=raw):
                self.assertIsNotNone(bot_handlers.URL_RE.search(raw))
                self.assertEqual(bot_handlers.extract_url(f"Смотрите: {raw}."), expected)
        # Старые платформы не ломаются.
        yt = "https://youtu.be/abc-XYZ_123?si=token"
        self.assertEqual(bot_handlers.extract_url(f"({yt})."), yt)


if __name__ == "__main__":
    unittest.main()
