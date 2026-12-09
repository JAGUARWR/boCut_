"""Регрессии: запрет 360p в цепочке/кэше и живой лог перерендера."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import downloader, source_cache  # noqa: E402


class TestYoutubeChainQuality(unittest.TestCase):
    def test_last_step_is_not_single_best(self):
        chain = downloader._youtube_video_attempts()
        self.assertEqual(len(chain), 3)
        for step in chain:
            self.assertNotEqual(step["format"], "best", "одиночный best отдаёт 360p")
            self.assertIn("bv*+ba", step["format"])

    def test_quality_selector_reaches_all_steps(self):
        selector = "bestvideo[height<=1080]+bestaudio/best[height<=1080]"
        chain = downloader._youtube_video_attempts(selector)
        self.assertEqual({step["format"] for step in chain}, {selector})

    def test_min_expected_height(self):
        self.assertEqual(downloader._min_expected_height("1080p"), 1080)
        self.assertEqual(downloader._min_expected_height("720p"), 720)
        # None = дефолт студии (1080p), поэтому 360p всё равно отбраковывается.
        self.assertEqual(downloader._min_expected_height(None), 1080)


class TestCacheQuality(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name) / "cache"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_entry(self, height: int) -> str:
        key = "k" * 16
        entry = self.root / key
        entry.mkdir(parents=True)
        (entry / "video.mp4").write_bytes(b"x" * 4096)
        (entry / "meta.json").write_text(
            json.dumps({
                "key": key,
                "source_url": "https://youtu.be/abc",
                "title": "t",
                "height": height,
                "requested_height": 1080,
                "duration": 10.0,
                "is_full": True,
            }),
            encoding="utf-8",
        )
        return key

    def _lookup(self, key: str, max_quality: str, probed_h: int):
        with (
            mock.patch.object(source_cache, "source_cache_dir", return_value=self.root),
            mock.patch.object(source_cache, "canonical_source_key", return_value=key),
            mock.patch.object(source_cache, "_probe_video_info", return_value=(10.0, probed_h)),
        ):
            return source_cache.lookup_cached_video("https://youtu.be/abc", max_quality=max_quality)

    def test_360p_cache_rejected_for_1080p(self):
        key = self._make_entry(360)
        self.assertIsNone(self._lookup(key, "1080p", 360))
        self.assertIsNone(self._lookup(key, "720p", 360))

    def test_1080p_cache_reused(self):
        key = self._make_entry(1080)
        hit = self._lookup(key, "1080p", 1080)
        self.assertIsNotNone(hit)
        self.assertEqual(int(hit.meta["height"]), 1080)

    def test_metadata_lie_is_corrected_by_probe(self):
        # meta врёт (1080), а реально 360p -> отказ
        key = self._make_entry(1080)
        self.assertIsNone(self._lookup(key, "1080p", 360))


class TestRerenderLogging(unittest.TestCase):
    def setUp(self) -> None:
        from studio.server.db import StudioDB
        from studio.server.jobs import JobManager

        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = StudioDB(Path(self.tmp.name) / "studio.db")
        self.manager = JobManager(self.db)
        self.proj = self.db.create_project("p", "src.mp4", "video", {})
        self.clip = self.db.replace_project_clips(
            self.proj["id"],
            [{
                "index_num": 0,
                "start_sec": 10.0,
                "end_sec": 20.0,
                "rel_start_sec": 10.0,
                "rel_end_sec": 20.0,
                "title": "clip",
                "words": [],
                "overrides": {},
            }],
        )[0]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_rerender_writes_start_progress_and_finish(self):
        from studio.server import jobs as jobs_mod
        from utils.system_check import SystemInfo

        clip = self.clip
        self.assertIsNotNone(clip)
        src = Path(self.tmp.name) / "src.mp4"
        src.write_bytes(b"x" * 2048)
        out_dir = Path(self.tmp.name) / "out"
        out_dir.mkdir()
        out_file = Path(self.tmp.name) / "rendered.mp4"
        out_file.write_bytes(b"v" * 2048)

        def fake_render_clips(*args, **kwargs):
            kwargs["log"]("FFmpeg: кодирую")
            kwargs["progress"](0.5)
            return [out_file]

        with (
            mock.patch.object(jobs_mod, "render_clips", side_effect=fake_render_clips),
            mock.patch.object(jobs_mod, "_build_clip_ass", return_value=(None, None)),
            mock.patch.object(jobs_mod, "_make_thumb", return_value=None),
            mock.patch.object(jobs_mod, "_project_out_dir", return_value=out_dir),
            mock.patch.object(jobs_mod, "_project_clips_dir", return_value=out_dir / "clips"),
            mock.patch.object(jobs_mod.processor, "has_video_stream", return_value=True),
            mock.patch.object(jobs_mod, "_maybe_autodetect_split"),
            mock.patch.object(jobs_mod.processor, "detect_letterbox_crop", return_value=None),
        ):
            self.manager._rerender_single_clip_atomic(
                self.proj, clip, src, SystemInfo(ffmpeg="ffmpeg", ffprobe="ffprobe", nvenc=False),
            )

        logs = self.manager.get_logs(self.proj["id"])
        text = "\n".join(logs)
        self.assertIn("Перерендер клипа #1", text)
        self.assertIn("энкодер", text)
        self.assertIn("FFmpeg", text)
        self.assertIn("50%", text)
        self.assertIn("готов за", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
