"""Офлайн-тесты пакета 1 (v1.7.2-hardening): retention, геометрия, range, downloader, lifecycle, E5."""
from __future__ import annotations

import json
import math
import os
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import (
    downloader,
    e5_worker,
    pipeline,
    processor,
    smart_cutter,
    splitter,
    transcriber,
)
from core.pipeline import JobConfig, build_hook_payload
from studio.server import config_bridge, media_loader
from studio.server.db import StudioDB
from studio.server.jobs import JobManager, _build_clip_ass
from studio.server.tg_export import TgExporter


def _sysinfo() -> SimpleNamespace:
    return SimpleNamespace(
        ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None
    )


class TestRetentionValidation(unittest.TestCase):
    def test_webcam_retention_without_source_rejected(self) -> None:
        cfg = config_bridge.merge_studio_config({"crop_mode": "webcam_retention"})
        self.assertTrue(cfg["retention_enabled"])
        self.assertEqual(cfg["retention_preset"], "")
        self.assertEqual(cfg["retention_videos"], [])
        with self.assertRaises(ValueError):
            config_bridge.validate_retention_config(cfg, check_files=False)

    def test_webcam_retention_with_preset_passes(self) -> None:
        cfg = config_bridge.merge_studio_config(
            {"crop_mode": "webcam_retention", "retention_preset": "ring_escape"}
        )
        config_bridge.validate_retention_config(cfg, check_files=False)
        with tempfile.TemporaryDirectory() as td:
            job = config_bridge.build_job_config(
                str(Path(td) / "src.mp4"), cfg, _sysinfo(), Path(td) / "out"
            )
        self.assertEqual(job.crop_mode, "webcam_retention")
        self.assertTrue(job.retention_enabled)
        self.assertEqual(job.retention_preset, "ring_escape")

    def test_full_retention_empty_with_enabled_gets_default_preset(self) -> None:
        cfg = config_bridge.merge_studio_config(
            {
                "crop_mode": "full_retention",
                "retention_enabled": True,
                "retention_videos": [],
                "retention_preset": "",
            }
        )
        self.assertEqual(cfg["retention_preset"], config_bridge.DEFAULT_RETENTION_PRESET)
        self.assertEqual(
            cfg["retention_videos"], [config_bridge.DEFAULT_RETENTION_PRESET]
        )
        config_bridge.validate_retention_config(cfg, check_files=False)
        with tempfile.TemporaryDirectory() as td:
            job = config_bridge.build_job_config(
                str(Path(td) / "src.mp4"), cfg, _sysinfo(), Path(td) / "out"
            )
        self.assertEqual(job.retention_preset, config_bridge.DEFAULT_RETENTION_PRESET)

    def test_full_retention_explicit_disable_clears_and_errors(self) -> None:
        cfg = config_bridge.merge_studio_config(
            {
                "crop_mode": "full_retention",
                "retention_enabled": False,
                "retention_preset": "ring_escape",
                "retention_videos": ["ring_escape"],
            }
        )
        self.assertFalse(cfg["retention_enabled"])
        self.assertEqual(cfg["retention_preset"], "")
        self.assertEqual(cfg["retention_videos"], [])
        self.assertEqual(cfg["retention_video"], "")
        with self.assertRaises(ValueError):
            config_bridge.validate_retention_config(cfg, check_files=False)
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                config_bridge.build_job_config(
                    str(Path(td) / "src.mp4"), cfg, _sysinfo(), Path(td) / "out"
                )

    def test_validate_checks_missing_files_and_random_pool(self) -> None:
        cfg = config_bridge.merge_studio_config(
            {
                "crop_mode": "webcam_retention",
                "retention_enabled": True,
                "retention_videos": ["missing.mp4"],
            }
        )
        with mock.patch.object(config_bridge.paths, "resolve_retention_path", return_value=None):
            with self.assertRaises(ValueError):
                config_bridge.validate_retention_config(cfg, check_files=True)
        config_bridge.validate_retention_config(cfg, check_files=False)

        single = config_bridge.merge_studio_config(
            {
                "crop_mode": "webcam_retention",
                "retention_enabled": True,
                "retention_video": "random",
                "retention_videos": [],
            }
        )
        with mock.patch.object(config_bridge.paths, "scan_retentions", return_value=[]):
            with self.assertRaises(ValueError):
                config_bridge.validate_retention_config(single, check_files=True)
        with mock.patch.object(
            config_bridge.paths,
            "scan_retentions",
            return_value=[{"name": "x.mp4", "path": "x.mp4"}],
        ):
            config_bridge.validate_retention_config(single, check_files=True)

    def test_api_create_project_returns_400_for_bad_retention(self) -> None:
        from fastapi.testclient import TestClient

        from studio.server import app as studio_app

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db = StudioDB(tmp / "studio.db")
            jobs = mock.MagicMock(spec=JobManager)
            app = studio_app.create_app(
                db=db, job_manager=jobs, web_dist=tmp / "no_dist", api_token="tok"
            )
            client = TestClient(app, headers={"X-API-Token": "tok"})
            resp = client.post(
                "/api/projects",
                json={
                    "source": "https://example.test/video",
                    "config": {"crop_mode": "webcam_retention"},
                },
            )
            self.assertEqual(resp.status_code, 400)
            self.assertIn("залипалк", resp.json()["detail"])
            jobs.enqueue_project.assert_not_called()


