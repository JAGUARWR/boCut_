"""Тесты лёгкой уникализации: команда, ASS, config_bridge и реальный FFmpeg."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import processor, runtime, uniquifier
from core.processor import Segment
from studio.server import config_bridge
from studio.server.config_bridge import build_job_config


class TestUniquifierPlan(unittest.TestCase):
    @staticmethod
    def _with_plan(plan: uniquifier.UniquifyPlan, **overrides):
        return uniquifier.UniquifyPlan(**{**plan.__dict__, **overrides})

    def test_off_does_not_change_command_at_all(self) -> None:
        base = processor.build_command(
            "ffmpeg", "in.mp4", Segment(0.0, 5.0), "out.mp4", "blur", "libx264"
        )
        off = processor.build_command(
            "ffmpeg", "in.mp4", Segment(0.0, 5.0), "out.mp4", "blur", "libx264",
            uniquify_mode="off",
        )
        self.assertEqual(base, off)

        graph = processor.build_filter_complex("blur", None)
        graph_off = processor.build_filter_complex("blur", None, uniquify=None)
        self.assertEqual(graph, graph_off)

    def test_plan_ranges_and_short_clip(self) -> None:
        plan = uniquifier.make_plan("light", 30.0, seed=7)
        assert plan is not None
        self.assertTrue(0.05 <= plan.trim_start <= 0.20)
        self.assertTrue(0.05 <= plan.trim_end <= 0.20)
        self.assertTrue(0.97 <= plan.speed <= 0.99 or 1.01 <= plan.speed <= 1.03)
        self.assertTrue(1.02 <= plan.zoom <= 1.05)
        self.assertIn(plan.sample_rate, (44100, 48000))
        self.assertIn(plan.audio_bitrate, ("128k", "160k", "192k"))

        short = uniquifier.make_plan("light", 2.0, seed=7)
        assert short is not None
        self.assertEqual(short.trim_start, 0.0)
        self.assertEqual(short.trim_end, 0.0)

    def test_light_no_zoom_has_no_zoom(self) -> None:
        light = uniquifier.make_plan("light", 30.0, seed=11)
        no_zoom = uniquifier.make_plan("light_no_zoom", 30.0, seed=11)
        assert light is not None and no_zoom is not None
        self.assertIn("scale=", uniquifier.video_prefix_filters(light))
        self.assertNotIn("scale=", uniquifier.video_prefix_filters(no_zoom))
        self.assertNotIn("crop=1080:1920:x=", uniquifier.video_prefix_filters(no_zoom))
        self.assertIn("eq=", uniquifier.video_prefix_filters(no_zoom))
        self.assertIn("drawgrid=", uniquifier.video_prefix_filters(no_zoom))

    def test_no_heavy_filters(self) -> None:
        for mode in ("light", "light_no_zoom"):
            plan = uniquifier.make_plan(mode, 30.0, seed=3)
            assert plan is not None
            text = (
                uniquifier.video_prefix_filters(plan)
                + uniquifier.video_suffix_filters(plan)
                + uniquifier.audio_filters(plan)
                + " ".join(uniquifier.metadata_args(plan))
            )
            for banned in ("noise", "unsharp", "geq", "vibrato", "anoisesrc"):
                self.assertNotIn(banned, text)

    def test_command_contains_expected_filters(self) -> None:
        plan = uniquifier.make_plan("light", 5.0, seed=5, now=datetime(2026, 12, 11, tzinfo=UTC))
        assert plan is not None
        cmd = processor.build_command(
            "ffmpeg", "in.mp4", Segment(0.0, 5.0), "out.mp4", "blur", "libx264",
            uniquify_plan=plan,
        )
        joined = " ".join(cmd)
        self.assertIn("eq=contrast=", joined)
        self.assertIn("drawgrid=", joined)
        self.assertIn("fps=30000/1001", joined)
        self.assertIn("asetrate=", joined)
        self.assertIn("-map_metadata -1", joined)
        self.assertIn("+faststart+use_metadata_tags", joined)
        self.assertIn(f"make={plan.make}", joined)
        self.assertIn(f"model={plan.model}", joined)
        self.assertEqual(plan.creation_time[-1], "Z")

    def test_full_retention_and_split_keep_uniquify(self) -> None:
        plan = uniquifier.make_plan("light", 5.0, seed=9)
        assert plan is not None
        for mode in ("full_retention", "split"):
            split = processor.SplitSettings(cam_pct=35, region_locked=True)
            graph = processor.build_filter_complex(
                mode, None, split=split if mode == "split" else None, uniquify=plan
            )
            self.assertIn("[u_pre]", graph)
            self.assertIn("fps=30000/1001", graph)

    def test_subtitles_after_setpts_and_zoom(self) -> None:
        plan = uniquifier.make_plan("light", 60.0, seed=21)
        assert plan is not None
        graph = processor.build_filter_complex(
            "blur", None, subtitles="C:/tmp/sub.ass", uniquify=plan
        )
        self.assertIn("ass=", graph)
        ass_pos = graph.index("ass=")
        self.assertGreater(ass_pos, graph.index(f"setpts=PTS/{plan.speed:.5f}"))
        self.assertGreater(ass_pos, graph.index("fps=30000/1001"))
        self.assertGreater(ass_pos, graph.index("drawgrid="))
        self.assertGreater(ass_pos, graph.index("crop=1080:1920:x="))

    def test_slowdown_output_t_uses_speed(self) -> None:
        plan = uniquifier.make_plan("light", 10.0, seed=2)
        assert plan is not None
        plan = self._with_plan(
            plan, trim_start=0.1, trim_end=0.1, speed=0.97, source_duration=10.0
        )
        cmd = processor.build_command(
            "ffmpeg", "in.mp4", Segment(0.0, 10.0), "out.mp4", "blur", "libx264",
            uniquify_plan=plan,
        )
        t_idx = len(cmd) - 1 - cmd[::-1].index("-t")
        t_val = float(cmd[t_idx + 1])
        trimmed = 10.0 - 0.1 - 0.1
        self.assertGreater(t_val, trimmed)
        self.assertAlmostEqual(t_val, trimmed / 0.97 + 0.05, places=3)


class TestAssAdjust(unittest.TestCase):
    ASS = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:00.40,Default,,0,0,0,,dropped\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,inside\n"
        "Dialogue: 0,0:00:04.90,0:00:05.50,Default,,0,0,0,,edge\n"
    )

    def test_shift_and_speed(self) -> None:
        plan = uniquifier.make_plan("light", 5.0, seed=1)
        assert plan is not None
        # Фиксируем параметры для точной проверки формулы.
        plan = uniquifier.UniquifyPlan(
            **{
                **plan.__dict__,
                "trim_start": 0.5,
                "trim_end": 0.5,
                "speed": 2.0,
                "source_duration": 5.0,
            }
        )
        text = uniquifier.adjust_ass_text(self.ASS, plan)
        self.assertNotIn("dropped", text)  # событие целиком до trim_start
        self.assertNotIn("edge", text)  # событие за end_limit
        self.assertIn("0:00:00.25,0:00:00.75", text)  # (1.0-0.5)/2 .. (2.0-0.5)/2

    def test_short_clip_has_no_trim(self) -> None:
        plan = uniquifier.make_plan("light", 2.0, seed=1)
        assert plan is not None
        self.assertEqual(plan.trim_start, 0.0)
        self.assertEqual(plan.trim_end, 0.0)
        self.assertIsInstance(uniquifier.adjust_ass_text(self.ASS, plan), str)


class TestUniquifierDefaults(unittest.TestCase):
    def test_default_from_settings_env_reaches_job_config(self) -> None:
        with mock.patch.dict(os.environ, {"UNIQUIFY_MODE_DEFAULT": "light"}):
            cfg = config_bridge.default_studio_config()
            self.assertEqual(cfg["uniquify_mode"], "light")
            with tempfile.TemporaryDirectory() as td:
                job = build_job_config(
                    "src.mp4",
                    {},
                    SimpleNamespace(
                        ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None
                    ),
                    Path(td) / "out",
                )
        self.assertEqual(job.uniquify_mode, "light")

    def test_save_settings_updates_default_and_env(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td) / ".env"
            with mock.patch.dict(os.environ, {}, clear=False):
                with mock.patch.object(config_bridge.paths, "configure", lambda: None):
                    saved = config_bridge.save_settings_payload(
                        {"UNIQUIFY_MODE_DEFAULT": "light_no_zoom"}, env_path=env_path
                    )
                self.assertEqual(saved["UNIQUIFY_MODE_DEFAULT"], "light_no_zoom")
                self.assertEqual(
                    config_bridge.default_studio_config()["uniquify_mode"], "light_no_zoom"
                )
                self.assertTrue(env_path.is_file())
                self.assertIn("UNIQUIFY_MODE_DEFAULT", env_path.read_text(encoding="utf-8"))

    def test_standard_preset_without_mode_keeps_explicit_choice(self) -> None:
        merged = config_bridge.merge_studio_config(
            {"uniquify_mode": "light"},
            {"crop_mode": "auto", "sub_model": "small", "retention_preset": ""},
        )
        self.assertEqual(merged["uniquify_mode"], "light")

    def test_custom_preset_restores_saved_mode(self) -> None:
        merged = config_bridge.merge_studio_config(
            {"uniquify_mode": "light"},
            {"uniquify_mode": "light_no_zoom"},
        )
        self.assertEqual(merged["uniquify_mode"], "light_no_zoom")


class TestConfigBridgeAndFfmpeg(unittest.TestCase):
    def test_config_bridge_passes_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            job = build_job_config(
                "src.mp4",
                {"uniquify_mode": "light"},
                SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None),
                Path(td) / "out",
            )
        self.assertEqual(job.uniquify_mode, "light")

        with tempfile.TemporaryDirectory() as td:
            job = build_job_config(
                "src.mp4",
                {"uniquify_mode": "unknown"},
                SimpleNamespace(ffmpeg="ffmpeg", ffprobe="ffprobe", encoder="libx264", hardware=None),
                Path(td) / "out",
            )
        self.assertEqual(job.uniquify_mode, "off")

    def _ffmpeg(self) -> str | None:
        return runtime.find_ffmpeg() or shutil.which("ffmpeg")

    def _ffprobe_json(self, ffprobe: str, path: Path) -> dict:
        proc = subprocess.run(
            [
                ffprobe, "-v", "error", "-show_entries",
                "stream=codec_type,codec_name,avg_frame_rate,r_frame_rate,sample_rate,channels",
                "-show_entries", "format=duration",
                "-show_entries", "format_tags=make,model,software,creation_time,encoder",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr[-800:])
        return json.loads(proc.stdout or "{}")

    def test_real_ffmpeg_smoke_light_modes(self) -> None:
        ffmpeg = self._ffmpeg()
        if not ffmpeg:
            self.skipTest("ffmpeg не найден")
        ffprobe = runtime.find_ffprobe() or shutil.which("ffprobe") or str(
            Path(ffmpeg).with_name("ffprobe.exe")
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.mp4"
            make = subprocess.run(
                [
                    ffmpeg, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=3",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", "-shortest", str(src),
                ],
                capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(make.returncode, 0, make.stderr[-800:])

            for mode in ("light", "light_no_zoom"):
                out = root / f"out_{mode}.mp4"
                plan = uniquifier.make_plan(
                    mode, 3.0, seed=123, now=datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
                )
                assert plan is not None
                cmd = processor.build_command(
                    ffmpeg, src, Segment(0.0, 3.0), out, "blur", "libx264",
                    uniquify_plan=plan,
                )
                run = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
                self.assertEqual(run.returncode, 0, run.stderr[-1200:])
                self.assertTrue(out.is_file() and out.stat().st_size > 10000)

                meta = self._ffprobe_json(ffprobe, out)
                streams = meta.get("streams", [])
                video = next(s for s in streams if s.get("codec_type") == "video")
                audio = next(s for s in streams if s.get("codec_type") == "audio")
                self.assertEqual(video.get("codec_name"), "h264")
                self.assertIn(
                    video.get("avg_frame_rate"), ("30000/1001", "29.97", "29.970")
                )
                self.assertEqual(audio.get("codec_name"), "aac")
                self.assertIn(int(audio.get("sample_rate", 0)), (44100, 48000))
                self.assertEqual(int(audio.get("channels", 0)), 2)

                tags = {k.lower(): v for k, v in (meta.get("format", {}).get("tags") or {}).items()}
                self.assertEqual(tags.get("make"), plan.make)
                self.assertEqual(tags.get("model"), plan.model)
                self.assertEqual(tags.get("software"), plan.software)
                self.assertIn(plan.creation_time, tags.get("creation_time", ""))
                self.assertFalse(tags.get("encoder", "").startswith("Lavf"))
                self.assertEqual(list(root.glob("*.ass")), [])

            slow = uniquifier.make_plan("light", 3.0, seed=321)
            assert slow is not None
            slow = uniquifier.UniquifyPlan(
                **{
                    **slow.__dict__,
                    "trim_start": 0.06,
                    "trim_end": 0.06,
                    "speed": 0.97,
                    "source_duration": 3.0,
                }
            )
            slow_out = root / "out_slow.mp4"
            slow_cmd = processor.build_command(
                ffmpeg, src, Segment(0.0, 3.0), slow_out, "blur", "libx264",
                uniquify_plan=slow,
            )
            slow_run = subprocess.run(slow_cmd, capture_output=True, text=True, timeout=180)
            self.assertEqual(slow_run.returncode, 0, slow_run.stderr[-1200:])
            slow_meta = self._ffprobe_json(ffprobe, slow_out)
            trimmed = 3.0 - slow.trim_start - slow.trim_end
            expected = trimmed / slow.speed
            self.assertGreaterEqual(
                float(slow_meta["format"]["duration"]) + 0.1, expected
            )
