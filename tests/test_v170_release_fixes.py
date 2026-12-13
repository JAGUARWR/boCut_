"""Офлайн-тесты фиксов v1.7.0: токен бота, хромакей баннера, залипалка."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bot import config as bot_config
from core import banner_utils, downloader, processor
from core.processor import BannerSettings, SplitSettings
from core.splitter import Segment
from studio.server import config_bridge


class TestBotSettingsRoundTrip(unittest.TestCase):
    def test_token_and_ids_survive_ui_scale_save(self) -> None:
        token = "123456789:ABCdefGHIjklMNOpqrSTUvwx7890"
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("UI_SCALE=1\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=False):
                for key in ("TG_BOT_TOKEN", "TG_ALLOWED_USER_IDS", "UI_SCALE"):
                    os.environ.pop(key, None)

                first = config_bridge.save_settings_payload(
                    {
                        "TG_BOT_TOKEN": token,
                        "TG_ALLOWED_USER_IDS": "123456789, 987654321",
                        "UI_SCALE": "1.1",
                    },
                    env_path=env_path,
                )
                self.assertTrue(first["TG_BOT_TOKEN_SET"])
                self.assertTrue(first["TG_BOT_TOKEN"].endswith("7890"))
                self.assertEqual(first["TG_ALLOWED_USER_IDS"], "123456789, 987654321")

                # Сохранение только UI_SCALE не должно затирать токен/ID.
                second = config_bridge.save_settings_payload(
                    {"UI_SCALE": "1.2"}, env_path=env_path
                )
                self.assertTrue(second["TG_BOT_TOKEN_SET"])
                self.assertEqual(second["TG_ALLOWED_USER_IDS"], "123456789, 987654321")
                raw = env_path.read_text(encoding="utf-8")
                self.assertIn(f"TG_BOT_TOKEN={token}", raw)
                parsed = config_bridge.get_masked_settings(env_path=env_path)
                self.assertTrue(parsed["TG_BOT_TOKEN_SET"])
                self.assertTrue(parsed["TG_BOT_TOKEN"].endswith("7890"))
                self.assertEqual(
                    parsed["TG_ALLOWED_USER_IDS"], "123456789, 987654321"
                )
                self.assertEqual(os.environ.get("TG_BOT_TOKEN"), token)
                self.assertEqual(os.environ.get("TG_ALLOWED_USER_IDS"), "123456789, 987654321")

                # Маска из формы не должна перезаписывать реальный токен.
                masked = second["TG_BOT_TOKEN"]
                config_bridge.save_settings_payload(
                    {"TG_BOT_TOKEN": masked, "TG_ALLOWED_USER_IDS": "555"},
                    env_path=env_path,
                )
                raw = env_path.read_text(encoding="utf-8")
                self.assertIn(f"TG_BOT_TOKEN={token}", raw)
                self.assertNotIn(f"TG_BOT_TOKEN={masked}", raw)

    def test_bot_config_accepts_space_and_semicolon_ids(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "TG_BOT_TOKEN": "123456789:ABCdefGHIjklMNOpqrSTUvwx7890",
                "TG_ALLOWED_USER_IDS": "111 222,333; 444",
            },
            clear=False,
        ):
            cfg = bot_config.load_bot_config()
        self.assertEqual(cfg.allowed_ids, {111, 222, 333, 444})


class TestBannerChromaRender(unittest.TestCase):
    def _graph(self, mode: str, path: str = "banner.mp4") -> str:
        split = SplitSettings(region=(0.2, 0.3, 0.4, 0.25), region_locked=True)
        banner = BannerSettings(
            path=path,
            key_mode="green",
            key_color="#14C832",
            key_similarity=0.22,
            key_blend=0.08,
        )
        return processor.build_filter_complex(
            mode,
            banner,
            split=split,
            retention_video=Path("retention.mp4"),
            retention_input_idx=1,
            banner_input_idx=2,
            source_size=(1920, 1080),
        )

    def test_key_before_scale_and_rgba_for_all_crop_modes(self) -> None:
        for mode in ("center", "split", "webcam_retention", "webcam_blur"):
            graph = self._graph(mode)
            self.assertIn("colorkey=0x14C832:0.220:0.080", graph)
            self.assertIn("format=rgba,colorkey=0x14C832", graph)
            self.assertIn("colorkey=0x14C832:0.220:0.080,format=rgba,fps=30,scale=", graph)
            self.assertLess(graph.index("colorkey="), graph.index("[bn]"))
            self.assertIn("overlay=", graph)

    def test_static_png_banner_does_not_use_shortest_overlay(self) -> None:
        graph = self._graph("center", path="banner.png")
        overlay = graph[graph.index("[base][bn]overlay="):]
        self.assertNotIn("shortest=1", overlay)
        # Ключ для PNG тоже строится, но одиночный кадр не должен
        # ограничивать длительность клипа через shortest=1.
        self.assertIn("colorkey=0x14C832", graph)

    def test_normalize_key_color_accepts_common_formats(self) -> None:
        for raw in ("#14c832", "14C832", "0x14C832", "0X14C832"):
            self.assertEqual(banner_utils.normalize_key_color(raw), "0x14C832")
        self.assertEqual(banner_utils.normalize_key_color("not-a-color"), "0x00B140")


class TestRetentionEndingFreeze(unittest.TestCase):
    def _cmd(self, mode: str = "full_retention") -> list[str]:
        split = SplitSettings(region=(0.2, 0.3, 0.4, 0.25), region_locked=True)
        return processor.build_command(
            "ffmpeg",
            "input.mp4",
            Segment(0.0, 30.0),
            "out.mp4",
            crop_mode=mode,
            encoder="libx264",
            split=split,
            retention_video=Path("retention.mp4"),
            retention_start_sec=2.0,
            retention_height_pct=50,
        )

    def _graph(self, cmd: list[str]) -> str:
        return cmd[cmd.index("-filter_complex") + 1]

    def test_retention_input_is_looped_before_i(self) -> None:
        cmd = self._cmd()
        loop_idx = cmd.index("-stream_loop")
        self.assertEqual(cmd[loop_idx + 1], "-1")
        ret_idx = cmd.index("retention.mp4")
        self.assertLess(loop_idx, ret_idx)
        self.assertEqual(cmd[ret_idx - 1], "-i")

    def test_unified_fps_pts_sar_and_shortest_vstack(self) -> None:
        graph = self._graph(self._cmd("full_retention"))
        self.assertIn("fps=30", graph)
        self.assertIn("setpts=PTS-STARTPTS", graph)
        self.assertIn("setsar=1", graph)
        self.assertIn("vstack=inputs=2:shortest=1", graph)
        self.assertIn("overlay=(W-w)/2:(H-h)/2:shortest=1", graph)

    def test_output_duration_is_explicit_and_audio_aligned(self) -> None:
        cmd = self._cmd("full_retention")
        joined = " ".join(cmd)
        self.assertIn("-fps_mode cfr", joined)
        self.assertIn("-shortest", joined)
        self.assertEqual(cmd[cmd.index("-t") + 1], "30.000")
        self.assertIn("aresample=async=1:first_pts=0", joined)

    def test_webcam_retention_also_loops_and_shortest(self) -> None:
        cmd = self._cmd("webcam_retention")
        graph = self._graph(cmd)
        self.assertIn("-stream_loop", cmd)
        self.assertIn("[cam_ret][bot_ret]vstack=inputs=2:shortest=1", graph)
        self.assertIn("fps=30", graph)

    def test_local_cut_encode_forces_cfr_and_async_audio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "input.mp4"
            source.write_bytes(b"input")
            out = folder / "out.mp4"
            commands: list[list[str]] = []

            def _fake_run(cmd, **_kwargs):
                commands.append(cmd)
                if "-c" in cmd and "copy" in cmd:
                    out.write_bytes(b"x" * 20000)
                else:
                    out.write_bytes(b"x" * 20000)
                return 0, ""

            def _fake_probe(_ffprobe, path):
                if Path(path) == out:
                    return 1.0  # copy-версия короче запрошенного -> encode
                return 120.0

            with (
                mock.patch.object(downloader, "_run_ffmpeg_cancellable", side_effect=_fake_run),
                mock.patch.object(downloader, "_probe_duration_seconds", side_effect=_fake_probe),
            ):
                downloader.cut_local_section(source, out, 10.0, 40.0, folder)
            self.assertGreaterEqual(len(commands), 2)
            encode = " ".join(commands[-1])
            self.assertIn("-fps_mode cfr", encode)
            self.assertIn("aresample=async=1:first_pts=0", encode)


if __name__ == "__main__":
    unittest.main()