class TestRenderGeometry(unittest.TestCase):
    def test_webcam_layout_zones(self) -> None:
        split_locked = processor.SplitSettings(
            region=(0.2, 0.3, 0.4, 0.25), cam_pct=35, region_locked=True
        )
        blur = processor.webcam_layout_zones(
            "webcam_blur", split_locked, retention_video=False
        )
        self.assertEqual(blur["webcam"], (360, 1560))
        self.assertEqual(blur["subtitle_zone"], (1560, 1920))

        retention = processor.webcam_layout_zones(
            "webcam_retention", split_locked, retention_video=True
        )
        h_cam, _ = processor.split_heights(35)
        self.assertEqual(retention["webcam"], (0, h_cam))
        self.assertEqual(retention["subtitle_zone"], (h_cam, 1920))

    def test_safe_subtitle_margin_v(self) -> None:
        split_locked = processor.SplitSettings(
            region=(0.2, 0.3, 0.4, 0.25), cam_pct=35, region_locked=True
        )
        # webcam_blur: 360 - (96*1.25*2=240) - 16 = 104
        self.assertEqual(
            processor.safe_subtitle_margin_v(
                "webcam_blur",
                400,
                split=split_locked,
                retention_video=False,
                font_size=96,
            ),
            104,
        )
        # webcam_retention: нижняя свободная зона 1920-672=1248
        h_cam, _ = processor.split_heights(35)
        self.assertEqual(
            processor.safe_subtitle_margin_v(
                "webcam_retention",
                1100,
                split=split_locked,
                retention_video=True,
                font_size=96,
            ),
            (1920 - h_cam) - 240 - 16,
        )
        self.assertEqual(
            processor.safe_subtitle_margin_v(
                "webcam_retention",
                400,
                split=split_locked,
                retention_video=True,
                font_size=96,
            ),
            400,
        )

    def test_safe_hook_y_position(self) -> None:
        split_locked = processor.SplitSettings(
            region=(0.2, 0.3, 0.4, 0.25), cam_pct=35, region_locked=True
        )
        h_cam, _ = processor.split_heights(35)
        y = processor.safe_hook_y_position(
            "webcam_retention",
            384,
            hook_font_size=58,
            split=split_locked,
            retention_video=True,
        )
        half = processor._estimate_text_block_height(58, lines=3) / 2.0
        self.assertGreaterEqual(y - half, h_cam + 16)
        self.assertLess(y, 1920)

        y_blur = processor.safe_hook_y_position(
            "webcam_blur",
            384,
            hook_font_size=58,
            split=split_locked,
            retention_video=False,
        )
        self.assertLessEqual(y_blur + half, 360 - 16)

    def test_build_hook_payload_uses_safe_y(self) -> None:
        cfg = JobConfig(src="video.mp4")
        cfg.crop_mode = "webcam_retention"
        cfg.retention_enabled = True
        cfg.retention_preset = "ring_escape"
        cfg.split = processor.SplitSettings(
            region=(0.2, 0.3, 0.4, 0.25), cam_pct=35, region_locked=True
        )
        cfg.hook_enabled = True
        cfg.hook_text = "Хук"
        cfg.hook_font_size = 58
        cfg.hook_y_pct = 20.0
        payload = build_hook_payload(cfg, "")
        assert payload is not None
        h_cam, _ = processor.split_heights(35)
        self.assertGreater(payload["y"], h_cam)
        self.assertGreater(payload["y_pct"], (h_cam / 1920) * 100)

    def test_build_clip_ass_applies_safe_margin_and_hook(self) -> None:
        cfg = JobConfig(src="video.mp4")
        cfg.crop_mode = "webcam_blur"
        cfg.split = processor.SplitSettings(
            region=(0.2, 0.3, 0.4, 0.25), cam_pct=35, region_locked=True
        )
        cfg.sub_margin_v = 400
        cfg.sub_size = 96
        cfg.sub_style = "Караоке"
        cfg.subs_enabled = True
        cfg.sub_font = "Arial"
        cfg.hook_enabled = True
        cfg.hook_text = "Хук"
        cfg.hook_font_size = 58
        cfg.hook_y_pct = 20.0
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch("studio.server.jobs.transcriber.build_karaoke_cues", return_value=[]),
                mock.patch("studio.server.jobs.transcriber.write_ass_karaoke") as writer,
            ):
                result, _fonts = _build_clip_ass(
                    [{"word": "слово", "start": 0.2, "end": 0.8}],
                    0.0,
                    2.0,
                    Path(td) / "clip.ass",
                    cfg,
                )
        self.assertIsNotNone(result)
        kwargs = writer.call_args.kwargs
        self.assertEqual(kwargs["margin_v"], 104)
        hook = kwargs["hook"]
        self.assertIsNotNone(hook)
        half = processor._estimate_text_block_height(58, lines=3) / 2.0
        self.assertTrue(
            hook["y"] + half <= 360 - 16 or hook["y"] - half >= 1560 + 16
        )


