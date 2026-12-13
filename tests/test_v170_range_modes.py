"""Офлайн-тесты диапазона нарезки и новых режимов вебки (v1.7.0)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import downloader, pipeline, processor, time_range
from core.pipeline import JobConfig
from core.splitter import Segment
from studio.server import config_bridge
from studio.server.db import StudioDB
from studio.server.jobs import JobManager


class TestTimeRange(unittest.TestCase):
    def test_parse_formats(self) -> None:
        self.assertEqual(time_range.parse_time_value("01:00:00"), 3600.0)
        self.assertEqual(time_range.parse_time_value("05:30"), 330.0)
        self.assertEqual(time_range.parse_time_value("90"), 90.0)
        self.assertEqual(time_range.parse_time_value(""), None)
        with self.assertRaises(ValueError):
            time_range.parse_time_value("1:75:00")
        with self.assertRaises(ValueError):
            time_range.parse_time_value("-5")

    def test_normalize_and_validate(self) -> None:
        self.assertEqual(time_range.normalize_time_range("", ""), (None, None))
        self.assertEqual(time_range.normalize_time_range("10", ""), (10.0, None))
        self.assertEqual(time_range.normalize_time_range("", "00:01:00"), (0.0, 60.0))
        with self.assertRaises(ValueError):
            time_range.normalize_time_range("60", "50")
        with self.assertRaises(ValueError):
            time_range.normalize_time_range("0", "5")

    def test_section_range_for_url(self) -> None:
        cfg = JobConfig(src="https://example.test/video", range_start=3600, range_end=7200)
        from core import pipeline

        self.assertEqual(pipeline._section_range(cfg), (3600.0, 7200.0))
        cfg.range_end = None
        start, end = pipeline._section_range(cfg) or (0, 0)
        self.assertEqual(start, 3600.0)
        self.assertGreater(end, start)

    def test_cut_local_section_uses_range_and_zeroes_timestamps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "input.mp4"
            source.write_bytes(b"input")
            output = folder / "out.mp4"
            commands: list[list[str]] = []

            def _fake_run(cmd: list[str], **_kwargs: object) -> tuple[int, str]:
                commands.append(cmd)
                output.write_bytes(b"x" * 20000)
                return 0, ""

            with (
                mock.patch.object(downloader, "_run_ffmpeg_cancellable", side_effect=_fake_run),
                mock.patch.object(downloader, "_probe_duration_seconds", return_value=0.0),
            ):
                result = downloader.cut_local_section(source, output, 10.0, 25.0, folder)
            self.assertEqual(result, output)
            self.assertIn("-ss", commands[0])
            self.assertIn("10.000", commands[0])
            self.assertIn("15.000", commands[0])
            self.assertIn("make_zero", commands[0])

    def test_cut_local_section_rejects_start_past_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "input.mp4"
            source.write_bytes(b"input")
            with mock.patch.object(downloader, "_probe_duration_seconds", return_value=120.0):
                with self.assertRaises(ValueError):
                    downloader.cut_local_section(source, folder / "out.mp4", 120.0, 150.0, folder)

    def test_stream_range_plan_uses_absolute_and_local_times(self) -> None:
        segments = [Segment(10.0, 20.0), Segment(30.0, 40.0)]
        local, absolute, localized = pipeline._stream_range_plan(segments, 60.0, 3600.0)
        self.assertEqual(local, [(8.0, 22.0), (28.0, 42.0)])
        self.assertEqual(absolute, [(3608.0, 3622.0), (3628.0, 3642.0)])
        self.assertEqual([(s.start, s.end) for s in localized], [(2.0, 12.0), (2.0, 12.0)])
        self.assertTrue(all(s.start >= 0 for s in localized))

    def test_range_clamp_and_start_error(self) -> None:
        logs: list[str] = []
        start, end = pipeline._clamp_range_to_duration(10.0, 999.0, 120.0, logs.append)
        self.assertEqual((start, end), (10.0, 120.0))
        self.assertTrue(logs)
        with self.assertRaises(ValueError):
            pipeline._clamp_range_to_duration(120.0, 150.0, 120.0, logs.append)


class TestRangeConfig(unittest.TestCase):
    def _sysinfo(self) -> SimpleNamespace:
        return SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")

    def test_build_job_config_parses_range(self) -> None:
        cfg = config_bridge.default_studio_config()
        cfg.update({"range_start": "01:00:00", "range_end": "02:00:00"})
        with tempfile.TemporaryDirectory() as tmp:
            job = config_bridge.build_job_config(
                "video.mp4", cfg, self._sysinfo(), Path(tmp)
            )
        self.assertEqual(job.range_start, 3600.0)
        self.assertEqual(job.range_end, 7200.0)

    def test_build_job_config_rejects_bad_range(self) -> None:
        cfg = config_bridge.default_studio_config()
        cfg.update({"range_start": "100", "range_end": "50"})
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                config_bridge.build_job_config("video.mp4", cfg, self._sysinfo(), Path(tmp))

    def test_new_webcam_modes_build_split_and_retention(self) -> None:
        for mode in ("webcam_retention", "webcam_blur"):
            with self.subTest(mode=mode):
                cfg = config_bridge.default_studio_config()
                cfg.update(
                    {
                        "crop_mode": mode,
                        "webcam_region": [0.2, 0.3, 0.4, 0.25],
                        "webcam_locked": True,
                        "retention_preset": "ring_escape",
                    }
                )
                with tempfile.TemporaryDirectory() as tmp:
                    job = config_bridge.build_job_config(
                        "video.mp4", cfg, self._sysinfo(), Path(tmp)
                    )
                self.assertEqual(job.crop_mode, mode)
                self.assertIsNotNone(job.split)
                if mode == "webcam_retention":
                    self.assertTrue(job.retention_enabled)


class TestJobsRangeRestore(unittest.TestCase):
    def test_section_restore_adds_range_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = StudioDB(Path(tmp) / "studio.db")
            manager = JobManager(db)
            self.addCleanup(manager.stop_all_active_processes)
            proj = db.create_project(
                "Range",
                "https://example.test/video",
                "stream_vod",
                {"range_start": "01:00:00", "range_end": "02:00:00"},
                output_dir=str(Path(tmp) / "project"),
            )
            section = Path(tmp) / "section.mp4"
            section.write_bytes(b"x" * 20000)
            clip = {
                "id": "clip1",
                "index_num": 0,
                "start_sec": 10.0,
                "end_sec": 20.0,
                "rel_start_sec": 2.0,
            }
            sysinfo = SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")
            with (
                mock.patch.object(downloader, "download_sections", return_value=[section]) as dl,
                mock.patch.object(processor, "has_video_stream", return_value=True),
                mock.patch.object(db, "update_clip"),
            ):
                path, offset = manager._resolve_clip_source_video(proj, clip, sysinfo)
            self.assertEqual((path, offset), (section, 10.0))
            self.assertEqual(dl.call_args.kwargs["ranges"], [(3610.0, 3620.0)])


class TestWebcamModeFilters(unittest.TestCase):
    def setUp(self) -> None:
        self.split = processor.SplitSettings(
            region=(0.2, 0.3, 0.4, 0.25), region_locked=True
        )

    def test_webcam_retention_filter(self) -> None:
        graph = processor.build_filter_complex(
            "webcam_retention",
            None,
            split=self.split,
            retention_video=Path("retention.mp4"),
            retention_input_idx=1,
            source_size=(1920, 1080),
        )
        self.assertIn("[cam_ret][bot_ret]vstack=inputs=2", graph)
        self.assertIn("crop=768:270:384:324", graph)
        self.assertNotIn("crop=iw*", graph)

    def test_webcam_blur_filter(self) -> None:
        graph = processor.build_filter_complex(
            "webcam_blur",
            None,
            split=self.split,
            retention_video=Path("ignored.mp4"),
            retention_input_idx=1,
            source_size=(1920, 1080),
        )
        self.assertIn("crop=768:270:384:324", graph)
        self.assertIn("gblur=sigma=24", graph)
        self.assertIn("eq=brightness=-0.06", graph)
        self.assertIn("scale=1080:1200", graph)
        self.assertIn("overlay=(W-w)/2:(H-h)/2", graph)
        self.assertNotIn("bot_ret", graph)


if __name__ == "__main__":
    unittest.main()
