"""Регрессионные тесты для v1.1.13: длина частей фильма (75 с) и точная секунда паузы баннера."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import processor, splitter
from studio.server import config_bridge


class TestV1113Regressions(unittest.TestCase):
    def test_movie_parts_respects_75s_duration_without_45s_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sysinfo = mock.MagicMock(
                ffmpeg="ffmpeg",
                ffprobe="ffprobe",
                encoder="libx264",
                hardware=None,
            )
            job_cfg = config_bridge.build_job_config(
                "movie.mp4",
                {
                    "source_mode": "movies",
                    "movie_split_mode": "parts",
                    "movie_part_len": 75.0,
                    "clip_len": 45.0,
                },
                sysinfo,
                Path(tmp),
            )
            self.assertEqual(job_cfg.movie_split_mode, "parts")
            self.assertEqual(job_cfg.movie_part_len, 75.0)

            parts = splitter.build_movie_parts(
                duration=200.0,
                part_len=job_cfg.movie_part_len,
                start_minute=0.0,
                start_part=1,
                movie_title="Фильм",
            )
            self.assertEqual(len(parts), 3)
            self.assertAlmostEqual(parts[0]["duration"], 75.0, places=2)
            self.assertAlmostEqual(parts[1]["duration"], 75.0, places=2)
            self.assertAlmostEqual(parts[2]["duration"], 50.0, places=2)

    def test_manual_banner_pause_at_sec_places_window_at_exact_second(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            banner_file = Path(tmp) / "banner.mp4"
            banner_file.write_bytes(b"fake")
            sysinfo = mock.MagicMock(
                ffmpeg="ffmpeg",
                ffprobe="ffprobe",
                encoder="libx264",
                hardware=None,
            )
            job_cfg = config_bridge.build_job_config(
                "clip.mp4",
                {
                    "banner_file": str(banner_file),
                    "banner_mode": "timed",
                    "banner_pause_video": True,
                    "banner_pause_at_sec": 10.0,
                },
                sysinfo,
                Path(tmp),
            )
            self.assertIsNotNone(job_cfg.banner)
            assert job_cfg.banner is not None
            self.assertTrue(job_cfg.banner.pause_video)
            self.assertEqual(job_cfg.banner.pause_at_sec, 10.0)

            win, reason = processor.resolve_banner_window(
                clip_duration=30.0,
                banner_duration=4.0,
                local_words=[(0.0, 2.0), (18.0, 22.0)],
                banner=job_cfg.banner,
            )
            self.assertEqual(reason, "manual")
            self.assertEqual(win, (10.0, 14.0))


if __name__ == "__main__":
    unittest.main()