class TestStreamRangeAndSections(unittest.TestCase):
    def test_section_range_open_end_and_cli_py_conversion(self) -> None:
        cfg = JobConfig(src="https://example.test/video", range_start=3600, range_end=None)
        self.assertEqual(pipeline._section_range(cfg), (3600.0, None))
        self.assertEqual(downloader._section_range_cli((3600.0, None)), "*3600.000-inf")
        start, end = downloader._section_range_py((3600.0, None))
        self.assertEqual(start, 3600.0)
        self.assertTrue(math.isinf(end))
        self.assertEqual(
            downloader._section_range_cli((10.0, 20.0)), "*10.000-20.000"
        )

    def test_cut_local_section_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "in.mp4"
            src.write_bytes(b"x" * 32)
            out = root / "out.mp4"
            with mock.patch.object(downloader, "_run_ffmpeg_cancellable") as run:
                with self.assertRaises(ValueError):
                    downloader.cut_local_section(src, out, 100.0, 90.0, root)
                with mock.patch.object(
                    downloader, "_probe_duration_seconds", return_value=100.0
                ):
                    with self.assertRaises(ValueError):
                        downloader.cut_local_section(src, out, 100.0, 150.0, root)
                with mock.patch.object(
                    downloader, "_probe_duration_seconds", return_value=0.0
                ):
                    with self.assertRaises(ValueError):
                        downloader.cut_local_section(src, out, 10.0, None, root)
                run.assert_not_called()

    def test_cut_direct_section_rejects_bad_range(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(downloader, "_run_ffmpeg_cancellable") as run:
                with self.assertRaises(ValueError):
                    downloader._cut_direct_section(
                        "https://example.test/a.mp4",
                        Path(td) / "out.mp4",
                        50.0,
                        50.0,
                        Path(td),
                    )
                run.assert_not_called()

    def test_direct_cut_atomic_part_and_flags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            calls: list[list[str]] = []

            def fake_run(cmd: list[str], **_kwargs):
                calls.append(cmd)
                if len(calls) == 1:
                    return 1, "copy failed"
                Path(cmd[-1]).write_bytes(b"x" * 20000)
                return 0, ""

            with mock.patch.object(
                downloader, "_run_ffmpeg_cancellable", side_effect=fake_run
            ):
                with mock.patch.object(downloader, "_probe_section_valid", return_value=True):
                    paths = downloader.download_sections(
                        "https://example.test/video.mp4",
                        tmp,
                        tmp,
                        [(10.0, 20.0)],
                    )
            self.assertEqual(paths, [tmp / "section_000.mp4"])
            self.assertTrue((tmp / "section_000.mp4").is_file())
            self.assertFalse((tmp / "section_000.mp4.part").exists())
            self.assertEqual(len(calls), 2)
            encode_cmd = calls[1]
            self.assertIn("-fps_mode", encode_cmd)
            self.assertEqual(encode_cmd[encode_cmd.index("-fps_mode") + 1], "cfr")
            self.assertIn("aresample=async=1:first_pts=0", encode_cmd)
            self.assertIn("-f", encode_cmd)
            self.assertEqual(encode_cmd[-1], str(tmp / "section_000.mp4.part"))

    def test_direct_cut_probe_failure_leaves_no_part(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)

            def fake_cut(url, out, start, end, ffmpeg_location, **kwargs):
                Path(out).write_bytes(b"x" * 20000)

            with (
                mock.patch.object(downloader, "_cut_direct_section", side_effect=fake_cut),
                mock.patch.object(downloader, "_probe_section_valid", return_value=False),
            ):
                with self.assertRaises(RuntimeError):
                    downloader.download_sections(
                        "https://example.test/video.mp4", tmp, tmp, [(10.0, 20.0)]
                    )
            self.assertFalse((tmp / "section_000.mp4.part").exists())
            self.assertFalse((tmp / "section_000.mp4").exists())

    def test_broken_resume_section_is_ignored_and_redownloaded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            broken = tmp / "section_000.mp4"
            broken.write_bytes(b"broken" * 3000)
            cut_calls: list[Path] = []
            probe_values = iter([False, True])

            def fake_cut(url, out, start, end, ffmpeg_location, **kwargs):
                cut_calls.append(Path(out))
                Path(out).write_bytes(b"new" * 8000)

            with (
                mock.patch.object(downloader, "_cut_direct_section", side_effect=fake_cut),
                mock.patch.object(
                    downloader,
                    "_probe_section_valid",
                    side_effect=lambda *_a, **_kw: next(probe_values),
                ),
            ):
                paths = downloader.download_sections(
                    "https://example.test/video.mp4", tmp, tmp, [(10.0, 20.0)]
                )
            self.assertEqual(len(cut_calls), 1)
            self.assertEqual(cut_calls[0].name, "section_000.mp4.part")
            self.assertEqual(paths, [broken])
            self.assertEqual(broken.read_bytes(), b"new" * 8000)

    def test_no_proxy_env_is_thread_local_without_environ_mutation(self) -> None:
        env_patch = {
            "HTTP_PROXY": "http://proxy.local:8080",
            "HTTPS_PROXY": "http://proxy.local:8080",
            "ALL_PROXY": "socks5://proxy.local:1080",
            "NO_PROXY": "localhost",
        }
        with (
            mock.patch.dict(os.environ, env_patch, clear=False),
            mock.patch.object(
                downloader.network,
                "resolve_active_proxy",
                return_value="http://proxy.local:8080",
            ),
        ):
            snapshot = os.environ.copy()
            other: dict[str, object] = {}

            def _probe_other_thread() -> None:
                other["proxy"] = downloader._system_proxy()
                env = downloader._cli_subprocess_env()
                other["has_proxy_env"] = any(
                    k.lower() in downloader._PROXY_ENV_KEYS_LOWER for k in env
                )

            with downloader.no_proxy_env() as clean_env:
                self.assertIsNone(downloader._system_proxy())
                self.assertEqual(
                    {k: v for k, v in clean_env.items() if k.lower() in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")},
                    {},
                )
                env = downloader._cli_subprocess_env()
                for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
                    self.assertNotIn(key, env)
                self.assertEqual(os.environ.copy(), snapshot)
                thread = threading.Thread(target=_probe_other_thread)
                thread.start()
                thread.join(timeout=2.0)
            self.assertEqual(other["proxy"], "http://proxy.local:8080")
            self.assertTrue(other["has_proxy_env"])
            self.assertEqual(downloader._system_proxy(), "http://proxy.local:8080")
            self.assertEqual(os.environ.copy(), snapshot)

    def test_restore_section_timeline_trims_from_zero(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db = StudioDB(tmp / "studio.db")
            mgr = JobManager(db)
            proj = db.create_project(
                title="Range",
                source_url_or_path="https://example.test/range-video",
                source_mode="stream_vod",
                config={"range_start": "10", "range_end": "30"},
                output_dir=str(tmp / "proj"),
            )
            sysinfo = _sysinfo()
            cut_calls: list[tuple[float, float | None]] = []

            def fake_download(url, temp_dir, ffmpeg_location, **kwargs):
                out = Path(temp_dir) / "downloaded.mp4"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"x" * 20000)
                fake_download.kwargs = kwargs
                return out

            def fake_cut(path, out, start, end, ffmpeg_location, **kwargs):
                cut_calls.append((start, end))
                out = Path(out)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"y" * 20000)
                return out

            fake_download.kwargs = {}
            with (
                mock.patch("studio.server.jobs.downloader.download_video", side_effect=fake_download),
                mock.patch("studio.server.jobs.downloader.cut_local_section", side_effect=fake_cut),
                mock.patch("studio.server.jobs.splitter.probe_duration", return_value=100.0),
                mock.patch("studio.server.jobs.source_cache.find_cached_video_for_project", return_value=None),
            ):
                restored = mgr._resolve_or_restore_project_source(proj, sysinfo)
            self.assertTrue(restored.is_file())
            self.assertEqual(fake_download.kwargs.get("section_range"), (10.0, 30.0))
            self.assertEqual(cut_calls, [(0.0, 20.0)])
            loaded = db.get_project(proj["id"])
            self.assertEqual((loaded or {}).get("checkpoint", {}).get("media_timeline"), "section_local")

    def test_restore_open_range_passes_none_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db = StudioDB(tmp / "studio.db")
            mgr = JobManager(db)
            proj = db.create_project(
                title="OpenRange",
                source_url_or_path="https://example.test/open-range-video",
                source_mode="stream_vod",
                config={"range_start": "10", "range_end": ""},
                output_dir=str(tmp / "proj"),
            )
            captured: dict = {}

            def fake_download(url, temp_dir, ffmpeg_location, **kwargs):
                captured.update(kwargs)
                out = Path(temp_dir) / "downloaded.mp4"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"x" * 20000)
                return out

            with (
                mock.patch("studio.server.jobs.downloader.download_video", side_effect=fake_download),
                mock.patch("studio.server.jobs.downloader.cut_local_section") as cut,
                mock.patch("studio.server.jobs.splitter.probe_duration", return_value=100.0),
                mock.patch("studio.server.jobs.source_cache.find_cached_video_for_project", return_value=None),
            ):
                restored = mgr._resolve_or_restore_project_source(proj, _sysinfo())
            self.assertTrue(restored.is_file())
            self.assertEqual(captured.get("section_range"), (10.0, None))
            cut.assert_not_called()


    def test_stream_download_sections_fallback_downloads_full_video_and_cuts_absolute(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            audio_file = root / "audio.m4a"
            audio_file.write_bytes(b"a" * 1000)
            full_video = root / "full.mp4"
            full_video.write_bytes(b"v" * 20000)
            cut_calls: list[tuple[float, float | None]] = []

            def fake_cut(path, out, start, end, ffmpeg_dir, **kwargs):
                cut_calls.append((start, end))
                out = Path(out)
                out.write_bytes(b"y" * 20000)
                return out

            with (
                mock.patch.object(
                    pipeline, "probe_media_metadata", return_value={"duration": 1575.0}
                ),
                mock.patch.object(pipeline, "download_audio", return_value=audio_file),
                mock.patch.object(
                    pipeline, "download_sections", side_effect=RuntimeError("section fail")
                ),
                mock.patch.object(pipeline, "download_video", return_value=full_video) as m_vid,
                mock.patch(
                    "core.processor.has_video_stream",
                    side_effect=lambda _ffprobe, p: Path(p).suffix.lower() == ".mp4",
                ),
                mock.patch.object(pipeline, "cut_local_section", side_effect=fake_cut) as m_cut,
                mock.patch.object(splitter, "probe_duration", return_value=60.0),
                mock.patch.object(
                    pipeline, "render_clips", return_value=[root / "clip_1.mp4"]
                ) as m_render,
                mock.patch.object(
                    splitter, "equal_segments", return_value=[splitter.Segment(5.0, 10.0)]
                ),
            ):
                cfg = pipeline.JobConfig(
                    src="https://www.youtube.com/watch?v=longvideo",
                    mode="duration",
                    source_mode="video",
                    auto_vod_minutes=25,
                    range_start=600.0,
                    range_end=660.0,
                    max_quality="720p",
                    out_dir=root / "out",
                    ffmpeg="ffmpeg",
                    ffprobe="ffprobe",
                )
                pipeline.run_job(cfg, log=lambda _m: None, work_dir=root / "work")
            m_vid.assert_called_once()
            self.assertNotIn("section_range", m_vid.call_args.kwargs)
            m_cut.assert_called_once()
            self.assertEqual(m_cut.call_args.args[2:4], (603.0, 612.0))
            self.assertEqual(cut_calls, [(603.0, 612.0)])
            segments = m_render.call_args.args[2]
            self.assertEqual([(s.start, s.end) for s in segments], [(2.0, 7.0)])

    def test_stream_download_sections_fallback_uses_existing_local_video(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            local_video = root / "audio.mkv"
            local_video.write_bytes(b"v" * 20000)
            cut_calls: list[tuple[float, float | None]] = []

            def fake_cut(path, out, start, end, ffmpeg_dir, **kwargs):
                cut_calls.append((start, end))
                out = Path(out)
                out.write_bytes(b"y" * 20000)
                return out

            with (
                mock.patch.object(
                    pipeline, "probe_media_metadata", return_value={"duration": 1575.0}
                ),
                mock.patch.object(pipeline, "download_audio", return_value=local_video),
                mock.patch.object(
                    pipeline, "download_sections", side_effect=RuntimeError("section fail")
                ),
                mock.patch.object(pipeline, "download_video") as m_vid,
                mock.patch.object(pipeline, "cut_local_section", side_effect=fake_cut) as m_cut,
                mock.patch.object(splitter, "probe_duration", return_value=60.0),
                mock.patch.object(
                    pipeline, "render_clips", return_value=[root / "clip_1.mp4"]
                ),
                mock.patch.object(
                    splitter, "equal_segments", return_value=[splitter.Segment(5.0, 10.0)]
                ),
            ):
                cfg = pipeline.JobConfig(
                    src="https://www.youtube.com/watch?v=longvideo",
                    mode="duration",
                    source_mode="video",
                    auto_vod_minutes=25,
                    range_start=600.0,
                    range_end=660.0,
                    out_dir=root / "out",
                    ffmpeg="ffmpeg",
                    ffprobe="ffprobe",
                )
                pipeline.run_job(cfg, log=lambda _m: None, work_dir=root / "work")
            m_vid.assert_not_called()
            m_cut.assert_called_once()
            self.assertEqual(m_cut.call_args.args[2:4], (3.0, 12.0))
            self.assertEqual(cut_calls, [(3.0, 12.0)])


class TestLifecycleAndE5(unittest.TestCase):
    def test_ascii_cache_concurrent_atomic_copies(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src_dir = root / "кириллица"
            src_dir.mkdir(parents=True)
            ret = src_dir / "ролик.mp4"
            ret.write_bytes(b"retention-data" * 1000)
            fonts_src = src_dir / "шрифты"
            fonts_src.mkdir()
            font = fonts_src / "шрифт.ttf"
            font.write_bytes(b"font-data" * 500)
            cache_dir = root / "ascii_cache"

            barrier = threading.Barrier(8)
            errors: list[BaseException] = []
            ret_paths: list[Path] = []
            font_dirs: list[Path] = []
            lock = threading.Lock()

            def worker() -> None:
                try:
                    barrier.wait(timeout=5.0)
                    rp = processor._prepare_ascii_retention(ret)
                    fd = processor._safe_ascii_fonts_dir(fonts_src)
                    with lock:
                        if isinstance(rp, Path):
                            ret_paths.append(rp)
                        if isinstance(fd, Path):
                            font_dirs.append(fd)
                except BaseException as exc:  # pragma: no cover - диагностика
                    with lock:
                        errors.append(exc)

            with (
                mock.patch.object(processor.runtime, "ascii_cache_dir", return_value=cache_dir),
                mock.patch.object(processor.runtime, "win_short_path", side_effect=lambda p: p),
            ):
                threads = [threading.Thread(target=worker) for _ in range(8)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=10.0)
            self.assertEqual(errors, [])
            self.assertEqual(len(ret_paths), 8)
            self.assertEqual(len(set(ret_paths)), 1)
            self.assertEqual(ret_paths[0].read_bytes(), ret.read_bytes())
            self.assertEqual(len(set(font_dirs)), 1)
            cached_font = font_dirs[0] / font.name
            self.assertEqual(cached_font.read_bytes(), font.read_bytes())
            leftovers = [p for p in cache_dir.rglob("*") if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_job_manager_stop_joins_worker_and_blocks_restart(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db = StudioDB(tmp / "studio.db")
            mgr = JobManager(db)
            started = threading.Event()

            def fake_run_project(pid: str, tok: int) -> None:
                started.set()
                mgr._stop_event.wait(timeout=5.0)

            proj = db.create_project(
                title="StopTest",
                source_url_or_path=str(tmp / "src.mp4"),
                source_mode="video",
                config={"mode": "duration"},
                output_dir=str(tmp / "out"),
            )
            with mock.patch.object(mgr, "_run_project", side_effect=fake_run_project):
                mgr.enqueue_project(proj["id"])
                self.assertTrue(started.wait(timeout=2.0))
                worker = mgr._worker
                self.assertTrue(worker.is_alive())
                self.assertTrue(mgr.stop(timeout=3.0))
                self.assertFalse(worker.is_alive())
                mgr._ensure_worker_alive()
                self.assertFalse(mgr._worker.is_alive())

    def test_cancel_keeps_active_slot_while_worker_alive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db = StudioDB(tmp / "studio.db")
            mgr = JobManager(db)
            started = threading.Event()
            release = threading.Event()

            def fake_run_project(pid: str, tok: int) -> None:
                started.set()
                release.wait(timeout=8.0)

            proj = db.create_project(
                title="CancelTest",
                source_url_or_path=str(tmp / "src.mp4"),
                source_mode="video",
                config={"mode": "duration"},
                output_dir=str(tmp / "out"),
            )
            try:
                with mock.patch.object(mgr, "_run_project", side_effect=fake_run_project):
                    mgr.enqueue_project(proj["id"])
                    self.assertTrue(started.wait(timeout=2.0))
                    t0 = time.monotonic()
                    self.assertTrue(mgr.cancel_project(proj["id"]))
                    elapsed = time.monotonic() - t0
                    self.assertGreaterEqual(elapsed, 1.7)
                    with mgr._cond:
                        self.assertIsNotNone(mgr._active_token)
                    self.assertEqual(db.get_project(proj["id"])["status"], "cancelling")
                    release.set()
                    deadline = time.monotonic() + 3.0
                    while time.monotonic() < deadline:
                        with mgr._cond:
                            if mgr._active_token is None:
                                break
                        time.sleep(0.05)
                    with mgr._cond:
                        self.assertIsNone(mgr._active_token)
            finally:
                release.set()
                mgr.stop(timeout=2.0)

    def test_tg_exporter_prunes_finished_jobs_and_stops_threads(self) -> None:
        exp = TgExporter(mock.Mock())
        for i in range(5):
            exp._jobs[f"j{i}"] = {"status": "ready", "items": []}
            exp._cancels[f"j{i}"] = threading.Event()
        active_ev = threading.Event()
        exp._jobs["active"] = {"status": "running", "items": []}
        exp._cancels["active"] = active_ev
        fake_active_thread = mock.Mock()
        fake_active_thread.is_alive.return_value = True
        exp._threads["active"] = fake_active_thread
        removed = exp._prune_jobs_locked(max_jobs=3)
        self.assertEqual(removed, 3)
        self.assertEqual(set(exp._jobs), {"j3", "j4", "active"})
        self.assertEqual(set(exp._cancels), {"j3", "j4", "active"})
        self.assertTrue(exp.has_active_jobs())
        self.assertEqual(exp.active_count(), 1)

        wait_ev = threading.Event()
        thread = threading.Thread(target=wait_ev.wait, daemon=True)
        exp2 = TgExporter(mock.Mock())
        exp2._jobs["run"] = {"status": "running", "items": []}
        exp2._cancels["run"] = wait_ev
        exp2._threads["run"] = thread
        thread.start()
        self.assertEqual(exp2.stop_all(timeout=2.0), 1)
        self.assertTrue(wait_ev.is_set())
        self.assertFalse(thread.is_alive())

    def test_media_loader_active_and_stop_waits_thread(self) -> None:
        wait_ev = threading.Event()
        thread = threading.Thread(target=wait_ev.wait, daemon=True)
        thread.start()
        tasks = {"t1": {"id": "t1", "status": "running"}}
        order = ["t1"]
        threads = {"t1": thread}
        with (
            mock.patch.object(media_loader, "_TASKS", tasks),
            mock.patch.object(media_loader, "_TASK_ORDER", order),
            mock.patch.object(media_loader, "_TASK_THREADS", threads),
            mock.patch.object(media_loader, "_ACTIVE_PROCS", {}),
            mock.patch.object(media_loader, "_CANCEL_EVENTS", {"t1": wait_ev}),
            mock.patch.object(media_loader, "_TEMP_ROOTS", {}),
        ):
            self.assertTrue(media_loader.has_active_downloads())
            media_loader.stop_all_downloads(wait_timeout=2.0)
            self.assertFalse(thread.is_alive())
            self.assertEqual(media_loader._TASKS["t1"]["status"], "cancelled")
            self.assertFalse(media_loader.has_active_downloads())

    def test_db_checkpoint_and_app_shutdown_services(self) -> None:
        from fastapi.testclient import TestClient

        from studio.server import app as studio_app

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db = StudioDB(tmp / "studio.db")
            self.assertTrue(db.checkpoint("TRUNCATE"))
            mgr = mock.MagicMock(spec=JobManager)
            mgr.is_busy.return_value = False
            exporter = mock.MagicMock()
            exporter.stop_all.return_value = 0
            db_mock = mock.MagicMock()
            db_mock.checkpoint.return_value = True
            app = studio_app.create_app(
                db=db_mock,
                job_manager=mgr,
                web_dist=tmp / "no_dist",
                tg_exporter=exporter,
                api_token="tok",
            )
            with mock.patch.object(media_loader, "stop_all_downloads") as stop_dl:
                with TestClient(app):
                    pass
            exporter.stop_all.assert_called_once()
            stop_dl.assert_called_once()
            mgr.stop_all_active_processes.assert_called_once()
            mgr.stop.assert_called_once()
            db_mock.checkpoint.assert_called_once_with("TRUNCATE")

    def test_jobs_busy_accounts_for_exporter_and_media_loader(self) -> None:
        from fastapi.testclient import TestClient

        from studio.server import app as studio_app

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db = StudioDB(tmp / "studio.db")
            mgr = mock.MagicMock(spec=JobManager)
            mgr.is_busy.return_value = False
            exporter = TgExporter(db)
            updater = mock.MagicMock()
            app = studio_app.create_app(
                db=db,
                job_manager=mgr,
                web_dist=tmp / "no_dist",
                tg_exporter=exporter,
                api_token="tok",
                update_manager=updater,
            )
            client = TestClient(app, headers={"X-API-Token": "tok"})
            exporter._jobs["busy"] = {"status": "running", "items": []}
            resp = client.post("/api/update/install")
            self.assertEqual(resp.status_code, 409)
            updater.install.assert_not_called()
            exporter._jobs.clear()
            with mock.patch.object(media_loader, "has_active_downloads", return_value=True):
                resp = client.post("/api/update/install")
                self.assertEqual(resp.status_code, 409)
            updater.install.assert_not_called()

    def test_e5_worker_error_eof_and_process_exit_abort_worker(self) -> None:
        class FakeStdio:
            def __init__(self) -> None:
                self.writes: list[str] = []
                self.closed = False

            def write(self, text: str) -> None:
                self.writes.append(text)

            def flush(self) -> None:
                return None

            def close(self) -> None:
                self.closed = True

        class FakeProc:
            def __init__(self) -> None:
                self.stdin = FakeStdio()
                self.stdout = None
                self.stderr = None
                self.terminated = False
                self.killed = False
                self.returncode = None

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                return 0

            def terminate(self) -> None:
                self.terminated = True

            def kill(self) -> None:
                self.killed = True

        for case in ("error", "eof", "exit"):
            with self.subTest(case=case):
                proc = FakeProc()
                client = e5_worker.E5WorkerClient(Path("m.onnx"), Path("t.json"))
                client._proc = proc
                if case == "error":
                    client._queue.put(json.dumps({"event": "error", "message": "load failed"}))
                    with self.assertRaises(e5_worker.E5WorkerError) as ctx:
                        client._next_message()
                    self.assertIn("load failed", str(ctx.exception))
                elif case == "eof":
                    client._queue.put(None)
                    with self.assertRaises(e5_worker.E5WorkerError):
                        client._next_message()
                else:
                    proc.returncode = 1
                    with mock.patch.object(client._queue, "get", side_effect=queue.Empty):
                        with self.assertRaises(e5_worker.E5WorkerError):
                            client._next_message()
                self.assertIsNone(client._proc)
                self.assertTrue(proc.terminated)

        # close(): отправляет exit до обнуления процесса и закрывает потоки
        proc = FakeProc()
        client = e5_worker.E5WorkerClient(Path("m.onnx"), Path("t.json"))
        client._proc = proc
        client.close()
        self.assertIsNone(client._proc)
        self.assertTrue(any('"exit"' in line for line in proc.stdin.writes))
        self.assertTrue(proc.stdin.closed)

    def test_smart_cutter_closes_client_when_start_fails(self) -> None:
        fake_client = mock.MagicMock()
        fake_client.start.side_effect = RuntimeError("worker start failed")
        words = [
            transcriber.Word(text="первое предложение.", start=0.0, end=1.0),
            transcriber.Word(text="второе предложение.", start=1.2, end=2.5),
        ]
        with (
            mock.patch("core.models_manager.is_e5_installed", return_value=True),
            mock.patch(
                "core.models_manager.resolve_e5_paths",
                return_value=(Path("m.onnx"), Path("t.json")),
            ),
            mock.patch.object(smart_cutter, "E5WorkerClient", return_value=fake_client),
        ):
            with self.assertRaises(RuntimeError):
                smart_cutter.find_smart_clips(words, 10.0, count=2)
        fake_client.start.assert_called_once()
        fake_client.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
