"""Тесты дискового кэша исходников (source_cache) и пакетного перерендера (rerender-all)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import downloader, paths, source_cache  # noqa: E402
from studio.server import app as studio_app  # noqa: E402
from studio.server.db import StudioDB  # noqa: E402
from studio.server.jobs import JobManager  # noqa: E402


class TestSourceCacheAndBatchRerender(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.orig_storage = os.environ.get("STORAGE_ROOT")
        os.environ["STORAGE_ROOT"] = str(self.tmp / "storage")
        paths.configure()

        self.db = StudioDB(self.tmp / "studio.db")
        self.jobs = JobManager(self.db)
        self.token = "test-cache-rerender-token-123"
        self.app = studio_app.create_app(
            db=self.db,
            job_manager=self.jobs,
            web_dist=self.tmp / "no_dist",
            api_token=self.token,
            server_port=8765,
        )
        self.anon_client = TestClient(self.app)
        self.auth_client = TestClient(self.app, headers={"X-API-Token": self.token})

    def tearDown(self):
        if self.orig_storage is None:
            os.environ.pop("STORAGE_ROOT", None)
        else:
            os.environ["STORAGE_ROOT"] = self.orig_storage
        paths.configure()
        self._tmp.cleanup()

    def test_canonical_source_keys_normalization(self):
        k1 = source_cache.canonical_source_key("https://youtu.be/dQw4w9WgXcQ?si=abc")
        k2 = source_cache.canonical_source_key("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=30s&list=PL123")
        k3 = source_cache.canonical_source_key("https://m.youtube.com/shorts/dQw4w9WgXcQ?feature=share")
        k4 = source_cache.canonical_source_key("https://youtube.com/live/dQw4w9WgXcQ")
        self.assertEqual(k1, "yt_dQw4w9WgXcQ")
        self.assertEqual(k1, k2)
        self.assertEqual(k1, k3)
        self.assertEqual(k1, k4)

        self.assertEqual(
            source_cache.canonical_source_key("https://www.twitch.tv/videos/234567890?t=01h02m"),
            "tw_234567890",
        )
        u1 = source_cache.canonical_source_key("https://Example.COM/video.mp4/")
        u2 = source_cache.canonical_source_key("https://example.com/video.mp4")
        self.assertTrue(u1.startswith("url_"))
        self.assertEqual(u1, u2)

    def test_download_video_cache_hit_is_full_and_quality_upgrade(self):
        url = "https://www.youtube.com/watch?v=abcDEF12345"
        dl_dir = self.tmp / "dl"
        dl_dir.mkdir(parents=True)
        sample = dl_dir / "raw.mp4"
        sample.write_bytes(b"0" * 50000)

        with mock.patch.object(source_cache, "_probe_video_info", return_value=(120.0, 1080)):
            cached_1080 = source_cache.store_cached_video(
                url, sample, is_full=True, max_quality="1080p", move=False
            )
        self.assertTrue(cached_1080.is_file())

        # Запрос 720p при наличии 1080p в кэше -> попадание в кэш без скачивания
        logs: list[str] = []
        with mock.patch.object(source_cache, "_probe_video_info", return_value=(120.0, 1080)):
            res_hit = downloader.download_video(
                "https://youtu.be/abcDEF12345?t=10",
                dl_dir,
                self.tmp,
                log=logs.append,
                max_quality="720p",
            )
        self.assertEqual(res_hit, cached_1080)
        self.assertTrue(any("кэш" in m.lower() for m in logs))

        # Неполное видео (is_full=False) не выдаётся как полное
        meta_path = cached_1080.parent / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["is_full"] = False
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        with mock.patch.object(source_cache, "_probe_video_info", return_value=(120.0, 1080)):
            self.assertIsNone(source_cache.lookup_cached_video(url, max_quality="720p"))

        # Кэш 720p достаточно хорош для запроса 1080p (порог отбраковки — ниже 720p).
        meta["is_full"] = True
        meta["height"] = 720
        meta["requested_height"] = 720
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        with mock.patch.object(source_cache, "_probe_video_info", return_value=(120.0, 720)):
            self.assertIsNotNone(source_cache.lookup_cached_video(url, max_quality="1080p"))
            self.assertIsNotNone(source_cache.lookup_cached_video(url, max_quality="720p"))
        with mock.patch.object(source_cache, "_probe_video_info", return_value=(120.0, 360)):
            self.assertIsNone(source_cache.lookup_cached_video(url, max_quality="1080p"))
            self.assertIsNone(source_cache.lookup_cached_video(url, max_quality="720p"))

    def test_lru_cleanup_respects_max_gb_ttl_and_active_keys(self):
        with mock.patch.object(source_cache, "_probe_video_info", return_value=(10.0, 720)):
            for idx, (u, age_days, size) in enumerate([
                ("https://youtu.be/old_expired1", 10, 2000),
                ("https://youtu.be/active_prot1", 10, 2000),
                ("https://youtu.be/recent_lru_1", 1, 2000),
                ("https://youtu.be/newest_kept1", 0, 2000),
            ]):
                f = self.tmp / f"v_{idx}.mp4"
                f.write_bytes(b"x" * size)
                stored = source_cache.store_cached_video(u, f, is_full=True, move=True)
                mp = stored.parent / "meta.json"
                m = json.loads(mp.read_text(encoding="utf-8"))
                m["last_used_at"] = time.time() - age_days * 86400.0
                mp.write_text(json.dumps(m), encoding="utf-8")

        res = source_cache.cleanup_source_cache(
            active_keys={"yt_active_prot1"},
            max_gb=0.000005,  # ~5.3 KB лимит -> останутся active + newest (~4.5 KB)
            ttl_days=7,
        )
        self.assertGreaterEqual(res["removed"], 2)
        self.assertFalse((source_cache.source_cache_dir() / "yt_old_expired1").exists())
        self.assertTrue((source_cache.source_cache_dir() / "yt_active_prot1").exists())
        self.assertTrue((source_cache.source_cache_dir() / "yt_newest_kept1").exists())

        self.assertEqual(self.anon_client.get("/api/cache/stats").status_code, 401)
        st = self.auth_client.get("/api/cache/stats").json()
        self.assertEqual(st["count"], 2)

        clr = self.auth_client.post("/api/cache/clear").json()
        self.assertTrue(clr["ok"])
        self.assertEqual(clr["stats"]["count"], 0)

    def test_whisper_transcript_cache_save_and_load(self):
        url = "https://youtu.be/trCacheTest1"
        f = self.tmp / "tr.mp4"
        f.write_bytes(b"x" * 20000)
        with mock.patch.object(source_cache, "_probe_video_info", return_value=(30.0, 720)):
            source_cache.store_cached_video(url, f, is_full=True, move=True)

        key = source_cache.canonical_source_key(url)
        words = [{"word": "привет", "start": 0.1, "end": 0.5}]
        p = source_cache.save_cached_transcript(key, "small", "ru", words)
        self.assertIsNotNone(p)
        self.assertTrue(p.is_file())
        loaded = source_cache.load_cached_transcript(key, "small", "ru")
        self.assertEqual(loaded, words)

    def test_batch_rerender_api_auth_atomic_replace_error_preservation_and_restore(self):
        proj_dir = paths.allocate_project_dir("BatchProj")
        clips_dir = proj_dir / "clips"
        mp4_1 = clips_dir / "clip_001.mp4"
        mp4_2 = clips_dir / "clip_002.mp4"
        mp4_1.write_bytes(b"OLD_CLIP_1")
        mp4_2.write_bytes(b"OLD_CLIP_2")

        url = "https://www.youtube.com/watch?v=restoreKey99"
        proj = self.db.create_project(
            "BatchProj",
            url,
            "video",
            {"crop_mode": "blur", "subs_enabled": True},
            output_dir=str(proj_dir),
        )
        self.db.replace_project_clips(
            proj["id"],
            [
                {"index_num": 0, "title": "C1", "start_sec": 0.0, "end_sec": 5.0, "mp4_path": str(mp4_1), "status": "ready"},
                {"index_num": 1, "title": "C2", "start_sec": 5.0, "end_sec": 10.0, "mp4_path": str(mp4_2), "status": "ready"},
            ],
        )

        # Без токена -> 401
        self.assertEqual(self.anon_client.post(f"/api/projects/{proj['id']}/rerender-all").status_code, 401)

        restored_src = self.tmp / "restored_source.mp4"
        restored_src.write_bytes(b"RESTORED_SRC" * 2000)

        def fake_download(u, dl_temp, ff_dir, **kwargs):
            return restored_src

        call_count = {"n": 0}

        def fake_render_clips(ffmpeg, src_media, segments, work_dir, *args, **kwargs):
            call_count["n"] += 1
            if call_count["n"] == 2:
                raise RuntimeError("simulated ffmpeg error on clip 2")
            out = Path(work_dir) / "out.mp4"
            out.write_bytes(b"NEW_CLIP_1" * 100)
            return [out]

        fake_sys = mock.MagicMock(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None)
        with mock.patch("studio.server.jobs.check_system", return_value=fake_sys), \
                mock.patch("studio.server.jobs.downloader.download_video", side_effect=fake_download) as m_dl, \
                mock.patch("studio.server.jobs.render_clips", side_effect=fake_render_clips), \
                mock.patch("studio.server.jobs._make_thumb", return_value=""):
            resp = self.auth_client.post(
                f"/api/projects/{proj['id']}/rerender-all",
                json={"overrides": {"crop_mode": "center"}},
            )
            self.assertEqual(resp.status_code, 200, resp.text)

            deadline = time.time() + 5.0
            final_st = None
            while time.time() < deadline:
                st = self.auth_client.get(f"/api/projects/{proj['id']}/rerender-all/status").json()["batch"]
                if st and st["status"] in ("done", "error", "cancelled"):
                    final_st = st
                    break
                time.sleep(0.05)

        self.assertIsNotNone(final_st)
        self.assertEqual(final_st["status"], "done")
        self.assertEqual(final_st["done"], 1)
        self.assertEqual(final_st["errors"], 1)
        m_dl.assert_called_once()
        # Клип 1 атомарно обновлён, клип 2 остался целым со старым содержимым
        self.assertEqual(mp4_1.read_bytes(), b"NEW_CLIP_1" * 100)
        self.assertEqual(mp4_2.read_bytes(), b"OLD_CLIP_2")

    def test_parallel_and_native_720p_downloads_invoke_ytdlp_only_once(self):
        import concurrent.futures

        dl_calls = {"n": 0}
        gate = threading.Event()
        dl_dir = self.tmp / "dl_par"
        dl_dir.mkdir(parents=True)

        def fake_bypass(url, opts, attempt_fn, log, cancel_event=None):
            dl_calls["n"] += 1
            if dl_calls["n"] == 1:
                gate.set()
                time.sleep(0.15)
            f = dl_dir / f"raw_{dl_calls['n']}.mp4"
            f.write_bytes(b"V" * 15000)
            return f

        with mock.patch.object(downloader, "_run_with_youtube_bypass", side_effect=fake_bypass), \
                mock.patch.object(source_cache, "_probe_video_info", return_value=(60.0, 720)), \
                mock.patch.object(source_cache.runtime, "is_frozen", return_value=False):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(
                    downloader.download_video,
                    "https://www.youtube.com/watch?v=parKey720p1&t=15s",
                    dl_dir,
                    self.tmp,
                    max_quality="1080p",
                )
                self.assertTrue(gate.wait(timeout=2.0))
                f2 = pool.submit(
                    downloader.download_video,
                    "https://youtu.be/parKey720p1?si=xyz",
                    dl_dir,
                    self.tmp,
                    max_quality="1080p",
                )
                p1, p2 = f1.result(timeout=5.0), f2.result(timeout=5.0)
            # Третий последовательный запуск (720p оригинал при запросе 1080p) тоже берёт из кэша!
            p3 = downloader.download_video(
                "https://youtube.com/shorts/parKey720p1",
                dl_dir,
                self.tmp,
                max_quality="1080p",
            )
        self.assertEqual(dl_calls["n"], 1)
        self.assertEqual(p1, p2)
        self.assertEqual(p2, p3)

    def test_ffmpeg_build_command_uses_input_seeking_before_i_at_3600s(self):
        from core import processor, splitter

        cmd = processor.build_command(
            "ffmpeg",
            Path("movie.mp4"),
            splitter.Segment(3600.0, 3630.0),
            Path("out.mp4"),
            "blur",
            "libx264",
        )
        ss_idx = cmd.index("-ss")
        i_idx = cmd.index("-i")
        self.assertLess(ss_idx, i_idx)
        self.assertEqual(cmd[ss_idx + 1], "3600.000")

    def test_rerender_caches_crop_path_and_updates_updated_at(self):
        proj_dir = paths.allocate_project_dir("CropCacheProj")
        mp4 = proj_dir / "clips" / "clip_001.mp4"
        mp4.write_bytes(b"OLD")
        src = self.tmp / "src.mp4"
        src.write_bytes(b"SRC" * 1000)

        proj = self.db.create_project("CropCacheProj", str(src), "local", {"crop_mode": "auto"}, output_dir=str(proj_dir))
        clips = self.db.replace_project_clips(
            proj["id"],
            [{"index_num": 0, "title": "C1", "start_sec": 0.0, "end_sec": 5.0, "mp4_path": str(mp4), "status": "ready"}],
        )
        clip = clips[0]
        old_updated = clip.get("updated_at", "")

        crop_calls = {"n": 0}

        def fake_render_clips(ffmpeg, src_media, segments, work_dir, *args, **kwargs):
            cp_in = kwargs.get("crop_paths")
            if cp_in is None:
                crop_calls["n"] += 1
                if kwargs.get("on_crop_path"):
                    kwargs["on_crop_path"](0, {"crop_w": 608, "crop_h": 1080, "keyframes": [(0.0, 0.5, 0.5)]})
            out = Path(work_dir) / "out.mp4"
            out.write_bytes(b"NEW" * 500)
            return [out]

        fake_sys = mock.MagicMock(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None)
        with mock.patch("studio.server.jobs.check_system", return_value=fake_sys), \
                mock.patch("studio.server.jobs.render_clips", side_effect=fake_render_clips), \
                mock.patch("studio.server.jobs._make_thumb", return_value=""):
            self.jobs._do_rerender_clip(clip["id"])
            c_mid = self.db.get_clip(clip["id"])
            self.assertEqual(crop_calls["n"], 1)
            self.assertIsNotNone(c_mid["overrides"].get("cached_crop_path"))
            self.assertNotEqual(c_mid.get("updated_at"), old_updated)

            # Повторный перерендер того же интервала не пересчитывает crop_path!
            self.jobs._do_rerender_clip(clip["id"])
            self.assertEqual(crop_calls["n"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
