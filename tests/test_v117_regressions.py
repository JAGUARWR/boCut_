import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import hardware, pipeline, runtime, updater
from studio.server import config_bridge
from studio.server.db import StudioDB
from studio.server.jobs import JobManager
from utils.system_check import SystemInfo


class TestV117Regressions(unittest.TestCase):
    def _sysinfo(self) -> SystemInfo:
        hw = hardware.HardwareProfile(
            cpu_name="Test CPU",
            cpu_physical_cores=4,
            cpu_logical_cores=8,
            ram_total_gb=16.0,
            ram_available_gb=10.0,
            gpu_name="Test GPU",
            encoders=["libx264"],
        )
        return SystemInfo(ffmpeg="ffmpeg", ffprobe="ffprobe", nvenc=False, hardware=hw)

    def test_app_version_is_117(self):
        import re
        toml_txt = Path("pyproject.toml").read_text(encoding="utf-8")
        m = re.search(r'version\s*=\s*"([^"]+)"', toml_txt)
        self.assertIsNotNone(m)
        self.assertEqual(
            updater.normalize_version(runtime.APP_VERSION),
            updater.normalize_version(m.group(1)),
        )

    def test_split_crop_mode_and_aliases_never_reset_to_blur(self):
        sysinfo = self._sysinfo()
        with tempfile.TemporaryDirectory() as td:
            db = StudioDB(Path(td) / "studio.db")
            for alias in ("split", "split_cam", "webcam", "вебка + экран"):
                cfg = config_bridge.default_studio_config()
                cfg["source_mode"] = "stream_vod"
                cfg["crop_mode"] = alias
                cfg["webcam_region"] = []
                job_cfg = config_bridge.build_job_config("in.mp4", cfg, sysinfo, Path(td))
                self.assertEqual(job_cfg.crop_mode, "split")
                self.assertIsNotNone(job_cfg.split)
                self.assertTrue(job_cfg.auto_detect_webcam)

            preset = db.save_preset("Стрим с вебкой", {"source_mode": "stream_vod", "crop_mode": "split"})
            self.assertEqual(preset["config"]["crop_mode"], "split")
            proj = db.create_project(
                title="Stream",
                source_url_or_path="in.mp4",
                source_mode="stream_vod",
                config={"source_mode": "stream_vod", "crop_mode": "split"},
                output_dir=td,
            )
            self.assertEqual(proj["config"]["crop_mode"], "split")

    def test_midroll_banner_rerender_has_no_part_badge_on_non_movie(self):
        cfg = config_bridge.default_studio_config()
        self.assertFalse(cfg["part_badge_enabled"])
        self.assertFalse(cfg["movie_part_badge"])
        self.assertFalse(pipeline.JobConfig(src="in.mp4").part_badge_enabled)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db = StudioDB(tmp / "studio.db")
            mgr = JobManager(db)
            src_vid = tmp / "stream.mp4"
            src_vid.write_bytes(b"0" * 2048)
            banner_vid = tmp / "midroll.mp4"
            banner_vid.write_bytes(b"0" * 2048)
            out_dir = tmp / "out"
            out_dir.mkdir(parents=True, exist_ok=True)

            proj = db.create_project(
                title="Stream",
                source_url_or_path=str(src_vid),
                source_mode="stream_vod",
                config={
                    "source_mode": "stream_vod",
                    "crop_mode": "split",
                    "banner_mode": "timed",
                    "banner_file": str(banner_vid),
                },
                output_dir=str(out_dir),
            )
            db.replace_project_clips(proj["id"], [{
                "index_num": 0,
                "title": "Clip 1",
                "start_sec": 0.0,
                "end_sec": 30.0,
                "rel_start_sec": 0.0,
                "rel_end_sec": 30.0,
                "duration_sec": 30.0,
                "words": [{"word": "Привет", "start": 1.0, "end": 1.5}],
                "overrides": {"top_badge": "Часть 1"},
                "source_media_path": str(src_vid),
                "status": "ready",
                "mp4_path": str(out_dir / "clip_001.mp4"),
                "thumb_path": "",
            }])
            clip = db.list_clips(proj["id"])[0]
            sysinfo = self._sysinfo()

            for pause_flag in (True, False):
                seen_ass_texts = []

                def fake_render_clips(_ff, _src, _segs, work_dir, *_args, **kwargs):
                    sub = kwargs.get("subtitles")
                    if sub and Path(sub).is_file():
                        seen_ass_texts.append(Path(sub).read_text(encoding="utf-8"))
                    out_mp4 = Path(work_dir) / "clip_001.mp4"
                    out_mp4.write_bytes(b"mp4" * 5000)
                    return [out_mp4]

                with mock.patch("core.processor.probe_banner_media", return_value=(4.0, pause_flag)), \
                     mock.patch("studio.server.jobs.render_clips", side_effect=fake_render_clips), \
                     mock.patch("studio.server.jobs._make_thumb", return_value=""):
                    mgr._rerender_single_clip_atomic(
                        proj,
                        clip,
                        src_vid,
                        sysinfo,
                        config_overrides={
                            "source_mode": "stream_vod",
                            "crop_mode": "split",
                            "banner_mode": "timed",
                            "banner_file": str(banner_vid),
                            "banner_pause_video": pause_flag,
                            "part_badge_enabled": False,
                        },
                    )
                for ass_txt in seen_ass_texts:
                    self.assertNotIn("PartBadge", ass_txt)
                    self.assertNotIn("Часть", ass_txt)


if __name__ == "__main__":
    unittest.main()
