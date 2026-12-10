"""Регрессии утечки состояния залипалки между режимами, пресетами и выбором.

Баг v1.3.0: включённая залипалка оставалась в превью и рендере после смены
crop_mode, применения пресета без залипалки или выбора «Без залипалки».
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import processor
from core.processor import Segment
from studio.server.config_bridge import (
    DEFAULT_RETENTION_PRESET,
    build_job_config,
    merge_studio_config,
)


def _sysinfo() -> SimpleNamespace:
    return SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264")


def _job(tmp: Path, cfg: dict, overrides: dict | None = None):
    return build_job_config(str(tmp / "src.mp4"), cfg, _sysinfo(), tmp / "out", overrides)


class TestConfigBridgeRetentionReset(unittest.TestCase):
    def test_explicit_disable_clears_all_three_fields(self) -> None:
        cfg = merge_studio_config(
            {
                "crop_mode": "full_retention",
                "retention_preset": "ring_escape",
                "retention_videos": ["ring_escape"],
                "retention_video": "ring_escape.mp4",
            },
            {"retention_enabled": False},
        )
        self.assertFalse(cfg["retention_enabled"])
        self.assertEqual(cfg["retention_preset"], "")
        self.assertEqual(cfg["retention_videos"], [])
        self.assertEqual(cfg["retention_video"], "")

    def test_none_overrides_clear_retention(self) -> None:
        cfg = merge_studio_config(
            {
                "crop_mode": "full_retention",
                "retention_preset": "ring_escape",
                "retention_videos": ["ring_escape"],
                "retention_video": "ring_escape.mp4",
            },
            {
                "crop_mode": "auto",
                "retention_preset": None,
                "retention_videos": None,
                "retention_video": None,
            },
        )
        self.assertEqual(cfg["retention_preset"], "")
        self.assertEqual(cfg["retention_videos"], [])
        self.assertEqual(cfg["retention_video"], "")

    def test_switching_to_non_retention_preset_drops_previous_selection(self) -> None:
        # «Стрим + залипалка» -> «Подкаст / Интервью»
        cfg = merge_studio_config(
            {"crop_mode": "split", "retention_preset": "ring_escape"},
            {"crop_mode": "auto", "retention_preset": None, "retention_enabled": False},
        )
        self.assertEqual(cfg["crop_mode"], "auto")
        self.assertIsNone(self._effective_preset(cfg))
        self.assertEqual(cfg["retention_videos"], [])

    @staticmethod
    def _effective_preset(cfg: dict) -> str | None:
        # Пустая строка = залипалки нет; None приходит только как маркер очистки.
        return cfg["retention_preset"] or None

    def test_full_retention_empty_still_gets_default_style(self) -> None:
        cfg = merge_studio_config({"crop_mode": "full_retention", "retention_videos": []})
        self.assertEqual(cfg["retention_preset"], DEFAULT_RETENTION_PRESET)
        self.assertEqual(cfg["retention_videos"], [DEFAULT_RETENTION_PRESET])

    def test_full_retention_explicit_disable_is_not_overridden_by_default(self) -> None:
        cfg = merge_studio_config(
            {"crop_mode": "full_retention"},
            {"retention_enabled": False},
        )
        self.assertEqual(cfg["retention_preset"], "")
        self.assertEqual(cfg["retention_videos"], [])


class TestBuildJobConfigRetentionReset(unittest.TestCase):
    def test_disabled_drops_stale_values(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            job = _job(
                tmp,
                {
                    "crop_mode": "full_retention",
                    "retention_preset": "ring_escape",
                    "retention_videos": ["ring_escape"],
                    "retention_enabled": False,
                },
            )
        self.assertIsNone(job.retention_preset)
        self.assertEqual(job.retention_videos, [])
        self.assertEqual(job.retention_video, "")
        self.assertFalse(job.retention_enabled)

    def test_preset_switch_to_auto_clears_retention(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            job = _job(
                tmp,
                {"crop_mode": "full_retention", "retention_preset": "ring_escape"},
                {
                    "crop_mode": "auto",
                    "retention_preset": None,
                    "retention_videos": None,
                    "retention_enabled": False,
                },
            )
        self.assertEqual(job.crop_mode, "auto")
        self.assertIsNone(job.retention_preset)
        self.assertEqual(job.retention_videos, [])

    def test_multiselect_survives_full_retention(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            job = _job(
                tmp,
                {
                    "crop_mode": "full_retention",
                    "retention_videos": ["a.mp4", "b.mp4"],
                    "retention_preset": "ring_escape",
                },
            )
        self.assertEqual(job.retention_videos, ["a.mp4", "b.mp4"])
        self.assertEqual(job.retention_preset, "ring_escape")

    def test_custom_files_do_not_override_preset_when_none_selected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            job = _job(tmp, {"crop_mode": "auto", "retention_enabled": False})
        self.assertIsNone(job.retention_preset)
        self.assertEqual(job.retention_videos, [])


class TestProcessorRetentionGate(unittest.TestCase):
    def test_non_retention_modes_drop_retention(self) -> None:
        for mode in ("center", "blur", "auto"):
            with self.subTest(mode=mode):
                resolved = processor.resolve_retention_settings(
                    mode,
                    preset="ring_escape",
                    videos=["ring_escape", "mine.mp4"],
                    video="mine.mp4",
                )
                self.assertEqual(resolved, (None, [], ""))

    def test_full_retention_and_split_keep_retention(self) -> None:
        for mode in ("full_retention", "split"):
            with self.subTest(mode=mode):
                preset, videos, video = processor.resolve_retention_settings(
                    mode,
                    preset="ring_escape",
                    videos=["mine.mp4"],
                    video="mine.mp4",
                )
                self.assertEqual(preset, "ring_escape")
                self.assertEqual(videos, ["mine.mp4"])
                self.assertEqual(video, "mine.mp4")

    def test_disabled_drops_retention_even_in_full_retention(self) -> None:
        resolved = processor.resolve_retention_settings(
            "full_retention",
            enabled=False,
            preset="ring_escape",
            videos=["ring_escape"],
            video="ring_escape.mp4",
        )
        self.assertEqual(resolved, (None, [], ""))

    def test_center_command_has_no_retention_input_or_overlay(self) -> None:
        preset, videos, video = processor.resolve_retention_settings(
            "center",
            preset="ring_escape",
            videos=["ring_escape"],
            video="ring_escape.mp4",
        )
        self.assertIsNone(preset)
        cmd = processor.build_command(
            "ffmpeg",
            "src.mp4",
            Segment(0.0, 5.0),
            "out.mp4",
            "center",
            "libx264",
            retention_video=video or None,
        )
        cmd_str = " ".join(cmd)
        self.assertNotIn("-stream_loop", cmd_str)
        self.assertNotIn("[1:v]", cmd_str)
        self.assertNotIn("vstack=inputs=2", cmd_str)

    def test_full_retention_command_keeps_retention_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ret = tmp / "ret.mp4"
            ret.write_bytes(b"ret")
            preset, videos, video = processor.resolve_retention_settings(
                "full_retention",
                preset="ring_escape",
                videos=[],
                video=str(ret),
            )
            self.assertEqual(video, str(ret))
            cmd = processor.build_command(
                "ffmpeg",
                "src.mp4",
                Segment(0.0, 5.0),
                "out.mp4",
                "full_retention",
                "libx264",
                retention_video=video or None,
            )
            cmd_str = " ".join(cmd)
            self.assertIn("-stream_loop", cmd_str)
            self.assertIn("vstack=inputs=2", cmd_str)

    def test_user_files_win_over_preset_in_split_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            user_clip = tmp / "mine.mp4"
            user_clip.write_bytes(b"mp4")
            with mock.patch("core.runtime.retentions_dir", return_value=tmp):
                pool = processor.resolve_retention_videos_pool(
                    ["mine.mp4"], shuffle=False
                )
                chosen = processor.resolve_retention_video_for_clip(
                    "ring_escape",
                    ["mine.mp4"],
                    clip_index=0,
                    shuffled_pool=pool,
                )
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen.name, "mine.mp4")


if __name__ == "__main__":
    unittest.main()
