"""Регрессионный тест выбора сегмента VOD при перерендере (v1.2.2)."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from studio.server.db import StudioDB
from studio.server.jobs import JobManager


class TestVodSegmentRerender(unittest.TestCase):
    def test_rerender_clip_7_uses_section_006_with_local_offset_not_section_000(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db = StudioDB(tmp_path / "studio.db")
            jm = JobManager(db)

            work_dir = tmp_path / "work"
            src_dir = work_dir / "source"
            src_dir.mkdir(parents=True)
            sec0 = src_dir / "section_000.mp4"
            sec6 = src_dir / "section_006.mp4"
            sec0.write_bytes(b"v0" * 5000)
            sec6.write_bytes(b"v6" * 5000)

            proj = db.create_project("vod-test", "https://www.twitch.tv/videos/999", "stream_vod", {})
            db.update_project(proj["id"], source_media_path=str(sec0))

            db.replace_project_clips(
                proj["id"],
                [
                    {
                        "index_num": 0,
                        "title": "Clip 1",
                        "start_sec": 10.0,
                        "end_sec": 25.0,
                        "duration_sec": 15.0,
                        "source_media_path": str(sec0),
                        "rel_start_sec": 10.0,
                        "rel_end_sec": 25.0,
                        "status": "ready",
                        "mp4_path": str(work_dir / "clip_001.mp4"),
                    },
                    {
                        "index_num": 6,
                        "title": "Clip 7",
                        "start_sec": 2710.0,
                        "end_sec": 2726.4,
                        "duration_sec": 16.4,
                        "source_media_path": str(sec6),
                        "rel_start_sec": 10.0,
                        "rel_end_sec": 26.4,
                        "status": "ready",
                        "mp4_path": str(work_dir / "clip_007.mp4"),
                    },
                ],
            )
            clips = db.list_clips(proj["id"])
            clip7 = clips[1]
            proj_loaded = db.get_project(proj["id"])
            assert proj_loaded is not None

            captured: list[tuple[Path, float, float]] = []

            def _fake_render_clips(_ff, src_path, segments, out_d, *_args, **_kw):
                seg = segments[0]
                captured.append((Path(src_path), seg.start, seg.end))
                out_p = Path(out_d) / "clip_001.mp4"
                out_p.parent.mkdir(parents=True, exist_ok=True)
                out_p.write_bytes(b"mp4" * 5000)
                return [out_p]

            sysinfo = mock.MagicMock(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None)
            with (
                mock.patch("studio.server.jobs.check_system", return_value=sysinfo),
                mock.patch("studio.server.jobs.processor.has_video_stream", return_value=True),
                mock.patch("studio.server.jobs._project_work_dir", return_value=work_dir),
                mock.patch("studio.server.jobs._project_out_dir", return_value=work_dir / "out"),
                mock.patch("studio.server.jobs._project_clips_dir", return_value=work_dir / "clips"),
                mock.patch("studio.server.jobs._make_thumb", return_value=str(work_dir / "thumb.jpg")),
                mock.patch("studio.server.jobs.render_clips", side_effect=_fake_render_clips),
            ):
                jm._do_rerender_clip(clip7["id"], cancel_event=threading.Event())

            self.assertEqual(len(captured), 1)
            used_src, s0, s1 = captured[0]
            self.assertEqual(used_src, sec6)
            self.assertNotEqual(used_src, sec0)
            self.assertAlmostEqual(s0, 10.0, places=2)
            self.assertAlmostEqual(s1, 26.4, places=2)


if __name__ == "__main__":
    unittest.main()
