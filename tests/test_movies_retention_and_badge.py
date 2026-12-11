from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from core import processor, transcriber
from studio.server import config_bridge
from utils.system_check import check_system


class TestMoviesRetentionAndBadge(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bocut_movies_badge_"))
        self.sysinfo = check_system()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_movies_mode_keeps_retention_preset_and_part_badge_fields(self) -> None:
        cfg = {
            "source_mode": "movies",
            "retention_enabled": True,
            "retention_preset": "ring_escape",
            "movie_autocrop": True,
            "part_badge_enabled": False,
            "part_badge_y": 320,
            "part_badge_x_align": "left",
            "part_badge_x": 180,
            "part_badge_prefix": "Серия",
            "part_start_number": 15,
        }
        job_cfg = config_bridge.build_job_config("movie.mp4", cfg, self.sysinfo, self.tmp)
        self.assertEqual(job_cfg.source_mode, "movies")
        self.assertEqual(job_cfg.retention_preset, "ring_escape")
        self.assertTrue(job_cfg.movie_autocrop)
        self.assertFalse(job_cfg.part_badge_enabled)
        self.assertEqual(job_cfg.part_badge_y, 320)
        self.assertEqual(job_cfg.part_badge_x_align, "left")
        self.assertEqual(job_cfg.part_badge_x, 180)
        self.assertEqual(job_cfg.part_badge_prefix, "Серия")
        self.assertEqual(job_cfg.part_start_number, 15)

    def test_filter_complex_combines_precrop_and_retention(self) -> None:
        graph = processor.build_filter_complex(
            "blur",
            None,
            pre_crop="crop=1920:800:0:140",
            retention_video="ret.mp4",
        )
        self.assertIn("[0:v]crop=1920:800:0:140[v_precrop]", graph)
        self.assertIn("[v_precrop]scale=1080:960", graph)
        self.assertIn("[top_ret][bot_ret]vstack=inputs=2", graph)

    def test_part_badge_ass_disabled_vs_custom_pos(self) -> None:
        off_ass = self.tmp / "off.ass"
        transcriber.write_ass_hook(
            5.0,
            off_ass,
            top_badge={"enabled": False, "text": "Часть 1", "y": 140},
        )
        off_text = off_ass.read_text(encoding="utf-8")
        self.assertNotIn("PartBadge", off_text)
        self.assertNotIn("Часть 1", off_text)

        on_ass = self.tmp / "on.ass"
        transcriber.write_ass_hook(
            5.0,
            on_ass,
            top_badge={"enabled": True, "text": "Серия 15", "y": 420, "x_align": "left", "x": 220},
        )
        on_text = on_ass.read_text(encoding="utf-8")
        self.assertIn("PartBadge", on_text)
        self.assertIn("Серия 15", on_text)
        self.assertIn("\\pos(220,420)", on_text)
